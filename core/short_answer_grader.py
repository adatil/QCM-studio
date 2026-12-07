#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Module de pré-correction des réponses courtes (Bac anticipé Maths 1ère) :
- Vérification d'équivalence mathématique sécurisée via AST (sans eval).
- Assemblage de planches-contact anonymisées par question.
- Pré-correction par Vision IA via Claude CLI ou Antigravity CLI (agy).
"""

import ast
import base64
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import cv2
import numpy as np

try:
    import sympy as sp
    from sympy.parsing.sympy_parser import (
        convert_xor as _sp_convert_xor,
    )
    from sympy.parsing.sympy_parser import (
        implicit_multiplication_application as _sp_impl_mult,
    )
    from sympy.parsing.sympy_parser import (
        parse_expr as _sp_parse_expr,
    )
    from sympy.parsing.sympy_parser import (
        standard_transformations as _sp_std_trans,
    )
    _HAS_SYMPY = True
except ImportError:
    sp = None
    _HAS_SYMPY = False

from core import ai_cli, albert_client, config
from core import llm_openai_compat as llm

# Ré-exports historiques
from core.ai_cli import get_agy_cli_path, get_claude_cli_path  # noqa: F401
from core.latex_engine import extract_balanced_block

logger = logging.getLogger(__name__)


_ALLOWED_VARS = {"x", "y", "a", "b", "m", "n", "t", "p", "k", "u", "v"}
_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub)

_UNIT_SUFFIXES = [
    r"km/h", r"m/s", r"m\^2", r"cm\^2", r"m\^3", r"cm\^3",
    r"€", r"euros?", r"%", r"°C", r"°", r"mL", r"cL", r"dL",
    r"km", r"cm", r"mm", r"kg", r"mg", r"min", r"ans?", r"mois",
    r"L", r"g", r"s", r"h",
]
_UNIT_RE = re.compile(
    r"(?:(?:\s*(?:" + "|".join(_UNIT_SUFFIXES) + r"))|\s+m)+\s*$",
    re.IGNORECASE,
)


def _replace_frac_and_sqrt(expr):
    """Remplace \\frac, \\dfrac, \\tfrac et \\sqrt avec accolades imbriquées."""
    out = expr
    frac_pat = re.compile(r"\\(?:d|t)?frac\b")
    while True:
        m = frac_pat.search(out)
        if not m:
            break
        num, p1 = extract_balanced_block(out, m.end())
        if num is None:
            break
        den, p2 = extract_balanced_block(out, p1)
        if den is None:
            break
        out = out[:m.start()] + f"(({num})/({den}))" + out[p2:]

    sqrt_pat = re.compile(r"\\sqrt\b")
    while True:
        m = sqrt_pat.search(out)
        if not m:
            break
        arg, p1 = extract_balanced_block(out, m.end())
        if arg is None:
            break
        out = out[:m.start()] + f"sqrt({arg})" + out[p1:]

    return out


def _strip_latex_wrappers(raw):
    """Nettoie les délimiteurs et mises en forme LaTeX courants."""
    s = (raw or "").strip()
    s = s.replace("$", "").replace(r"\(", "").replace(r"\)", "")
    s = s.replace(r"\[", "").replace(r"\]", "")
    # Supprimer espaces insécables et fines espaces LaTeX (sans casser \\ des matrices)
    s = re.sub(r"(?<!\\)\\[,;:! ]", " ", s)
    s = s.replace("\u202f", "").replace("\xa0", " ")
    # Séparateurs de milliers (ex: 1\,250 ou 1 250 -> 1250)
    s = re.sub(r"(?<=\d)\s+(?=\d{3}\b)", "", s)
    # Remplacer \text{...} et \mathrm{...} par leur contenu
    for cmd in ("text", "mathrm", "mathbf", "boldsymbol"):
        pat = re.compile(r"\\" + cmd + r"\b")
        while True:
            m = pat.search(s)
            if not m:
                break
            inner, end_pos = extract_balanced_block(s, m.end())
            if inner is None:
                break
            s = s[:m.start()] + " " + inner + " " + s[end_pos:]
    s = s.replace(r"\%", "%").replace("{,}", ".")
    return " ".join(s.split()).strip()


def _extract_fraction_pair(raw):
    """Retourne (num, den) si l'expression représente une simple fraction d'entiers p/q."""
    s = _strip_latex_wrappers(raw)
    s = s.replace(" ", "")
    m_tex = re.fullmatch(r"([+-]?)\\(?:d|t)?frac\{([+-]?\d+)\}\{([+-]?\d+)\}", s)
    if m_tex:
        sign = -1 if m_tex.group(1) == "-" else 1
        return sign * int(m_tex.group(2)), int(m_tex.group(3))
    m_slash = re.fullmatch(r"\(?([+-]?\d+)\)?/\(?([+-]?\d+)\)?", s)
    if m_slash:
        return int(m_slash.group(1)), int(m_slash.group(2))
    return None


def _latex_to_ast_expr(cleaned):
    """Convertit une expression mathématique nettoyée en chaîne Python parsable par ast.parse."""
    s = cleaned
    # Normaliser la racine unicode √
    s = re.sub(r"√\s*\(([^()]+)\)", r"sqrt(\1)", s)
    s = re.sub(r"√\s*([0-9]+(?:\.[0-9]+)?|[a-zA-Z])", r"sqrt(\1)", s)
    s = _replace_frac_and_sqrt(s)
    s = re.sub(r"\\(?:times|cdot)\b", "*", s)
    s = re.sub(r"\\div\b", "/", s)
    s = re.sub(r"\\pi\b", "pi", s)
    s = re.sub(r"\\left\s*([(\[{])", r"\1", s)
    s = re.sub(r"\\right\s*([)\]}])", r"\1", s)
    s = s.replace("×", "*").replace("·", "*").replace("÷", "/")
    s = s.replace("−", "-").replace("–", "-")
    s = s.replace("²", "**2").replace("³", "**3")

    # Virgule décimale française (hors tuples)
    s = re.sub(r"(\d),(\d)", r"\1.\2", s)
    # Exposants LaTeX ^{...} ou ^n
    s = re.sub(r"\^\{([^}]+)\}", r"**(\1)", s)
    s = re.sub(r"\^([0-9]+|[a-zA-Z])", r"**\1", s)
    s = s.replace("{", "(").replace("}", ")")
    s = s.replace(" ", "")

    # Protéger 'sqrt' et 'pi' avant insertion de multiplications implicites
    s = s.replace("sqrt", "__SQRT__").replace("pi", "__PI__")
    s = re.sub(r"(\d)([a-zA-Z_(])", r"\1*\2", s)
    s = re.sub(r"([a-zA-Z_)])(\d)", r"\1*\2", s)
    s = re.sub(r"(\))(\()", r"\1*\2", s)
    s = re.sub(r"(\))([a-zA-Z_])", r"\1*\2", s)
    s = re.sub(r"([a-zA-Z])(\()", r"\1*\2", s)
    s = s.replace("__SQRT__", "sqrt").replace("__PI__", "pi")
    # Corriger éventuel func*(...) introduit par la règle générique
    s = re.sub(r"\b(sqrt|ln|log|exp|sin|cos|tan|abs|Abs)\*\(", r"\1(", s)
    return s


def _eval_ast_node(node, env):
    """Évalue un AST mathématique strictement limité (aucun exec/eval)."""
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, env)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        raise ValueError("Constante non numérique")
    if isinstance(node, ast.Name):
        if node.id == "pi":
            return math.pi
        if node.id in env:
            return float(env[node.id])
        raise ValueError(f"Symbole non autorisé: {node.id}")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, _ALLOWED_UNARYOPS):
        val = _eval_ast_node(node.operand, env)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp) and isinstance(node.op, _ALLOWED_BINOPS):
        left = _eval_ast_node(node.left, env)
        right = _eval_ast_node(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            if abs(right) < 1e-12:
                raise ZeroDivisionError("Division par zéro")
            return left / right
        if isinstance(node.op, ast.Pow):
            if abs(right) > 50:
                raise ValueError("Exposant trop grand")
            res = left ** right
            if isinstance(res, complex):
                raise ValueError("Résultat complexe")
            return float(res)
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "sqrt"
            and len(node.args) == 1
            and not node.keywords
        ):
            arg_val = _eval_ast_node(node.args[0], env)
            if arg_val < 0:
                raise ValueError("Racine négative")
            return math.sqrt(arg_val)
    raise ValueError("Opération AST non autorisée")


def _parse_safe_math(expr_str):
    """Parse une expression mathématique via ast.parse et retourne (tree, used_vars) ou (None, None)."""
    if not expr_str or any(ch in expr_str for ch in (";", "[", "]", "<", ">", "≤", "≥")):
        return None, None
    try:
        tree = ast.parse(expr_str, mode="eval")
    except SyntaxError:
        return None, None

    used_vars = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id not in _ALLOWED_VARS and node.id not in ("sqrt", "pi"):
                return None, None
            if node.id in _ALLOWED_VARS:
                used_vars.add(node.id)
        elif isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id == "sqrt" and len(node.args) == 1):
                return None, None
        elif not isinstance(
            node,
            (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Load)
            + _ALLOWED_BINOPS
            + _ALLOWED_UNARYOPS,
        ):
            return None, None

    return tree, used_vars


_SYMPY_LOCALS = (
    {
        **{v: sp.Symbol(v, real=True) for v in _ALLOWED_VARS},
        "sqrt": sp.sqrt,
        "pi": sp.pi,
        "E": sp.E,
        "e": sp.E,
        "exp": sp.exp,
        "ln": sp.log,
        "log": sp.log,
        "sin": sp.sin,
        "cos": sp.cos,
        "tan": sp.tan,
        "Abs": sp.Abs,
        "abs": sp.Abs,
        "oo": sp.oo,
    }
    if _HAS_SYMPY
    else {}
)


_SYMPY_GLOBALS = (
    {
        "Integer": sp.Integer,
        "Float": sp.Float,
        "Rational": sp.Rational,
        "Symbol": sp.Symbol,
        "Mul": sp.Mul,
        "Add": sp.Add,
        "Pow": sp.Pow,
        "__builtins__": {},
    }
    if _HAS_SYMPY
    else {}
)


# ---------------------------------------------------------------------------
# Durcissement du parseur SymPy (audit P0)
# `parse_expr` repose sur `eval` : l'entrée (souvent issue d'une lecture IA de
# l'écriture d'un élève) est donc validée structurellement AVANT tout appel,
# puis SymPy est exécuté dans un processus isolé avec un délai maximal.
# ---------------------------------------------------------------------------
_SYMPY_MAX_LEN = 60
_SYMPY_MAX_EXPONENT = 50
_SYMPY_TIMEOUT_S = 3.0
_SYMPY_ALLOWED_FUNCS = {"sqrt", "exp", "ln", "log", "sin", "cos", "tan", "abs", "Abs"}
_SYMPY_STRAY_DOT_RE = re.compile(r"(?<!\d)\.|\.(?!\d)")
_SYMPY_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def _ast_contains_pow(node):
    return any(
        isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Pow, ast.BitXor))
        for n in ast.walk(node)
    )


def _is_safe_sympy_input(expr_str):
    """Valide structurellement une expression avant de la confier à SymPy.

    Refuse : longueur > _SYMPY_MAX_LEN, '__', tout '.' qui n'est pas un séparateur
    décimal (donc tout accès à un attribut), toute construction Python autre que
    l'arithmétique de base et les fonctions mathématiques autorisées, les exposants
    imbriqués (tours de puissances) et les exposants numériques > _SYMPY_MAX_EXPONENT.
    """
    if not expr_str or len(expr_str) > _SYMPY_MAX_LEN:
        return False
    if "__" in expr_str or _SYMPY_STRAY_DOT_RE.search(expr_str):
        return False
    try:
        tree = ast.parse(expr_str, mode="eval")
    except (SyntaxError, ValueError):
        return False

    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load)):
            continue
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                return False
            continue
        if isinstance(node, ast.Name):
            if not _SYMPY_NAME_RE.match(node.id):
                return False
            continue
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, _ALLOWED_UNARYOPS):
                return False
            continue
        if isinstance(node, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.BitXor, ast.UAdd, ast.USub)):
            continue
        if isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.BitXor)):
                return False
            if isinstance(node.op, (ast.Pow, ast.BitXor)):
                exponent = node.right
                # Pas de tour de puissances (9^{9^{9}}).
                if _ast_contains_pow(exponent):
                    return False
                has_names = any(isinstance(n, ast.Name) for n in ast.walk(exponent))
                if has_names:
                    # Exposant symbolique : chaque constante reste bornée.
                    for n in ast.walk(exponent):
                        if isinstance(n, ast.Constant) and abs(n.value) > _SYMPY_MAX_EXPONENT:
                            return False
                else:
                    try:
                        exp_val = _eval_ast_node(exponent, {})
                    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
                        return False
                    if abs(exp_val) > _SYMPY_MAX_EXPONENT:
                        return False
            continue
        if isinstance(node, ast.Call):
            if (
                not isinstance(node.func, ast.Name)
                or node.func.id not in _SYMPY_ALLOWED_FUNCS
                or node.keywords
                or len(node.args) != 1
            ):
                return False
            continue
        # Attribute, Subscript, Lambda, Compare, comprehension, etc. : interdit.
        return False
    return True


def _sympy_parse_direct(expr_str, evaluate=True):
    """Appel brut à parse_expr (exécuté dans le processus isolé)."""
    try:
        return _sp_parse_expr(
            expr_str,
            local_dict=_SYMPY_LOCALS,
            global_dict=_SYMPY_GLOBALS,
            transformations=_sp_std_trans + (_sp_impl_mult, _sp_convert_xor),
            evaluate=evaluate,
        )
    except Exception:
        return None


_sympy_pool = None
_sympy_pool_lock = threading.Lock()
_sympy_pool_broken = False


def _get_sympy_pool():
    """Pool d'un seul processus (forkserver : sûr même avec des threads Tk actifs)."""
    global _sympy_pool, _sympy_pool_broken
    with _sympy_pool_lock:
        if _sympy_pool is None and not _sympy_pool_broken:
            try:
                import multiprocessing as _mp

                try:
                    ctx = _mp.get_context("forkserver")
                except ValueError:
                    ctx = _mp.get_context("spawn")
                _sympy_pool = ctx.Pool(processes=1)
            except Exception as exc:
                logger.warning("[SymPy] Processus isolé indisponible (%s) : analyse en ligne.", exc)
                _sympy_pool_broken = True
                _sympy_pool = None
        return _sympy_pool


def _reset_sympy_pool(pool):
    """Tue le processus SymPy bloqué ; un nouveau sera créé au prochain appel."""
    global _sympy_pool
    with _sympy_pool_lock:
        if _sympy_pool is pool:
            _sympy_pool = None
    try:
        pool.terminate()
    except Exception:
        pass


def _shutdown_sympy_pool():
    global _sympy_pool
    with _sympy_pool_lock:
        pool, _sympy_pool = _sympy_pool, None
    if pool is not None:
        try:
            pool.terminate()
        except Exception:
            pass


import atexit as _atexit  # noqa: E402

_atexit.register(_shutdown_sympy_pool)


def _sympy_parse_with_timeout(expr_str, evaluate=True, timeout=_SYMPY_TIMEOUT_S):
    """Exécute parse_expr dans le processus isolé ; None si délai dépassé ou erreur."""
    pool = _get_sympy_pool()
    if pool is None:
        # Repli : l'entrée a déjà passé _is_safe_sympy_input (exposants bornés).
        return _sympy_parse_direct(expr_str, evaluate)
    try:
        return pool.apply_async(_sympy_parse_direct, (expr_str, evaluate)).get(timeout=timeout)
    except Exception as exc:
        import multiprocessing as _mp

        if isinstance(exc, _mp.TimeoutError):
            logger.warning("[SymPy] Délai de %.0f s dépassé : expression ignorée.", timeout)
        _reset_sympy_pool(pool)
        return None


def _to_sympy_expr(raw_clean, evaluate=True):
    """Convertit une expression LaTeX nettoyée en expression SymPy exacte (ou None).

    L'entrée est validée par _is_safe_sympy_input puis analysée dans un processus
    isolé avec délai maximal (voir _sympy_parse_with_timeout).
    """
    if not _HAS_SYMPY or not raw_clean:
        return None
    s = raw_clean.strip()
    if "__" in s:
        return None
    s = re.sub(r"\\infty|∞", "oo", s)
    s = re.sub(r"\\(ln|exp|sin|cos|tan)\b", r"\1", s)
    s = re.sub(r"\\log\b", "log", s)
    s = s.replace(",", ".")
    expr_str = _latex_to_ast_expr(s)
    if not expr_str or any(ch in expr_str for ch in (";", "[", "]", "<", ">", "≤", "≥", "=")):
        return None
    if not _is_safe_sympy_input(expr_str):
        return None
    return _sympy_parse_with_timeout(expr_str, evaluate)


def _is_sympy_developed(expr_raw):
    """Vérifie structurellement (sur l'AST non évalué) qu'une expression est développée."""
    for node in sp.preorder_traversal(expr_raw):
        if isinstance(node, sp.Mul):
            if any(isinstance(arg, sp.Add) for arg in node.args):
                return False
        elif isinstance(node, sp.Pow):
            base, exp = node.args
            if isinstance(base, sp.Add) and exp.is_Integer and int(exp) >= 2:
                return False
    return True


def _is_scientific_notation(raw_clean):
    """Vérifie que l'écriture est de la forme a × 10^n avec 1 <= |a| < 10."""
    s = raw_clean.strip().replace("{,}", ".").replace(",", ".")
    m = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?)\s*(?:\\times|\\cdot|\*|×)\s*10\s*\^\s*\{?\s*([+-]?\d+)\s*\}?",
        s,
    )
    if not m:
        return False
    try:
        mantissa = abs(float(m.group(1)))
        return 1.0 <= mantissa < 10.0
    except ValueError:
        return False


def _has_squarefree_radicals(expr_raw):
    """Vérifie qu'aucun sqrt(n) entier n'a un facteur carré parfait (ex: sqrt(8) -> False)."""
    for node in sp.preorder_traversal(expr_raw):
        arg = None
        if isinstance(node, sp.Pow) and node.args[1] == sp.Rational(1, 2):
            arg = node.args[0]
        elif getattr(node, "func", None) == sp.sqrt and len(node.args) == 1:
            arg = node.args[0]
        if arg is not None and arg.is_Integer:
            n = abs(int(arg))
            d = 2
            while d * d <= n:
                if n % (d * d) == 0:
                    return False
                d += 1
    return True


def _is_sympy_factored(expr_raw, expected_sym):
    """Vérifie structurellement qu'une expression est sous forme factorisée quand l'attendu est factorisable."""
    e_fac = sp.factor(expected_sym)
    has_var_factors = isinstance(e_fac, (sp.Mul, sp.Pow)) and bool(e_fac.free_symbols)
    if not has_var_factors:
        return True
    # Tolérer un signe '-' devant un produit (Mul(-1, ...)), mais rejeter toute somme Add au sommet
    if isinstance(expr_raw, sp.Add):
        return False
    if isinstance(expr_raw, sp.Mul):
        non_num = [a for a in expr_raw.args if not a.is_number]
        if len(non_num) == 1 and isinstance(non_num[0], sp.Add):
            # Ex: -(x^2 - 1) ou 2*(x^2 - 1) quand (x-1)(x+1) est attendu
            if len([a for a in e_fac.args if not a.is_number]) >= 2 or isinstance(e_fac, sp.Pow):
                return False
    return True


def _sympy_equal(a, b):
    """Vérifie l'égalité mathématique exacte de deux expressions SymPy."""
    if a is None or b is None:
        return False
    try:
        if a == b:
            return True
        diff = sp.simplify(a - b)
        if diff == 0 or diff.equals(0):
            return True
    except Exception:
        pass
    return False


def _parse_french_interval_union(raw_clean):
    """Parse un intervalle ou une union d'intervalles français (ex: ]-2 ; 5] \\cup [6 ; +\\infty[)."""
    if not _HAS_SYMPY:
        return None
    s = re.sub(r"^[a-zA-Z]\s*\\in\s*", "", raw_clean.strip())
    s = s.replace(r"\cup", "∪")
    parts = [p.strip() for p in s.split("∪") if p.strip()]
    if not parts:
        return None
    intervals = []
    for part in parts:
        m = re.fullmatch(r"([\[\]])\s*(.+?)\s*;\s*(.+?)\s*([\[\]])", part)
        if not m:
            return None
        l_br, lo_s, hi_s, r_br = m.groups()
        lo = _to_sympy_expr(lo_s)
        hi = _to_sympy_expr(hi_s)
        if lo is None or hi is None:
            return None
        left_open = (l_br == "]")
        right_open = (r_br == "[")
        intervals.append(sp.Interval(lo, hi, left_open=left_open, right_open=right_open))
    return sp.Union(*intervals) if len(intervals) > 1 else intervals[0]


def _parse_inequality_set(raw_clean):
    """Convertit une inéquation univariée (ex: x >= 3 ou 3 <= x) en ensemble SymPy."""
    if not _HAS_SYMPY:
        return None
    s = raw_clean.strip()
    s = s.replace(r"\leq", "<=").replace(r"\le", "<=").replace("≤", "<=")
    s = s.replace(r"\geq", ">=").replace(r"\ge", ">=").replace("≥", ">=")
    m = re.fullmatch(r"(.+?)\s*(<=|>=|<|>)\s*(.+)", s)
    if not m:
        return None
    lhs_s, op, rhs_s = m.groups()
    lhs = _to_sympy_expr(lhs_s)
    rhs = _to_sympy_expr(rhs_s)
    if lhs is None or rhs is None:
        return None
    vars_used = (lhs.free_symbols | rhs.free_symbols)
    if len(vars_used) != 1:
        return None
    var = next(iter(vars_used))
    rel = {"<=": sp.Le, ">=": sp.Ge, "<": sp.Lt, ">": sp.Gt}[op](lhs, rhs)
    try:
        return sp.solveset(rel, var, sp.S.Reals)
    except Exception:
        return None


def _parse_solution_set(raw_clean):
    """Parse un ensemble de solutions (ex: S = \\{-2 ; 3\\}, {-2 ; 3} ou -2 ; 3)."""
    if not _HAS_SYMPY:
        return None
    s = re.sub(r"^[sS]\s*=\s*", "", raw_clean.strip())
    s = re.sub(r"^\\?\{(.*?)(?:\\\}|\})$", r"\1", s).strip()
    if ";" not in s:
        return None
    # Ne pas confondre avec un intervalle ou un couple (...)
    if s.startswith(("[", "]", "(")) or s.endswith(("[", "]", ")")):
        return None
    items = [p.strip() for p in s.split(";") if p.strip()]
    if len(items) < 2:
        return None
    parsed = [_to_sympy_expr(it) for it in items]
    if any(p is None for p in parsed):
        return None
    return parsed


def _parse_tuple_or_vector(raw_clean):
    """Parse un couple/vecteur (2 ; -3) ou \\begin{pmatrix} 2 \\\\ -3 \\end{pmatrix}."""
    if not _HAS_SYMPY:
        return None
    s = raw_clean.strip()
    m_mat = re.fullmatch(r"\\begin\{[pb]?matrix\}(.*?)\\end\{[pb]?matrix\}", s)
    if m_mat:
        parts = [p.strip() for p in re.split(r"\\\\|&", m_mat.group(1)) if p.strip()]
    else:
        m_tup = re.fullmatch(r"\((.+;.+)\)", s)
        if not m_tup:
            return None
        parts = [p.strip() for p in m_tup.group(1).split(";")]
    if len(parts) < 2:
        return None
    parsed = [_to_sympy_expr(p) for p in parts]
    if any(p is None for p in parsed):
        return None
    return parsed


def _try_eval_scalar(clean_str):
    """Tente d'évaluer numériquement une expression scalaire sans variable. Retourne float ou None."""
    if not clean_str:
        return None
    if _HAS_SYMPY:
        sym = _to_sympy_expr(clean_str)
        if sym is not None and not sym.free_symbols:
            try:
                val = complex(sym.evalf())
                if abs(val.imag) < 1e-9 and math.isfinite(val.real):
                    return float(val.real)
            except Exception:
                pass
    ast_str = _latex_to_ast_expr(clean_str)
    tree, used_vars = _parse_safe_math(ast_str)
    if tree is not None and not used_vars:
        try:
            val = _eval_ast_node(tree, {})
            if isinstance(val, (int, float)) and not isinstance(val, complex) and math.isfinite(val):
                return float(val)
        except Exception:
            pass
    return None


def _normalize_variant_text(raw):
    """Normalise une chaîne LaTeX pour comparaison directe de variantes acceptées."""
    return re.sub(r"\s+", " ", _strip_latex_wrappers(raw)).strip()


def detect_borderline_reason(ai_latex, expected_latex, constraints=None):
    """
    Détecte si une réponse élève non strictement équivalente est une réponse « limite »
    méritant un arbitrage enseignant.
    Retourne `(code, label)` ou `(None, "")`.
    Codes possibles :
      - NON_IRREDUCIBLE
      - MISSING_UNIT / EXTRA_UNIT
      - EQUATION_PREFIX
      - MISSING_CARET
      - NOTATION_VARIANT
      - CLOSE_ROUNDING
    """
    constraints = constraints or {}
    if not ai_latex or not expected_latex:
        return None, ""

    s_clean = _strip_latex_wrappers(ai_latex)
    e_clean = _strip_latex_wrappers(expected_latex)
    if not s_clean or not e_clean or s_clean == e_clean:
        return None, ""

    # 1. Fraction non irréductible (équivalente à l'attendu)
    frac_pair = _extract_fraction_pair(ai_latex)
    if frac_pair is not None:
        num, den = frac_pair
        if den != 0 and math.gcd(abs(num), abs(den)) > 1:
            st, _ = check_math_equivalence(f"{num}/{den}", expected_latex, constraints={})
            if st == "MATCH":
                return "NON_IRREDUCIBLE", f"Fraction {num}/{den} non irréductible"

    # 2. Unité manquante ou en trop (ex: 25 vs 25%, 12 vs 12 €)
    m_eu = _UNIT_RE.search(e_clean)
    m_su = _UNIT_RE.search(s_clean)
    if m_eu and not m_su:
        e_unit = m_eu.group(0).strip()
        e_base = e_clean[:m_eu.start()].strip()
        if e_base:
            st, _ = check_math_equivalence(s_clean, e_base, constraints={})
            if st == "MATCH":
                return "MISSING_UNIT", f"Unité manquante ({e_unit})"
    elif m_su and not m_eu:
        s_unit = m_su.group(0).strip()
        s_base = s_clean[:m_su.start()].strip()
        if s_base:
            st, _ = check_math_equivalence(s_base, e_clean, constraints={})
            if st == "MATCH":
                return "EXTRA_UNIT", f"Unité en trop ({s_unit})"

    # 3. Préfixe d'équation ajouté ou omis (ex: x = 3 ou f(2) = 5 vs 3 / 5)
    if "=" in s_clean and "=" not in e_clean:
        parts = s_clean.split("=")
        if len(parts) == 2:
            lhs, rhs = parts[0].strip(), parts[1].strip()
            if lhs and rhs and len(lhs) <= 20 and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_'\s\(\),]*", lhs):
                st, _ = check_math_equivalence(rhs, e_clean, constraints={})
                if st == "MATCH":
                    return "EQUATION_PREFIX", f"Préfixe d'équation ({lhs} = ...)"
    elif "=" in e_clean and "=" not in s_clean:
        parts = e_clean.split("=")
        if len(parts) == 2:
            lhs, rhs = parts[0].strip(), parts[1].strip()
            if lhs and rhs and len(lhs) <= 20 and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_'\s\(\),]*", lhs):
                st, _ = check_math_equivalence(s_clean, rhs, constraints={})
                if st == "MATCH":
                    return "EQUATION_PREFIX", f"Préfixe d'équation omis ({lhs} = ...)"

    # 4. Exposant sans accent circonflexe (ex: 3x2 - 12x + 10 vs 3x^2 - 12x + 10)
    fixed_caret = re.sub(
        r"(?:(?<![\\a-zA-Z])([a-zA-Z])|(\)))([2-9])(?![0-9\.])",
        lambda m: f"{m.group(1) or m.group(2)}^{m.group(3)}",
        s_clean,
    )
    if fixed_caret != s_clean:
        orig_st, _ = check_math_equivalence(s_clean, e_clean, constraints={})
        if orig_st != "MATCH":
            fixed_st, _ = check_math_equivalence(fixed_caret, e_clean, constraints={})
            if fixed_st == "MATCH":
                return "MISSING_CARET", "Exposant sans ^ (ex. x2 au lieu de x^2)"

    # 5. Variante de notation (intervalles anglo-saxons, virgule vs point-virgule dans couple/ensemble)
    if _HAS_SYMPY:
        # 5a. Intervalles : (2;5) ou (2, 5) vs ]2;5[, [2;5) vs [2;5[, ]2,5[ vs ]2;5[
        e_set = _parse_french_interval_union(e_clean) or _parse_inequality_set(e_clean)
        if e_set is not None:
            s_norm = re.sub(r"^[a-zA-Z]\s*\\in\s*", "", s_clean)
            s_norm = s_norm.replace(r"\cup", "∪")
            raw_parts = [p.strip() for p in s_norm.split("∪") if p.strip()]
            conv_parts = []
            for p in raw_parts:
                m_int = re.fullmatch(r"([\[\]\(\)])\s*(.+?)\s*([\[\]\(\)])", p)
                if not m_int:
                    conv_parts = []
                    break
                lb, body, rb = m_int.groups()
                lb = "]" if lb == "(" else lb
                rb = "[" if rb == ")" else rb
                if ";" not in body and "," in body:
                    if ", " in body:
                        body = body.replace(", ", " ; ", 1)
                    elif body.count(",") == 1:
                        body = body.replace(",", " ; ", 1)
                conv_parts.append(f"{lb}{body}{rb}")
            if conv_parts:
                s_conv = " ∪ ".join(conv_parts)
                s_set = _parse_french_interval_union(s_conv)
                if s_set is not None:
                    try:
                        if s_set == e_set or bool(s_set.symmetric_difference(e_set).is_empty):
                            return "NOTATION_VARIANT", "Variante de notation d'intervalle"
                    except Exception:
                        pass

        # 5b. Couple / vecteur avec virgule au lieu de point-virgule : (2, 5) vs (2 ; 5)
        e_vec = _parse_tuple_or_vector(e_clean)
        if e_vec is not None and ";" not in s_clean and "," in s_clean:
            m_tup = re.fullmatch(r"\((.+)\)", s_clean)
            if m_tup:
                candidate = "(" + m_tup.group(1).replace(",", ";") + ")"
                s_vec = _parse_tuple_or_vector(candidate)
                if s_vec is not None and len(s_vec) == len(e_vec):
                    if all(_sympy_equal(sv, ev) for sv, ev in zip(s_vec, e_vec, strict=False)):
                        return "NOTATION_VARIANT", "Variante de notation (virgule / point-virgule)"

        # 5c. Ensemble de solutions avec virgule, parenthèses ou conjonction (« -3 et 3 », « x = -3 et x = 3 »)
        e_sols = _parse_solution_set(e_clean)
        if e_sols is not None:
            cand_sol = None
            s_work = re.sub(r"^[sS]\s*=\s*", "", s_clean.strip())
            s_work = re.sub(r"^\\?\{(.*?)(?:\\\}|\})$", r"\1", s_work).strip()
            if s_work.startswith("(") and s_work.endswith(")"):
                s_work = s_work[1:-1].strip()
            if re.search(r"\b(?:et|ou)\b|&", s_work, flags=re.IGNORECASE):
                parts = re.split(r"\s*(?:\bet\b|\bou\b|&|;|,)\s*", s_work, flags=re.IGNORECASE)
                cleaned_parts = [re.sub(r"^[a-zA-Z](?:_?\d+)?\s*=\s*", "", p.strip()) for p in parts if p.strip()]
                if len(cleaned_parts) >= 2:
                    cand_sol = " ; ".join(cleaned_parts)
            elif ";" not in s_work and "," in s_work:
                cand_sol = s_work.replace(",", ";")
            elif s_clean.startswith("(") and s_clean.endswith(")") and ";" in s_work:
                cand_sol = s_work
            elif "=" in s_work and ";" in s_work:
                parts = [re.sub(r"^[a-zA-Z](?:_?\d+)?\s*=\s*", "", p.strip()) for p in s_work.split(";") if p.strip()]
                if len(parts) >= 2:
                    cand_sol = " ; ".join(parts)
            if cand_sol:
                s_sols = _parse_solution_set(cand_sol)
                if s_sols is not None and len(s_sols) == len(e_sols):
                    if all(any(_sympy_equal(sx, ex) for ex in e_sols) for sx in s_sols) and all(
                        any(_sympy_equal(sx, ex) for sx in s_sols) for ex in e_sols
                    ):
                        return "NOTATION_VARIANT", "Variante de notation d'ensemble"

    # 6. Arrondi proche (écart relatif <= 2% ou absolu <= 0.02)
    s_num_str, e_num_str = s_clean, e_clean
    if m_eu and m_su:
        s_num_str = s_clean[:m_su.start()].strip()
        e_num_str = e_clean[:m_eu.start()].strip()
    if (bool(m_eu) == bool(m_su)):
        sv = _try_eval_scalar(s_num_str)
        ev = _try_eval_scalar(e_num_str)
        if sv is not None and ev is not None:
            abs_err = abs(sv - ev)
            if abs_err > 1e-9:
                rel_err = abs_err / abs(ev) if abs(ev) > 1e-12 else float("inf")
                if abs_err <= 0.02 or rel_err <= 0.02:
                    return "CLOSE_ROUNDING", f"Arrondi proche ({s_clean} ≈ {e_clean})"

    return None, ""


def check_math_equivalence(student_latex, expected_latex, constraints=None, accepted_variants=None):
    """
    Compare mathématiquement une transcription élève et la réponse attendue.
    Utilise SymPy (calcul formel exact : expressions, équations proportionnelles,
    inéquations, intervalles, ensembles, vecteurs) avec repli AST sécurisé.
    Si `accepted_variants` est fourni (liste de chaînes ou dicts {"latex": ..., "points": ...}),
    retourne `("MATCH", "Variante acceptée")` en cas de correspondance.
    Retourne (status, detail) où status ∈ {"MATCH", "MISMATCH", "NON_IRREDUCIBLE", "UNKNOWN"}.
    """
    status, detail = _check_math_equivalence_core(student_latex, expected_latex, constraints=constraints)
    if status == "MATCH" or not accepted_variants or not student_latex:
        return status, detail

    s_norm = _normalize_variant_text(student_latex)
    if not s_norm:
        return status, detail

    for variant in accepted_variants:
        if isinstance(variant, dict):
            var_latex = variant.get("latex") or ""
        elif isinstance(variant, str):
            var_latex = variant
        else:
            continue
        v_norm = _normalize_variant_text(var_latex)
        if not v_norm:
            continue
        if s_norm == v_norm:
            return "MATCH", "Variante acceptée"
        v_status, _ = _check_math_equivalence_core(student_latex, var_latex, constraints=None)
        if v_status == "MATCH":
            return "MATCH", "Variante acceptée"

    return status, detail


def _check_math_equivalence_core(student_latex, expected_latex, constraints=None):
    """Implémentation interne de comparaison mathématique (sans accepted_variants)."""
    constraints = constraints or {}
    if not student_latex or not expected_latex:
        return "UNKNOWN", ""

    s_clean = _strip_latex_wrappers(student_latex)
    e_clean = _strip_latex_wrappers(expected_latex)

    if not s_clean or not e_clean:
        return "UNKNOWN", ""

    # 1. Contrôle spécifique : fraction irréductible exigée
    if constraints.get("irreducible"):
        frac_pair = _extract_fraction_pair(student_latex)
        if frac_pair is not None:
            num, den = frac_pair
            if den != 0 and math.gcd(abs(num), abs(den)) > 1:
                return "NON_IRREDUCIBLE", f"Fraction {num}/{den} non irréductible"

    # 2. Retrait prudent d'unités terminales uniquement si compatibles
    m_eu = _UNIT_RE.search(e_clean)
    m_su = _UNIT_RE.search(s_clean)
    if m_eu:
        e_unit = m_eu.group(0).strip().lower()
        e_clean = e_clean[:m_eu.start()].strip()
        if m_su:
            s_unit = m_su.group(0).strip().lower()
            if s_unit == e_unit or (e_unit in ("€", "euro", "euros") and s_unit in ("€", "euro", "euros")):
                s_clean = s_clean[:m_su.start()].strip()
            elif e_unit == "%" and s_unit != "%":
                return "UNKNOWN", ""
        elif e_unit == "%":
            # Ex: attendu '22,5 %' -> accepter '0,225' uniquement s'il vaut e/100, sinon UNKNOWN
            if _HAS_SYMPY:
                e_pct = _to_sympy_expr(e_clean)
                s_dec = _to_sympy_expr(s_clean)
                if e_pct is not None and s_dec is not None and _sympy_equal(s_dec, e_pct / 100):
                    return "MATCH", "Pourcentage équivalent en écriture décimale"
            return "UNKNOWN", ""
    elif m_su:
        s_clean = s_clean[:m_su.start()].strip()

    # 3. Intervalles / Unions / Inéquations univariées (SymPy Set)
    if _HAS_SYMPY:
        e_set = _parse_french_interval_union(e_clean) or _parse_inequality_set(e_clean)
        s_set = _parse_french_interval_union(s_clean) or _parse_inequality_set(s_clean)
        if e_set is not None and s_set is not None:
            try:
                if s_set == e_set or bool(s_set.symmetric_difference(e_set).is_empty):
                    return "MATCH", "Intervalle / inéquation équivalente"
                return "MISMATCH", "Intervalle / inéquation différent(e)"
            except Exception:
                return "UNKNOWN", ""
        if (e_set is not None) != (s_set is not None):
            return "UNKNOWN", ""

        # 4. Vecteurs / Couples ordonnés
        e_vec = _parse_tuple_or_vector(e_clean)
        s_vec = _parse_tuple_or_vector(s_clean)
        if e_vec is not None and s_vec is not None:
            if len(e_vec) != len(s_vec):
                return "MISMATCH", "Dimensions différentes"
            if all(_sympy_equal(sv, ev) for sv, ev in zip(s_vec, e_vec, strict=False)):
                return "MATCH", "Couple / vecteur équivalent"
            return "MISMATCH", "Coordonnées différentes"

        # 5. Ensembles de solutions (ordre indifférent)
        e_sols = _parse_solution_set(e_clean)
        s_sols = _parse_solution_set(s_clean)
        if e_sols is not None and s_sols is not None:
            # Dédupliquer chaque ensemble par équivalence SymPy
            def _dedup(lst):
                out = []
                for x in lst:
                    if not any(_sympy_equal(x, y) for y in out):
                        out.append(x)
                return out
            eu, su = _dedup(e_sols), _dedup(s_sols)
            if len(eu) != len(su):
                return "MISMATCH", "Nombre de solutions différent"
            if all(any(_sympy_equal(sx, ex) for ex in eu) for sx in su):
                return "MATCH", "Ensemble de solutions équivalent"
            return "MISMATCH", "Solutions différentes"

    # Rejeter les autres réponses multi-champs non reconnues
    if ";" in e_clean or ";" in s_clean:
        return "UNKNOWN", ""

    # 6. Gestion des égalités / équations (y compris proportionnelles : 2x-y=1 vs y=2x-1)
    if "=" in e_clean or "=" in s_clean:
        e_parts = e_clean.split("=")
        s_parts = s_clean.split("=")
        if len(e_parts) > 2 or len(s_parts) > 2:
            return "UNKNOWN", ""
        if len(e_parts) == 2 and len(s_parts) == 2:
            if _HAS_SYMPY:
                el, er = _to_sympy_expr(e_parts[0]), _to_sympy_expr(e_parts[1])
                sl, sr = _to_sympy_expr(s_parts[0]), _to_sympy_expr(s_parts[1])
                if None not in (el, er, sl, sr):
                    d_e = sp.simplify(el - er)
                    d_s = sp.simplify(sl - sr)
                    if d_e == 0 and d_s == 0:
                        return "MATCH", "Équation équivalente"
                    if d_e == 0 or d_s == 0:
                        return "MISMATCH", "Équation non équivalente"
                    try:
                        ratio = sp.simplify(d_s / d_e)
                        if ratio != 0 and not ratio.free_symbols:
                            return "MATCH", "Équation équivalente"
                    except Exception:
                        pass
                    return "MISMATCH", "Équation non équivalente"
            e_lhs, e_rhs = e_parts[0].strip(), e_parts[1].strip()
            s_lhs, s_rhs = s_parts[0].strip(), s_parts[1].strip()
            if e_lhs == s_lhs:
                e_clean, s_clean = e_rhs, s_rhs
            else:
                e_clean = f"({e_lhs})-({e_rhs})"
                s_clean = f"({s_lhs})-({s_rhs})"
        elif len(e_parts) == 2 and len(s_parts) == 1:
            if len(e_parts[0].strip()) <= 2:
                e_clean = e_parts[1].strip()
            else:
                return "UNKNOWN", ""
        elif len(s_parts) == 2 and len(e_parts) == 1:
            if len(s_parts[0].strip()) <= 2:
                s_clean = s_parts[1].strip()
            else:
                return "UNKNOWN", ""

    # 7. Vérification formelle exacte SymPy pour expressions / nombres scalaires
    if _HAS_SYMPY:
        s_sym = _to_sympy_expr(s_clean)
        e_sym = _to_sympy_expr(e_clean)
        if s_sym is not None and e_sym is not None:
            if s_sym.free_symbols != e_sym.free_symbols:
                return "MISMATCH", "Variables différentes"
            if not _sympy_equal(s_sym, e_sym):
                return "MISMATCH", "Valeurs mathématiques différentes"
            # Contrôle structurel strict de forme attendue
            if constraints.get("scientific") and not _is_scientific_notation(s_clean):
                return "MISMATCH", "Écriture scientifique attendue (a × 10^n, 1 ≤ |a| < 10)"
            if constraints.get("developed") or constraints.get("factored") or constraints.get("radical_reduced"):
                s_raw = _to_sympy_expr(s_clean, evaluate=False)
                if s_raw is not None:
                    if constraints.get("developed") and not _is_sympy_developed(s_raw):
                        return "MISMATCH", "Forme non développée (attendu : forme développée)"
                    if constraints.get("factored") and not _is_sympy_factored(s_raw, e_sym):
                        return "MISMATCH", "Forme non factorisée (attendu : forme factorisée)"
                    if constraints.get("radical_reduced") and not _has_squarefree_radicals(s_raw):
                        return "MISMATCH", "Racine carrée non simplifiée (forme a√b attendue)"
            return "MATCH", "Équivalence formelle vérifiée (SymPy)"

    # 8. Repli AST sécurisé si SymPy n'a pas pu parser
    if constraints.get("developed") and "(" in s_clean and "(" not in e_clean:
        return "UNKNOWN", "Forme développée à vérifier"
    if constraints.get("factored") and "(" in e_clean and "(" not in s_clean:
        return "UNKNOWN", "Forme factorisée à vérifier"

    s_expr = _latex_to_ast_expr(s_clean)
    e_expr = _latex_to_ast_expr(e_clean)

    s_tree, s_vars = _parse_safe_math(s_expr)
    e_tree, e_vars = _parse_safe_math(e_expr)

    if s_tree is None or e_tree is None:
        return "UNKNOWN", ""

    if s_vars != e_vars:
        # Ex: '3x' vs '3y' ou variable oubliée
        return "MISMATCH", "Variables différentes"

    # 7. Évaluation sur 5 points de test décimaux non entiers
    test_scalars = [1.37, 2.71, 3.19, 0.43, 4.11]
    if "sqrt" not in s_expr and "sqrt" not in e_expr:
        test_scalars[3] = -0.83

    valid_evals = 0
    all_vars = sorted(e_vars)
    for _idx, base_val in enumerate(test_scalars):
        env = {v: base_val + 0.17 * i for i, v in enumerate(all_vars)}
        try:
            sv = _eval_ast_node(s_tree, env)
            ev = _eval_ast_node(e_tree, env)
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            continue

        if isinstance(sv, complex) or isinstance(ev, complex):
            continue
        if math.isnan(sv) or math.isnan(ev) or math.isinf(sv) or math.isinf(ev):
            continue

        valid_evals += 1
        scale = max(1.0, abs(ev), abs(sv))
        if abs(sv - ev) > 1e-5 * scale:
            return "MISMATCH", "Valeurs mathématiques différentes"

    if valid_evals == 0:
        return "UNKNOWN", ""

    # Seuil strict 1e-7 revérifié pour valider le MATCH
    for _idx, base_val in enumerate(test_scalars):
        env = {v: base_val + 0.17 * i for i, v in enumerate(all_vars)}
        try:
            sv = _eval_ast_node(s_tree, env)
            ev = _eval_ast_node(e_tree, env)
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            continue
        if isinstance(sv, complex) or isinstance(ev, complex):
            continue
        if math.isnan(sv) or math.isnan(ev) or math.isinf(sv) or math.isinf(ev):
            continue
        if abs(sv - ev) > 1e-7 * max(1.0, abs(ev)):
            return "MISMATCH", "Valeurs mathématiques différentes"

    return "MATCH", "Équivalence mathématique vérifiée"


def build_question_contact_sheet(qid, items, cols=2):
    """
    Assemble les crops manuscrits non vides d'une question en une planche-contact anonymisée.
    items: [(copy_id, crop_bgr), ...]
    Retourne (sheet_bgr, cell_to_copy_id).
    """
    if not items:
        return None, {}

    cols = max(1, int(cols))
    cell_w = 920
    header_h = 36
    crop_max_h = 220
    cell_h = header_h + crop_max_h + 16
    margin = 16

    rows = (len(items) + cols - 1) // cols
    sheet_w = cols * cell_w + (cols + 1) * margin
    sheet_h = rows * cell_h + (rows + 1) * margin + 40

    sheet = np.full((sheet_h, sheet_w, 3), 240, dtype=np.uint8)
    cv2.putText(
        sheet,
        f"Question {qid} - {len(items)} reponses anonymisees",
        (margin, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.75,
        (30, 30, 30),
        2,
    )

    cell_to_copy_id = {}
    for idx, (copy_id, crop_bgr) in enumerate(items):
        cell_label = f"C{idx + 1:02d}"
        cell_to_copy_id[cell_label] = copy_id

        r = idx // cols
        c = idx % cols
        x0 = margin + c * (cell_w + margin)
        y0 = 40 + margin + r * (cell_h + margin)

        # Fond blanc + bordure de cellule
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (255, 255, 255), -1)
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (160, 160, 160), 2)

        # Bandeau supérieur avec identifiant anonymisé Cxx
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + header_h), (45, 62, 80), -1)
        cv2.putText(
            sheet,
            cell_label,
            (x0 + 12, y0 + 25),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (255, 255, 255),
            2,
        )

        if crop_bgr is not None and crop_bgr.size > 0:
            enhanced = _enhance_short_answer_crop(crop_bgr)
            ch, cw = enhanced.shape[:2]
            avail_w = cell_w - 16
            avail_h = crop_max_h
            scale = min(avail_w / max(1, cw), avail_h / max(1, ch))
            nw = max(1, int(cw * scale))
            nh = max(1, int(ch * scale))
            resized = cv2.resize(enhanced, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
            px = x0 + (cell_w - nw) // 2
            py = y0 + header_h + 8 + (avail_h - nh) // 2
            sheet[py : py + nh, px : px + nw] = resized

    return sheet, cell_to_copy_id


def _enhance_short_answer_crop(crop_bgr):
    """
    Renforce légèrement le contraste local (CLAHE sur luminance) et la netteté des traits
    pâles (crayon à papier, stylo fin) sans altérer les couleurs ni créer d'artefacts.
    """
    if crop_bgr is None or getattr(crop_bgr, "size", 0) == 0:
        return crop_bgr
    try:
        if crop_bgr.ndim == 2:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            enhanced = clahe.apply(crop_bgr)
            return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)
        lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        l_enh = clahe.apply(l_ch)
        merged = cv2.merge((l_enh, a_ch, b_ch))
        out = cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)
        # Léger masque flou pour accentuer les chiffres manuscrits
        blurred = cv2.GaussianBlur(out, (0, 0), 1.0)
        return cv2.addWeighted(out, 1.25, blurred, -0.25, 0)
    except Exception:
        return crop_bgr


def _build_vision_prompt(image_filename, qid, q_meta, cell_labels):
    """Construit le prompt structuré pour l'analyse de la planche-contact par Vision IA."""
    stmt = (q_meta or {}).get("statement_text") or (q_meta or {}).get("statement_latex") or f"Question {qid}"
    expected = (q_meta or {}).get("expected_latex") or (q_meta or {}).get("expected_display") or ""
    constraints = (q_meta or {}).get("constraints") or {}

    extra_rules = []
    if constraints.get("irreducible"):
        extra_rules.append("- Une fraction NON irréductible (ex: 10/24 au lieu de 5/12) est INCORRECT.")
    if constraints.get("developed"):
        extra_rules.append("- L'expression doit être développée et réduite ; si laissée factorisée, mettre INCORRECT.")
    if constraints.get("factored"):
        extra_rules.append("- L'expression doit être factorisée ; si laissée développée, mettre INCORRECT.")
    extra_block = "\n".join(extra_rules)

    cells_list_str = ", ".join(cell_labels)
    prompt = f"""Lis attentivement l'image '{image_filename}' située dans le répertoire courant.
Elle contient les réponses manuscrites d'élèves (cellules numérotées {cells_list_str}) à la question de mathématiques suivante :

ÉNONCÉ : {stmt}
RÉPONSE ATTENDUE (référence) : {expected}

RÈGLES DE CORRECTION (BARÈME BINAIRE STRICT 0 ou 1) :
- Transcris ce que l'élève a écrit dans chaque cellule en LaTeX concis (ou "" si totalement vide/illisible).
- Les écritures mathématiquement équivalentes sont acceptées (ex: 0,25 = 1/4 = 25% si la forme n'est pas imposée ; -12x + 3x^2 + 10 = 3x^2 - 12x + 10 ; a = 3 = 3), sauf contrainte explicite ci-dessous :
{extra_block if extra_block else "- Pas de contrainte de forme particulière au-delà de l'énoncé."}
- Ratures : si l'élève a barré une réponse et écrit clairement la réponse finale à côté, juge uniquement la réponse finale retenue.
- En cas d'écriture illisible, ambiguë ou de doute réel, mets verdict = "DOUBT".
- Ne donne JAMAIS de demi-point : uniquement "CORRECT", "INCORRECT" ou "DOUBT".

Réponds UNIQUEMENT par un tableau JSON valide (sans texte autour, sans bloc markdown) contenant exactement un objet par cellule ({cells_list_str}) :
[{{"cell": "C01", "latex": "...", "verdict": "CORRECT|INCORRECT|DOUBT", "confidence": 0, "reason": "..."}}]"""
    return prompt


def resolve_ai_model(engine, model=None):
    """Modèle effectif : celui fourni, sinon le défaut configuré pour ce moteur
    (ai.ollama_vision_model pour Ollama, ai.albert_vision_model pour Albert, ai.agy_vision_model
    pour les CLI). Autres profils OpenAI-compatibles (LM Studio, Mistral…) : ``ai.<profil>_vision_model``
    si défini, sinon ``""`` = modèle du profil actif (Paramètres)."""
    if model:
        return model
    if engine == "ollama":
        return config.ollama_vision_model()
    if engine == "albert":
        return config.albert_vision_model()
    if llm.is_compat_engine(engine):
        return str(config.get("ai", f"{engine}_vision_model", "") or "")
    return config.agy_vision_model()


def is_local_engine(engine):
    """Vrai pour les moteurs 100 % locaux (Ollama, LM Studio) : traitement séquentiel (1 GPU)."""
    return llm.is_compat_engine(engine) and llm.get_profile(engine).local


def _consent_kwargs(engine, rgpd_consent):
    """``{"rgpd_consent": ...}`` pour les profils OpenAI-compatibles uniquement.

    Les moteurs CLI (``auto``/``claude``/``agy``) gardent leur appel historique inchangé.
    """
    return {"rgpd_consent": bool(rgpd_consent)} if llm.is_compat_engine(engine) else {}


def _vision_client(engine, timeout_seconds=120):
    """Client unifié si ``engine`` est le profil OpenAI-compatible actif, sinon ``None``."""
    return llm.engine_client(engine, timeout=max(float(timeout_seconds or 0), 1.0))


def _guard_short_answer_rgpd(profile_or_id, rgpd_consent: bool) -> llm.Profile:
    """Résout le profil pour les extraits isolés de réponses courtes (sans aucune mention nominative)."""
    del rgpd_consent  # seules les réponses courtes isolées sont envoyées (jamais les noms d'élèves)
    return llm.get_profile(profile_or_id) if isinstance(profile_or_id, str) else profile_or_id


def _run_compat_vision(client, prompt, tmp_dir, model=None, timeout_seconds=120, rgpd_consent=False):
    """Vision via le connecteur unifié (``core.llm_openai_compat``).

    Les extraits de réponses courtes sont pseudonymisés (aucun nom d'élève) : tout moteur configuré
    est autorisé après confirmation RGPD explicite pour les services distants.
    """
    prof = _guard_short_answer_rgpd(client.profile or "custom", rgpd_consent)
    if prof.id == "ollama":
        ensure_ollama_server()
    img_files = _collect_tmp_images(tmp_dir)
    if not img_files:
        raise llm.LLMConfigError("Aucune image à analyser.")
    chosen = client.resolve_model(model)
    text = client.vision(
        prompt,
        img_files,
        model=chosen,
        temperature=0.0,
        student_data=False,
    )
    if not text:
        raise llm.LLMResponseError(f"{client.label} ({chosen}) a renvoyé une réponse vide.")
    return text, f"{prof.badge} {client.label} ({chosen})"


def _collect_tmp_images(tmp_dir):
    """Liste les images PNG/JPG d'un dossier temporaire (planches à analyser avant la référence)."""
    img_files = []
    if tmp_dir and os.path.isdir(tmp_dir):
        for fn in sorted(os.listdir(tmp_dir)):
            if fn.lower().endswith((".png", ".jpg", ".jpeg")):
                img_files.append(os.path.join(tmp_dir, fn))
    img_files.sort(key=lambda p: (1 if "reference" in os.path.basename(p).lower() else 0, os.path.basename(p)))
    return img_files


def _run_albert_vision(prompt, tmp_dir, model=None, timeout_seconds=120, rgpd_consent=False):
    """Appelle l'API souveraine Albert (DINUM / État français) avec les extraits isolés de réponses courtes."""
    del rgpd_consent
    model = model or config.albert_vision_model()
    img_files = _collect_tmp_images(tmp_dir)
    return albert_client.chat_completion(
        prompt,
        model=model,
        image_paths=img_files,
        temperature=0.0,
        timeout=timeout_seconds,
    )


def _run_vision_cli(prompt, tmp_dir, engine="auto", agy_model=None, timeout_seconds=120, rgpd_consent=False):
    """Lecture d'images par IA : Claude CLI (outil Read limité à tmp_dir), agy (sandbox),
    profil OpenAI-compatible actif (connecteur unifié : Ollama, LM Studio, Albert…),
    Albert API (DINUM) ou Ollama local. Exécution et bascule Claude -> agy communes : core/ai_cli.py.

    Sécurité : les images contiennent l'écriture des élèves (risque d'injection
    d'instructions) ; agy n'est jamais lancé avec --dangerously-skip-permissions.
    RGPD : ``check_student_data_allowed`` est appliqué avant tout appel réseau d'un profil.
    """
    client = _vision_client(engine, timeout_seconds)
    if client is not None:
        return _run_compat_vision(
            client,
            prompt,
            tmp_dir,
            model=resolve_ai_model(engine, agy_model),
            timeout_seconds=timeout_seconds,
            rgpd_consent=rgpd_consent,
        )
    if engine == "ollama":
        return _run_ollama_vision(
            prompt,
            tmp_dir,
            model=resolve_ai_model("ollama", agy_model),
            timeout_seconds=max(timeout_seconds, 180),
        )
    if engine == "albert":
        return _run_albert_vision(
            prompt,
            tmp_dir,
            model=resolve_ai_model("albert", agy_model),
            timeout_seconds=timeout_seconds,
            rgpd_consent=rgpd_consent,
        )
    return ai_cli.run_with_fallback(
        prompt,
        engine=engine,
        agy_model=resolve_ai_model(engine, agy_model),
        timeout=timeout_seconds,
        read_dirs=(tmp_dir,),
    )


def ensure_ollama_server(host=None, use_vulkan=True, wait_seconds=8.0):
    """
    Vérifie qu'Ollama répond sur `host` (par défaut http://localhost:11434).
    Si le serveur local n'est pas lancé et que le binaire `ollama` est installé,
    le démarre automatiquement en arrière-plan avec OLLAMA_VULKAN=1 (accélération GPU AMD/Vulkan).
    """
    # Hôte configurable : ai.ollama_host / variable OLLAMA_HOST (core/config.py)
    base_url = (host or config.ollama_host()).strip().rstrip("/")
    if not base_url.startswith("http://") and not base_url.startswith("https://"):
        base_url = "http://" + base_url

    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _is_alive():
        try:
            with no_proxy_opener.open(f"{base_url}/api/tags", timeout=1.5) as resp:
                return resp.status == 200
        except Exception:
            return False

    if _is_alive():
        return base_url

    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        raise FileNotFoundError(
            "Ollama introuvable sur cette machine. Installez-le depuis https://ollama.com"
        )

    env = os.environ.copy()
    if use_vulkan:
        env["OLLAMA_VULKAN"] = "1"
    try:
        subprocess.Popen(
            [ollama_bin, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
    except Exception as exc:
        raise RuntimeError(f"Impossible de démarrer Ollama : {exc}") from exc

    deadline = time.time() + float(wait_seconds)
    while time.time() < deadline:
        if _is_alive():
            return base_url
        time.sleep(0.35)

    raise RuntimeError(
        f"Ollama ne répond pas sur {base_url}. Lancez-le manuellement avec : OLLAMA_VULKAN=1 ollama serve"
    )


def _run_ollama_vision(prompt, tmp_dir, model=None, timeout_seconds=180, host=None):
    """Appelle l'API locale Ollama (/api/chat) avec toutes les images présentes dans tmp_dir."""
    model = model or config.ollama_vision_model()
    base_url = ensure_ollama_server(host=host, use_vulkan=True)

    img_files = []
    if tmp_dir and os.path.isdir(tmp_dir):
        for fn in sorted(os.listdir(tmp_dir)):
            if fn.lower().endswith((".png", ".jpg", ".jpeg")):
                img_files.append(os.path.join(tmp_dir, fn))
    # Mettre les planches à analyser avant la planche de référence
    img_files.sort(key=lambda p: (1 if "reference" in os.path.basename(p).lower() else 0, os.path.basename(p)))

    b64_images = []
    for path in img_files:
        with open(path, "rb") as f:
            b64_images.append(base64.b64encode(f.read()).decode("ascii"))

    payload = {
        "model": model,
        "stream": False,
        "options": {"temperature": 0.0, "num_ctx": 4096},
        "messages": [
            {
                "role": "user",
                "content": prompt,
                "images": b64_images,
            }
        ],
    }
    req = urllib.request.Request(
        f"{base_url}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with no_proxy_opener.open(req, timeout=timeout_seconds) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as he:
        err_body = ""
        try:
            err_body = he.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        if he.code == 404 or "not found" in err_body.lower():
            raise RuntimeError(
                f"Modèle Ollama '{model}' introuvable. Téléchargez-le avec : ollama pull {model}"
            ) from he
        raise RuntimeError(f"Erreur Ollama HTTP {he.code} : {err_body or he}") from he
    except Exception as exc:
        raise RuntimeError(f"Erreur lors de l'appel Ollama ({model}) : {exc}") from exc

    msg = body.get("message") or {}
    content = (msg.get("content") or "").strip()
    if not content:
        raise RuntimeError(f"Ollama ({model}) a renvoyé une réponse vide.")
    return content, f"Ollama local ({model})"


def _parse_ai_json_array(raw_output):
    """Extrait un tableau JSON depuis la sortie brute de l'IA."""
    text = (raw_output or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"```\s*$", "", text, flags=re.MULTILINE).strip()

    m = re.search(r"\[[\s\S]*\]", text)
    if not m:
        raise ValueError(f"Réponse IA non JSON : {text[:250]}")
    raw_json = m.group(0)
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        # Certains VLM (ex. Gemma 4) omettent de doubler certains antislashs LaTeX
        # (\{, \}, \sqrt, \underline...) dans les chaînes JSON. On préserve les
        # séquences JSON valides (\\, \", \n, \uXXXX...) et on double uniquement
        # les antislashs orphelins (sans casser un \\{ déjà valide).
        repaired = re.sub(
            r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})|\\',
            lambda match: match.group(0) if len(match.group(0)) > 1 else r"\\",
            raw_json,
        )
        data = json.loads(repaired)
    if not isinstance(data, list):
        raise ValueError("Le JSON retourné n'est pas une liste.")
    return data


def _clean_ocr_math_output(raw_text):
    """Nettoie la sortie LaTeX d'un modèle OCR dédié (ex: glm-ocr, LightOnOCR) pour la comparaison mathématique."""
    s = ai_cli.strip_code_fences(raw_text or "")
    s = " ".join(s.splitlines()).strip()
    # Retirer les délimiteurs $$ ... $$ ou $ ... $ externes
    while len(s) >= 4 and s.startswith("$$") and s.endswith("$$"):
        s = s[2:-2].strip()
    while len(s) >= 2 and s.startswith("$") and s.endswith("$"):
        s = s[1:-1].strip()
    # Supprimer les espaces parasites introduits par glm-ocr : "1 0" -> "10", "- 2" -> "-2", "\frac {1}{4}" -> "\frac{1}{4}"
    s = re.sub(r"\\(d?frac|tfrac|sqrt|mathrm|text)\s+\{", r"\\\1{", s)
    s = re.sub(r"\s*\^\s*\{", "^{", s)
    s = re.sub(r"(?<=\d)\s+(?=\d)", "", s)
    s = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", s)
    s = re.sub(r"(?<=\d)\s*,\s*(?=\d)", ",", s)
    s = re.sub(r"(?:^|(?<=[=(,;\{\[]))\s*-\s+(?=\d|[a-zA-Z\\])", "-", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+\)", ")", s)
    # Supprimer un éventuel point final de phrase (ex: "4." -> "4", "\frac{1}{4}." -> "\frac{1}{4}")
    s = re.sub(r"(?<=[\d\}\)])\.\s*$", "", s)
    return " ".join(s.split()).strip()


def _grade_question_with_ocr_crops(
    qid, q_meta, items, *, engine="ollama", model=None, timeout_seconds=120, rgpd_consent=False
):
    """
    Mode dédié OCR par crop individuel (ex: glm-ocr sur Ollama local, ou openweight-ocr / LightOnOCR sur Albert,
    ou tout profil OpenAI-compatible actif servant un modèle OCR).
    Transcrit chaque réponse courte en LaTeX puis évalue via SymPy/AST (`check_math_equivalence`)
    + détecteur de variantes limites.
    """
    client = _vision_client(engine, min(timeout_seconds, 90))
    if client is not None:
        # Garde-fou RGPD avant toute boucle d'envoi (extraits pseudonymisés, sans nom d'élève)
        _guard_short_answer_rgpd(client.profile or "custom", rgpd_consent)
    if client is not None and engine != "ollama":
        model = model or resolve_ai_model(engine)
        ocr_label = f"OCR {client.label} ({model or client.model or 'modèle actif'})"
        ocr_prompt = (
            "Transcribe the handwritten math expression in LaTeX only. "
            "Output only the expression, with no explanation."
        )
    elif engine == "albert":
        model = model or config.albert_ocr_model()
        ocr_label = f"Albert OCR ({model})"
        ocr_prompt = (
            "Transcribe the handwritten math expression in LaTeX only. "
            "Output only the expression, with no explanation."
        )
    else:
        model = model or config.ollama_ocr_model()
        ocr_label = f"OCR local ({model})"
        ocr_prompt = "Formula Recognition:"

    expected_latex = (q_meta or {}).get("expected_latex", "")
    constraints = (q_meta or {}).get("constraints", {})
    accepted_variants = (q_meta or {}).get("accepted_variants")

    results = {}
    tmp_dir = tempfile.mkdtemp(prefix="amc_short_ocr_")
    try:
        img_path = os.path.join(tmp_dir, "answer_crop.png")
        for copy_id, crop_bgr in items:
            if crop_bgr is None or getattr(crop_bgr, "size", 0) == 0:
                continue
            cv2.imwrite(img_path, _enhance_short_answer_crop(crop_bgr))
            if client is not None:
                raw_out, _ = _run_compat_vision(
                    client,
                    ocr_prompt,
                    tmp_dir,
                    model=model,
                    timeout_seconds=min(timeout_seconds, 90),
                    rgpd_consent=rgpd_consent,
                )
            elif engine == "albert":
                raw_out, _ = _run_albert_vision(
                    ocr_prompt,
                    tmp_dir,
                    model=model,
                    timeout_seconds=min(timeout_seconds, 90),
                    rgpd_consent=rgpd_consent,
                )
            else:
                raw_out, _ = _run_ollama_vision(
                    ocr_prompt,
                    tmp_dir,
                    model=model,
                    timeout_seconds=min(timeout_seconds, 90),
                )
            ai_latex = _clean_ocr_math_output(raw_out)

            # Si l'attendu ne contient pas '=' mais que l'élève a écrit "f(-2) = 10" (un seul '='),
            # tester aussi le membre droit tout en conservant la transcription complète `ai_latex`.
            eval_expr = ai_latex
            if "=" in ai_latex and "=" not in _strip_latex_wrappers(expected_latex):
                parts = [p.strip() for p in ai_latex.split("=") if p.strip()]
                if len(parts) == 2 and len(parts[0]) <= 12:
                    eval_expr = parts[1]

            try:
                math_status, math_detail = check_math_equivalence(
                    eval_expr,
                    expected_latex,
                    constraints=constraints,
                    accepted_variants=accepted_variants,
                )
            except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                math_status, math_detail = "UNKNOWN", ""

            borderline_code = None
            borderline_reason = ""
            if math_status in ("MISMATCH", "NON_IRREDUCIBLE", "UNKNOWN"):
                try:
                    borderline_code, borderline_reason = detect_borderline_reason(
                        ai_latex, expected_latex, constraints=constraints
                    )
                except Exception:
                    borderline_code, borderline_reason = None, ""

            if math_status == "MATCH":
                verdict = "CORRECT"
                status = "AUTO_CORRECT"
                is_correct = True
                confidence = 90.0
                reason = math_detail or ocr_label
            elif math_status == "NON_IRREDUCIBLE":
                verdict = "DOUBT"
                status = "DOUBT"
                is_correct = False
                confidence = 75.0
                reason = math_detail or "Fraction non irréductible détectée"
                borderline_code = borderline_code or "NON_IRREDUCIBLE"
                borderline_reason = borderline_reason or "Fraction non irréductible"
            elif borderline_code:
                verdict = "DOUBT"
                status = "DOUBT"
                is_correct = False
                confidence = 70.0
                reason = f"Réponse limite : {borderline_reason}" if borderline_reason else "Réponse limite à vérifier"
            elif math_status == "MISMATCH":
                # Politique "Zéro faux zéro" pour OCR pur : ne jamais auto-rejeter
                # sur un chiffre potentiellement mal lu (ex: '1' à la française). Tout non-MATCH
                # passe en DOUBT dans la mosaïque pour validation visuelle rapide.
                verdict = "DOUBT"
                status = "DOUBT"
                is_correct = False
                confidence = 55.0
                reason = f"À vérifier ({ocr_label} : lu « {ai_latex} »)" if ai_latex else f"À vérifier ({ocr_label})"
            else:
                verdict = "DOUBT"
                status = "DOUBT"
                is_correct = False
                confidence = 50.0
                reason = f"À vérifier dans la mosaïque ({ocr_label})"

            results[copy_id] = {
                "ai_latex": ai_latex,
                "verdict": verdict,
                "confidence": confidence,
                "status": status,
                "is_correct": is_correct,
                "reason": reason,
                "borderline_code": borderline_code,
                "borderline_reason": borderline_reason,
            }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return results


def _grade_question_with_ollama_ocr(qid, q_meta, items, model=None, timeout_seconds=120):
    """Compatibilité historique : délègue à `_grade_question_with_ocr_crops(engine='ollama')`."""
    return _grade_question_with_ocr_crops(
        qid, q_meta, items, engine="ollama", model=model, timeout_seconds=timeout_seconds
    )


def grade_question_with_ai(qid, q_meta, items, engine="auto", agy_model=None, timeout_seconds=120,
                           rgpd_consent=False):
    """
    Pré-corrige les réponses courtes non vides d'une question via une planche-contact + VLM + vérif AST.
    items: [(copy_id, crop_bgr), ...]
    rgpd_consent : consentement explicite de l'enseignant (profil Albert 🟡) ; les profils
    hors UE / UE sans pseudonymisation restent bloqués quoi qu'il arrive.
    Retourne {copy_id: {"ai_latex": ..., "verdict": ..., "confidence": ..., "status": ..., "is_correct": ..., "reason": ...}}.
    """
    if not items:
        return {}

    agy_model = resolve_ai_model(engine, agy_model)
    if llm.is_compat_engine(engine) and "ocr" in (agy_model or "").lower():
        return _grade_question_with_ocr_crops(
            qid,
            q_meta,
            items,
            engine=engine,
            model=agy_model,
            timeout_seconds=timeout_seconds,
            rgpd_consent=rgpd_consent,
        )

    sheet_bgr, cell_to_copy_id = build_question_contact_sheet(qid, items, cols=2)
    if sheet_bgr is None:
        return {}

    tmp_dir = tempfile.mkdtemp(prefix="amc_short_ai_")
    try:
        img_name = "contact_sheet.png"
        img_path = os.path.join(tmp_dir, img_name)
        cv2.imwrite(img_path, sheet_bgr)

        prompt = _build_vision_prompt(img_name, qid, q_meta, list(cell_to_copy_id.keys()))
        raw_out, _ = _run_vision_cli(
            prompt,
            tmp_dir,
            engine=engine,
            agy_model=agy_model,
            timeout_seconds=timeout_seconds,
            **_consent_kwargs(engine, rgpd_consent),
        )
        entries = _parse_ai_json_array(raw_out)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    expected_latex = (q_meta or {}).get("expected_latex", "")
    constraints = (q_meta or {}).get("constraints", {})
    accepted_variants = (q_meta or {}).get("accepted_variants")

    results = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        cell = str(item.get("cell", "")).strip().upper()
        if cell not in cell_to_copy_id:
            continue
        copy_id = cell_to_copy_id[cell]

        ai_latex = str(item.get("latex", "") or "").strip()
        verdict = str(item.get("verdict", "DOUBT") or "DOUBT").strip().upper()
        if verdict not in ("CORRECT", "INCORRECT", "DOUBT"):
            verdict = "DOUBT"
        try:
            confidence = float(item.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        # Certains VLM (ex. Gemma 4) renvoient une probabilité dans [0, 1] au lieu de [0, 100].
        if 0.0 < confidence <= 1.0:
            confidence *= 100.0
        reason = str(item.get("reason", "") or "").strip()

        # Réconciliation VLM + vérificateur mathématique AST
        try:
            math_status, math_detail = check_math_equivalence(
                ai_latex,
                expected_latex,
                constraints=constraints,
                accepted_variants=accepted_variants,
            )
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            math_status, math_detail = "UNKNOWN", ""

        borderline_code = None
        borderline_reason = ""
        if math_status in ("MISMATCH", "NON_IRREDUCIBLE", "UNKNOWN"):
            try:
                borderline_code, borderline_reason = detect_borderline_reason(
                    ai_latex, expected_latex, constraints=constraints
                )
            except Exception:
                borderline_code, borderline_reason = None, ""

        if math_status == "NON_IRREDUCIBLE":
            if verdict == "CORRECT":
                status = "DOUBT"
                is_correct = False
                reason = math_detail or "Fraction non irréductible détectée"
            else:
                status = "AUTO_INCORRECT"
                is_correct = False
                if not reason:
                    reason = math_detail
        elif verdict == "DOUBT" or confidence < 85:
            status = "DOUBT"
            is_correct = (verdict == "CORRECT")
        elif (math_status == "MATCH" and verdict == "INCORRECT") or (math_status == "MISMATCH" and verdict == "CORRECT"):
            # Désaccord VLM vs calculateur symbolique -> arbitrage enseignant
            status = "DOUBT"
            is_correct = (verdict == "CORRECT")
            reason = f"Désaccord IA/Maths ({math_detail}) — à vérifier"
        else:
            if verdict == "CORRECT":
                status = "AUTO_CORRECT"
                is_correct = True
            else:
                status = "AUTO_INCORRECT"
                is_correct = False

        if borderline_code:
            status = "DOUBT"
            if math_status == "NON_IRREDUCIBLE":
                is_correct = False
            bl_prefix = f"Réponse limite : {borderline_reason}"
            if reason and bl_prefix not in reason and borderline_reason not in reason:
                reason = f"{bl_prefix} ({reason})"
            else:
                reason = bl_prefix

        entry_res = {
            "ai_latex": ai_latex,
            "verdict": verdict,
            "confidence": confidence,
            "status": status,
            "is_correct": is_correct,
            "reason": reason,
        }
        if borderline_code:
            entry_res["borderline_code"] = borderline_code
            entry_res["borderline_reason"] = borderline_reason
        results[copy_id] = entry_res

    return results


def grade_evaluation_short_answers(
    scan_results,
    answer_key,
    engine="auto",
    agy_model=None,
    on_progress=None,
    skip_validated=True,
    target_qids=None,
    batch_size=16,
    max_workers=3,
    rgpd_consent=False,
):
    """
    Pré-corrige en lot toutes les réponses courtes non vides de scan_results.
    Regroupe par qid en lots de `batch_size` cellules max (16 par défaut pour garder
    des planches très lisibles) et parallélise jusqu'à `max_workers` appels cloud.
    Ne modifie jamais les réponses déjà marquées VALIDATED si skip_validated=True.

    RGPD : pour un profil OpenAI-compatible, ``check_student_data_allowed`` est vérifié dès
    l'entrée (lève ``LLMBlockedError`` avant tout appel réseau) puis à chaque envoi.
    """
    if llm.is_compat_engine(engine):
        _guard_short_answer_rgpd(engine, rgpd_consent)
    # Collecter les réponses à traiter par qid
    by_qid = {}
    for copy_id, copy_data in sorted(scan_results.items()):
        for sa in copy_data.get("short_answers", []):
            qid = sa["qid"]
            if target_qids is not None and qid not in target_qids:
                continue
            if sa.get("is_blank", False) or sa.get("status") == "BLANK":
                continue
            if skip_validated and sa.get("status") == "VALIDATED":
                continue

            raw_crop = sa.get("crop_png")
            if raw_crop is None:
                continue
            if isinstance(raw_crop, np.ndarray) and raw_crop.ndim == 1:
                crop_bgr = cv2.imdecode(raw_crop, cv2.IMREAD_COLOR)
            elif isinstance(raw_crop, np.ndarray):
                crop_bgr = raw_crop
            else:
                crop_bgr = None

            if crop_bgr is None:
                continue
            by_qid.setdefault(qid, []).append((copy_id, sa, crop_bgr))

    effective_batch = max(1, int(batch_size or 16))
    tasks = []
    for qid, entries in by_qid.items():
        q_meta = (answer_key or {}).get(qid, {})
        for start in range(0, len(entries), effective_batch):
            chunk = entries[start : start + effective_batch]
            tasks.append((qid, q_meta, chunk))

    total_tasks = len(tasks)
    if not tasks:
        return []

    errors = []
    # Ollama local traite 1 requête GPU à la fois -> séquentiel ; moteurs cloud -> jusqu'à 3 en parallèle
    workers = 1 if is_local_engine(engine) else max(1, min(int(max_workers or 3), total_tasks))
    progress_lock = threading.Lock()
    completed_count = [0]

    def _run_chunk(task):
        qid, q_meta, chunk = task
        items = [(cid, crop) for cid, _, crop in chunk]
        ai_res = grade_question_with_ai(
            qid,
            q_meta,
            items,
            engine=engine,
            agy_model=agy_model,
            **_consent_kwargs(engine, rgpd_consent),
        )
        return qid, chunk, ai_res

    def _apply_chunk_result(qid, chunk, ai_res):
        for cid, sa, _ in chunk:
            if cid in ai_res:
                r = ai_res[cid]
                sa["ai_latex"] = r["ai_latex"]
                sa["confidence"] = r["confidence"]
                sa["status"] = r["status"]
                sa["is_correct"] = r["is_correct"]
                sa["reason"] = r["reason"]
                if r.get("borderline_code"):
                    sa["borderline_code"] = r["borderline_code"]
                    sa["borderline_reason"] = r.get("borderline_reason", "")
                else:
                    sa.pop("borderline_code", None)
                    sa.pop("borderline_reason", None)

    if workers == 1:
        for idx, task in enumerate(tasks, 1):
            qid = task[0]
            if on_progress:
                on_progress(idx, total_tasks, qid)
            try:
                _, chunk, ai_res = _run_chunk(task)
                _apply_chunk_result(qid, chunk, ai_res)
            except Exception as exc:
                errors.append(f"{qid}: {exc}")
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_to_qid = {pool.submit(_run_chunk, t): t[0] for t in tasks}
            for fut in as_completed(future_to_qid):
                qid = future_to_qid[fut]
                try:
                    _, chunk, ai_res = fut.result()
                    _apply_chunk_result(qid, chunk, ai_res)
                except Exception as exc:
                    errors.append(f"{qid}: {exc}")
                with progress_lock:
                    completed_count[0] += 1
                    done_idx = completed_count[0]
                if on_progress:
                    on_progress(done_idx, total_tasks, qid)

    return errors
