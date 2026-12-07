import json
import os
import tempfile
import unittest

from core.classes import get_classes_meta, merge_classes, parse_students_from_csv


class TestMergeClasses(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name
        self.data_dir = os.path.join(self.base_dir, "data")
        os.makedirs(self.data_dir, exist_ok=True)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_csv(self, name, content):
        path = os.path.join(self.data_dir, f"{name}.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        return path

    def test_merge_preserves_pronote_columns_sorts_and_deduplicates(self):
        header = "Élèves;Né(e) le;Classe\n"
        self._write_csv(
            "g1",
            header
            + "ZOLA Émile;02/04/2010;1G1\n"
            + "DUPONT Alice;10/05/2010;1G1\n",
        )
        self._write_csv(
            "g2",
            header
            + "BERNARD Léo;12/06/2010;1G2\n"
            + "DUPONT Alice;10/05/2010;1G1\n",  # doublon
        )
        with open(os.path.join(self.data_dir, "classes_meta.json"), "w", encoding="utf-8") as f:
            json.dump({"g1": {"level": "1ere", "subject": "maths"}}, f)

        res = merge_classes(self.base_dir, ["g1", "g2"], "g_all")

        self.assertEqual(res["target"], "g_all")
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["duplicates_removed"], 1)
        self.assertTrue(res["preserved_pronote_columns"])
        self.assertEqual(res["level"], "1ere")
        self.assertEqual(res["subject"], "maths")

        # Fichiers générés
        self.assertTrue(os.path.exists(os.path.join(self.data_dir, "g_all.csv")))
        self.assertTrue(os.path.exists(os.path.join(self.data_dir, "g_all_amc.csv")))
        self.assertTrue(os.path.exists(os.path.join(self.data_dir, "g_all_amc_pronote.csv")))

        students, meta = parse_students_from_csv(os.path.join(self.data_dir, "g_all.csv"))
        self.assertEqual(meta["header"], ["Élèves", "Né(e) le", "Classe"])
        self.assertEqual([(s["nom"], s["prenom"]) for s in students], [
            ("BERNARD", "Léo"),
            ("DUPONT", "Alice"),
            ("ZOLA", "Émile"),
        ])

    def test_merge_different_headers_fallback_and_delete_sources(self):
        self._write_csv("a", "Nom;Prénom\nMARTIN;Chloé\n")
        self._write_csv("b", "Élèves;Sexe;Classe\nADAM Noah;Masculin;1G4\n")

        res = merge_classes(self.base_dir, ["a", "b"], "ab", delete_sources=True)

        self.assertFalse(res["preserved_pronote_columns"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["deleted_sources"], ["a", "b"])
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, "a.csv")))
        self.assertFalse(os.path.exists(os.path.join(self.data_dir, "b.csv")))

        students, meta = parse_students_from_csv(os.path.join(self.data_dir, "ab.csv"))
        self.assertEqual(meta["header"], ["Nom", "Prénom"])
        self.assertEqual([(s["nom"], s["prenom"]) for s in students], [
            ("ADAM", "Noah"),
            ("MARTIN", "Chloé"),
        ])

        cls_meta = get_classes_meta(self.base_dir)
        self.assertIn("ab", cls_meta)
        self.assertNotIn("a", cls_meta)
        self.assertNotIn("b", cls_meta)

    def test_merge_validation_errors(self):
        self._write_csv("c1", "Nom;Prénom\nA;B\n")
        self._write_csv("c2", "Nom;Prénom\nC;D\n")

        with self.assertRaises(ValueError):
            merge_classes(self.base_dir, ["c1"], "out")

        merge_classes(self.base_dir, ["c1", "c2"], "out")
        with self.assertRaises(FileExistsError):
            merge_classes(self.base_dir, ["c1", "c2"], "out", overwrite=False)


if __name__ == "__main__":
    unittest.main()
