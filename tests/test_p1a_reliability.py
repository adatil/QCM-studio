#!/usr/bin/env python3
"""Tests du lot P1a : notation QCM, clean_csv robuste, lecture optique des cases,
linter ciblé, écriture atomique et sauvegarde avant suppression de classe."""

import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import unittest

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.evaluation_manager import atomic_write_text  # noqa: E402
from core.grader import Grader  # noqa: E402
from core.omr_engine import BOX_SIZE_PX, OMREngine  # noqa: E402
from utils.csv_helper import clean_csv, detect_delimiter  # noqa: E402
from utils.linter import resolve_lint_target, run_linter  # noqa: E402


def _box(correct, checked, multi=0, status=None):
    return {
        "qid": "q1",
        "is_multi": multi,
        "correct": 1 if correct else 0,
        "is_checked": checked,
        "status": status or ("CHECKED" if checked else "UNCHECKED"),
    }


class TestScoreQcmQuestion(unittest.TestCase):
    score = staticmethod(Grader.score_qcm_question)

    def test_mz1_all_or_nothing(self):
        perfect = [_box(True, True), _box(False, False), _box(False, False)]
        self.assertEqual(self.score(perfect, "mz1"), (1.0, 1.0))
        wrong = [_box(True, False), _box(False, True), _box(False, False)]
        self.assertEqual(self.score(wrong, "mz1"), (0.0, 1.0))
        empty = [_box(True, False), _box(False, False)]
        self.assertEqual(self.score(empty, "mz1"), (0.0, 1.0))

    def test_mz1_multi_partial_gets_zero(self):
        partial = [_box(True, True, 1), _box(True, False, 1), _box(False, False, 1)]
        self.assertEqual(self.score(partial, "mz1"), (0.0, 1.0))
        full = [_box(True, True, 1), _box(True, True, 1), _box(False, False, 1)]
        self.assertEqual(self.score(full, "mz1"), (1.0, 1.0))

    def test_standard_single_penalty(self):
        self.assertEqual(self.score([_box(True, True), _box(False, False)], "standard"), (1.0, 1.0))
        self.assertEqual(self.score([_box(True, False), _box(False, True)], "standard"), (-0.5, 1.0))
        self.assertEqual(self.score([_box(True, False), _box(False, False)], "standard"), (0.0, 1.0))
        # Deux cases cochées en simple = pénalité
        self.assertEqual(self.score([_box(True, True), _box(False, True)], "standard"), (-0.5, 1.0))

    def test_proportional_multi(self):
        boxes = [_box(True, True, 1), _box(True, False, 1), _box(False, False, 1)]
        self.assertEqual(self.score(boxes, "proportional"), (0.5, 1.0))
        boxes = [_box(True, True, 1), _box(True, False, 1), _box(False, True, 1)]
        self.assertEqual(self.score(boxes, "proportional"), (0.25, 1.0))
        boxes = [_box(True, False, 1), _box(False, True, 1), _box(False, True, 1)]
        self.assertEqual(self.score(boxes, "proportional"), (0.0, 1.0))  # plancher à 0

    def test_relevant_ambiguous_only_when_score_can_change(self):
        # Doute sur la bonne réponse : peut changer la note -> pertinent
        boxes = [_box(True, False, status="AMBIGUOUS"), _box(False, False)]
        self.assertEqual(len(Grader.get_relevant_ambiguous_boxes(boxes, "mz1")), 1)
        # Doute sur une mauvaise réponse alors qu'une autre mauvaise est cochée : 0 dans tous les cas
        boxes = [_box(True, False), _box(False, True), _box(False, False, status="AMBIGUOUS")]
        self.assertEqual(Grader.get_relevant_ambiguous_boxes(boxes, "mz1"), [])


def _quiet(fn, *a, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **kw)


class TestCleanCsvRobustness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "classe.csv")
        self.amc = os.path.join(self.tmp.name, "classe_amc.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, text):
        with open(self.src, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def _rows(self):
        with open(self.amc, encoding="utf-8") as f:
            return [(r["id"], r["nom"], r["prenom"]) for r in csv.DictReader(f)]

    def test_detect_delimiter_never_raises(self):
        self.assertEqual(detect_delimiter("Élèves"), ";")          # 1 colonne : csv.Error -> défaut
        self.assertEqual(detect_delimiter("Nom;Prénom;Classe"), ";")
        self.assertEqual(detect_delimiter("id,nom,prenom"), ",")
        self.assertEqual(detect_delimiter("Nom\tPrénom"), "\t")
        self.assertEqual(detect_delimiter(""), ";")

    def test_sniffer_error_is_caught(self):
        # Cet en-tête fait lever csv.Error au Sniffer standard
        with self.assertRaises(csv.Error):
            csv.Sniffer().sniff("Élèves", delimiters=";,\t|")
        self._write("Élèves\nDUPONT Jean\nMARTIN-DURAND Marie Claire\n")
        _quiet(clean_csv, self.src, self.amc)
        self.assertEqual(
            self._rows(),
            [("1", "DUPONT", "Jean"), ("2", "MARTIN-DURAND", "Marie Claire")],
        )

    def test_single_column_pronote_format(self):
        self._write("Élèves;Né(e) le\nDUPONT Jean;01/01/2010\nLEROY Léa;02/02/2010\n")
        _quiet(clean_csv, self.src, self.amc)
        self.assertEqual(self._rows(), [("1", "DUPONT", "Jean"), ("2", "LEROY", "Léa")])

    def test_split_columns_and_empty_rows(self):
        self._write("Nom;Prénom\nDUPONT;Jean\n;\n\nLEROY;Léa\n")
        _quiet(clean_csv, self.src, self.amc)
        self.assertEqual(self._rows(), [("1", "DUPONT", "Jean"), ("2", "LEROY", "Léa")])


class TestReadCheckboxes(unittest.TestCase):
    """Lecture des cases sur une page A4 synthétique (300 dpi) construite en mémoire."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        layout = os.path.join(self.tmp.name, "layout.csv")
        rows = [
            # copy;page;qid;rid;is_multi;correct;x_sp;y_sp  (colonne gauche, y décroissant)
            (1, 1, "q1", 1, 0, 1, 5_000_000, 40_000_000),
            (1, 1, "q1", 2, 0, 0, 5_000_000, 38_000_000),
            (1, 1, "q1", 3, 0, 0, 5_000_000, 36_000_000),
        ]
        with open(layout, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["copy", "page", "qid", "rid", "is_multi", "correct", "x_sp", "y_sp"])
            w.writerows(rows)
        self.engine = OMREngine(layout)
        self.page = np.full((3508, 2480, 3), 245, dtype=np.uint8)  # papier légèrement gris

    def tearDown(self):
        self.tmp.cleanup()

    def _bbox_by_rid(self):
        return {b["rid"]: b["bbox"] for b in self.engine.read_checkboxes(self.page, 1, 1)}

    def _fill(self, bbox, ratio):
        x, y, w, h = bbox
        m = 8
        inner_w = w - 2 * m
        cv2.rectangle(self.page, (x, y), (x + w - 1, y + h - 1), (60, 60, 60), 2)  # contour imprimé
        fill_h = int((h - 2 * m) * ratio)
        if fill_h > 0:
            cv2.rectangle(self.page, (x + m, y + m), (x + m + inner_w - 1, y + m + fill_h - 1), (20, 20, 20), -1)

    def test_blank_page_all_unchecked(self):
        res = self.engine.read_checkboxes(self.page, 1, 1)
        self.assertEqual(len(res), 3)
        self.assertTrue(all(b["status"] == "UNCHECKED" and not b["is_checked"] for b in res))
        self.assertTrue(all(b["bbox"][2] == BOX_SIZE_PX for b in res))

    def test_checked_ambiguous_unchecked(self):
        bboxes = self._bbox_by_rid()
        self._fill(bboxes[1], 0.8)    # bien noircie -> CHECKED
        self._fill(bboxes[2], 0.10)   # trait léger -> AMBIGUOUS (0.07 <= fill < 0.14)
        self._fill(bboxes[3], 0.0)    # contour seul -> UNCHECKED
        by_rid = {b["rid"]: b for b in self.engine.read_checkboxes(self.page, 1, 1)}
        self.assertEqual(by_rid[1]["status"], "CHECKED")
        self.assertTrue(by_rid[1]["is_checked"])
        self.assertEqual(by_rid[2]["status"], "AMBIGUOUS")
        self.assertFalse(by_rid[2]["is_checked"])
        self.assertEqual(by_rid[3]["status"], "UNCHECKED")
        # Chaîne complète : lecture -> notation
        self.assertEqual(Grader.score_qcm_question(list(by_rid.values()), "mz1"), (1.0, 1.0))

    def test_box_outside_image_is_ambiguous(self):
        small = np.full((500, 500, 3), 245, dtype=np.uint8)
        res = self.engine.read_checkboxes(small, 1, 1)
        self.assertTrue(all(b["status"] == "AMBIGUOUS" for b in res))

    def test_other_page_returns_nothing(self):
        self.assertEqual(self.engine.read_checkboxes(self.page, 1, 2), [])


class TestScopedLinter(unittest.TestCase):
    def test_resolve_target(self):
        root = os.path.join("src", "questions")
        self.assertEqual(resolve_lint_target(root), root)
        self.assertEqual(resolve_lint_target(root, level="2nde"), os.path.join(root, "2nde"))
        self.assertEqual(
            resolve_lint_target(root, level="2nde", subject="snt"), os.path.join(root, "2nde", "snt")
        )
        self.assertEqual(resolve_lint_target(root, path="x.tex", level="2nde"), "x.tex")
        with self.assertRaises(ValueError):
            resolve_lint_target(root, subject="snt")

    def test_error_in_other_subject_does_not_block_target(self):
        with tempfile.TemporaryDirectory() as td:
            good = os.path.join(td, "2nde", "snt")
            bad = os.path.join(td, "1ere", "nsi")
            os.makedirs(good)
            os.makedirs(bad)
            with open(os.path.join(good, "snt-web.tex"), "w", encoding="utf-8") as f:
                f.write(
                    "\\element{snt-web}{\n  \\begin{question}{snt-web-1}\n    Q ?\n"
                    "    \\begin{reponses}\n      \\bonne{A}\n      \\mauvaise{B}\n"
                    "    \\end{reponses}\n  \\end{question}}\n"
                )
            with open(os.path.join(bad, "nsi-x.tex"), "w", encoding="utf-8") as f:
                f.write("\\element{mauvais-nom}{\n  \\begin{question}{a}\n  \\end{question}}\n")
            self.assertEqual(_quiet(run_linter, good), 0)
            self.assertEqual(_quiet(run_linter, bad), 1)
            self.assertEqual(_quiet(run_linter, td), 1)          # global : l'erreur est vue
            self.assertEqual(_quiet(run_linter, os.path.join(td, "absent")), 1)


class TestAtomicWriteAndBackups(unittest.TestCase):
    def test_atomic_write_text(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "layout.csv")
            atomic_write_text(p, "a;b\n1;2\n")
            atomic_write_text(p, "a;b\n1;2\n3;4\n")
            with open(p, encoding="utf-8") as f:
                self.assertEqual(f.read(), "a;b\n1;2\n3;4\n")
            self.assertEqual(os.listdir(td), ["layout.csv"])  # aucun fichier temporaire résiduel

    def test_backup_class_files(self):
        from core.classes import backup_class_files

        with tempfile.TemporaryDirectory() as td:
            data = os.path.join(td, "data")
            os.makedirs(data)
            for suffix in (".csv", "_amc.csv", "_amc_pronote.csv"):
                with open(os.path.join(data, f"c1{suffix}"), "w", encoding="utf-8") as f:
                    f.write(f"contenu{suffix}")
            bdir = backup_class_files(td, "c1", {"level": "2nde", "subject": "snt"})
            self.assertTrue(bdir.startswith(os.path.join(td, "scratch", "backups", "deleted_classes")))
            self.assertEqual(
                sorted(os.listdir(bdir)),
                ["c1.csv", "c1_amc.csv", "c1_amc_pronote.csv", "classes_meta_entry.json"],
            )
            with open(os.path.join(bdir, "classes_meta_entry.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"c1": {"level": "2nde", "subject": "snt"}})
            # Rien à sauvegarder -> None
            self.assertIsNone(backup_class_files(td, "inconnue", None))


if __name__ == "__main__":
    unittest.main()
