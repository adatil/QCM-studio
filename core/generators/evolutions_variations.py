# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateurs à la volée — Thème : evolutions-variations (2nde & 1ère — maths, domaine automatismes).
"""

import random
from fractions import Fraction

from core.generators.base import GeneratedQuestion, QuestionTemplate, register_template
from core.generators.math_utils import fmt_dec, fmt_int, fmt_pct, unique_distractors


def _gen_taux_vers_cm(rng: random.Random) -> GeneratedQuestion:
    sens = rng.choice(["hausse", "baisse"])
    if sens == "hausse":
        t = rng.choice([2, 4, 5, 8, 12, 15, 20, 25, 35, 45, 75, 120, 150])
        cm = Fraction(100 + t, 100)
        w1 = Fraction(t, 100)
        w2 = Fraction(100 - t, 100) if t < 100 else Fraction(t, 10)
        w3 = Fraction(1000 + t, 1000)
        mot = "une augmentation"
    else:
        t = rng.choice([2, 4, 5, 8, 12, 15, 20, 25, 30, 40, 65, 85])
        cm = Fraction(100 - t, 100)
        w1 = Fraction(t, 100)
        w2 = Fraction(100 + t, 100)
        w3 = Fraction(1000 - t, 1000)
        mot = "une diminution"

    correct = fmt_dec(cm)
    distractors = unique_distractors(
        correct,
        [fmt_dec(w1), fmt_dec(w2), fmt_dec(w3)],
        fallback_fn=lambda k: fmt_dec(cm + Fraction(k, 10)),
    )
    return GeneratedQuestion(
        statement_qcm=f"Le coefficient multiplicateur associé à {mot} de ${fmt_pct(t)}$ est :",
        statement_short=f"Donner le coefficient multiplicateur associé à {mot} de ${fmt_pct(t)}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_cm_vers_taux(rng: random.Random) -> GeneratedQuestion:
    cm_choices = [
        (Fraction(105, 100), 5, "hausse"),
        (Fraction(112, 100), 12, "hausse"),
        (Fraction(125, 100), 25, "hausse"),
        (Fraction(140, 100), 40, "hausse"),
        (Fraction(175, 100), 75, "hausse"),
        (Fraction(230, 100), 130, "hausse"),
        (Fraction(95, 100), -5, "baisse"),
        (Fraction(92, 100), -8, "baisse"),
        (Fraction(85, 100), -15, "baisse"),
        (Fraction(72, 100), -28, "baisse"),
        (Fraction(60, 100), -40, "baisse"),
        (Fraction(35, 100), -65, "baisse"),
    ]
    cm, t, _ = rng.choice(cm_choices)
    sign_str = f"+{fmt_pct(t)}" if t > 0 else f"-{fmt_pct(abs(t))}"
    correct = sign_str

    cands = [
        f"-{fmt_pct(t)}" if t > 0 else f"+{fmt_pct(abs(t))}",
        f"+{fmt_pct(int(cm * 100))}" if t > 0 else f"-{fmt_pct(int(cm * 100))}",
        f"+{fmt_pct(t / 10)}" if t > 0 else f"-{fmt_pct(abs(t) / 10)}",
        f"+{fmt_pct(100 - abs(t))}" if t < 0 else f"+{fmt_pct(t + 100)}",
    ]
    distractors = unique_distractors(
        correct,
        cands,
        fallback_fn=lambda k: f"+{fmt_pct(abs(t) + 5 * k)}",
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=f"Multiplier une quantité par ${fmt_dec(cm)}$ correspond à un taux d'évolution de :",
        statement_short=f"Donner le taux d'évolution (en $\\%$, avec son signe) correspondant à un coefficient multiplicateur de ${fmt_dec(cm)}$.",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prix_final(rng: random.Random) -> GeneratedQuestion:
    sens = rng.choice(["hausse", "baisse"])
    t = rng.choice([10, 15, 20, 25, 30, 40])
    p0 = rng.choice([40, 50, 60, 80, 120, 150, 200, 250, 300])
    delta = Fraction(p0 * t, 100)
    while delta.denominator != 1:
        p0 = rng.choice([40, 60, 80, 120, 200])
        delta = Fraction(p0 * t, 100)
    d = delta.numerator
    p1 = p0 + d if sens == "hausse" else p0 - d
    mot = "augmente" if sens == "hausse" else "baisse"

    correct = f"{fmt_int(p1)}\\,\\text{{€}}"
    w1 = f"{fmt_int(p0 - d if sens == 'hausse' else p0 + d)}\\,\\text{{€}}"
    w2 = f"{fmt_int(p0 + t if sens == 'hausse' else p0 - t)}\\,\\text{{€}}"
    w3 = f"{fmt_int(d)}\\,\\text{{€}}"
    distractors = unique_distractors(
        correct,
        [w1, w2, w3],
        fallback_fn=lambda k: f"{fmt_int(p1 + k * 5)}\\,\\text{{€}}",
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=f"Un article coûte ${fmt_int(p0)}\\,\\text{{€}}$. Son prix {mot} de ${fmt_pct(t)}$. Le nouveau prix est :",
        statement_short=f"Un article coûte ${fmt_int(p0)}\\,\\text{{€}}$. Son prix {mot} de ${fmt_pct(t)}$. Calculer le nouveau prix (en €).",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_prix_initial(rng: random.Random) -> GeneratedQuestion:
    # Choisir p0 et t tels que p1 est entier
    configs = [
        ("hausse", 25, Fraction(5, 4), [40, 60, 80, 120, 160, 200]),
        ("hausse", 20, Fraction(6, 5), [50, 75, 100, 125, 150, 200]),
        ("hausse", 50, Fraction(3, 2), [40, 60, 80, 100, 140, 200]),
        ("baisse", 20, Fraction(4, 5), [50, 75, 100, 125, 150, 200]),
        ("baisse", 25, Fraction(3, 4), [40, 60, 80, 120, 160, 200]),
        ("baisse", 50, Fraction(1, 2), [40, 60, 80, 110, 130, 160]),
    ]
    sens, t, cm, p0_list = rng.choice(configs)
    p0 = rng.choice(p0_list)
    p1 = int(p0 * cm)
    mot = "une hausse" if sens == "hausse" else "une baisse"

    # Distracteur classique : appliquer l'évolution inverse (-t% ou +t%) sur p1
    wrong_sym = Fraction(p1 * (100 - t if sens == "hausse" else 100 + t), 100)
    wrong_add = p1 - t if sens == "hausse" else p1 + t
    wrong_cm_mult = Fraction(p1, 1) * cm

    correct = f"{fmt_int(p0)}\\,\\text{{€}}"
    distractors = unique_distractors(
        correct,
        [f"{fmt_dec(wrong_sym)}\\,\\text{{€}}", f"{fmt_int(wrong_add)}\\,\\text{{€}}", f"{fmt_dec(wrong_cm_mult)}\\,\\text{{€}}"],
        fallback_fn=lambda k: f"{fmt_int(p0 + k * 10)}\\,\\text{{€}}",
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=f"Après {mot} de ${fmt_pct(t)}$, un article coûte ${fmt_int(p1)}\\,\\text{{€}}$. Son prix initial était :",
        statement_short=f"Après {mot} de ${fmt_pct(t)}$, un article coûte ${fmt_int(p1)}\\,\\text{{€}}$. Calculer son prix initial (en €).",
        correct_latex=correct,
        distractors_latex=distractors,
    )


def _gen_evol_successives(rng: random.Random) -> GeneratedQuestion:
    taux_pool = [-40, -30, -25, -20, -10, 10, 20, 25, 30, 40, 50]
    for _ in range(50):
        t1 = rng.choice(taux_pool)
        t2 = rng.choice(taux_pool)
        cm = Fraction(100 + t1, 100) * Fraction(100 + t2, 100)
        global_t = (cm - 1) * 100
        if global_t.denominator == 1 and global_t.numerator != 0 and global_t.numerator != (t1 + t2):
            tg = global_t.numerator
            break

    def _verb(t):
        return f"une hausse de ${fmt_pct(t)}$" if t > 0 else f"une baisse de ${fmt_pct(abs(t))}$"

    def _fmt_signed_pct(val):
        if val > 0:
            return f"+{fmt_pct(val)}"
        if val < 0:
            return f"-{fmt_pct(abs(val))}"
        return "0\\,\\%"

    correct = _fmt_signed_pct(tg)
    w_sum = _fmt_signed_pct(t1 + t2)
    w_opp = _fmt_signed_pct(-tg)
    w_diff = _fmt_signed_pct(t1 - t2)
    distractors = unique_distractors(
        correct,
        [w_sum, w_opp, w_diff],
        fallback_fn=lambda k: _fmt_signed_pct(tg + 2 * k),
        check_math_eq=False,
    )
    return GeneratedQuestion(
        statement_qcm=(
            f"Un prix subit {_verb(t1)} suivie d'{_verb(t2)}. "
            f"Le taux d'évolution global est :"
        ),
        statement_short=(
            f"Un prix subit {_verb(t1)} suivie d'{_verb(t2)}. "
            f"Calculer le taux d'évolution global (en $\\%$, avec son signe)."
        ),
        correct_latex=correct,
        distractors_latex=distractors,
    )


register_template(QuestionTemplate(
    id="dyn-evol-taux-cm",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="evolutions-variations",
    title="Taux d'évolution → Coefficient multiplicateur",
    preview_pattern="Trouver le CM associé à une hausse ou baisse de t %",
    generator_fn=_gen_taux_vers_cm,
))

register_template(QuestionTemplate(
    id="dyn-evol-cm-taux",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="evolutions-variations",
    title="Coefficient multiplicateur → Taux d'évolution",
    preview_pattern="Trouver le taux d'évolution associé à un CM donné",
    generator_fn=_gen_cm_vers_taux,
))

register_template(QuestionTemplate(
    id="dyn-evol-prix-final",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="evolutions-variations",
    title="Prix après hausse ou baisse",
    preview_pattern="Calculer la valeur finale après une évolution de t %",
    generator_fn=_gen_prix_final,
))

register_template(QuestionTemplate(
    id="dyn-evol-prix-init",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="evolutions-variations",
    title="Retrouver le prix initial",
    preview_pattern="Calculer le prix initial avant une hausse/baisse de t %",
    generator_fn=_gen_prix_initial,
))

register_template(QuestionTemplate(
    id="dyn-evol-successives",
    levels=["2nde", "1ere"],
    subject="maths",
    domain="automatismes",
    theme="evolutions-variations",
    title="Évolutions successives (taux global)",
    preview_pattern="Taux global après deux évolutions successives de t1 % et t2 %",
    generator_fn=_gen_evol_successives,
))
