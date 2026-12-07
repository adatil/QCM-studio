#!/usr/bin/env python3
"""
Tests unitaires pour :
- la détection des réponses « limites » (`detect_borderline_reason`),
- les variantes acceptées dans `check_math_equivalence` et `grade_question_with_ai`,
- les suggestions groupées (`collect_borderline_suggestions`),
- la persistance des variantes (`save_accepted_variant` / `load_accepted_variants`),
- le mini-bilan « Erreurs fréquentes de la classe » (`build_class_common_errors_report`).
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.short_answer_grader import (
    check_math_equivalence,
    detect_borderline_reason,
    grade_question_with_ai,
)
from core.short_mosaic_helpers import (
    build_class_common_errors_report,
    collect_borderline_suggestions,
    load_accepted_variants,
    save_accepted_variant,
)


class TestDetectBorderlineReason(unittest.TestCase):
    def test_missing_and_extra_units(self):
        code, label = detect_borderline_reason("25", "25%")
        self.assertEqual(code, "MISSING_UNIT")
        self.assertIn("%", label)

        code, label = detect_borderline_reason("12", "12 €")
        self.assertEqual(code, "MISSING_UNIT")
        self.assertIn("€", label)

        code, label = detect_borderline_reason("25%", "25")
        self.assertEqual(code, "EXTRA_UNIT")
        self.assertIn("%", label)

        code, label = detect_borderline_reason("12 €", "12")
        self.assertEqual(code, "EXTRA_UNIT")
        self.assertIn("€", label)

        # Valeur fausse sans unité -> pas limite
        self.assertEqual(detect_borderline_reason("30", "25%"), (None, ""))

    def test_equation_prefix(self):
        code, label = detect_borderline_reason("x = 3", "3")
        self.assertEqual(code, "EQUATION_PREFIX")
        self.assertIn("x", label)

        code, label = detect_borderline_reason("f(2) = 5", "5")
        self.assertEqual(code, "EQUATION_PREFIX")
        self.assertIn("f(2)", label)

        code, label = detect_borderline_reason("3", "x = 3")
        self.assertEqual(code, "EQUATION_PREFIX")

        # Préfixe mais mauvaise valeur
        self.assertEqual(detect_borderline_reason("f(2) = 9", "5"), (None, ""))

    def test_close_rounding(self):
        code, label = detect_borderline_reason("0,33", "1/3")
        self.assertEqual(code, "CLOSE_ROUNDING")
        self.assertTrue(label)

        code, _ = detect_borderline_reason("0.333", r"\frac{1}{3}")
        self.assertEqual(code, "CLOSE_ROUNDING")

        code, _ = detect_borderline_reason("3,14", r"\pi")
        self.assertEqual(code, "CLOSE_ROUNDING")

        code, _ = detect_borderline_reason("1,41", r"\sqrt{2}")
        self.assertEqual(code, "CLOSE_ROUNDING")

        # Exact match ou trop éloigné -> pas CLOSE_ROUNDING
        self.assertEqual(detect_borderline_reason("0.5", "1/2"), (None, ""))
        self.assertEqual(detect_borderline_reason("0.5", "1/3"), (None, ""))
        self.assertEqual(detect_borderline_reason("2", "3"), (None, ""))

    def test_non_irreducible(self):
        code, label = detect_borderline_reason("10/24", "5/12", {"irreducible": True})
        self.assertEqual(code, "NON_IRREDUCIBLE")
        self.assertIn("10/24", label)

        code, _ = detect_borderline_reason(r"\frac{6}{8}", r"\frac{3}{4}")
        self.assertEqual(code, "NON_IRREDUCIBLE")

        # Fraction réductible mais valeur fausse -> pas limite
        self.assertEqual(detect_borderline_reason("10/24", "7/12", {"irreducible": True}), (None, ""))
        # Déjà irréductible -> pas limite
        self.assertEqual(detect_borderline_reason("5/12", "5/12", {"irreducible": True}), (None, ""))

    def test_missing_caret(self):
        code, label = detect_borderline_reason("3x2 - 12x + 10", "3x^2 - 12x + 10")
        self.assertEqual(code, "MISSING_CARET")
        self.assertIn("^", label)

        code, _ = detect_borderline_reason("(x+1)2", "(x+1)^2")
        self.assertEqual(code, "MISSING_CARET")

        self.assertEqual(detect_borderline_reason("3x2 - 10", "3x^2 - 12x + 10"), (None, ""))

    def test_notation_variant(self):
        code, _ = detect_borderline_reason("(2;5)", "]2;5[")
        self.assertEqual(code, "NOTATION_VARIANT")

        code, _ = detect_borderline_reason("[2;5)", "[2;5[")
        self.assertEqual(code, "NOTATION_VARIANT")

        code, _ = detect_borderline_reason("(2, 5)", "(2 ; 5)")
        self.assertEqual(code, "NOTATION_VARIANT")

        code, _ = detect_borderline_reason(r"\{-2, 3\}", r"\{-2 ; 3\}")
        self.assertEqual(code, "NOTATION_VARIANT")

        # Bornes différentes -> pas juste variante de notation
        self.assertEqual(detect_borderline_reason("(2;6)", "]2;5["), (None, ""))

    def test_empty_and_exact_inputs(self):
        self.assertEqual(detect_borderline_reason("", "5"), (None, ""))
        self.assertEqual(detect_borderline_reason("5", ""), (None, ""))
        self.assertEqual(detect_borderline_reason(None, "5"), (None, ""))
        self.assertEqual(detect_borderline_reason("$5$", "5"), (None, ""))


class TestAcceptedVariantsInEquivalence(unittest.TestCase):
    def test_string_and_dict_variants(self):
        # Sans variante -> UNKNOWN pour 25 vs 25%
        st, _ = check_math_equivalence("25", "25%")
        self.assertEqual(st, "UNKNOWN")

        # Avec variante chaîne
        st, detail = check_math_equivalence("25", "25%", accepted_variants=["25"])
        self.assertEqual(st, "MATCH")
        self.assertEqual(detail, "Variante acceptée")

        # Avec variante dict et normalisation LaTeX
        st, detail = check_math_equivalence(
            "$25$", "25%", accepted_variants=[{"latex": "25", "points": 1.0}]
        )
        self.assertEqual(st, "MATCH")
        self.assertEqual(detail, "Variante acceptée")

        # Équivalence mathématique sur variante acceptée (0.33 vs 0,33)
        st, detail = check_math_equivalence(
            "0.33", "1/3", accepted_variants=[{"latex": "0,33", "points": 1.0}]
        )
        self.assertEqual(st, "MATCH")
        self.assertEqual(detail, "Variante acceptée")

        # Fraction non irréductible acceptée explicitement
        st, detail = check_math_equivalence(
            "10/24",
            "5/12",
            constraints={"irreducible": True},
            accepted_variants=[{"latex": "10/24", "points": 0.5}],
        )
        self.assertEqual(st, "MATCH")
        self.assertEqual(detail, "Variante acceptée")

        # Réponse non couverte par les variantes
        st, _ = check_math_equivalence("99", "25%", accepted_variants=["25"])
        self.assertNotEqual(st, "MATCH")


class TestGradeQuestionWithAiBorderline(unittest.TestCase):
    def _dummy_crop(self):
        return np.full((60, 200, 3), 255, dtype=np.uint8)

    @patch("core.short_answer_grader._run_vision_cli")
    def test_borderline_downgrades_to_doubt_and_accepted_variants_match(self, mock_cli):
        fake_json = json.dumps(
            [
                {"cell": "C01", "latex": "0,33", "verdict": "INCORRECT", "confidence": 96, "reason": "Arrondi"},
                {"cell": "C02", "latex": "99", "verdict": "INCORRECT", "confidence": 98, "reason": "Faux"},
                {"cell": "C03", "latex": "0.333", "verdict": "CORRECT", "confidence": 95, "reason": "OK"},
            ]
        )
        mock_cli.return_value = (fake_json, "mock")

        q_meta = {
            "expected_latex": r"\frac{1}{3}",
            "constraints": {},
            "accepted_variants": [{"latex": "0,333", "points": 1.0}],
        }
        items = [(1, self._dummy_crop()), (2, self._dummy_crop()), (3, self._dummy_crop())]
        res = grade_question_with_ai("q1", q_meta, items)

        # C01 : 0,33 est borderline CLOSE_ROUNDING -> DOUBT + champs borderline
        self.assertEqual(res[1]["status"], "DOUBT")
        self.assertEqual(res[1]["borderline_code"], "CLOSE_ROUNDING")
        self.assertIn("Réponse limite", res[1]["reason"])

        # C02 : 99 est clairement faux -> AUTO_INCORRECT sans borderline_code
        self.assertEqual(res[2]["status"], "AUTO_INCORRECT")
        self.assertNotIn("borderline_code", res[2])

        # C03 : 0.333 matche la variante acceptée "0,333" -> AUTO_CORRECT
        self.assertEqual(res[3]["status"], "AUTO_CORRECT")
        self.assertTrue(res[3]["is_correct"])
        self.assertNotIn("borderline_code", res[3])

    @patch("core.short_answer_grader._run_vision_cli")
    def test_non_irreducible_and_missing_unit_become_doubt(self, mock_cli):
        fake_json = json.dumps(
            [
                {"cell": "C01", "latex": "10/24", "verdict": "INCORRECT", "confidence": 95, "reason": "Non simplifiée"},
            ]
        )
        mock_cli.return_value = (fake_json, "mock")
        res = grade_question_with_ai(
            "q2",
            {"expected_latex": "5/12", "constraints": {"irreducible": True}},
            [(10, self._dummy_crop())],
        )
        self.assertEqual(res[10]["status"], "DOUBT")
        self.assertFalse(res[10]["is_correct"])
        self.assertEqual(res[10]["borderline_code"], "NON_IRREDUCIBLE")
        self.assertIn("Réponse limite", res[10]["reason"])

        # Unité manquante (25 vs 25%) -> DOUBT
        mock_cli.return_value = (
            json.dumps([{"cell": "C01", "latex": "25", "verdict": "INCORRECT", "confidence": 92, "reason": "Sans %"}]),
            "mock",
        )
        res2 = grade_question_with_ai(
            "q3",
            {"expected_latex": "25%", "constraints": {}},
            [(11, self._dummy_crop())],
        )
        self.assertEqual(res2[11]["status"], "DOUBT")
        self.assertEqual(res2[11]["borderline_code"], "MISSING_UNIT")
        self.assertIn("%", res2[11]["borderline_reason"])


class TestCollectBorderlineSuggestions(unittest.TestCase):
    def test_grouping_filtering_and_sorting(self):
        q_meta = {"expected_latex": "25%", "constraints": {}}
        items = [
            # Borderline détecté dynamiquement (1 seule copie) -> inclus en tête
            (1, {}, {"qid": "q1", "status": "DOUBT", "is_correct": False, "ai_latex": "25"}),
            # Borderline déjà tagué (2 copies) -> inclus tout en tête avant count=1
            (2, {}, {"qid": "q1", "status": "DOUBT", "is_correct": False, "ai_latex": "0,25", "borderline_code": "NOTATION_VARIANT", "borderline_reason": "Écriture décimale"}),
            (3, {}, {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False, "ai_latex": "$0,25$"}),
            # Non borderline mais fréquent (count=3) -> inclus APRÈS les borderlines
            (4, {}, {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False, "ai_latex": "50%"}),
            (5, {}, {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False, "ai_latex": " 50% "}),
            (6, {}, {"qid": "q1", "status": "PENDING", "is_correct": False, "ai_latex": "$50%$"}),
            # Non borderline unique -> exclu
            (7, {}, {"qid": "q1", "status": "AUTO_INCORRECT", "is_correct": False, "ai_latex": "99%"}),
            # Déjà VALIDATED -> exclu même si fréquent/borderline
            (8, {}, {"qid": "q1", "status": "VALIDATED", "is_correct": False, "ai_latex": "25"}),
            (9, {}, {"qid": "q1", "status": "VALIDATED", "is_correct": False, "ai_latex": "75%"}),
            (10, {}, {"qid": "q1", "status": "VALIDATED", "is_correct": False, "ai_latex": "75%"}),
            # Déjà AUTO_CORRECT -> exclu
            (11, {}, {"qid": "q1", "status": "AUTO_CORRECT", "is_correct": True, "ai_latex": "25%"}),
            (12, {}, {"qid": "q1", "status": "AUTO_CORRECT", "is_correct": True, "ai_latex": "25%"}),
            # Blanc / vide -> exclu
            (13, {}, {"qid": "q1", "status": "BLANK", "is_blank": True, "ai_latex": ""}),
        ]

        suggestions = collect_borderline_suggestions(items, q_meta)
        self.assertEqual([s["norm"] for s in suggestions], ["0,25", "25", "50%"])

        self.assertEqual(suggestions[0]["count"], 2)
        self.assertEqual(suggestions[0]["borderline_code"], "NOTATION_VARIANT")
        self.assertEqual(suggestions[0]["copy_ids"], [2, 3])

        self.assertEqual(suggestions[1]["count"], 1)
        self.assertEqual(suggestions[1]["borderline_code"], "MISSING_UNIT")
        self.assertEqual(suggestions[1]["copy_ids"], [1])

        self.assertEqual(suggestions[2]["count"], 3)
        self.assertIsNone(suggestions[2]["borderline_code"])
        self.assertEqual(suggestions[2]["copy_ids"], [4, 5, 6])

        self.assertEqual(collect_borderline_suggestions([], q_meta), [])


class TestAcceptedVariantsPersistence(unittest.TestCase):
    def test_save_and_load_no_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            ak_path = os.path.join(tmp, "answer_key.json")
            with open(ak_path, "w", encoding="utf-8") as f:
                json.dump({"q1": {"qid": "q1", "expected_latex": "25%"}}, f)

            self.assertEqual(load_accepted_variants(ak_path, "q1"), [])
            self.assertEqual(load_accepted_variants(ak_path, "missing"), [])

            v1 = save_accepted_variant(ak_path, "q1", "$25$", points=1.0)
            self.assertEqual(v1, [{"latex": "25", "points": 1.0}])

            # Doublon normalisé -> met à jour points sans dupliquer
            v2 = save_accepted_variant(ak_path, "q1", "  25  ", points=0.5)
            self.assertEqual(v2, [{"latex": "25", "points": 0.5}])

            # Deuxième variante distincte
            v3 = save_accepted_variant(ak_path, "q1", "0,25", points=1.0)
            self.assertEqual(len(v3), 2)

            loaded = load_accepted_variants(ak_path, "q1")
            self.assertEqual(loaded, [{"latex": "25", "points": 0.5}, {"latex": "0,25", "points": 1.0}])

            # Les autres champs de answer_key.json sont préservés
            with open(ak_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw["q1"]["expected_latex"], "25%")

            # Variante vide ignorée
            save_accepted_variant(ak_path, "q1", "   ", points=1.0)
            self.assertEqual(len(load_accepted_variants(ak_path, "q1")), 2)


class TestBuildClassCommonErrorsReport(unittest.TestCase):
    def test_report_markdown_and_struct(self):
        answer_key = {
            "q1": {"expected_latex": "25%", "expected_display": "25 %", "statement_text": "Taux d'évolution ?"},
            "q2": {"expected_latex": "5/12", "expected_display": "5/12", "constraints": {"irreducible": True}},
        }
        scan_results = {
            1: {
                "short_answers": [
                    {"qid": "q1", "ai_latex": "25%", "is_correct": True, "points": 1.0, "status": "VALIDATED"},
                    {"qid": "q2", "ai_latex": "10/24", "is_correct": False, "points": 0.5, "status": "VALIDATED"},
                ]
            },
            2: {
                "short_answers": [
                    {"qid": "q1", "ai_latex": "25", "is_correct": False, "points": 0.0, "status": "DOUBT"},
                    {"qid": "q2", "ai_latex": "5/12", "is_correct": True, "points": 1.0, "status": "VALIDATED"},
                ]
            },
            3: {
                "short_answers": [
                    {"qid": "q1", "ai_latex": "$25$", "is_correct": False, "points": 0.0, "status": "AUTO_INCORRECT"},
                    {"qid": "q2", "ai_latex": "", "is_correct": False, "is_blank": True, "status": "BLANK"},
                ]
            },
            4: {
                "short_answers": [
                    {"qid": "q1", "ai_latex": "20%", "is_correct": False, "points": 0.0, "status": "AUTO_INCORRECT"},
                    {"qid": "q2", "ai_latex": "7/12", "is_correct": False, "points": 0.0, "status": "AUTO_INCORRECT"},
                ]
            },
        }

        md, data = build_class_common_errors_report(
            scan_results,
            answer_key,
            class_name="1G1",
            eval_title="Automatismes #2",
            top_n=2,
        )

        self.assertEqual(data["class_name"], "1G1")
        self.assertEqual(data["eval_title"], "Automatismes #2")
        self.assertEqual(data["total_copies"], 4)
        self.assertEqual([q["qid"] for q in data["questions"]], ["q1", "q2"])

        q1 = data["questions"][0]
        self.assertEqual(q1["success_rate"], 25.0)
        self.assertEqual(q1["correct_count"], 1)
        self.assertEqual(q1["incorrect_count"], 3)
        self.assertEqual(len(q1["top_errors"]), 2)
        self.assertEqual(q1["top_errors"][0]["norm"], "25")
        self.assertEqual(q1["top_errors"][0]["count"], 2)
        self.assertEqual(q1["top_errors"][0]["borderline_code"], "MISSING_UNIT")

        q2 = data["questions"][1]
        # 1.0 + 0.5 = 1.5 / 4 = 37.5%
        self.assertEqual(q2["success_rate"], 37.5)
        self.assertEqual(q2["blank_count"], 1)
        self.assertEqual(q2["partial_count"], 1)

        self.assertIn("# Erreurs fréquentes de la classe — 1G1 — Automatismes #2", md)
        self.assertIn("q1", md)
        self.assertIn("25 %", md)
        self.assertIn("`25`", md)

    def test_empty_scan_results(self):
        md, data = build_class_common_errors_report({}, {})
        self.assertEqual(data["total_copies"], 0)
        self.assertEqual(data["questions"], [])
        self.assertIn("Aucune réponse courte analysée", md)


class TestSolutionSetVariants(unittest.TestCase):
    def test_braces_without_backslashes_match(self):
        self.assertEqual(check_math_equivalence("{-3; 3}", r"$\{-3;3\}$")[0], "MATCH")
        self.assertEqual(check_math_equivalence("S = {-3; 3}", r"$\{-3;3\}$")[0], "MATCH")

    def test_french_conjunction_set_variants_detected(self):
        for ans in ("-3 et 3", "3 et -3", "x = -3 et x = 3", "-3 ou 3", "-3, 3"):
            code, _ = detect_borderline_reason(ans, r"$\{-3;3\}$")
            self.assertEqual(code, "NOTATION_VARIANT", f"Échec pour {ans!r}")

    def test_duplicate_element_not_accepted_as_variant(self):
        code, _ = detect_borderline_reason("3 et 3", r"$\{-3;3\}$")
        self.assertIsNone(code)


if __name__ == "__main__":
    unittest.main()
