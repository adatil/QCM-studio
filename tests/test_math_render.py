"""Tests unitaires pour le rendu léger de formules LaTeX (core/math_render.py)."""

from __future__ import annotations

from PIL import ImageFont

from core.math_render import (
    needs_math_render,
    render_expected_line_image,
    render_latex_math_image,
)


def test_needs_math_render() -> None:
    assert needs_math_render("42") is False
    assert needs_math_render("Oui") is False
    assert needs_math_render("9x^2 - 12x + 4") is True
    assert needs_math_render(r"\frac{3}{4}") is True
    assert needs_math_render(r"\sqrt{x^2+1}") is True


def test_render_latex_math_image_and_expected_line() -> None:
    img = render_latex_math_image(r"$9x^2 - 12x + 4$", font_px=20, color=(185, 0, 0))
    assert img is not None
    assert img.mode == "RGBA"
    assert img.width > 20 and img.height > 8

    frac_img = render_latex_math_image(r"\dfrac{a+1}{b-2}", font_px=20, max_width=80)
    assert frac_img is not None
    assert frac_img.width <= 80

    font = ImageFont.load_default()
    line_img = render_expected_line_image("Attendu : ", r"\sqrt{2}", font=font, font_px=20)
    assert line_img is not None
    assert line_img.mode == "RGBA"
    assert line_img.width > 30


def test_render_latex_math_fallback_on_plain_or_invalid() -> None:
    assert render_latex_math_image("") is None
    assert render_latex_math_image("42") is None
    assert render_latex_math_image(r"\commandeInconnueXYZ{1}") is None
