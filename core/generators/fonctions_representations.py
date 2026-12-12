# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : fonctions-representations (2nde & 1ère — maths, domaine automatismes).
"""

import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import (
    fmt_affine,
    fmt_frac,
    fmt_int,
    fmt_quadratic,
    unique_distractors,
)


def _gen_fonc_image(rng: random.Random) -> GeneratedQuestion:
    if rng.random() < 0.5:
        # Fonction affine f(x) = ax + b
        a = rng.choice([-5, -4, -3, -2, 2, 3, 4, 5])
        b = rng.choice([-7, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 7])
        x0 = rng.choice([-4, -3, -2, -1, 2, 3, 4, 5])
        res = a * x0 + b
        expr = fmt_affine(a, b)
        w1 = a * x0 - b
        w2 = -a * x0 + b
        w3 = a + x0 + b
        w4 = a * (x0 + b)
    else:
        # Fonction polynôme de degré 2 : f(x) = ax^2 + bx + c
        a = rng.choice([-3, -2, -1, 1, 2, 3])
        b = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4])
        c = rng.choice([-5, -3, -2, -1, 1, 2, 3, 5])
        x0 = rng.choice([-3, -2, -1, 2, 3])
        res = a * (x0 ** 2) + b * x0 + c
        expr = fmt_quadratic(a, b, c)
        w1 = -a * (x0 ** 2) + b * x0 + c if x0 < 0 else a * (2 * x0) + b * x0 + c
        w2 = a * (x0 ** 2) - b * x0 + c
        w3 = (a * x0) ** 2 + b * x0 + c
        w4 = a * (x0 ** 2) + b * x0 - c

    correct = fmt_int(res)
    distractors = unique_distractors(
        correct,
        [fmt_int(w1), fmt_int(w2), fmt_int(w3), fmt_int(w4)],
        fallback_fn=lambda k: fmt_int(res + (2 * k if k % 2 else -2 * k)),
    )
    return GeneratedQuestion(
        statement_qcm=f"Soit $f$ la fonction définie sur $\\mathbb{{R}}$ par $f(x) = {expr}$. L'image de ${fmt_int(x0)}$ par $f$ est :",
        statement_short=f"Soit $f(x) = {expr}$. Calculer $f({fmt_int(x0)})$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_fonc_antecedent(rng: random.Random) -> GeneratedQuestion:
    for _ in range(40):
        a = rng.choice([-5, -4, -3, -2, 2, 3, 4, 5])
        b = rng.choice([-9, -7, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 7, 9])
        x0 = rng.choice([-5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6])
        y0 = a * x0 + b
        if y0 != x0 and abs(y0) <= 25:
            break

    correct = fmt_int(x0)
    # Distracteur classique : calculer f(y0) au lieu de résoudre f(x)=y0 !
    w_img = a * y0 + b
    w_sign = Fraction(y0 + b, a)
    w_opp = -x0
    w_add = y0 - b
    distractors = unique_distractors(
        correct,
        [fmt_int(w_img), fmt_frac(w_sign), fmt_int(w_opp), fmt_int(w_add)],
        fallback_fn=lambda k: fmt_int(x0 + k),
    )
    expr = fmt_affine(a, b)
    return GeneratedQuestion(
        statement_qcm=f"Soit $f$ la fonction définie sur $\\mathbb{{R}}$ par $f(x) = {expr}$. L'antécédent de ${fmt_int(y0)}$ par $f$ est :",
        statement_short=f"Soit $f(x) = {expr}$. Calculer l'antécédent de ${fmt_int(y0)}$ par $f$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_fonc_pente(rng: random.Random) -> GeneratedQuestion:
    for _ in range(50):
        xa = rng.randint(-4, 4)
        dx = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4, 5])
        xb = xa + dx
        ya = rng.randint(-5, 5)
        dy = rng.choice([-8, -6, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6, 8])
        yb = ya + dy
        m = Fraction(dy, dx)
        if m.denominator <= 4 and abs(m.numerator) <= 8:
            break

    correct = fmt_frac(m)
    w_inv = Fraction(dx, dy)
    w_opp = -m
    w_sum = Fraction(yb + ya, xb + xa) if (xb + xa) != 0 else m + 1
    w_num = Fraction(dy, 1)
    distractors = unique_distractors(
        correct,
        [fmt_frac(w_inv), fmt_frac(w_opp), fmt_frac(w_sum), fmt_frac(w_num)],
        fallback_fn=lambda k: fmt_frac(m + k),
    )
    return GeneratedQuestion(
        statement_qcm=(
            f"Dans un repère, on donne $A({xa}\\,;\\,{ya})$ et $B({xb}\\,;\\,{yb})$. "
            f"Le coefficient directeur de la droite $(AB)$ est :"
        ),
        statement_short=(
            f"Dans un repère, calculer le coefficient directeur de la droite $(AB)$ "
            f"avec $A({xa}\\,;\\,{ya})$ et $B({xb}\\,;\\,{yb})$."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_fonc_eq_droite(rng: random.Random) -> GeneratedQuestion:
    for _ in range(40):
        m = rng.choice([-4, -3, -2, -1, 1, 2, 3, 4])
        xa = rng.choice([-3, -2, -1, 1, 2, 3, 4])
        p = rng.choice([-7, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 7])
        ya = m * xa + p
        if abs(ya) <= 15:
            break

    correct = f"y = {fmt_affine(m, p)}"
    w1 = f"y = {fmt_affine(m, -p)}"
    w2 = f"y = {fmt_affine(m, ya + m * xa)}"
    w3 = f"y = {fmt_affine(m, ya)}"
    w4 = f"y = {fmt_affine(-m, p)}"
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: f"y = {fmt_affine(m, p + k)}",
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=(
            f"La droite de coefficient directeur ${fmt_int(m)}$ passant par le point $A({xa}\\,;\\,{ya})$ "
            f"a pour équation réduite :"
        ),
        statement_short=(
            f"Déterminer l'équation réduite de la droite de coefficient directeur ${fmt_int(m)}$ "
            f"passant par $A({xa}\\,;\\,{ya})$."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_fonc_racine_affine(rng: random.Random) -> GeneratedQuestion:
    for _ in range(40):
        a = rng.choice([-6, -5, -4, -3, -2, 2, 3, 4, 5, 6])
        b = rng.choice([-12, -10, -9, -8, -6, -5, -4, -3, -2, 2, 3, 4, 5, 6, 8, 9, 10, 12])
        root = Fraction(-b, a)
        if root.denominator <= 5 and abs(root.numerator) <= 12:
            break

    correct = fmt_frac(root)
    w1 = fmt_frac(-root)
    w2 = fmt_frac(Fraction(a, b))
    w3 = fmt_frac(Fraction(-a, b))
    w4 = fmt_int(-b)
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_frac(root + k),
    )
    expr = fmt_affine(a, b)
    return GeneratedQuestion(
        statement_qcm=f"La valeur de $x$ pour laquelle la fonction affine $f(x) = {expr}$ s'annule est :",
        statement_short=f"Déterminer la valeur de $x$ qui annule $f(x) = {expr}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-fonc-image",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="fonctions-representations",
    title="Calcul d'image f(x0)",
    preview_pattern="Calculer l'image d'un réel par une fonction affine ou du 2nd degré",
    generator_fn=_gen_fonc_image,
))

register_template(QuestionTemplate(
    id="dyn-fonc-antecedent",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="fonctions-representations",
    title="Calcul d'antécédent (fonction affine)",
    preview_pattern="Déterminer l'antécédent de y0 par f(x) = ax + b",
    generator_fn=_gen_fonc_antecedent,
))

register_template(QuestionTemplate(
    id="dyn-fonc-pente",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="fonctions-representations",
    title="Coefficient directeur d'une droite (AB)",
    preview_pattern="Calculer la pente de (AB) à partir des coordonnées de A et B",
    generator_fn=_gen_fonc_pente,
))

register_template(QuestionTemplate(
    id="dyn-fonc-eq-droite",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="fonctions-representations",
    title="Équation réduite d'une droite",
    preview_pattern="Trouver y = mx + p connaissant la pente m et un point A",
    generator_fn=_gen_fonc_eq_droite,
))

register_template(QuestionTemplate(
    id="dyn-fonc-racine-affine",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="fonctions-representations",
    title="Racine d'une fonction affine",
    preview_pattern="Trouver la valeur qui annule f(x) = ax + b",
    generator_fn=_gen_fonc_racine_affine,
))
