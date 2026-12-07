#!/usr/bin/env python3
"""Tests du lot P0 de l'audit : parseur SymPy durci et ID élèves stables."""

import csv
import os
import sys
import tempfile
import time
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.short_answer_grader import (  # noqa: E402
    _is_safe_sympy_input,
    _sympy_parse_with_timeout,
    _to_sympy_expr,
    check_math_equivalence,
)
from utils.csv_helper import clean_csv  # noqa: E402


class TestSympyHardening(unittest.TestCase):
    def test_attribute_access_blocked(self):
        for payload in ("().__class__", "x.__class__.__name__", "x.real", "(1).bit_length()"):
            self.assertIsNone(_to_sympy_expr(payload), payload)

    def test_power_tower_blocked_fast(self):
        t0 = time.time()
        self.assertIsNone(_to_sympy_expr("9^{9^{9}}"))
        self.assertIsNone(_to_sympy_expr("2^{3}^{2}"))
        self.assertLess(time.time() - t0, 1.0)

    def test_exponent_limit(self):
        self.assertIsNone(_to_sympy_expr("2^{51}"))
        self.assertIsNone(_to_sympy_expr("x^{100}"))
        self.assertEqual(int(_to_sympy_expr("2^{10}")), 1024)

    def test_length_limit(self):
        self.assertIsNone(_to_sympy_expr("1+" * 40 + "1"))
        self.assertFalse(_is_safe_sympy_input("1" * 61))

    def test_legit_expressions_still_work(self):
        self.assertIsNotNone(_to_sympy_expr("\\frac{3}{4}"))
        self.assertIsNotNone(_to_sympy_expr("2x+1"))
        self.assertIsNotNone(_to_sympy_expr("0,5"))
        self.assertIsNotNone(_to_sympy_expr("\\sqrt{2}"))
        self.assertIsNotNone(_to_sympy_expr("(x+1)(x-1)"))
        self.assertEqual(check_math_equivalence("\\frac{1}{2}", "0,5")[0], "MATCH")

    def test_timeout_kills_worker(self):
        # Contourne volontairement la validation pour vérifier le délai maximal.
        t0 = time.time()
        self.assertIsNone(_sympy_parse_with_timeout("9**(9**9)", timeout=1.5))
        self.assertLess(time.time() - t0, 10.0)
        # Le processus est recréé pour les appels suivants
        self.assertEqual(int(_to_sympy_expr("2^{3}")), 8)


def _write(path, lines):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(lines) + "\n")


def _read_ids(amc_path):
    with open(amc_path, "r", encoding="utf-8") as f:
        return {(r["nom"], r["prenom"]): int(r["id"]) for r in csv.DictReader(f)}


class TestStableStudentIds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "classe.csv")
        self.amc = os.path.join(self.tmp.name, "classe_amc.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_import_sequential(self):
        _write(self.src, ["Nom;Prénom", "ALPHA;Anna", "BRAVO;Ben", "CHARLIE;Chloé"])
        clean_csv(self.src, self.amc)
        self.assertEqual(
            _read_ids(self.amc),
            {("ALPHA", "Anna"): 1, ("BRAVO", "Ben"): 2, ("CHARLIE", "Chloé"): 3},
        )

    def test_reimport_keeps_ids_and_new_student_gets_max_plus_one(self):
        _write(self.src, ["Nom;Prénom", "ALPHA;Anna", "BRAVO;Ben", "CHARLIE;Chloé"])
        clean_csv(self.src, self.amc)
        # Nouvel export : un élève inséré au milieu, un élève parti, ordre changé
        _write(self.src, ["Nom;Prénom", "AARON;Zoé", "CHARLIE;Chloé", "ALPHA;Anna"])
        clean_csv(self.src, self.amc)
        ids = _read_ids(self.amc)
        self.assertEqual(ids[("ALPHA", "Anna")], 1)
        self.assertEqual(ids[("CHARLIE", "Chloé")], 3)
        self.assertEqual(ids[("AARON", "Zoé")], 4)

    def test_explicit_id_column_survives_rename(self):
        _write(self.src, ["Nom;Prénom;id", "ALPHA;Anna;7", "BRAVO;Ben;2"])
        clean_csv(self.src, self.amc)
        # Correction d'orthographe : l'ID explicite est conservé
        _write(self.src, ["Nom;Prénom;id", "ALPHA;Annabelle;7", "BRAVO;Ben;2", "DELTA;Dan;"])
        clean_csv(self.src, self.amc)
        ids = _read_ids(self.amc)
        self.assertEqual(ids[("ALPHA", "Annabelle")], 7)
        self.assertEqual(ids[("BRAVO", "Ben")], 2)
        self.assertEqual(ids[("DELTA", "Dan")], 8)

    def test_duplicate_explicit_ids_are_reassigned(self):
        _write(self.src, ["Nom;Prénom;id", "ALPHA;Anna;1", "BRAVO;Ben;1"])
        clean_csv(self.src, self.amc)
        ids = _read_ids(self.amc)
        self.assertEqual(sorted(ids.values()), [1, 2])

    def test_source_columns_do_not_overwrite_generated(self):
        # Réimport d'un fichier déjà au format AMC : id/nom/prenom ne sont pas écrasés
        _write(self.src, ["id,nom,prenom", "5,ALPHA,Anna", "9,BRAVO,Ben"])
        clean_csv(self.src, self.amc)
        ids = _read_ids(self.amc)
        self.assertEqual(ids, {("ALPHA", "Anna"): 5, ("BRAVO", "Ben"): 9})


if __name__ == "__main__":
    unittest.main()
