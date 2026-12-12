# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : statistiques (2nde & 1ère — maths, domaine automatismes).
"""

import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import fmt_dec, fmt_int, unique_distractors


def _gen_stat_moyenne(rng: random.Random) -> GeneratedQuestion:
    n = rng.choice([4, 5])
    for _ in range(50):
        vals = [rng.randint(5, 19) for _ in range(n)]
        s = sum(vals)
        avg = Fraction(s, n)
        if avg.denominator in (1, 2) and len(set(vals)) >= 3:
            break

    correct = fmt_dec(avg)
    sorted_v = sorted(vals)
    med = sorted_v[n // 2] if n % 2 == 1 else Fraction(sorted_v[n // 2 - 1] + sorted_v[n // 2], 2)
    w1 = fmt_dec(med)
    w2 = fmt_dec(avg + 1)
    w3 = fmt_dec(avg - 1)
    w4 = fmt_dec(Fraction(s, n - 1))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_dec(avg + Fraction(k, 2)),
    )
    serie_str = " ; ".join(fmt_int(v) for v in vals)
    return GeneratedQuestion(
        statement_qcm=f"La moyenne de la série de notes suivante : ${serie_str}$ est :",
        statement_short=f"Calculer la moyenne de la série : ${serie_str}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_stat_moyenne_pond(rng: random.Random) -> GeneratedQuestion:
    for _ in range(60):
        v1 = rng.randint(7, 13)
        v2 = rng.randint(12, 18)
        v3 = rng.randint(8, 17)
        if len({v1, v2, v3}) < 3:
            continue
        c1, c2, c3 = rng.choice([(1, 2, 2), (1, 1, 2), (2, 3, 5), (1, 2, 1), (2, 1, 2)])
        total_c = c1 + c2 + c3
        num = v1 * c1 + v2 * c2 + v3 * c3
        avg = Fraction(num, total_c)
        if avg.denominator in (1, 2):
            break

    correct = fmt_dec(avg)
    wrong_unweighted = Fraction(v1 + v2 + v3, 3)
    w1 = fmt_dec(round(float(wrong_unweighted), 1))
    w2 = fmt_dec(avg + 1)
    w3 = fmt_dec(avg - 1)
    w4 = fmt_dec(Fraction(num, 3))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_dec(avg + Fraction(k, 2)),
    )
    txt = (
        f"Un élève obtient ${v1}$ (coefficient ${c1}$), ${v2}$ (coefficient ${c2}$) "
        f"et ${v3}$ (coefficient ${c3}$)."
    )
    return GeneratedQuestion(
        statement_qcm=f"{txt} Sa moyenne pondérée est :",
        statement_short=f"{txt} Calculer sa moyenne pondérée.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_stat_mediane(rng: random.Random) -> GeneratedQuestion:
    n = rng.choice([5, 6, 7])
    for _ in range(40):
        vals = rng.sample(range(2, 25), n)
        # S'assurer que la série n'est pas déjà triée
        if vals == sorted(vals) or vals == sorted(vals, reverse=True):
            rng.shuffle(vals)
        sv = sorted(vals)
        if n % 2 == 1:
            med = Fraction(sv[n // 2], 1)
            wrong_unsorted = Fraction(vals[n // 2], 1)
        else:
            med = Fraction(sv[n // 2 - 1] + sv[n // 2], 2)
            wrong_unsorted = Fraction(vals[n // 2 - 1] + vals[n // 2], 2)
        if wrong_unsorted != med:
            break

    correct = fmt_dec(med)
    w1 = fmt_dec(wrong_unsorted)
    w2 = fmt_dec(sv[n // 2 - 1])
    w3 = fmt_dec(sv[n // 2] if n % 2 == 0 else sv[n // 2 + 1])
    w4 = fmt_dec(round(sum(vals) / n, 1))
    distractors = unique_distractors(
        correct,
        [w1, w2, w3, w4],
        fallback_fn=lambda k: fmt_dec(med + k),
    )
    serie_str = " ; ".join(fmt_int(v) for v in vals)
    return GeneratedQuestion(
        statement_qcm=f"La médiane de la série suivante : ${serie_str}$ est :",
        statement_short=f"Déterminer la médiane de la série : ${serie_str}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_stat_etendue(rng: random.Random) -> GeneratedQuestion:
    use_neg = rng.random() < 0.5
    for _ in range(40):
        if use_neg:
            vals = rng.sample(range(-12, 16), 6)
            if min(vals) >= 0:
                continue
        else:
            vals = rng.sample(range(4, 35), 6)
        if vals[0] == min(vals) and vals[-1] == max(vals):
            rng.shuffle(vals)
        vmin, vmax = min(vals), max(vals)
        etendue = vmax - vmin
        if etendue > 5:
            break

    correct = fmt_int(etendue)
    w_endpoints = abs(vals[-1] - vals[0])
    w_sign_err = vmax + vmin if vmin < 0 else vmax - vmin - 1
    w_mid = (vmax + vmin) // 2
    w_max = vmax
    distractors = unique_distractors(
        correct,
        [fmt_int(w_endpoints), fmt_int(w_sign_err), fmt_int(w_mid), fmt_int(w_max)],
        fallback_fn=lambda k: fmt_int(etendue + k),
    )
    serie_str = " ; ".join(fmt_int(v) for v in vals)
    unit_ctx = "de températures (en °C) " if use_neg else "de valeurs "
    return GeneratedQuestion(
        statement_qcm=f"L'étendue de la série {unit_ctx}suivante : ${serie_str}$ est :",
        statement_short=f"Calculer l'étendue de la série {unit_ctx}: ${serie_str}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-stat-moyenne",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="statistiques",
    title="Moyenne d'une série simple",
    preview_pattern="Calculer la moyenne d'une série de 4 ou 5 valeurs",
    generator_fn=_gen_stat_moyenne,
))

register_template(QuestionTemplate(
    id="dyn-stat-moyenne-pond",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="statistiques",
    title="Moyenne pondérée (avec coefficients)",
    preview_pattern="Calculer une moyenne de 3 notes avec coefficients",
    generator_fn=_gen_stat_moyenne_pond,
))

register_template(QuestionTemplate(
    id="dyn-stat-mediane",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="statistiques",
    title="Médiane d'une série non triée",
    preview_pattern="Déterminer la médiane d'une série de 5 à 7 valeurs",
    generator_fn=_gen_stat_mediane,
))

register_template(QuestionTemplate(
    id="dyn-stat-etendue",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="statistiques",
    title="Étendue d'une série statistique",
    preview_pattern="Calculer max - min d'une série (avec ou sans négatifs)",
    generator_fn=_gen_stat_etendue,
))
