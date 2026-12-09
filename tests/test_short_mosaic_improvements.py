#!/usr/bin/env python3
"""
Tests unitaires pour les helpers de la mosaïque des réponses courtes
(`core/short_mosaic_helpers.py`) et l'agrégation par compétence dans
`Grader.compute_class_statistics` (`core/grader.py`).
"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.grader import Grader
from core.short_mosaic_helpers import (
    apply_same_answer_decision,
    collect_global_doubts,
    confirm_all_ai_prechoices,
    count_same_answer,
    detect_version_badge,
    normalize_ai_text,
    normalize_skill_id,
)


def test_detect_version_badge():
    assert detect_version_badge("2nd-calc-01-A") == "[A]"
    assert detect_version_badge("2nd-calc-01-B") == "[B]"
    assert detect_version_badge("dyn-calc-frac-add-2-A") == "[A]"
    assert detect_version_badge("dyn-calc-frac-add-2-B") == "[B]"
    assert detect_version_badge("2nd-calc-01") == ""
    assert detect_version_badge("2nd-calc-01-C") == ""
    assert detect_version_badge("2nd-calc-01-a") == ""
    assert detect_version_badge("A") == ""
    assert detect_version_badge("") == ""
    assert detect_version_badge(None) == ""
    print("[OK] detect_version_badge")


def test_normalize_skill_id():
    assert normalize_skill_id("dyn-calc-frac-add-2-A") == "dyn-calc-frac-add"
    assert normalize_skill_id("dyn-calc-frac-add-12-B") == "dyn-calc-frac-add"
    assert normalize_skill_id("dyn-calc-frac-add-B") == "dyn-calc-frac-add"
    assert normalize_skill_id("dyn-calc-frac-add-3") == "dyn-calc-frac-add"
    assert normalize_skill_id("dyn-calc-frac-add") == "dyn-calc-frac-add"
    assert normalize_skill_id("2nd-calc-01-A") == "2nd-calc-01"
    assert normalize_skill_id("2nd-calc-01-B") == "2nd-calc-01"
    assert normalize_skill_id("2nd-calc-01") == "2nd-calc-01"
    assert normalize_skill_id("") == ""
    assert normalize_skill_id(None) == ""
    print("[OK] normalize_skill_id")


def test_normalize_ai_text():
    assert normalize_ai_text("  3/4  ") == "3/4"
    assert normalize_ai_text("$3/4$") == "3/4"
    assert normalize_ai_text("  $$  3/4  $$ ") == "3/4"
    assert normalize_ai_text("$  \\frac{1}{2}  +   x $") == "\\frac{1}{2} + x"
    assert normalize_ai_text("2   x\t+\n1") == "2 x + 1"
    assert normalize_ai_text("") == ""
    assert normalize_ai_text("   ") == ""
    assert normalize_ai_text("$$") == ""
    assert normalize_ai_text("$   $") == ""
    assert normalize_ai_text(None) == ""
    print("[OK] normalize_ai_text")


def test_collect_global_doubts():
    assert collect_global_doubts({}) == []
    assert collect_global_doubts(None) == []

    scan_results = {
        10: {
            "student_id": "S10",
            "short_answers": [
                {"qid": "q1-A", "status": "DOUBT", "is_correct": False},
                {"qid": "q2-A", "status": "VALIDATED", "is_correct": True},
            ],
        },
        2: {
            "student_id": "S2",
            "short_answers": [
                {"qid": "q2-B", "status": "PENDING", "is_correct": False},
                {"qid": "q1-A", "status": "AUTO_CORRECT", "is_correct": True},
                {"qid": "q1-A", "status": "DOUBT", "is_correct": False},
            ],
        },
        5: {
            "student_id": "S5",
            "short_answers": [
                {"qid": "q1-B", "status": "AUTO_INCORRECT", "is_correct": False},
                {"qid": "q1-B", "status": "PENDING", "is_correct": False},
            ],
        },
    }

    doubts = collect_global_doubts(scan_results)
    keys = [(sa["qid"], copy_id, sa["status"]) for copy_id, _cd, sa in doubts]
    assert keys == [
        ("q1-A", 2, "DOUBT"),
        ("q1-A", 10, "DOUBT"),
        ("q1-B", 5, "PENDING"),
        ("q2-B", 2, "PENDING"),
    ], f"Tri ou filtrage incorrect : {keys}"
    print("[OK] collect_global_doubts")


def test_confirm_all_ai_prechoices():
    assert confirm_all_ai_prechoices({}) == (0, set())

    scan_results = {
        1: {
            "short_answers": [
                {"qid": "q1", "status": "AUTO_CORRECT", "is_correct": True},
                {"qid": "q2", "status": "DOUBT", "is_correct": False},
            ]
        },
        2: {
            "short_answers": [
                {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False},
                {"qid": "q2", "status": "VALIDATED", "is_correct": True},
            ]
        },
        3: {
            "short_answers": [
                {"qid": "q1", "status": "PENDING", "is_correct": False},
            ]
        },
    }

    count, modified = confirm_all_ai_prechoices(scan_results)
    assert count == 2
    assert modified == {1, 2}
    # Statuts promus, décisions is_correct conservées
    assert scan_results[1]["short_answers"][0]["status"] == "VALIDATED"
    assert scan_results[1]["short_answers"][0]["is_correct"] is True
    assert scan_results[2]["short_answers"][0]["status"] == "VALIDATED"
    assert scan_results[2]["short_answers"][0]["is_correct"] is False
    # Les autres statuts restent inchangés
    assert scan_results[1]["short_answers"][1]["status"] == "DOUBT"
    assert scan_results[2]["short_answers"][1]["status"] == "VALIDATED"
    assert scan_results[3]["short_answers"][0]["status"] == "PENDING"

    # Confirmation ciblée sur une seule question (qid)
    scoped = {
        1: {
            "short_answers": [
                {"qid": "q1", "status": "AUTO_CORRECT", "is_correct": True},
                {"qid": "q2", "status": "AUTO_INCORRECT", "is_correct": False},
            ]
        },
        2: {
            "short_answers": [
                {"qid": "q2", "status": "AUTO_CORRECT", "is_correct": True},
            ]
        },
    }
    count_q1, modified_q1 = confirm_all_ai_prechoices(scoped, qid="q1")
    assert count_q1 == 1
    assert modified_q1 == {1}
    assert scoped[1]["short_answers"][0]["status"] == "VALIDATED"
    assert scoped[1]["short_answers"][1]["status"] == "AUTO_INCORRECT"
    assert scoped[2]["short_answers"][0]["status"] == "AUTO_CORRECT"
    print("[OK] confirm_all_ai_prechoices")


def test_same_answer_count_and_apply():
    sa1 = {"qid": "q1", "status": "DOUBT", "is_correct": False, "ai_latex": "$ 3/4 $"}
    sa2 = {"qid": "q1", "status": "PENDING", "is_correct": False, "ai_latex": "  3/4"}
    sa3 = {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False, "ai_latex": "$$3/4$$"}
    sa4 = {"qid": "q1", "status": "DOUBT", "is_correct": False, "ai_latex": "1/2"}
    sa5 = {"qid": "q1", "status": "PENDING", "is_correct": False, "ai_latex": ""}
    sa6 = {"qid": "q1", "status": "PENDING", "is_correct": False, "ai_latex": "   "}

    items = [
        (1, {}, sa1),
        (2, {}, sa2),
        (3, {}, sa3),
        (4, {}, sa4),
        (5, {}, sa5),
        (6, {}, sa6),
    ]

    assert count_same_answer(items, "3/4") == 3
    assert count_same_answer(items, "$3/4$") == 3
    assert count_same_answer(items, "1/2") == 1
    assert count_same_answer(items, "99") == 0
    # Transcriptions vides : jamais regroupées ni modifiées
    assert count_same_answer(items, "") == 0
    assert count_same_answer(items, "   ") == 0
    assert count_same_answer(items, "$$") == 0

    n_empty, mods_empty = apply_same_answer_decision(items, "  $$  ", True)
    assert n_empty == 0 and mods_empty == set()
    assert sa5["status"] == "PENDING" and sa5["is_correct"] is False
    assert sa6["status"] == "PENDING" and sa6["is_correct"] is False

    # Appliquer "Juste" sur "3/4"
    n_mod, mods = apply_same_answer_decision(items, " $3/4$ ", True)
    assert n_mod == 3
    assert mods == {1, 2, 3}
    for sa in (sa1, sa2, sa3):
        assert sa["is_correct"] is True
        assert sa["status"] == "VALIDATED"
    assert sa4["status"] == "DOUBT" and sa4["is_correct"] is False

    # Appliquer "Faux" sur "1/2"
    n_mod2, mods2 = apply_same_answer_decision(items, "1/2", False)
    assert n_mod2 == 1
    assert mods2 == {4}
    assert sa4["is_correct"] is False
    assert sa4["status"] == "VALIDATED"
    print("[OK] apply_same_answer_decision & count_same_answer")


def test_compute_class_statistics_ab_weighted():
    grader = Grader()
    assert grader.compute_class_statistics({}) == {}

    # 3 élèves en version A (3/3 juste -> 100%) et 1 élève en version B (0/1 juste -> 0%)
    # Taux pondéré réel = 3/4 = 75.0% (et NON la moyenne naïve (100+0)/2 = 50.0%)
    # + Question dynamique répétée dyn-calc-frac-add-1-A / -2-B : 2 justes sur 3 tentatives -> 66.7%
    all_scores = {
        1: {
            "note_20": 20.0,
            "questions": {
                "2nd-calc-01-A": {"is_correct": True},
                "dyn-calc-frac-add-1-A": {"is_correct": True},
            },
        },
        2: {
            "note_20": 20.0,
            "questions": {
                "2nd-calc-01-A": {"is_correct": True},
                "dyn-calc-frac-add-1-A": {"is_correct": False},
            },
        },
        3: {
            "note_20": 20.0,
            "questions": {
                "2nd-calc-01-A": {"is_correct": True},
            },
        },
        4: {
            "note_20": 10.0,
            "questions": {
                "2nd-calc-01-B": {"is_correct": False},
                "dyn-calc-frac-add-2-B": {"is_correct": True},
            },
        },
    }

    stats = grader.compute_class_statistics(all_scores)
    assert stats["question_success_rates"]["2nd-calc-01-A"] == 100.0
    assert stats["question_success_rates"]["2nd-calc-01-B"] == 0.0
    assert stats["skill_success_rates"]["2nd-calc-01"] == 75.0
    assert stats["skill_success_rates"]["dyn-calc-frac-add"] == 66.7
    assert stats["has_ab_skill_groups"] is True
    print("[OK] Grader.compute_class_statistics (A/B pondéré + dyn-*)")


def test_compute_class_statistics_no_ab():
    grader = Grader()
    all_scores = {
        1: {
            "note_20": 15.0,
            "questions": {
                "2nd-calc-01": {"is_correct": True},
                "2nd-calc-02": {"is_correct": False},
            },
        },
        2: {
            "note_20": 20.0,
            "questions": {
                "2nd-calc-01": {"is_correct": True},
                "2nd-calc-02": {"is_correct": True},
            },
        },
    }

    stats = grader.compute_class_statistics(all_scores)
    assert stats["question_success_rates"] == {"2nd-calc-01": 100.0, "2nd-calc-02": 50.0}
    assert stats["skill_success_rates"] == {"2nd-calc-01": 100.0, "2nd-calc-02": 50.0}
    assert stats["has_ab_skill_groups"] is False
    print("[OK] Grader.compute_class_statistics (sans A/B)")


if __name__ == "__main__":
    test_detect_version_badge()
    test_normalize_skill_id()
    test_normalize_ai_text()
    test_collect_global_doubts()
    test_confirm_all_ai_prechoices()
    test_same_answer_count_and_apply()
    test_compute_class_statistics_ab_weighted()
    test_compute_class_statistics_no_ab()
    print("\n=== TOUS LES TESTS SHORT MOSAIC IMPROVEMENTS SONT PASSÉS AVEC SUCCÈS ===")
