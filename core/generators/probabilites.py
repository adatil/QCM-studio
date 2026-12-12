# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : probabilites (2nde & 1ère — maths, domaine automatismes).
"""

import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import fmt_dec, fmt_frac, unique_distractors


def _gen_prob_urne(rng: random.Random) -> GeneratedQuestion:
    colors = [("rouges", "rouge"), ("bleues", "bleue"), ("vertes", "verte"), ("jaunes", "jaune")]
    c1, c2, c3 = rng.sample(colors, 3)
    for _ in range(40):
        n1 = rng.randint(2, 9)
        n2 = rng.randint(2, 9)
        n3 = rng.randint(2, 9)
        total = n1 + n2 + n3
        if total in (10, 12, 15, 16, 18, 20, 24):
            p = Fraction(n1, total)
            if p.denominator <= 12:
                break

    correct = fmt_frac(p)
    w1 = fmt_frac(Fraction(n1, n2 + n3))
    w2 = fmt_frac(Fraction(n2 + n3, total))
    w3 = fmt_frac(Fraction(1, n1))
    w4 = fmt_frac(Fraction(n2, total))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_frac(Fraction(min(total - 1, n1 + k), total)),
    )
    return GeneratedQuestion(
        statement_qcm=(
            f"Une urne contient ${n1}$ boules {c1[0]}, ${n2}$ boules {c2[0]} et ${n3}$ boules {c3[0]}, "
            f"indiscernables au toucher. On tire une boule au hasard. La probabilité d'obtenir une boule {c1[1]} est :"
        ),
        statement_short=(
            f"Une urne contient ${n1}$ boules {c1[0]}, ${n2}$ boules {c2[0]} et ${n3}$ boules {c3[0]}. "
            f"On tire une boule au hasard. Donner (sous forme de fraction irréductible) la probabilité d'obtenir une boule {c1[1]}."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prob_contraire(rng: random.Random) -> GeneratedQuestion:
    if rng.random() < 0.5:
        # Format décimal
        p_hundredths = rng.choice([12, 15, 23, 28, 34, 37, 42, 46, 55, 62, 68, 73, 84, 91])
        p = Fraction(p_hundredths, 100)
        q = 1 - p
        correct = fmt_dec(q)
        cands = [
            fmt_dec(p),
            fmt_dec(q + Fraction(1, 10)),
            fmt_dec(q - Fraction(1, 10)),
            fmt_dec(Fraction(100 - p_hundredths, 10)),
        ]
        p_str = fmt_dec(p)
        def fallback(k):
            return fmt_dec(q + Fraction(k, 20))
    else:
        # Format fraction
        den = rng.choice([5, 6, 7, 8, 9, 10, 12])
        num = rng.randint(1, den - 1)
        p = Fraction(num, den)
        q = 1 - p
        correct = fmt_frac(q)
        cands = [
            fmt_frac(p),
            fmt_frac(Fraction(1, den)),
            fmt_frac(Fraction(num, den - num)) if den != num else fmt_frac(q + Fraction(1, den)),
            fmt_frac(Fraction(max(1, q.numerator - 1), q.denominator)),
        ]
        p_str = fmt_frac(p)
        def fallback(k):
            return fmt_frac(Fraction((q.numerator + k) % den or 1, den))

    distractors = unique_distractors(correct, cands, fallback_fn=fallback)
    return GeneratedQuestion(
        statement_qcm=f"Soit $A$ un événement tel que $P(A) = {p_str}$. La probabilité $P(\\overline{{A}})$ de l'événement contraire est :",
        statement_short=f"Soit $A$ un événement tel que $P(A) = {p_str}$. Calculer $P(\\overline{{A}})$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _build_contingency_table(rng: random.Random):
    """Construit un tableau croisé 2x2 propre avec totaux ronds."""
    for _ in range(50):
        a = rng.randint(6, 24)
        b = rng.randint(6, 24)
        c = rng.randint(6, 24)
        d = rng.randint(6, 24)
        r1, r2 = a + b, c + d
        c1, c2 = a + c, b + d
        tot = r1 + r2
        if tot in (40, 50, 60, 80, 100) and r1 in (15, 20, 24, 25, 30, 40, 50, 60):
            return a, b, c, d, r1, r2, c1, c2, tot
    # Fallback garanti
    return 12, 18, 8, 12, 30, 20, 20, 30, 50


def _format_table_latex(a, b, c, d, r1, r2, c1, c2, tot):
    return (
        "\\begin{center}\\small\n"
        "      \\begin{tabular}{|l|c|c|c|}\\hline\n"
        "        & Sport ($S$) & Non Sport ($\\overline{S}$) & Total \\\\ \\hline\n"
        f"        Filles ($F$) & {a} & {b} & {r1} \\\\ \\hline\n"
        f"        Garçons ($G$) & {c} & {d} & {r2} \\\\ \\hline\n"
        f"        Total & {c1} & {c2} & {tot} \\\\ \\hline\n"
        "      \\end{tabular}\n"
        "    \\end{center}"
    )


def _gen_prob_tableau(rng: random.Random) -> GeneratedQuestion:
    a, b, c, d, r1, r2, c1, c2, tot = _build_contingency_table(rng)
    p = Fraction(a, tot)
    correct = fmt_frac(p)
    w1 = fmt_frac(Fraction(a, r1))
    w2 = fmt_frac(Fraction(a, c1))
    w3 = fmt_frac(Fraction(r1, tot))
    w4 = fmt_frac(Fraction(c1, tot))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_frac(Fraction(min(tot - 1, a + k), tot)),
    )
    tbl = _format_table_latex(a, b, c, d, r1, r2, c1, c2, tot)
    return GeneratedQuestion(
        statement_qcm=(
            f"On interroge un élève au hasard dans un groupe réparti selon le tableau suivant :\n"
            f"    {tbl}\n"
            f"    La probabilité $P(F \\cap S)$ sous forme de fraction irréductible est :"
        ),
        statement_short=(
            f"On interroge un élève au hasard dans le groupe ci-dessous :\n"
            f"    {tbl}\n"
            f"    Calculer $P(F \\cap S)$ sous forme de fraction irréductible."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prob_cond(rng: random.Random) -> GeneratedQuestion:
    a, b, c, d, r1, r2, c1, c2, tot = _build_contingency_table(rng)
    p = Fraction(a, r1)
    correct = fmt_frac(p)
    # Distracteurs classiques : P(F inter S), P_S(F), P(F), P(S)
    w1 = fmt_frac(Fraction(a, tot))
    w2 = fmt_frac(Fraction(a, c1))
    w3 = fmt_frac(Fraction(b, r1))
    w4 = fmt_frac(Fraction(r1, tot))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_frac(Fraction(min(r1 - 1, a + k), r1)),
    )
    tbl = _format_table_latex(a, b, c, d, r1, r2, c1, c2, tot)
    return GeneratedQuestion(
        statement_qcm=(
            f"On choisit un élève au hasard dans un groupe réparti selon le tableau suivant :\n"
            f"    {tbl}\n"
            f"    La probabilité conditionnelle $P_F(S)$ (sachant que l'élève est une fille, qu'elle fasse du sport) "
            f"sous forme de fraction irréductible est :"
        ),
        statement_short=(
            f"On choisit un élève au hasard dans le groupe ci-dessous :\n"
            f"    {tbl}\n"
            f"    Calculer la probabilité conditionnelle $P_F(S)$ sous forme de fraction irréductible."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-prob-urne",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="probabilites",
    title="Tirage dans une urne (probabilité simple)",
    preview_pattern="Calculer la probabilité d'un tirage simple (fraction irréductible)",
    generator_fn=_gen_prob_urne,
))

register_template(QuestionTemplate(
    id="dyn-prob-contraire",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="probabilites",
    title="Probabilité de l'événement contraire",
    preview_pattern="Calculer P(Ā) = 1 - P(A) (décimal ou fraction)",
    generator_fn=_gen_prob_contraire,
))

register_template(QuestionTemplate(
    id="dyn-prob-tableau",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="probabilites",
    title="Probabilité d'intersection (tableau croisé)",
    preview_pattern="Lire P(F ∩ S) dans un tableau croisé d'effectifs 2×2",
    generator_fn=_gen_prob_tableau,
))

register_template(QuestionTemplate(
    id="dyn-prob-cond",
    levels=["1ere"],
    subject="maths",
    domain="automatismes",
    theme="probabilites",
    title="Probabilité conditionnelle (tableau croisé)",
    preview_pattern="Calculer P_F(S) à partir d'un tableau croisé 2×2 (1ère)",
    generator_fn=_gen_prob_cond,
))
