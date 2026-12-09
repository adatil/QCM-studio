#!/usr/bin/env python3
"""Tests unitaires pour core/name_recognizer.py."""

import csv
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.name_recognizer import (
    associate_copies,
    get_missing_students,
    load_name_aliases,
    load_students,
    match_student,
    ocr_batch_vision_names,
    preprocess_name_crop,
    save_name_alias,
)


def _write_students_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "nom", "prenom"])
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def _make_dummy_crop(width=320, height=90):
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    cv2.putText(img, "TEST", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
    return img


class TestPreprocessNameCrop(unittest.TestCase):
    def test_removes_horizontal_line_and_preserves_handwriting(self):
        img = np.full((120, 420, 3), 255, dtype=np.uint8)
        # Trait horizontal imprimé (ligne de formulaire)
        cv2.line(img, (20, 92), (400, 92), (20, 20, 20), 2)
        # Texte manuscrit simulé traversant/surmontant la ligne
        cv2.putText(img, "DUPONT", (45, 78), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3)
        # Jambage vertical traversant la ligne horizontale
        cv2.line(img, (120, 65), (120, 110), (0, 0, 0), 3)

        out = preprocess_name_crop(img)
        self.assertEqual(out.shape, (120, 420))
        self.assertEqual(out.dtype, np.uint8)

        # La portion libre de la ligne horizontale (à droite du texte, x=280..390) doit être effacée
        line_band = out[89:96, 280:390]
        dark_ratio_line = np.mean(line_band == 0)
        self.assertLess(dark_ratio_line, 0.05, f"Ligne horizontale encore présente ({dark_ratio_line:.2%})")

        # Le texte manuscrit doit être préservé
        text_region = out[40:82, 40:250]
        dark_pixels_text = int(np.sum(text_region == 0))
        self.assertGreater(dark_pixels_text, 400)

        # Le croisement du jambage vertical sur la ligne (y=92, x=119..121) doit rester continu
        crossing_region = out[90:95, 118:123]
        self.assertGreater(int(np.sum(crossing_region == 0)), 0)

    def test_removes_dotfill_dots_and_preserves_text(self):
        img = np.full((120, 420, 3), 255, dtype=np.uint8)
        # Rangée de pointillés (\dotfill) en bas
        for x in range(25, 400, 14):
            cv2.circle(img, (x, 96), 2, (15, 15, 15), -1)
        # Texte manuscrit simulé au-dessus
        cv2.putText(img, "MAZE", (50, 65), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 0, 0), 3)

        out = preprocess_name_crop(img)

        # Les pointillés à y=96 doivent avoir été supprimés
        dot_band = out[90:103, 20:405]
        dark_ratio_dots = np.mean(dot_band == 0)
        self.assertLess(dark_ratio_dots, 0.02, f"Pointillés encore présents ({dark_ratio_dots:.2%})")

        # Le texte au-dessus reste bien présent
        text_region = out[25:75, 45:230]
        self.assertGreater(int(np.sum(text_region == 0)), 300)

    def test_accepts_grayscale_input(self):
        gray = np.full((80, 200), 255, dtype=np.uint8)
        cv2.putText(gray, "OK", (30, 55), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2)
        out = preprocess_name_crop(gray)
        self.assertEqual(out.shape, (80, 200))


class TestCompoundNamesAndUniqueness(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmpdir.name, "students.csv")
        _write_students_csv(
            self.csv_path,
            [
                {"id": "1", "nom": "ALLAIN-MAZE", "prenom": "Loucas"},
                {"id": "2", "nom": "BELEC MAINGANT", "prenom": "Kemo"},
                {"id": "3", "nom": "ROPARS--FIAT", "prenom": "Lenny"},
                {"id": "4", "nom": "ASSOUMANI", "prenom": "Nina"},
                {"id": "5", "nom": "COLS", "prenom": "Nina"},
                {"id": "6", "nom": "BÉGOC", "prenom": "Zazie"},
                {"id": "7", "nom": "LE ROUX", "prenom": "Eden"},
                {"id": "8", "nom": "REIS DE OLIVEIRA", "prenom": "Sofia"},
            ],
        )
        self.students = load_students(self.csv_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_load_students_splits_compound_tokens(self):
        by_id = {s["id"]: s for s in self.students}
        self.assertEqual(by_id["1"]["nom_tokens"], ["allain", "maze"])
        self.assertEqual(by_id["2"]["nom_tokens"], ["belec", "maingant"])
        self.assertEqual(by_id["3"]["nom_tokens"], ["ropars", "fiat"])

    def test_partial_compound_surname_matches_strongly(self):
        st, score, _ = match_student("MAZE Loucas", self.students)
        self.assertEqual(st["id"], "1")
        self.assertGreaterEqual(score, 90.0)
        self.assertLessEqual(score, 100.0)

        st2, score2, _ = match_student("BELEC", self.students)
        self.assertEqual(st2["id"], "2")
        self.assertGreaterEqual(score2, 90.0)

        st3, score3, _ = match_student("FIAT Lenny", self.students)
        self.assertEqual(st3["id"], "3")
        self.assertGreaterEqual(score3, 90.0)

    def test_uniqueness_bonus_distinguishes_unique_vs_duplicate_first_name(self):
        # Zazie est unique dans la classe -> bonus d'unicité
        st_z, score_z, _ = match_student("Zazie", self.students)
        self.assertEqual(st_z["id"], "6")

        # Nina est partagée par 2 élèves -> pas de bonus d'unicité
        st_n, score_n, scored_n = match_student("Nina", self.students)
        self.assertIn(st_n["id"], ("4", "5"))
        self.assertGreater(score_z, score_n)
        self.assertLessEqual(score_z, 100.0)
        # Les 2 Nina doivent avoir exactement le même score (ambiguïté préservée)
        nina_scores = {s["id"]: sc for s, sc in scored_n if s["id"] in ("4", "5")}
        self.assertEqual(nina_scores["4"], nina_scores["5"])

    def test_short_tokens_under_3_letters_do_not_trigger_false_positive(self):
        # "LE" et "DE" ont < 3 lettres : aucun bonus d'unicité ni faux match fort
        _, score_le, _ = match_student("LE", self.students)
        _, score_de, _ = match_student("DE", self.students)
        self.assertLess(score_le, 65.0)
        self.assertLess(score_de, 65.0)

    def test_backward_compatible_with_legacy_student_dicts(self):
        legacy_students = [
            {"id": "10", "nom": "DUPONT-DURAND", "prenom": "Alice", "norm_nom": "dupont durand", "norm_prenom": "alice"},
            {"id": "11", "nom": "MARTIN", "prenom": "Paul", "norm_nom": "martin", "norm_prenom": "paul"},
        ]
        st, score, _ = match_student("DURAND Alice", legacy_students)
        self.assertEqual(st["id"], "10")
        self.assertGreaterEqual(score, 90.0)


class TestNameAliases(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmpdir.name, "students.csv")
        _write_students_csv(
            self.csv_path,
            [
                {"id": "1", "nom": "ALLAIN-MAZE", "prenom": "Loucas"},
                {"id": "2", "nom": "BELEC MAINGANT", "prenom": "Kemo"},
                {"id": "3", "nom": "ROPARS--FIAT", "prenom": "Lenny"},
            ],
        )
        self.students = load_students(self.csv_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_save_and_load_aliases_per_class_and_global(self):
        self.assertEqual(load_name_aliases(self.tmpdir.name, "maths-specif"), {})

        self.assertTrue(save_name_alias(self.tmpdir.name, "Kémo B.", "2", class_name="maths-specif"))
        self.assertTrue(save_name_alias(self.tmpdir.name, "Surnom Global", "1", class_name=None))
        self.assertTrue(save_name_alias(self.tmpdir.name, "Autre Classe", "3", class_name="seconde5"))
        # Entrées invalides refusées
        self.assertFalse(save_name_alias(self.tmpdir.name, "   ", "1", class_name="maths-specif"))
        self.assertFalse(save_name_alias(self.tmpdir.name, "Valide", "", class_name="maths-specif"))

        # Vérifie le fichier JSON créé dans data/name_aliases.json
        json_path = os.path.join(self.tmpdir.name, "data", "name_aliases.json")
        self.assertTrue(os.path.exists(json_path))

        aliases_ms = load_name_aliases(self.tmpdir.name, class_name="maths-specif")
        self.assertEqual(aliases_ms.get("kemo b"), "2")
        self.assertEqual(aliases_ms.get("surnom global"), "1")
        self.assertNotIn("autre classe", aliases_ms)

        aliases_s5 = load_name_aliases(self.tmpdir.name, class_name="seconde5")
        self.assertEqual(aliases_s5.get("autre classe"), "3")
        self.assertNotIn("kemo b", aliases_s5)

    def test_match_student_and_associate_copies_with_aliases(self):
        save_name_alias(self.tmpdir.name, "Lulu", "1", class_name="maths-specif")
        aliases = load_name_aliases(self.tmpdir.name, class_name="maths-specif")

        st, score, _ = match_student("Lulu", self.students, aliases=aliases)
        self.assertEqual(st["id"], "1")
        self.assertGreaterEqual(score, 95.0)

        scan_results = {
            "copy_1": {"student_id": "", "name_crop": _make_dummy_crop()},
        }
        with patch("core.name_recognizer.ocr_tesseract", return_value="lulu"):
            associate_copies(scan_results, self.csv_path, use_ai_fallback=False, aliases=aliases)

        self.assertEqual(scan_results["copy_1"]["student_id"], "1")
        self.assertEqual(scan_results["copy_1"]["association"]["status"], "AUTO")


class TestVisionBatchAndElimination(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmpdir.name, "students.csv")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_ocr_batch_vision_names_chunks_by_18_and_filters_high_confidence_students(self):
        students = [
            {"id": str(i), "nom": f"NOM{i:02d}", "prenom": f"Prenom{i:02d}"}
            for i in range(1, 41)
        ]
        items = [(f"copy_{i:02d}", _make_dummy_crop()) for i in range(1, 41)]

        captured_prompts = []

        def fake_vision_cli(prompt, tmp_dir, engine="auto", agy_model="", timeout_seconds=120):
            captured_prompts.append(prompt)
            call_idx = len(captured_prompts)
            if call_idx == 1:
                # Lot 1 (18 copies) : C01..C17 >= 88, C18 = 70 (< 88)
                entries = [
                    {
                        "cell": f"C{k:02d}",
                        "ocr_text": f"NOM{k:02d} Prenom{k:02d}",
                        "student_id": str(k),
                        "confidence": 95 if k <= 17 else 70,
                    }
                    for k in range(1, 19)
                ]
            elif call_idx == 2:
                # Lot 2 (18 copies) : copies 19..36
                entries = [
                    {
                        "cell": f"C{k:02d}",
                        "ocr_text": f"NOM{18 + k:02d} Prenom{18 + k:02d}",
                        "student_id": str(18 + k),
                        "confidence": 92,
                    }
                    for k in range(1, 19)
                ]
            else:
                # Lot 3 (4 copies) : copies 37..40
                entries = [
                    {
                        "cell": f"C{k:02d}",
                        "ocr_text": f"NOM{36 + k:02d} Prenom{36 + k:02d}",
                        "student_id": str(36 + k),
                        "confidence": 90,
                    }
                    for k in range(1, 5)
                ]
            return json.dumps(entries), "mock"

        with patch("core.short_answer_grader._run_vision_cli", side_effect=fake_vision_cli):
            res = ocr_batch_vision_names(
                items, students, engine="auto", agy_model="gemini-3.8-flash-high",
                batch_size=18, raise_on_error=True,
            )

        # 40 items / 18 = 3 lots (18 + 18 + 4)
        self.assertEqual(len(captured_prompts), 3)
        self.assertEqual(len(res), 40)

        # Les élèves 1..17 (>= 88) doivent avoir été retirés du prompt du lot 2
        self.assertNotIn("- 1: NOM01 Prenom01", captured_prompts[1])
        self.assertNotIn("- 17: NOM17 Prenom17", captured_prompts[1])
        # L'élève 18 (confiance 70 < 88) doit rester dans le prompt du lot 2
        self.assertIn("- 18: NOM18 Prenom18", captured_prompts[1])
        # Les élèves du lot 2 (>= 88) doivent avoir été retirés du prompt du lot 3
        self.assertNotIn("- 19: NOM19 Prenom19", captured_prompts[2])
        self.assertIn("- 40: NOM40 Prenom40", captured_prompts[2])

    def test_associate_copies_runs_elimination_pass_when_12_or_fewer_students_remain(self):
        rows = [{"id": str(i), "nom": f"ELEVE{i:02d}", "prenom": f"Pre{i:02d}"} for i in range(1, 7)]
        _write_students_csv(self.csv_path, rows)

        scan_results = {
            f"copy_{i}": {"student_id": "", "name_crop": _make_dummy_crop()}
            for i in range(1, 7)
        }

        cli_calls = []

        def fake_vision_cli(prompt, tmp_dir, engine="auto", agy_model="", timeout_seconds=120):
            cli_calls.append(prompt)
            if len(cli_calls) == 1:
                # Passe 2 : résout 4 copies avec haute confiance, laisse 2 copies illisibles
                entries = [
                    {"cell": "C01", "ocr_text": "ELEVE01 Pre01", "student_id": "1", "confidence": 96},
                    {"cell": "C02", "ocr_text": "ELEVE02 Pre02", "student_id": "2", "confidence": 96},
                    {"cell": "C03", "ocr_text": "ELEVE03 Pre03", "student_id": "3", "confidence": 96},
                    {"cell": "C04", "ocr_text": "ELEVE04 Pre04", "student_id": "4", "confidence": 96},
                    {"cell": "C05", "ocr_text": "", "student_id": "", "confidence": 0},
                    {"cell": "C06", "ocr_text": "", "student_id": "", "confidence": 0},
                ]
                return json.dumps(entries), "mock"
            else:
                # Passe 3 d'élimination : seulement 2 cellules (C01, C02) et 2 élèves restants (5, 6)
                entries = [
                    {"cell": "C01", "ocr_text": "ELEVE05 Pre05", "student_id": "5", "confidence": 91},
                    {"cell": "C02", "ocr_text": "ELEVE06 Pre06", "student_id": "6", "confidence": 91},
                ]
                return json.dumps(entries), "mock"

        with patch("core.name_recognizer.ocr_tesseract", return_value=""), patch(
            "core.short_answer_grader._run_vision_cli", side_effect=fake_vision_cli
        ):
            associate_copies(
                scan_results, self.csv_path, use_ai_fallback=True,
                ai_engine="auto", agy_model="gemini-3.8-flash-high",
            )

        # 2 appels : Passe 2 + mini-passe d'élimination
        self.assertEqual(len(cli_calls), 2)
        # Le prompt de la passe d'élimination ne doit contenir que les 2 élèves restants (5 et 6)
        elim_prompt = cli_calls[1]
        self.assertNotIn("- 1: ELEVE01 Pre01", elim_prompt)
        self.assertNotIn("- 4: ELEVE04 Pre04", elim_prompt)
        self.assertIn("- 5: ELEVE05 Pre05", elim_prompt)
        self.assertIn("- 6: ELEVE06 Pre06", elim_prompt)

        # Les 6 copies sont toutes résolues en AUTO
        for i in range(1, 7):
            self.assertEqual(scan_results[f"copy_{i}"]["student_id"], str(i))
            self.assertEqual(scan_results[f"copy_{i}"]["association"]["status"], "AUTO")

    def test_associate_copies_skips_elimination_pass_when_more_than_12_students_remain(self):
        rows = [{"id": str(i), "nom": f"ELEVE{i:02d}", "prenom": f"Pre{i:02d}"} for i in range(1, 16)]
        _write_students_csv(self.csv_path, rows)

        scan_results = {
            f"copy_{i}": {"student_id": "", "name_crop": _make_dummy_crop()}
            for i in range(1, 16)
        }

        cli_calls = []

        def fake_vision_cli(prompt, tmp_dir, engine="auto", agy_model="", timeout_seconds=120):
            cli_calls.append(prompt)
            # Ne résout que 2 copies -> il reste 13 élèves (> 12) non associés
            entries = [
                {"cell": "C01", "ocr_text": "ELEVE01 Pre01", "student_id": "1", "confidence": 96},
                {"cell": "C02", "ocr_text": "ELEVE02 Pre02", "student_id": "2", "confidence": 96},
            ]
            for k in range(3, 16):
                entries.append({"cell": f"C{k:02d}", "ocr_text": "", "student_id": "", "confidence": 0})
            return json.dumps(entries), "mock"

        with patch("core.name_recognizer.ocr_tesseract", return_value=""), patch(
            "core.short_answer_grader._run_vision_cli", side_effect=fake_vision_cli
        ):
            associate_copies(
                scan_results, self.csv_path, use_ai_fallback=True,
                ai_engine="auto", agy_model="gemini-3.8-flash-high",
            )

        # Un seul appel Vision (pas de mini-passe d'élimination car 13 > 12 élèves restants)
        self.assertEqual(len(cli_calls), 1)


class TestGetMissingStudents(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.csv_path = os.path.join(self.tmpdir.name, "students.csv")
        _write_students_csv(
            self.csv_path,
            [
                {"id": "3", "nom": "ROPARS--FIAT", "prenom": "Lenny"},
                {"id": "1", "nom": "ALLAIN-MAZE", "prenom": "Loucas"},
                {"id": "2", "nom": "BÉGOC", "prenom": "Zazie"},
                {"id": "4", "nom": "DUVAL", "prenom": "Manon"},
            ],
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_returns_sorted_missing_students(self):
        scan_results = {
            "c1": {"student_id": "2", "association": {"status": "AUTO"}},
            "c2": {"student_id": "ANON_01", "association": {"status": "UNMATCHED"}},
            "c3": {"student_id": "", "association": {"status": "UNMATCHED"}},
            "c4": {"student_id": "3", "association": {"status": "QR"}},
        }
        missing = get_missing_students(scan_results, self.csv_path)
        self.assertEqual([s["id"] for s in missing], ["1", "4"])
        self.assertEqual([s["nom"] for s in missing], ["ALLAIN-MAZE", "DUVAL"])

    def test_all_present_returns_empty(self):
        scan_results = {f"c{i}": {"student_id": str(i)} for i in range(1, 5)}
        self.assertEqual(get_missing_students(scan_results, self.csv_path), [])

    def test_pronote_raw_csv_fallback(self):
        pronote_csv = os.path.join(self.tmpdir.name, "pronote.csv")
        with open(pronote_csv, "w", encoding="utf-8") as f:
            f.write("Élèves;Classe de rattachement\nDUPONT Jean;2nde7\nMARTIN Alice;2nde7\n")
        missing = get_missing_students({"c1": {"student_id": "1", "association": {"status": "AUTO"}}}, pronote_csv)
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["nom"], "MARTIN")
        self.assertEqual(missing[0]["prenom"], "Alice")


if __name__ == "__main__":
    unittest.main()
