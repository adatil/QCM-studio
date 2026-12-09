# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rendu léger de formules LaTeX en images RGBA via ``matplotlib.mathtext`` (avec cache).

Utilisé pour afficher proprement les expressions mathématiques (exposants, fractions,
racines, symboles) dans l'encadré « Attendu : … » des copies annotées sans dépendre
d'une compilation ``pdflatex``.
"""

from __future__ import annotations

import io
import re
from functools import lru_cache
from typing import Any

from PIL import Image, ImageDraw

_MATH_TRIGGER_RE = re.compile(r"[\\^_{}]")
_WRAPPER_RE = re.compile(r"^\s*(?:\$\$?(.*?)\$\$?|\\\((.*?)\\\)|\\\[(.*?)\\\])\s*$", re.DOTALL)


def _clean_latex_for_mathtext(raw_latex: str) -> str:
    """Nettoie une expression LaTeX pour ``matplotlib.mathtext``."""
    text = (raw_latex or "").strip()
    if not text:
        return ""
    m = _WRAPPER_RE.match(text)
    if m:
        text = next((g for g in m.groups() if g is not None), text).strip()
    if not text:
        return ""
    # Remplacements courants non supportés nativement par mathtext
    text = text.replace(r"\dfrac", r"\frac").replace(r"\tfrac", r"\frac")
    text = text.replace(r"\text{", r"\mathrm{").replace(r"\textbf{", r"\mathbf{")
    text = text.replace(r"\mathbb{R}", r"\mathbf{R}").replace(r"\mathbb{N}", r"\mathbf{N}")
    text = text.replace(r"\mathbb{Z}", r"\mathbf{Z}").replace(r"\mathbb{Q}", r"\mathbf{Q}")
    text = text.replace(r"\euro", "€")
    return text


def needs_math_render(raw_latex: str) -> bool:
    """Indique si l'expression contient une syntaxe LaTeX justifiant ``mathtext``."""
    return bool(raw_latex and _MATH_TRIGGER_RE.search(raw_latex))


@lru_cache(maxsize=256)
def _render_mathtext_png(clean_expr: str, font_px: int, color: tuple[int, int, int]) -> bytes | None:
    """Rend une expression mathtext en PNG RGBA (mis en cache par formule/taille/couleur)."""
    try:
        from matplotlib import mathtext
        from matplotlib.font_manager import FontProperties
    except ImportError:
        return None

    dpi = 180
    # Convertit la hauteur cible en pixels vers des points typographiques à 180 DPI
    pt_size = max(7.0, float(font_px) * 72.0 / dpi * 1.15)
    hex_color = f"#{color[0]:02x}{color[1]:02x}{color[2]:02x}"
    buf = io.BytesIO()
    try:
        mathtext.math_to_image(
            f"${clean_expr}$",
            buf,
            dpi=dpi,
            format="png",
            prop=FontProperties(size=pt_size),
            color=hex_color,
        )
    except Exception:
        return None
    return buf.getvalue()


def render_latex_math_image(
    raw_latex: str,
    *,
    font_px: int = 20,
    color: tuple[int, int, int] = (185, 0, 0),
    max_width: int | None = None,
) -> Image.Image | None:
    """Retourne une image RGBA rognée de la formule LaTeX, ou ``None`` en cas de repli."""
    if not needs_math_render(raw_latex):
        return None
    clean_expr = _clean_latex_for_mathtext(raw_latex)
    if not clean_expr:
        return None
    png_bytes = _render_mathtext_png(clean_expr, int(font_px), color)
    if not png_bytes:
        return None
    try:
        img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    except Exception:
        return None
    bbox = img.getbbox()
    if bbox:
        img = img.crop(bbox)
    if max_width and max_width > 20 and img.width > max_width:
        ratio = max_width / float(img.width)
        new_h = max(8, int(round(img.height * ratio)))
        img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
    return img


def render_expected_line_image(
    prefix: str,
    raw_latex: str,
    *,
    font: Any,
    font_px: int = 20,
    color: tuple[int, int, int] = (185, 0, 0),
    max_width: int | None = None,
) -> Image.Image | None:
    """Compose ``prefix`` (ex. ``'Attendu : '``) suivi de la formule LaTeX rendue en RGBA."""
    if not raw_latex:
        return None
    probe = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(probe)
    left, top, right, bottom = pdraw.textbbox((0, 0), prefix, font=font)
    pw = max(1, right - left)
    ph = max(1, bottom - top)
    gap = max(3, int(round(font_px * 0.2)))
    avail_math_w = (max_width - pw - gap) if (max_width and max_width > pw + gap + 20) else None
    math_img = render_latex_math_image(raw_latex, font_px=font_px, color=color, max_width=avail_math_w)
    if math_img is None:
        return None

    total_w = pw + gap + math_img.width
    total_h = max(ph, math_img.height)
    canvas = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(canvas)
    text_y = (total_h - ph) // 2 - top
    cdraw.text((-left, text_y), prefix, fill=(*color, 255), font=font)
    math_y = (total_h - math_img.height) // 2
    canvas.paste(math_img, (pw + gap, math_y), math_img)
    return canvas
