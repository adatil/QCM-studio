# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests de la Phase 7.3 : génération IA en JSON structuré vers Question.to_latex()."""

from __future__ import annotations

from core import ai_service
from web.services import question_ai_service


def test_pedagogical_guidelines_cover_multi_disciplines() -> None:
    assert "UNITÉS" in ai_service.get_pedagogical_guidelines("2nde", "physique-chimie").upper()
    assert "SVT" in ai_service.get_pedagogical_guidelines("2nde", "svt").upper()
    assert "CORRÉLATION" in ai_service.get_pedagogical_guidelines("1ere", "ses").upper()
    assert "FRANÇAIS" in ai_service.get_pedagogical_guidelines("2nde", "francais").upper()
    assert "PHILOSOPHIE" in ai_service.get_pedagogical_guidelines("Terminale", "philosophie").upper()
    assert "CECRL" in ai_service.get_pedagogical_guidelines("2nde", "anglais").upper()
    assert "EMC" in ai_service.get_pedagogical_guidelines("2nde", "emc").upper()


def test_structured_json_prompt_and_tikz_switch() -> None:
    assert ai_service.should_use_structured_json("La Révolution française") is True
    assert ai_service.should_use_structured_json("Courbe représentative avec TikZ") is False
    assert ai_service.should_use_structured_json("Fonctions", "Tracer un tkz-tab") is False

    p_qcm = ai_service.build_structured_json_prompt(
        "La cellule",
        "2nde",
        "svt",
        "svt-cellule",
        3,
        question_format="qcm",
    )
    assert "JSON" in p_qcm and "RÈGLES SVT" in p_qcm
    assert '"choices"' in p_qcm

    p_short = ai_service.build_structured_json_prompt(
        "Calcul",
        "1ere",
        "maths",
        "calc",
        2,
        question_format="short",
        domain="automatismes",
    )
    assert '"short_answers"' in p_short and "AUTOMATISMES" in p_short


def test_parse_json_questions_escapes_latex_and_passes_structural_check() -> None:
    raw = """Voici les questions demandées :
```json
[
  {
    "id": "svt-cellule-01",
    "qtype": "qcm",
    "stem": "Quel **organite** produit 90% de l'ATP & gère l'énergie (A_1) ?",
    "choices": [
      {"text": "La mitochondrie", "correct": true},
      {"text": "Le ribosome", "correct": false},
      {"text": "La vacuole", "correct": false},
      {"text": "L'appareil de Golgi", "correct": false}
    ],
    "skill": "Identifier les organites",
    "diff": 2
  },
  {
    "id": "svt-cellule-01",
    "qtype": "short",
    "stem": "Quelle formule chimique correspond à l'eau : $\\\\text{H}_2\\\\text{O}$ ?",
    "short_answers": ["H2O", "eau"],
    "skill": "Connaître les formules",
    "diff": 1
  }
]
```"""
    cards = ai_service.parse_ai_response_into_cards(
        raw,
        "svt-cellule",
        existing_ids={"svt-cellule-02"},
        default_format="qcm",
        level="2nde",
    )
    assert len(cards) == 2
    c1, c2 = cards
    assert c1["qid"] == "svt-cellule-01"
    assert c2["qid"] == "svt-cellule-03"  # 01 déjà pris et 02 dans existing_ids
    assert "\\textbf{organite}" in c1["raw_latex"]
    assert "90\\%" in c1["raw_latex"]
    assert "\\&" in c1["raw_latex"]
    assert "\\_" in c1["raw_latex"]
    assert "% skill: Identifier les organites" in c1["raw_latex"]
    assert "% diff: 2" in c1["raw_latex"]
    assert "% niveaux: 2nde" in c1["raw_latex"]

    ok1, err1 = question_ai_service._structural_check(c1, "qcm")
    assert ok1, err1
    ok2, err2 = question_ai_service._structural_check(c2, "short")
    assert ok2, err2
    assert "\\reponsecourte{H2O}" in c2["raw_latex"]


def test_parse_ai_response_falls_back_to_latex() -> None:
    latex_resp = """\\begin{question}{hg-reperes-01}
En quelle année a eu lieu la chute du mur de Berlin ?
\\begin{choices}
  \\correctchoice{1989}
  \\wrongchoice{1991}
\\end{choices}
\\end{question}"""
    cards = ai_service.parse_ai_response_into_cards(latex_resp, "hg-reperes")
    assert len(cards) == 1
    assert cards[0]["qid"] == "hg-reperes-01"
    assert cards[0]["correct_choices"] == ["1989"]
