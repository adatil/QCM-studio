# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : proportions-pourcentages (2nde & 1ère — maths, domaine automatismes).
"""

import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import fmt_dec, fmt_int, fmt_pct, unique_distractors


def _gen_prop_appliquer(rng: random.Random) -> GeneratedQuestion:
    pcts = [5, 10, 15, 20, 25, 30, 40, 60, 75, 80]
    for _ in range(40):
        t = rng.choice(pcts)
        q = rng.choice([40, 60, 80, 120, 140, 160, 200, 240, 250, 300, 400, 500])
        val = Fraction(t * q, 100)
        if val.denominator == 1:
            res = val.numerator
            break

    correct = fmt_int(res)
    w1 = fmt_dec(res / 10)
    w2 = fmt_int(q - res)
    w3 = fmt_int(res + t)
    w4 = fmt_dec(Fraction(q, t))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_int(res + k * 5),
    )
    return GeneratedQuestion(
        statement_qcm=f"Combien vaut ${fmt_pct(t)}$ de ${fmt_int(q)}$ ?",
        statement_short=f"Calculer ${fmt_pct(t)}$ de ${fmt_int(q)}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prop_taux(rng: random.Random) -> GeneratedQuestion:
    # Choisir (n, N) donnant un pourcentage exact sans calculatrice
    bases = [20, 25, 40, 50, 80, 125, 200, 250, 400, 500]
    for _ in range(50):
        total = rng.choice(bases)
        pct = rng.choice([8, 12, 15, 16, 20, 24, 25, 30, 32, 35, 40, 45, 60, 64, 75, 80])
        part = Fraction(pct * total, 100)
        if part.denominator == 1 and 1 < part.numerator < total:
            n = part.numerator
            break

    correct = fmt_pct(pct)
    w1 = fmt_pct(100 - pct)
    w2 = fmt_pct(n)
    w3 = fmt_pct(round(pct / 2, 1))
    w4 = fmt_pct(pct + 10)
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_pct(pct + 5 * k),
        check_math_eq=False,
    )
    context = rng.choice([
        f"Dans un lycée de ${fmt_int(total)}$ élèves, ${fmt_int(n)}$ pratiquent un sport en club.",
        f"Sur un lot de ${fmt_int(total)}$ pièces produites, ${fmt_int(n)}$ sont conformes au contrôle.",
        f"Dans une médiathèque de ${fmt_int(total)}$ ouvrages, ${fmt_int(n)}$ sont des bandes dessinées.",
    ])
    return GeneratedQuestion(
        statement_qcm=f"{context} La proportion correspondante en pourcentage est :",
        statement_short=f"{context} Donner cette proportion en pourcentage.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prop_retrouver(rng: random.Random) -> GeneratedQuestion:
    pcts = [10, 20, 25, 40, 50, 75, 80]
    for _ in range(40):
        t = rng.choice(pcts)
        total = rng.choice([60, 80, 100, 120, 150, 160, 200, 240, 300, 400])
        part = Fraction(t * total, 100)
        if part.denominator == 1:
            v = part.numerator
            break

    correct = fmt_int(total)
    w1 = fmt_dec(Fraction(v * t, 100))
    w2 = fmt_int(v + t)
    w3 = fmt_int(total // 2)
    w4 = fmt_int(total * 2)
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_int(total + k * 20),
    )
    return GeneratedQuestion(
        statement_qcm=f"Sachant que ${fmt_pct(t)}$ d'une quantité vaut ${fmt_int(v)}$, cette quantité totale est égale à :",
        statement_short=f"Sachant que ${fmt_pct(t)}$ d'une quantité vaut ${fmt_int(v)}$, calculer la quantité totale.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prop_composee(rng: random.Random) -> GeneratedQuestion:
    pcts = [10, 20, 25, 30, 40, 50, 60, 75, 80]
    for _ in range(50):
        p1 = rng.choice(pcts)
        p2 = rng.choice(pcts)
        res = Fraction(p1 * p2, 100)
        if res.denominator == 1 and res.numerator not in (p1, p2):
            pct_res = res.numerator
            break

    correct = fmt_pct(pct_res)
    w1 = fmt_pct(p1 + p2)
    w2 = fmt_pct(abs(p1 - p2) if p1 != p2 else p1 // 2)
    w3 = fmt_pct(round((p1 + p2) / 2, 1))
    w4 = fmt_pct(pct_res * 2 if pct_res * 2 <= 100 else pct_res + 10)
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_pct(pct_res + 5 * k),
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=(
            f"Dans un lycée, ${fmt_pct(p1)}$ des élèves sont en Seconde, et parmi eux, "
            f"${fmt_pct(p2)}$ étudient l'espagnol. La proportion d'élèves de Seconde étudiant l'espagnol dans ce lycée est :"
        ),
        statement_short=(
            f"Dans un lycée, ${fmt_pct(p1)}$ des élèves sont en Seconde, et parmi eux, "
            f"${fmt_pct(p2)}$ étudient l'espagnol. Quelle proportion (en $\\%$) des élèves du lycée cela représente-t-il ?"
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-prop-appliquer",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="proportions-pourcentages",
    title="Calculer t% d'une quantité",
    preview_pattern="Calculer t % d'une quantité Q sans calculatrice",
    generator_fn=_gen_prop_appliquer,
))

register_template(QuestionTemplate(
    id="dyn-prop-taux",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="proportions-pourcentages",
    title="Proportion en pourcentage",
    preview_pattern="Exprimer une proportion n / N en pourcentage",
    generator_fn=_gen_prop_taux,
))

register_template(QuestionTemplate(
    id="dyn-prop-retrouver",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="proportions-pourcentages",
    title="Retrouver la quantité totale",
    preview_pattern="Retrouver le total sachant que t % vaut V",
    generator_fn=_gen_prop_retrouver,
))

register_template(QuestionTemplate(
    id="dyn-prop-composee",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="proportions-pourcentages",
    title="Proportion de proportion",
    preview_pattern="Calculer p1 % de p2 % d'une population",
    generator_fn=_gen_prop_composee,
))
