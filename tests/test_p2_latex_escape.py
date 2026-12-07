#!/usr/bin/env python3
"""Tests unitaires pour escape_latex (lot P2, point 17)."""

import os
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.latex_engine import escape_latex  # noqa: E402


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("\\", r"\textbackslash{}"),
        ("{", r"\{"),
        ("}", r"\}"),
        ("~", r"\textasciitilde{}"),
        ("^", r"\textasciicircum{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
    ],
)
def test_escape_latex_single_special_chars(raw, expected):
    assert escape_latex(raw) == expected


def test_escape_latex_no_double_escape_on_backslash_and_braces():
    """Le remplacement en une passe ne doit jamais ré-échapper les accolades de \\textbackslash{}."""
    assert escape_latex(r"\{}") == r"\textbackslash{}\{\}"
    assert escape_latex(r"\textbf{abc}") == r"\textbackslash{}textbf\{abc\}"
    assert escape_latex(r"\~^") == r"\textbackslash{}\textasciitilde{}\textasciicircum{}"


def test_escape_latex_all_specials_combined():
    raw = r"2nde_A & 100% $x^2$ #1 ~ \path{a/b}"
    expected = (
        r"2nde\_A \& 100\% \$x\textasciicircum{}2\$ \#1 "
        r"\textasciitilde{} \textbackslash{}path\{a/b\}"
    )
    assert escape_latex(raw) == expected


def test_escape_latex_plain_and_non_string_inputs():
    assert escape_latex("") == ""
    assert escape_latex("Seconde 5 - Mathématiques") == "Seconde 5 - Mathématiques"
    assert escape_latex(42) == "42"
