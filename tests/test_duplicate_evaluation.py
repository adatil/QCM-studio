import json
import os
import tempfile
import unittest

from core.evaluation_manager import (
    inspect_evaluation_reuse_compatibility,
    duplicate_evaluation_to_class,
)


class TestDuplicateEvaluationToClass(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name
        self.data_dir = os.path.join(self.base_dir, "data")
        self.src_eval = os.path.join(self.base_dir, "evaluations", "gpe1", "2026-11-30_automatismes")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.src_eval, "scans"), exist_ok=True)
        os.makedirs(os.path.join(self.src_eval, "copies_corrigees"), exist_ok=True)

        # Classes
        with open(os.path.join(self.data_dir, "gpe2_amc.csv"), "w", encoding="utf-8") as f:
            f.write("id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Léo\n")
        with open(os.path.join(self.data_dir, "big_amc.csv"), "w", encoding="utf-8") as f:
            f.write("id,nom,prenom\n1,A,A\n2,B,B\n3,C,C\n4,D,D\n")

        # Source evaluation artifacts
        with open(os.path.join(self.src_eval, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"classe": "gpe1", "subject": "automatismes", "name": "2026-11-30_automatismes", "seed": 123}, f)
        with open(os.path.join(self.src_eval, "layout.csv"), "w", encoding="utf-8") as f:
            f.write("copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n1;1;q1;0;2;1;100;200\n2;2;q1;0;2;1;100;200\n3;3;q1;0;2;1;100;200\n")
        with open(os.path.join(self.src_eval, "source.tex"), "w", encoding="utf-8") as f:
            f.write("\\providecommand{\\anonymousmode}{1}\n\\begin{document}\\end{document}\n")
        with open(os.path.join(self.src_eval, "answer_key.json"), "w", encoding="utf-8") as f:
            json.dump({"q1": {"expected_latex": "25%", "accepted_variants": [{"latex": "25", "points": 1.0}]}}, f)
        with open(os.path.join(self.src_eval, "sujet_gpe1_automatismes.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 dummy")
        with open(os.path.join(self.src_eval, "sujet_gpe1_automatismes_2parPage.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 dummy 2up")
        # Scan & grades qui NE doivent PAS être copiés
        with open(os.path.join(self.src_eval, "scans", "scan1.pdf"), "wb") as f:
            f.write(b"%PDF-scan")
        with open(os.path.join(self.src_eval, "short_answers_grades.json"), "w", encoding="utf-8") as f:
            f.write("{}")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_duplicate_copies_subject_and_accepted_variants_only(self):
        res = duplicate_evaluation_to_class(self.base_dir, self.src_eval, "gpe2")
        dst = res["eval_dir"]

        self.assertEqual(res["classe"], "gpe2")
        self.assertEqual(res["compatibility"]["warnings"], [])
        self.assertTrue(os.path.exists(os.path.join(dst, "layout.csv")))
        self.assertTrue(os.path.exists(os.path.join(dst, "sujet_gpe2_automatismes.pdf")))
        self.assertTrue(os.path.exists(os.path.join(dst, "sujet_gpe2_automatismes_2parPage.pdf")))
        self.assertTrue(os.path.exists(os.path.join(dst, "students.csv")))

        # Vérifie que students.csv est bien celui de gpe2
        with open(os.path.join(dst, "students.csv"), encoding="utf-8") as f:
            st_txt = f.read()
        self.assertIn("DUPONT,Alice", st_txt)

        # Vérifie que accepted_variants est préservé
        with open(os.path.join(dst, "answer_key.json"), encoding="utf-8") as f:
            ak = json.load(f)
        self.assertEqual(ak["q1"]["accepted_variants"], [{"latex": "25", "points": 1.0}])

        # Vérifie que scans et notes source ne sont PAS copiés
        self.assertEqual(os.listdir(os.path.join(dst, "scans")), [])
        self.assertFalse(os.path.exists(os.path.join(dst, "short_answers_grades.json")))

        # Vérifie meta.json
        with open(os.path.join(dst, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["classe"], "gpe2")
        self.assertEqual(meta["cloned_from"], "gpe1/2026-11-30_automatismes")

    def test_compatibility_warns_when_target_larger_or_non_anonymous(self):
        compat_big = inspect_evaluation_reuse_compatibility(self.base_dir, self.src_eval, "big")
        self.assertTrue(compat_big["is_anonymous"])
        self.assertEqual(compat_big["source_copies"], 3)
        self.assertEqual(compat_big["target_students"], 4)
        self.assertTrue(any("compte 4" in w for w in compat_big["warnings"]))

        with open(os.path.join(self.src_eval, "source.tex"), "w", encoding="utf-8") as f:
            f.write("\\providecommand{\\anonymousmode}{0}\n")
        compat_nom = inspect_evaluation_reuse_compatibility(self.base_dir, self.src_eval, "gpe2")
        self.assertFalse(compat_nom["is_anonymous"])
        self.assertTrue(any("nominatif" in w for w in compat_nom["warnings"]))

    def test_duplicate_auto_suffixes_when_name_exists(self):
        res1 = duplicate_evaluation_to_class(self.base_dir, self.src_eval, "gpe2")
        res2 = duplicate_evaluation_to_class(self.base_dir, self.src_eval, "gpe2")
        self.assertNotEqual(res1["eval_dir"], res2["eval_dir"])
        self.assertTrue(res2["name"].endswith("_v2"))


if __name__ == "__main__":
    unittest.main()
