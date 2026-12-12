#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Extrait les questions d'automatismes (BO 2025, 6 thèmes × 2 niveaux : 2nde & 1ere)
depuis la banque active (`<banque>/{2nde,1ere}/maths/automatismes/*.tex` — domaine
« automatismes » des maths ; ancien rangement `<banque>/<niveau>/automatismes/` accepté —,
option `--banque`) et
génère les fichiers JSON prêts pour les modules HTML autonomes Éléa/Moodle
(zéro CDN externe) :
  - scratch/elea_data_2nde.json
  - scratch/elea_data_1ere.json
"""

from __future__ import annotations

import html
import json
import random
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# 6 thèmes officiels BO 2025 (exclut volontairement suites-analyse.tex et exponentielle.tex)
THEMES_BO_2025 = [
    "calcul-numerique",
    "proportions-pourcentages",
    "evolutions-variations",
    "fonctions-representations",
    "statistiques",
    "probabilites",
]

LEVEL_OUTPUTS = {
    "2nde": ROOT / "scratch" / "elea_data_2nde.json",
    "1ere": ROOT / "scratch" / "elea_data_1ere.json",
}

MATH_SYMBOLS = {
    "times": "×",
    "div": "÷",
    "pm": "±",
    "mp": "∓",
    "le": "≤",
    "leqslant": "≤",
    "ge": "≥",
    "geqslant": "≥",
    "neq": "≠",
    "ne": "≠",
    "approx": "≈",
    "equiv": "≡",
    "infty": "∞",
    "cup": "∪",
    "cap": "∩",
    "in": "∈",
    "notin": "∉",
    "subset": "⊂",
    "subseteq": "⊆",
    "setminus": "∖",
    "emptyset": "∅",
    "varnothing": "∅",
    "dots": "…",
    "ldots": "…",
    "cdots": "⋯",
    "cdot": "·",
    "to": "→",
    "rightarrow": "→",
    "leftarrow": "←",
    "Rightarrow": "⇒",
    "Leftarrow": "⇐",
    "Leftrightarrow": "⇔",
    "iff": "⇔",
    "circ": "°",
    "degree": "°",
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "Delta": "Δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "theta": "θ",
    "lambda": "λ",
    "mu": "μ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "Sigma": "Σ",
    "tau": "τ",
    "phi": "φ",
    "varphi": "φ",
    "omega": "ω",
    "Omega": "Ω",
    "R": "ℝ",
    "N": "ℕ",
    "Z": "ℤ",
    "Q": "ℚ",
    "D": "𝔻",
    "C": "ℂ",
}

BLACKBOARD_MAP = {
    "R": "ℝ",
    "N": "ℕ",
    "Z": "ℤ",
    "Q": "ℚ",
    "D": "𝔻",
    "C": "ℂ",
}


# ---------------------------------------------------------------------------
# Utilitaires de parsing équilibré LaTeX
# ---------------------------------------------------------------------------

def skip_ws(s: str, pos: int) -> int:
    n = len(s)
    while pos < n and s[pos] in " \t\r\n":
        pos += 1
    return pos


def extract_braced(s: str, pos: int) -> tuple[str, int]:
    """Extrait le contenu entre `{` et `}` équilibrés à partir de `pos`."""
    pos = skip_ws(s, pos)
    if pos >= len(s) or s[pos] != "{":
        raise ValueError(f"Attendu '{{' à l'offset {pos}: {s[pos:pos+30]!r}")
    depth = 0
    start = pos + 1
    i = pos
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    raise ValueError(f"Accolade non fermée à partir de {pos}: {s[pos:pos+40]!r}")


def extract_optional_bracket(s: str, pos: int) -> tuple[str | None, int]:
    """Extrait un argument optionnel `[...]` s'il est présent à `pos`."""
    p = skip_ws(s, pos)
    if p >= len(s) or s[p] != "[":
        return None, pos
    depth = 0
    start = p + 1
    i = p
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return s[start:i], i + 1
        i += 1
    return None, pos


def strip_latex_comments(text: str) -> str:
    """Supprime les commentaires LaTeX (% jusqu'en fin de ligne) sans toucher à \\%."""
    out_lines = []
    for line in text.splitlines():
        i = 0
        n = len(line)
        cut = n
        while i < n:
            if line[i] == "\\":
                i += 2
                continue
            if line[i] == "%":
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


def resolve_qcmoucourt(tex: str, pick_short: bool) -> str:
    """Remplace chaque \\qcmoucourt{arg1}{arg2} par arg1 (QCM) ou arg2 (réponse courte)."""
    needle = "\\qcmoucourt"
    out = []
    i = 0
    n = len(tex)
    while i < n:
        idx = tex.find(needle, i)
        if idx == -1:
            out.append(tex[i:])
            break
        # Vérifier que ce n'est pas un préfixe d'une autre commande
        after = idx + len(needle)
        if after < n and tex[after].isalpha():
            out.append(tex[i:after])
            i = after
            continue
        out.append(tex[i:idx])
        arg1, pos = extract_braced(tex, after)
        arg2, pos = extract_braced(tex, pos)
        out.append(arg2 if pick_short else arg1)
        i = pos
    return "".join(out)


def find_matching_end(s: str, env_name: str, start_after_begin: int) -> tuple[int, int]:
    """Trouve l'index de `\\end{env_name}` correspondant (en gérant l'imbrication)."""
    begin_pat = f"\\begin{{{env_name}}}"
    end_pat = f"\\end{{{env_name}}}"
    depth = 1
    i = start_after_begin
    while depth > 0:
        next_b = s.find(begin_pat, i)
        next_e = s.find(end_pat, i)
        if next_e == -1:
            raise ValueError(f"\\end{{{env_name}}} introuvable")
        if next_b != -1 and next_b < next_e:
            depth += 1
            i = next_b + len(begin_pat)
        else:
            depth -= 1
            if depth == 0:
                return next_e, next_e + len(end_pat)
            i = next_e + len(end_pat)
    raise ValueError(f"\\end{{{env_name}}} introuvable")


def split_top_level(s: str, sep: str) -> list[str]:
    """Découpe `s` sur `sep` hors accolades et hors environnements imbriqués."""
    parts = []
    buf = []
    i = 0
    n = len(s)
    brace_depth = 0
    math_mode = False
    while i < n:
        if s[i] == "\\":
            if sep == "\\\\" and brace_depth == 0 and s.startswith("\\\\", i):
                # Vérifier qu'on n'est pas dans un sous-environnement
                parts.append("".join(buf))
                buf = []
                i += 2
                # Ignorer éventuel [0.5em]
                _, i = extract_optional_bracket(s, i)
                continue
            buf.append(s[i : i + 2])
            i += 2
            continue
        if s[i] == "$":
            math_mode = not math_mode
            buf.append("$")
            i += 1
            continue
        if s[i] == "{":
            brace_depth += 1
        elif s[i] == "}":
            brace_depth = max(0, brace_depth - 1)
        if sep != "\\\\" and brace_depth == 0 and not math_mode and s.startswith(sep, i):
            parts.append("".join(buf))
            buf = []
            i += len(sep)
            continue
        buf.append(s[i])
        i += 1
    parts.append("".join(buf))
    return parts


# ---------------------------------------------------------------------------
# Conversion LaTeX -> HTML (sans CDN)
# ---------------------------------------------------------------------------

def _read_script_arg(s: str, pos: int) -> tuple[str, int]:
    """Lit l'argument d'un exposant `^` ou indice `_` (soit `{...}`, soit `\\cmd`, soit 1 caractère)."""
    pos = skip_ws(s, pos)
    if pos >= len(s):
        return "", pos
    if s[pos] == "{":
        return extract_braced(s, pos)
    if s[pos] == "\\":
        j = pos + 1
        while j < len(s) and s[j].isalpha():
            j += 1
        if j == pos + 1 and j < len(s):
            j += 1
        return s[pos:j], j
    return s[pos], pos + 1


def convert_pmatrix_to_html(inner: str) -> str:
    """Convertit le contenu d'un `\\begin{pmatrix}...\\end{pmatrix}` en vecteur/matrice HTML."""
    rows = [r.strip() for r in split_top_level(inner.strip(), "\\\\") if r.strip()]
    parsed_rows = [[math_to_html(c.strip()) for c in split_top_level(r, "&")] for r in rows]
    max_cols = max((len(r) for r in parsed_rows), default=1)
    if max_cols == 1:
        cells = "".join(f"<span>{r[0]}</span>" for r in parsed_rows)
        return (
            '<span class="vec">'
            '<span class="vec-paren">(</span>'
            f'<span class="vec-col">{cells}</span>'
            '<span class="vec-paren">)</span>'
            "</span>"
        )
    # Matrice multi-colonnes
    row_html = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
        for r in parsed_rows
    )
    return (
        '<span class="vec">'
        '<span class="vec-paren">(</span>'
        f'<table class="matrix-inner">{row_html}</table>'
        '<span class="vec-paren">)</span>'
        "</span>"
    )


def math_to_html(expr: str) -> str:
    """Convertit une expression mathématique LaTeX (sans les `$`) en HTML propre."""
    out: list[str] = []
    i = 0
    n = len(expr)

    while i < n:
        ch = expr[i]

        # Espaces simples
        if ch in " \t\r\n":
            if out and not out[-1].endswith(" "):
                out.append(" ")
            i += 1
            continue

        # Exposant ^
        if ch == "^":
            arg, i = _read_script_arg(expr, i + 1)
            if arg.strip() in ("\\circ", "\\degree"):
                out.append("°")
            else:
                out.append(f"<sup>{math_to_html(arg)}</sup>")
            continue

        # Indice _
        if ch == "_":
            arg, i = _read_script_arg(expr, i + 1)
            out.append(f"<sub>{math_to_html(arg)}</sub>")
            continue

        # Groupe { ... } (ex: {,}, {-1})
        if ch == "{":
            inner, i = extract_braced(expr, i)
            if inner == ",":
                out.append(",")
            else:
                out.append(math_to_html(inner))
            continue

        # Commandes LaTeX \...
        if ch == "\\":
            if i + 1 >= n:
                i += 1
                continue
            nxt = expr[i + 1]

            # Commandes à 1 caractère non alphabétique
            if not nxt.isalpha():
                i += 2
                if nxt == ",":
                    out.append("\u202f")
                elif nxt == ";":
                    out.append("\u2009")
                elif nxt == ":":
                    out.append("\u2009")
                elif nxt == "!":
                    pass
                elif nxt == " ":
                    out.append("&nbsp;")
                elif nxt == "%":
                    out.append("%")
                elif nxt == "{":
                    out.append("{")
                elif nxt == "}":
                    out.append("}")
                elif nxt == "|":
                    out.append("‖")
                elif nxt == "\\":
                    out.append("<br>")
                else:
                    out.append(html.escape(nxt))
                continue

            # Lire le nom de la commande
            j = i + 1
            while j < n and expr[j].isalpha():
                j += 1
            cmd = expr[i + 1 : j]
            i = j

            # Environnements en mode math (ex: pmatrix)
            if cmd == "begin":
                env_name, i = extract_braced(expr, i)
                end_pos, after_end = find_matching_end(expr, env_name, i)
                inner = expr[i:end_pos]
                i = after_end
                if env_name in ("pmatrix", "bmatrix", "vmatrix", "matrix"):
                    out.append(convert_pmatrix_to_html(inner))
                else:
                    out.append(math_to_html(inner))
                continue

            if cmd in ("dfrac", "frac", "tfrac"):
                num, i = extract_braced(expr, i)
                den, i = extract_braced(expr, i)
                out.append(
                    '<span class="frac">'
                    f'<span class="num">{math_to_html(num)}</span>'
                    f'<span class="den">{math_to_html(den)}</span>'
                    "</span>"
                )
                continue

            if cmd == "sqrt":
                opt, i = extract_optional_bracket(expr, i)
                rad, i = extract_braced(expr, i)
                rad_html = math_to_html(rad)
                prefix = f"<sup>{math_to_html(opt)}</sup>" if opt else ""
                out.append(f'{prefix}<span class="sqrt">√<span class="radicand">{rad_html}</span></span>')
                continue

            if cmd in ("overline", "bar"):
                inner, i = extract_braced(expr, i)
                out.append(f'<span class="overline">{math_to_html(inner)}</span>')
                continue

            if cmd in ("vec", "overrightarrow"):
                inner, i = extract_braced(expr, i)
                out.append(f'<span class="vec-arrow">{math_to_html(inner)}</span>')
                continue

            if cmd in ("text", "textrm", "mathrm", "mbox"):
                inner, i = extract_braced(expr, i)
                out.append(f'<span class="math-text">{text_to_html(inner)}</span>')
                continue

            if cmd == "textbf":
                inner, i = extract_braced(expr, i)
                out.append(f"<strong>{text_to_html(inner)}</strong>")
                continue

            if cmd == "texttt":
                inner, i = extract_braced(expr, i)
                out.append(f"<code>{html.escape(inner)}</code>")
                continue

            if cmd == "mathbb":
                inner, i = extract_braced(expr, i)
                key = inner.strip()
                out.append(BLACKBOARD_MAP.get(key, f"<strong>{html.escape(key)}</strong>"))
                continue

            if cmd == "mathcal":
                inner, i = extract_braced(expr, i)
                out.append(f'<span class="mathcal">{html.escape(inner.strip())}</span>')
                continue

            if cmd in ("left", "right", "big", "Big", "bigg", "Bigg"):
                i = skip_ws(expr, i)
                if i < n:
                    if expr[i] == ".":
                        i += 1
                    elif expr[i] == "\\":
                        if i + 1 < n and expr[i + 1] in "{}|":
                            out.append("‖" if expr[i + 1] == "|" else expr[i + 1])
                            i += 2
                    else:
                        out.append(html.escape(expr[i]))
                        i += 1
                continue

            if cmd == "quad":
                out.append("&emsp;")
                continue

            if cmd == "qquad":
                out.append("&emsp;&emsp;")
                continue

            if cmd in ("displaystyle", "textstyle", "scriptstyle", "limits", "nolimits"):
                continue

            if cmd in MATH_SYMBOLS:
                out.append(MATH_SYMBOLS[cmd])
                continue

            # Fonctions mathématiques usuelles (ln, exp, sin, cos, tan, log, lim, max, min)
            if cmd in ("ln", "exp", "sin", "cos", "tan", "log", "lim", "max", "min", "mod"):
                out.append(cmd)
                continue

            # Fallback : garder le nom proprement (ne devrait pas arriver sur notre corpus)
            out.append(html.escape(cmd))
            continue

        # Caractères ordinaires en mode math
        if ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == "&":
            out.append("&amp;")
        elif ch == "-":
            out.append("−")
        elif ch == "'":
            out.append("′")
        else:
            out.append(ch)
        i += 1

    res = "".join(out).strip()
    # Nettoyer les espaces autour de la virgule décimale ou des signes superflus
    res = re.sub(r"\s{2,}", " ", res)
    return res


def convert_tabular_to_html(inner: str) -> str:
    """Convertit un `\\begin{tabular}{...}...\\end{tabular}` en `<table class="data-table">`."""
    # Enlever l'argument de spécification de colonnes `{|c|c|...}`
    _, pos = extract_braced(inner, 0)
    body = inner[pos:]
    # Supprimer \hline et \cline{...}
    body = re.sub(r"\\cline\{[^}]*\}", "", body)
    body = re.sub(r"\\hline\b", "", body)
    raw_rows = split_top_level(body, "\\\\")

    rows: list[list[str]] = []
    for r in raw_rows:
        r_clean = r.strip()
        if not r_clean:
            continue
        cells = [text_to_html(c.strip()) for c in split_top_level(r_clean, "&")]
        rows.append(cells)

    if not rows:
        return ""

    html_rows = []
    for idx, cells in enumerate(rows):
        tag = "th" if idx == 0 else "td"
        row_inner = "".join(f"<{tag}>{c}</{tag}>" for c in cells)
        html_rows.append(f"<tr>{row_inner}</tr>")
    return '<table class="data-table">' + "".join(html_rows) + "</table>"


def convert_minipage_code_to_html(inner: str) -> str:
    """Convertit un `\\begin{minipage}{...}\\ttfamily ...\\end{minipage}` en bloc `<pre class="code-block">`."""
    # Ignorer l'argument de largeur `{...}`
    _, pos = extract_braced(inner, 0)
    body = inner[pos:]
    body = re.sub(r"\\ttfamily\b", "", body)
    body = re.sub(r"\\hspace\*?\{[^}]*\}[ \t]?", "\x00INDENT\x00", body)
    body = re.sub(r"\\quad(?![a-zA-Z])[ \t]?", "\x00INDENT\x00", body)
    body = body.replace("\\%", "%").replace("\\_", "_")
    code_lines = []
    for raw in re.split(r"\\\\(?:\[[^\]]*\])?", body):
        s = raw.strip()
        if not s:
            continue
        s = s.replace("\x00INDENT\x00", "    ")
        code_lines.append(html.escape(s))
    return '<pre class="code-block"><code>' + "\n".join(code_lines) + "</code></pre>"


def convert_itemize_to_html(inner: str) -> str:
    """Convertit un `\\begin{itemize}...\\end{itemize}` en `<ul class="q-list">`."""
    items = re.split(r"\\item\b", inner)
    li_parts = []
    for item in items[1:]:
        content = text_to_html(item.strip())
        if content:
            li_parts.append(f"<li>{content}</li>")
    return '<ul class="q-list">' + "".join(li_parts) + "</ul>"


def text_to_html(tex: str) -> str:
    """Convertit un fragment LaTeX (texte + maths + environnements) en HTML autonome."""
    out: list[str] = []
    i = 0
    n = len(tex)

    while i < n:
        ch = tex[i]

        # Math inline $ ... $
        if ch == "$":
            # Chercher le $ fermant (non échappé)
            j = i + 1
            while j < n:
                if tex[j] == "\\":
                    j += 2
                    continue
                if tex[j] == "$":
                    break
                j += 1
            if j < n and tex[j] == "$":
                math_expr = tex[i + 1 : j]
                out.append(f'<span class="math">{math_to_html(math_expr)}</span>')
                i = j + 1
                continue
            out.append("$")
            i += 1
            continue

        # Commandes LaTeX
        if ch == "\\":
            if i + 1 >= n:
                i += 1
                continue
            nxt = tex[i + 1]

            # Math display \[ ... \]
            if nxt == "[":
                end_idx = tex.find("\\]", i + 2)
                if end_idx != -1:
                    math_expr = tex[i + 2 : end_idx]
                    out.append(f'<div class="math-display">{math_to_html(math_expr)}</div>')
                    i = end_idx + 2
                    continue

            # Retour à la ligne \\ ou \\[0.5em]
            if nxt == "\\":
                _, i = extract_optional_bracket(tex, i + 2)
                out.append("<br>")
                continue

            # Commandes à 1 caractère non alphabétique
            if not nxt.isalpha():
                i += 2
                if nxt == ",":
                    out.append("\u202f")
                elif nxt == ";":
                    out.append("\u2009")
                elif nxt == " ":
                    out.append("&nbsp;")
                elif nxt == "%":
                    out.append("%")
                elif nxt == "&":
                    out.append("&amp;")
                elif nxt == "_":
                    out.append("_")
                elif nxt == "$":
                    out.append("$")
                elif nxt == "{":
                    out.append("{")
                elif nxt == "}":
                    out.append("}")
                elif nxt == "#":
                    out.append("#")
                else:
                    out.append(html.escape(nxt))
                continue

            # Nom de commande alphabétique
            j = i + 1
            while j < n and tex[j].isalpha():
                j += 1
            cmd = tex[i + 1 : j]
            i = j

            # Environnements
            if cmd == "begin":
                env_name, i = extract_braced(tex, i)
                end_pos, after_end = find_matching_end(tex, env_name, i)
                inner = tex[i:end_pos]
                i = after_end
                if env_name == "center":
                    out.append(f'<div class="center-block">{text_to_html(inner.strip())}</div>')
                elif env_name == "tabular":
                    out.append(convert_tabular_to_html(inner))
                elif env_name == "minipage":
                    if "\\ttfamily" in inner:
                        out.append(convert_minipage_code_to_html(inner))
                    else:
                        _, pos = extract_braced(inner, 0)
                        out.append(f'<div class="minipage-block">{text_to_html(inner[pos:].strip())}</div>')
                elif env_name == "itemize":
                    out.append(convert_itemize_to_html(inner))
                elif env_name in ("pmatrix", "bmatrix", "matrix"):
                    out.append(convert_pmatrix_to_html(inner))
                else:
                    out.append(text_to_html(inner.strip()))
                continue

            if cmd == "texttt":
                inner, i = extract_braced(tex, i)
                inner = inner.replace("\\_", "_").replace("\\%", "%")
                out.append(f"<code>{html.escape(inner)}</code>")
                continue

            if cmd == "textbf":
                inner, i = extract_braced(tex, i)
                out.append(f"<strong>{text_to_html(inner)}</strong>")
                continue

            if cmd in ("textit", "emph"):
                inner, i = extract_braced(tex, i)
                out.append(f"<em>{text_to_html(inner)}</em>")
                continue

            if cmd in ("hspace", "vspace"):
                if i < n and tex[i] == "*":
                    i += 1
                _, i = extract_braced(tex, i)
                if cmd == "hspace":
                    out.append("&emsp;")
                continue

            if cmd == "quad":
                out.append("&emsp;")
                continue

            if cmd == "qquad":
                out.append("&emsp;&emsp;")
                continue

            if cmd in ("small", "footnotesize", "normalsize", "large", "Large", "centering"):
                continue

            if cmd == "euro":
                out.append("€")
                continue

            if cmd in MATH_SYMBOLS:
                out.append(MATH_SYMBOLS[cmd])
                continue

            # Fallback
            out.append(html.escape(cmd))
            continue

        # Caractères spéciaux texte LaTeX
        if ch == "~":
            out.append("&nbsp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == "&":
            out.append("&amp;")
        elif ch == "\n":
            out.append(" ")
        else:
            out.append(ch)
        i += 1

    res = "".join(out)
    # Normaliser les espaces multiples hors <pre>
    # Protéger les blocs <pre>...</pre> pendant la normalisation des espaces
    pre_blocks: list[str] = []

    def _save_pre(m: re.Match[str]) -> str:
        pre_blocks.append(m.group(0))
        return f"\x00PRE{len(pre_blocks) - 1}\x00"

    res = re.sub(r"<pre\b[^>]*>.*?</pre>", _save_pre, res, flags=re.S)
    res = re.sub(r"[ \t]{2,}", " ", res)
    res = re.sub(r"(<br>\s*)+", "<br>", res)
    res = re.sub(r"^\s*<br>\s*|\s*<br>\s*$", "", res)
    res = res.strip()

    for idx, block in enumerate(pre_blocks):
        res = res.replace(f"\x00PRE{idx}\x00", block)
    return res


# ---------------------------------------------------------------------------
# Conversion LaTeX -> texte brut normalisé (pour `answer_raw`)
# ---------------------------------------------------------------------------

def _math_to_raw(expr: str) -> str:
    """Convertit une expression mathématique LaTeX en texte brut propre pour vérification JS."""
    out: list[str] = []
    i = 0
    n = len(expr)

    while i < n:
        ch = expr[i]
        if ch in " \t\r\n":
            if out and not out[-1].endswith(" "):
                out.append(" ")
            i += 1
            continue
        if ch == "^":
            arg, i = _read_script_arg(expr, i + 1)
            if arg.strip() in ("\\circ", "\\degree"):
                out.append("°")
            else:
                raw_arg = _math_to_raw(arg)
                out.append(f"^{raw_arg}")
            continue
        if ch == "_":
            arg, i = _read_script_arg(expr, i + 1)
            out.append(f"_{_math_to_raw(arg)}")
            continue
        if ch == "{":
            inner, i = extract_braced(expr, i)
            out.append("," if inner == "," else _math_to_raw(inner))
            continue
        if ch == "\\":
            if i + 1 >= n:
                i += 1
                continue
            nxt = expr[i + 1]
            if not nxt.isalpha():
                i += 2
                if nxt in (",", ";", ":"):
                    out.append(" ")
                elif nxt == "!":
                    pass
                elif nxt == "%":
                    out.append("%")
                elif nxt in ("{", "}"):
                    out.append(nxt)
                elif nxt == " ":
                    out.append(" ")
                else:
                    out.append(nxt)
                continue
            j = i + 1
            while j < n and expr[j].isalpha():
                j += 1
            cmd = expr[i + 1 : j]
            i = j

            if cmd in ("dfrac", "frac", "tfrac"):
                num, i = extract_braced(expr, i)
                den, i = extract_braced(expr, i)
                rn = _math_to_raw(num)
                rd = _math_to_raw(den)
                if any(op in rn[1:] for op in ("+", "-")):
                    rn = f"({rn})"
                if any(op in rd[1:] for op in ("+", "-")):
                    rd = f"({rd})"
                out.append(f"{rn}/{rd}")
                continue
            if cmd == "sqrt":
                opt, i = extract_optional_bracket(expr, i)
                rad, i = extract_braced(expr, i)
                rr = _math_to_raw(rad)
                if any(op in rr for op in ("+", "-", " ", "/")):
                    out.append(f"√({rr})")
                else:
                    out.append(f"√{rr}")
                continue
            if cmd in ("overline", "bar"):
                inner, i = extract_braced(expr, i)
                out.append(_math_to_raw(inner))
                continue
            if cmd in ("text", "textrm", "mathrm", "mbox", "textbf", "texttt"):
                inner, i = extract_braced(expr, i)
                out.append(latex_to_raw(inner))
                continue
            if cmd == "mathbb":
                inner, i = extract_braced(expr, i)
                out.append(BLACKBOARD_MAP.get(inner.strip(), inner.strip()))
                continue
            if cmd == "mathcal":
                inner, i = extract_braced(expr, i)
                out.append(inner.strip())
                continue
            if cmd in ("left", "right", "big", "Big", "bigg", "Bigg"):
                i = skip_ws(expr, i)
                if i < n:
                    if expr[i] == ".":
                        i += 1
                    elif expr[i] == "\\" and i + 1 < n and expr[i + 1] in "{}|":
                        out.append(expr[i + 1])
                        i += 2
                    else:
                        out.append(expr[i])
                        i += 1
                continue
            if cmd in ("quad", "qquad"):
                out.append(" ")
                continue
            if cmd in ("displaystyle", "textstyle"):
                continue
            if cmd in MATH_SYMBOLS:
                out.append(MATH_SYMBOLS[cmd])
                continue
            out.append(cmd)
            continue

        out.append(ch)
        i += 1

    res = "".join(out)
    res = re.sub(r"\s+", " ", res).strip()
    res = re.sub(r"\s+%", "%", res)
    res = re.sub(r"\s+°", "°", res)
    return res


def latex_to_raw(tex: str) -> str:
    """Convertit un choix LaTeX en texte brut normalisé (pour `answer_raw`)."""
    out: list[str] = []
    i = 0
    n = len(tex)
    while i < n:
        ch = tex[i]
        if ch == "$":
            j = i + 1
            while j < n:
                if tex[j] == "\\":
                    j += 2
                    continue
                if tex[j] == "$":
                    break
                j += 1
            if j < n and tex[j] == "$":
                out.append(_math_to_raw(tex[i + 1 : j]))
                i = j + 1
                continue
            out.append("$")
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                i += 1
                continue
            nxt = tex[i + 1]
            if not nxt.isalpha():
                i += 2
                if nxt in (",", ";", " "):
                    out.append(" ")
                elif nxt in ("%", "&", "_", "$", "{", "}"):
                    out.append(nxt)
                else:
                    out.append(nxt)
                continue
            j = i + 1
            while j < n and tex[j].isalpha():
                j += 1
            cmd = tex[i + 1 : j]
            i = j
            if cmd in ("texttt", "textbf", "textit", "emph", "text"):
                inner, i = extract_braced(tex, i)
                out.append(latex_to_raw(inner))
            elif cmd == "euro":
                out.append("€")
            elif cmd in MATH_SYMBOLS:
                out.append(MATH_SYMBOLS[cmd])
            elif cmd in ("quad", "qquad"):
                out.append(" ")
            continue
        if ch == "~":
            out.append(" ")
        elif ch == "\n":
            out.append(" ")
        else:
            out.append(ch)
        i += 1

    res = re.sub(r"\s+", " ", "".join(out)).strip()
    res = re.sub(r"\s+%", "%", res)
    res = re.sub(r"\s+°", "°", res)
    return res


# ---------------------------------------------------------------------------
# Extraction des questions depuis un fichier .tex
# ---------------------------------------------------------------------------

def extract_choices(choices_body: str) -> list[tuple[bool, str]]:
    """Extrait la liste `[(is_correct, tex_content), ...]` dans un environnement choices."""
    results: list[tuple[bool, str]] = []
    i = 0
    n = len(choices_body)
    while i < n:
        m = re.search(r"\\(correctchoice|wrongchoice)\b", choices_body[i:])
        if not m:
            break
        is_correct = m.group(1) == "correctchoice"
        arg, next_i = extract_braced(choices_body, i + m.end())
        results.append((is_correct, arg.strip()))
        i = next_i
    return results


def parse_tex_file(path: Path, theme: str) -> tuple[list[dict[str, Any]], int]:
    """Parse un fichier `.tex` d'automatismes. Retourne `(questions, nb_ignored_graphics)`."""
    text = path.read_text(encoding="utf-8")
    questions: list[dict[str, Any]] = []
    ignored = 0

    pattern = re.compile(r"\\begin\{(question(?:mult)?)\}\{([^}]+)\}")
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            break
        qtype = m.group(1)
        qid = m.group(2).strip()
        end_pos, after_end = find_matching_end(text, qtype, m.end())
        raw_body = text[m.end() : end_pos]
        pos = after_end

        # Ignorer les questions avec TikZ ou image externe
        if "\\begin{tikzpicture}" in raw_body or "\\includegraphics" in raw_body:
            ignored += 1
            continue

        has_qcm_only = bool(re.search(r"(?<!\\)%\s*qcm-only\b", raw_body, re.IGNORECASE))
        is_mult = qtype == "questionmult"

        body = strip_latex_comments(raw_body)

        # Trouver l'environnement choices ou choiceshoriz
        cm = re.search(r"\\begin\{(choices(?:horiz)?)\}", body)
        if not cm:
            continue
        c_end, c_after = find_matching_end(body, cm.group(1), cm.end())
        prompt_tex = (body[: cm.start()] + "\n" + body[c_after:]).strip()
        choices_body = body[cm.end() : c_end]

        choices = extract_choices(choices_body)
        if not choices:
            continue

        correct_items = [tex for ok, tex in choices if ok]
        short_ok = (not has_qcm_only) and (not is_mult) and (len(correct_items) == 1)

        # Résoudre \qcmoucourt{a}{b}
        prompt_qcm_tex = resolve_qcmoucourt(prompt_tex, pick_short=False)
        prompt_short_tex = resolve_qcmoucourt(prompt_tex, pick_short=True)

        prompt_qcm_html = text_to_html(prompt_qcm_tex)
        prompt_short_html = text_to_html(prompt_short_tex)

        # Mélanger les choix de manière déterministe (graine = id de la question)
        indexed_choices = [
            (ok, text_to_html(c_tex), latex_to_raw(c_tex))
            for ok, c_tex in choices
        ]
        rng = random.Random(f"elea-2025::{qid}")
        rng.shuffle(indexed_choices)

        correct_index = next((idx for idx, item in enumerate(indexed_choices) if item[0]), 0)
        answer_html = indexed_choices[correct_index][1]
        answer_raw = indexed_choices[correct_index][2]

        questions.append(
            {
                "id": qid,
                "theme": theme,
                "prompt_qcm_html": prompt_qcm_html,
                "prompt_short_html": prompt_short_html,
                "choices_html": [item[1] for item in indexed_choices],
                "correct_index": correct_index,
                "answer_raw": answer_raw,
                "answer_html": answer_html,
                "short_ok": short_ok,
            }
        )

    return questions, ignored


# ---------------------------------------------------------------------------
# Audit qualité (zéro LaTeX brut résiduel)
# ---------------------------------------------------------------------------

RESIDUAL_LATEX_RE = re.compile(
    r"\\(?:dfrac|frac|times|div|sqrt|begin|end|overline|bar|mathbb|mathcal|text|left|right|qcmoucourt|hline|item|quad|hspace|ttfamily|textbf|texttt|infty|cup|cap|neq|leqslant|geqslant|le\b|ge\b|approx|pm\b|circ|setminus|emptyset|Omega|Delta|sigma|dots)"
)


def audit_questions(questions: list[dict[str, Any]], level: str) -> list[str]:
    """Vérifie qu'il n'y a aucun LaTeX brut cassé dans les champs HTML générés."""
    issues: list[str] = []
    for q in questions:
        fields = [
            ("prompt_qcm_html", q["prompt_qcm_html"]),
            ("prompt_short_html", q["prompt_short_html"]),
            ("answer_html", q["answer_html"]),
        ] + [(f"choices_html[{i}]", c) for i, c in enumerate(q["choices_html"])]

        for fname, val in fields:
            m = RESIDUAL_LATEX_RE.search(val)
            if m:
                issues.append(f"[{level}] {q['id']}.{fname}: résidu LaTeX {m.group(0)!r} dans {val[:120]!r}")
            # Vérifier aussi tout backslash isolé suspect (hors code-block)
            no_code = re.sub(r"<pre\b[^>]*>.*?</pre>", "", val, flags=re.S)
            if "\\" in no_code:
                issues.append(f"[{level}] {q['id']}.{fname}: backslash résiduel dans {no_code[:120]!r}")
            if "$" in no_code:
                issues.append(f"[{level}] {q['id']}.{fname}: '$' résiduel dans {no_code[:120]!r}")
    return issues


def _default_bank() -> Path:
    """Banque active de l'espace de travail (source unique, ex. ~/QCM-Studio/banque)."""
    import sys

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from core.paths import bank_root

    return bank_root()


def build_all(banque: Path | None = None) -> None:
    all_issues: list[str] = []
    bank = Path(banque) if banque is not None else _default_bank()

    for level, out_path in LEVEL_OUTPUTS.items():
        # Automatismes = domaine des maths ; repli sur l'ancien dossier « matière » automatismes
        base_dir = bank / level / "maths" / "automatismes"
        if not base_dir.is_dir() and (bank / level / "automatismes").is_dir():
            base_dir = bank / level / "automatismes"
        all_questions: list[dict[str, Any]] = []
        counts_by_theme: dict[str, dict[str, int]] = {}

        for theme in THEMES_BO_2025:
            tex_path = base_dir / f"{theme}.tex"
            if not tex_path.exists():
                raise FileNotFoundError(f"Fichier introuvable : {tex_path}")
            qs, ignored = parse_tex_file(tex_path, theme)
            all_questions.extend(qs)
            counts_by_theme[theme] = {
                "total": len(qs),
                "short_ok": sum(1 for q in qs if q["short_ok"]),
                "ignored_graphics": ignored,
            }

        issues = audit_questions(all_questions, level)
        all_issues.extend(issues)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(all_questions, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        total_q = len(all_questions)
        total_short = sum(1 for q in all_questions if q["short_ok"])
        total_ignored = sum(v["ignored_graphics"] for v in counts_by_theme.values())
        print(f"=== {level.upper()} -> {out_path.relative_to(ROOT)} ===")
        print(f"Total : {total_q} questions ({total_short} short_ok, {total_ignored} ignorées TikZ/img)")
        for theme, stats in counts_by_theme.items():
            print(
                f"  - {theme:28s}: {stats['total']:3d} "
                f"(short_ok: {stats['short_ok']:3d}, ignorées: {stats['ignored_graphics']:2d})"
            )
        print()

    if all_issues:
        print(f"ERREURS D'AUDIT ({len(all_issues)}) :")
        for iss in all_issues[:30]:
            print("  !", iss)
        raise SystemExit(1)
    print("AUDIT OK : 0 résidu LaTeX, 0 backslash, 0 '$' dans le HTML généré.")


if __name__ == "__main__":
    import argparse

    _parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    _parser.add_argument("--banque", type=Path, help="Racine de la banque (défaut : banque active).")
    build_all(_parser.parse_args().banque)
