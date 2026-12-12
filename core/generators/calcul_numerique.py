# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : calcul-numerique (2nde & 1ère — maths, domaine automatismes).
"""

import math
import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import (
    fmt_affine,
    fmt_frac,
    fmt_int,
    fmt_radical,
    unique_distractors,
)


def _gen_frac_add(rng: random.Random) -> GeneratedQuestion:
    dens = [2, 3, 4, 5, 6, 8, 9, 10, 12]
    for _ in range(50):
        b = rng.choice(dens)
        d = rng.choice([x for x in dens if x != b])
        a = rng.randint(1, b - 1)
        c = rng.randint(1, d - 1)
        if math.gcd(a, b) != 1 or math.gcd(c, d) != 1:
            continue
        op = rng.choice(["+", "-"])
        f1 = Fraction(a, b)
        f2 = Fraction(c, d)
        res = f1 + f2 if op == "+" else f1 - f2
        if res == 0 or res.denominator > 24:
            continue
        break

    correct = fmt_frac(res)
    # Distracteurs pédagogiques : additionner numérateurs et dénominateurs, erreur de signe, mauvais dénominateur
    if op == "+":
        wrong_naive = Fraction(a + c, b + d)
        wrong_opp = f1 - f2
    else:
        wrong_naive = Fraction(a - c, b - d) if b != d else Fraction(a - c, b)
        wrong_opp = f1 + f2
    wrong_cross = Fraction(a * b + (c * d if op == "+" else -c * d), b * d)
    wrong_num = Fraction(res.numerator + 1, res.denominator)
    wrong_num2 = Fraction(res.numerator - 1, res.denominator)

    distractors = unique_distractors(
        correct,
        [fmt_frac(wrong_naive), fmt_frac(wrong_opp), fmt_frac(wrong_cross), fmt_frac(wrong_num), fmt_frac(wrong_num2)],
        fallback_fn=lambda k: fmt_frac(res + Fraction(k if k % 2 else -k, res.denominator + 1)),
    )

    expr = f"\\dfrac{{{a}}}{{{b}}} {op} \\dfrac{{{c}}}{{{d}}}"
    stmt_qcm = f"Le résultat du calcul ${expr}$ sous forme de fraction irréductible est :"
    stmt_short = f"Calculer ${expr}$ et donner le résultat sous forme de fraction irréductible."
    return GeneratedQuestion(
        statement_qcm=stmt_qcm,
        statement_short=stmt_short,
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_frac_div(rng: random.Random) -> GeneratedQuestion:
    pairs = [(2, 3), (3, 4), (4, 5), (3, 5), (5, 6), (2, 5), (3, 8), (5, 8), (4, 9), (7, 6), (5, 4), (7, 10)]
    for _ in range(50):
        a, b = rng.choice(pairs)
        c, d = rng.choice(pairs)
        if (a, b) == (c, d):
            continue
        res = Fraction(a, b) / Fraction(c, d)
        if res.denominator == 1 or res.denominator > 20 or res.numerator > 20:
            continue
        break

    correct = fmt_frac(res)
    wrong_mult = Fraction(a * c, b * d)
    wrong_inv = Fraction(1, 1) / res
    wrong_flip1 = Fraction(b * c, a * d)
    distractors = unique_distractors(
        correct,
        [fmt_frac(wrong_mult), fmt_frac(wrong_inv), fmt_frac(wrong_flip1)],
        fallback_fn=lambda k: fmt_frac(Fraction(res.numerator + k, res.denominator)),
    )
    expr = f"\\dfrac{{{a}}}{{{b}}} \\div \\dfrac{{{c}}}{{{d}}}"
    return GeneratedQuestion(
        statement_qcm=f"Le quotient ${expr}$ sous forme de fraction irréductible est égal à :",
        statement_short=f"Calculer ${expr}$ sous forme de fraction irréductible.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_priorites(rng: random.Random) -> GeneratedQuestion:
    variant = rng.choice([1, 2])
    if variant == 1:
        a = rng.randint(2, 9)
        b = rng.randint(2, 5)
        c = rng.randint(1, 6)
        d = rng.randint(c + 2, c + 5)
        res = a - b * (c - d) ** 2
        wrong1 = (a - b) * (c - d) ** 2
        wrong2 = a + b * (c - d) ** 2
        wrong3 = a - b * (c - d) * 2
        wrong4 = a - (b * (c - d)) ** 2
        expr = f"{a} - {b} \\times ({c} - {d})^2"
    else:
        a = rng.randint(2, 6)
        b = rng.randint(2, 4)
        res = -(a ** 2) + ((-b) ** 3)
        wrong1 = (a ** 2) + ((-b) ** 3)
        wrong2 = -(a ** 2) + (b ** 3)
        wrong3 = (a ** 2) + (b ** 3)
        wrong4 = -(2 * a) - (3 * b)
        expr = f"-{a}^2 + (-{b})^3"

    correct = fmt_int(res)
    distractors = unique_distractors(
        correct,
        [fmt_int(wrong1), fmt_int(wrong2), fmt_int(wrong3), fmt_int(wrong4)],
        fallback_fn=lambda k: fmt_int(res + (2 * k if k % 2 else -2 * k)),
    )
    return GeneratedQuestion(
        statement_qcm=f"Le résultat du calcul ${expr}$ est :",
        statement_short=f"Calculer ${expr}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_puiss10(rng: random.Random) -> GeneratedQuestion:
    for _ in range(40):
        a = rng.choice([-5, -4, -3, -2, 2, 3, 4, 5, 6, 7])
        b = rng.choice([-4, -3, -2, 2, 3, 4, 5])
        c = rng.choice([-4, -3, -2, 2, 3, 4, 5, 6])
        exp = a + b - c
        if exp not in (0, 1) and -9 <= exp <= 9:
            break

    correct = f"10^{{{exp}}}"
    cands = [
        f"10^{{{a + b + c}}}",
        f"10^{{{a * b - c}}}",
        f"10^{{{-exp}}}",
        f"10^{{{a - b - c}}}",
        f"10^{{{exp + 1}}}",
    ]
    distractors = unique_distractors(
        correct,
        cands,
        fallback_fn=lambda k: f"10^{{{exp + k + 1}}}",
        check_math_eq=False,
    )
    expr = f"\\dfrac{{10^{{{a}}} \\times 10^{{{b}}}}}{{10^{{{c}}}}}"
    return GeneratedQuestion(
        statement_qcm=f"Le nombre ${expr}$ écrit sous la forme d'une puissance de $10$ est égal à :",
        statement_short=f"Écrire ${expr}$ sous la forme d'une puissance de $10$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_radicaux(rng: random.Random) -> GeneratedQuestion:
    m = rng.choice([2, 3, 5, 6, 7])
    k1 = rng.randint(3, 6)
    k2 = rng.randint(2, k1 - 1)
    op = rng.choice(["+", "-"])
    n1 = k1 * k1 * m
    n2 = k2 * k2 * m
    coeff = k1 + k2 if op == "+" else k1 - k2

    correct = fmt_radical(coeff, m)
    wrong_inside = f"\\sqrt{{{n1 + n2 if op == '+' else n1 - n2}}}"
    wrong_opp = fmt_radical(k1 - k2 if op == "+" else k1 + k2, m)
    wrong_no_sqrt = fmt_int(coeff * m)
    wrong_k = fmt_radical(coeff + 1, m)

    distractors = unique_distractors(
        correct,
        [wrong_inside, wrong_opp, wrong_no_sqrt, wrong_k],
        fallback_fn=lambda k: fmt_radical(coeff + k + 1, m),
    )
    expr = f"\\sqrt{{{n1}}} {op} \\sqrt{{{n2}}}"
    return GeneratedQuestion(
        statement_qcm=f"L'expression ${expr}$ s'écrit sous la forme $a\\sqrt{{{m}}}$ :",
        statement_short=f"Écrire ${expr}$ sous la forme $a\\sqrt{{{m}}}$ (avec $a$ entier).",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_dev_red(rng: random.Random) -> GeneratedQuestion:
    for _ in range(40):
        a = rng.choice([-4, -3, -2, 2, 3, 4, 5])
        b = rng.choice([1, 2, 3])
        c = rng.choice([-5, -4, -3, -2, -1, 1, 2, 3, 4, 5])
        d = rng.choice([-4, -3, -2, 2, 3, 4])
        e = rng.choice([1, 2, 3])
        f = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4])
        res_x = a * b + d * e
        res_c = a * c + d * f
        if res_x != 0 and res_c != 0:
            break

    correct = fmt_affine(res_x, res_c)
    # Erreurs classiques : oubli de distribuer sur la constante, erreur de signe sur d
    w1 = fmt_affine(res_x, c + f)
    w2 = fmt_affine(res_x, a * c - d * f)
    w3 = fmt_affine(a * b - d * e, res_c)
    w4 = fmt_affine(res_x, res_c + d)

    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_affine(res_x, res_c + k),
    )
    p1 = fmt_affine(b, c)
    p2 = fmt_affine(e, f)
    sign_d = f"+ {d}" if d > 0 else f"- {abs(d)}"
    expr = f"{a}({p1}) {sign_d}({p2})"
    return GeneratedQuestion(
        statement_qcm=f"La forme développée et réduite de ${expr}$ est :",
        statement_short=f"Développer et réduire ${expr}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_eq_affine(rng: random.Random) -> GeneratedQuestion:
    for _ in range(50):
        a = rng.randint(2, 8)
        c = rng.choice([x for x in range(-5, 7) if x != 0 and x != a])
        sol_num = rng.randint(-6, 6)
        if sol_num == 0:
            continue
        # Choisir solution entière ou fraction simple
        if rng.random() < 0.65:
            x_sol = Fraction(sol_num, 1)
            b = rng.randint(-9, 9)
            if b == 0:
                continue
            d = (a - c) * sol_num + b
            if d == 0 or abs(d) > 25:
                continue
        else:
            b = rng.randint(-8, 8)
            d = rng.randint(-8, 8)
            if b == 0 or d == 0 or b == d:
                continue
            x_sol = Fraction(d - b, a - c)
            if x_sol.denominator > 6 or abs(x_sol.numerator) > 15:
                continue
        break

    correct = fmt_frac(x_sol)
    w1 = fmt_frac(-x_sol)
    w2 = fmt_frac(Fraction(d + b, a - c)) if a != c else fmt_int(0)
    w3 = fmt_frac(Fraction(d - b, a + c)) if (a + c) != 0 else fmt_frac(x_sol + 1)
    w4 = fmt_frac(Fraction(a - c, d - b)) if d != b else fmt_frac(x_sol - 1)

    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_frac(x_sol + k),
    )
    lhs = fmt_affine(a, b)
    rhs = fmt_affine(c, d)
    return GeneratedQuestion(
        statement_qcm=f"La solution de l'équation ${lhs} = {rhs}$ est :",
        statement_short=f"Résoudre l'équation ${lhs} = {rhs}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-calc-frac-add",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Somme / différence de deux fractions",
    preview_pattern="Calcul de a/b ± c/d sous forme irréductible",
    generator_fn=_gen_frac_add,
))

register_template(QuestionTemplate(
    id="dyn-calc-frac-div",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Quotient de deux fractions",
    preview_pattern="Calcul de (a/b) ÷ (c/d) sous forme irréductible",
    generator_fn=_gen_frac_div,
))

register_template(QuestionTemplate(
    id="dyn-calc-priorites",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Priorités opératoires et puissances",
    preview_pattern="Calcul avec parenthèses, carrés et cubes (a - b×(c-d)² ou -a² + (-b)³)",
    generator_fn=_gen_priorites,
))

register_template(QuestionTemplate(
    id="dyn-calc-puiss10",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Calcul avec puissances de 10",
    preview_pattern="Simplifier (10^a × 10^b) / 10^c sous forme 10^n",
    generator_fn=_gen_puiss10,
))

register_template(QuestionTemplate(
    id="dyn-calc-radicaux",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Simplification de racines carrées",
    preview_pattern="Écrire √(n1) ± √(n2) sous la forme a√b",
    generator_fn=_gen_radicaux,
))

register_template(QuestionTemplate(
    id="dyn-calc-dev-red",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Développer et réduire une expression",
    preview_pattern="Développer et réduire a(bx + c) + d(ex + f)",
    generator_fn=_gen_dev_red,
))

register_template(QuestionTemplate(
    id="dyn-calc-eq-affine",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="calcul-numerique",
    title="Équation du premier degré",
    preview_pattern="Résoudre ax + b = cx + d",
    generator_fn=_gen_eq_affine,
))
