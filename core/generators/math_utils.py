# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Utilitaires mathématiques et formatage LaTeX (conventions françaises)
pour la génération à la volée de questions d'automatismes.
"""

from fractions import Fraction
import math
import re

try:
    import sympy as sp
    _HAS_SYMPY = True
except ImportError:
    sp = None
    _HAS_SYMPY = False


def fmt_int(n):
    """Formate un entier avec séparateur de milliers LaTeX si >= 10000."""
    n = int(n)
    if abs(n) >= 10000:
        sign = "-" if n < 0 else ""
        s = f"{abs(n):,}".replace(",", r"\,")
        return f"{sign}{s}"
    return str(n)


def fmt_dec(val, max_decimals=4):
    """Formate un nombre décimal à la française (virgule LaTeX `{,}`, sans zéros inutiles)."""
    if isinstance(val, Fraction):
        if val.denominator == 1:
            return fmt_int(val.numerator)
        val = float(val)
    if isinstance(val, int):
        return fmt_int(val)
    if abs(val - round(val)) < 1e-9:
        return fmt_int(int(round(val)))
    s = f"{val:.{max_decimals}f}".rstrip("0").rstrip(".")
    if s in ("-0", "-0.0"):
        return "0"
    if "." in s:
        int_part, dec_part = s.split(".", 1)
        if abs(int(int_part)) >= 10000:
            int_part = fmt_int(int(int_part))
        return f"{int_part}{{,}}{dec_part}"
    return fmt_int(int(s))


def fmt_frac(p, q=1, style="dfrac"):
    """Formate une fraction réduite en LaTeX (entier si dénominateur == 1)."""
    if isinstance(p, Fraction):
        f = p
    else:
        f = Fraction(int(p), int(q))
    if f.denominator == 1:
        return fmt_int(f.numerator)
    sign = "-" if f.numerator < 0 else ""
    return f"{sign}\\{style}{{{abs(f.numerator)}}}{{{f.denominator}}}"


def fmt_raw_frac(num, den, style="dfrac"):
    """Formate une fraction NON réduite (utile pour les énoncés ou distracteurs d'oubli de simplification)."""
    if den < 0:
        num, den = -num, -den
    if den == 1:
        return fmt_int(num)
    sign = "-" if num < 0 else ""
    return f"{sign}\\{style}{{{abs(num)}}}{{{den}}}"


def fmt_signed_term(coeff, var="x", first=False):
    """Formate un terme ax (ou constante si var=='') avec gestion propre des signes et du coeff ±1."""
    if coeff == 0:
        return ""
    if isinstance(coeff, Fraction):
        is_neg = coeff < 0
        abs_c = abs(coeff)
        c_str = fmt_frac(abs_c)
        is_one = (abs_c == 1)
    else:
        is_neg = coeff < 0
        abs_c = abs(coeff)
        c_str = fmt_int(abs_c) if isinstance(abs_c, int) else fmt_dec(abs_c)
        is_one = (abs_c == 1)

    if var:
        body = var if is_one else f"{c_str}{var}"
    else:
        body = c_str

    if first:
        return f"-{body}" if is_neg else body
    return f" - {body}" if is_neg else f" + {body}"


def fmt_affine(a, b, var="x"):
    """Formate ax + b proprement en LaTeX."""
    parts = []
    if a != 0:
        parts.append(fmt_signed_term(a, var=var, first=True))
    if b != 0:
        parts.append(fmt_signed_term(b, var="", first=(len(parts) == 0)))
    return "".join(parts) if parts else "0"


def fmt_quadratic(a, b, c, var="x"):
    """Formate ax^2 + bx + c proprement en LaTeX."""
    parts = []
    if a != 0:
        parts.append(fmt_signed_term(a, var=f"{var}^2", first=True))
    if b != 0:
        parts.append(fmt_signed_term(b, var=var, first=(len(parts) == 0)))
    if c != 0:
        parts.append(fmt_signed_term(c, var="", first=(len(parts) == 0)))
    return "".join(parts) if parts else "0"


def fmt_radical(a, b):
    """Formate a\\sqrt{b} proprement (ex: a=1 -> \\sqrt{b}, b=1 -> a, a=0 -> 0)."""
    a = int(a)
    b = int(b)
    if a == 0 or b == 0:
        return "0"
    if b == 1:
        return fmt_int(a)
    if a == 1:
        return f"\\sqrt{{{b}}}"
    if a == -1:
        return f"-\\sqrt{{{b}}}"
    return f"{a}\\sqrt{{{b}}}"


def simplify_radical(n):
    """Retourne (a, b) tels que sqrt(n) = a*sqrt(b) avec b sans facteur carré."""
    n = int(n)
    a = 1
    b = n
    d = 2
    while d * d <= b:
        while b % (d * d) == 0:
            a *= d
            b //= (d * d)
        d += 1
    return a, b


def fmt_sci(mantissa, exp):
    """Formate une écriture scientifique m \\times 10^{exp}."""
    m_str = fmt_dec(mantissa)
    return f"{m_str} \\times 10^{{{int(exp)}}}"


def fmt_pct(val):
    """Formate un pourcentage français (ex: 25\\,\\%)."""
    return f"{fmt_dec(val)}\\,\\%"


def _normalize_latex_for_eq(s):
    """Normalise une chaîne LaTeX mathématique pour comparaison approximative."""
    t = str(s).strip().replace("$", "")
    t = t.replace("{,}", ".").replace(",", ".")
    t = re.sub(r"\\(?:,|;|:|!|\s+)", "", t)
    t = t.replace(r"\,", "").replace(" ", "")
    return t


def _try_numeric_key(latex_str):
    """Tente d'extraire une clé mathématique canonique via SymPy pour éviter les doublons équivalents."""
    if not _HAS_SYMPY:
        return None
    s = str(latex_str).strip()
    if any(tok in s for tok in (r"\text", r"\%", ";", "[", "]", "<", ">", r"\leqslant", r"\geqslant", "=")):
        return None
    try:
        # Conversion légère LaTeX -> expression SymPy
        t = s.replace("$", "").replace("{,}", ".").replace(r"\times", "*").replace(r"\cdot", "*")
        t = re.sub(r"\\(?:d|t)?frac\{([^{}]+)\}\{([^{}]+)\}", r"((\1)/(\2))", t)
        t = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", t)
        t = re.sub(r"\^\{([^{}]+)\}", r"**(\1)", t)
        t = t.replace("^", "**")
        t = re.sub(r"\\(?:left|right|,|;|:|!)", "", t)
        t = t.strip()
        if not t or "\\" in t:
            return None
        expr = sp.sympify(t, locals={"x": sp.Symbol("x"), "y": sp.Symbol("y"), "t": sp.Symbol("t")})
        simplified = sp.simplify(expr)
        return str(simplified)
    except Exception:
        return None


def unique_distractors(correct_latex, candidates, fallback_fn=None, count=3, check_math_eq=True):
    """
    Filtre une liste de distracteurs candidats pour garantir exactement `count` distracteurs
    strictement distincts entre eux et différents de `correct_latex` (textuellement et mathématiquement).
    """
    seen_txt = {_normalize_latex_for_eq(correct_latex)}
    seen_math = set()
    if check_math_eq:
        mk = _try_numeric_key(correct_latex)
        if mk is not None:
            seen_math.add(mk)

    result = []

    def _try_add(cand):
        if cand is None:
            return False
        cand_s = str(cand).strip()
        if not cand_s:
            return False
        nt = _normalize_latex_for_eq(cand_s)
        if nt in seen_txt:
            return False
        if check_math_eq:
            mk = _try_numeric_key(cand_s)
            if mk is not None:
                if mk in seen_math:
                    return False
                seen_math.add(mk)
        seen_txt.add(nt)
        result.append(cand_s)
        return True

    for c in candidates:
        if len(result) >= count:
            break
        _try_add(c)

    if fallback_fn is not None:
        for step in range(1, 30):
            if len(result) >= count:
                break
            _try_add(fallback_fn(step))

    return result[:count]
