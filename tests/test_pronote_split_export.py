import csv
import os
import tempfile
import unittest

from core.grader import Grader, detect_matching_subgroups, export_pronote_split


def _read_pronote_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, delimiter=";"))


class TestPronoteSplitExport(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name
        self.data_dir = os.path.join(self.base_dir, "data")
        self.out_dir = os.path.join(self.base_dir, "exports")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.out_dir, exist_ok=True)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_file(self, rel_path, content, encoding="utf-8-sig"):
        full_path = os.path.join(self.base_dir, rel_path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding=encoding, newline="") as f:
            f.write(content)
        return full_path

    def _create_merged_fixture(self):
        # Groupe 1 : 3 élèves (1G1 et 1G5)
        g1 = self._write_file(
            "data/maths-specif1.csv",
            "Élèves;Sexe;Classe\n"
            "ALLAIN-MAZE Loucas;Masculin;1G1\n"
            "BÉGOC Zazie;Féminin;1G1\n"
            "ANTHONIOZ Claire;Féminin;1G5\n",
        )
        # Groupe 2 : 2 élèves (1G3 et 1G4)
        g2 = self._write_file(
            "data/maths-specif2.csv",
            "Élèves;Sexe;Classe\n"
            "BELEC MAINGANT Kemo;Masculin;1G4\n"
            "BOURGOIN Augustin;Masculin;1G3\n",
        )
        # Classe non liée
        self._write_file(
            "data/seconde5.csv",
            "Élèves;Sexe;Classe\n"
            "DUPONT Jean;Masculin;2ND5\n"
            "MARTIN Léa;Féminin;2ND5\n",
        )
        # Classe fusionnée (brut + _amc.csv + _amc_pronote.csv)
        merged_raw = self._write_file(
            "data/maths-specif.csv",
            "Élèves;Sexe;Classe\n"
            "ALLAIN-MAZE Loucas;Masculin;1G1\n"
            "ANTHONIOZ Claire;Féminin;1G5\n"
            "BÉGOC Zazie;Féminin;1G1\n"
            "BELEC MAINGANT Kemo;Masculin;1G4\n"
            "BOURGOIN Augustin;Masculin;1G3\n",
        )
        merged_amc = self._write_file(
            "data/maths-specif_amc.csv",
            "id,nom,prenom\n"
            "1,ALLAIN-MAZE,Loucas\n"
            "2,ANTHONIOZ,Claire\n"
            "3,BÉGOC,Zazie\n"
            "4,BELEC MAINGANT,Kemo\n"
            "5,BOURGOIN,Augustin\n",
        )
        merged_pronote = self._write_file(
            "data/maths-specif_amc_pronote.csv",
            "id,nom,prenom,Élèves,Sexe,Classe\n"
            "1,ALLAIN-MAZE,Loucas,ALLAIN-MAZE Loucas,Masculin,1G1\n"
            "2,ANTHONIOZ,Claire,ANTHONIOZ Claire,Féminin,1G5\n"
            "3,BÉGOC,Zazie,BÉGOC Zazie,Féminin,1G1\n"
            "4,BELEC MAINGANT,Kemo,BELEC MAINGANT Kemo,Masculin,1G4\n"
            "5,BOURGOIN,Augustin,BOURGOIN Augustin,Masculin,1G3\n",
        )
        # Fichiers dérivés _amc / _pronote des sous-groupes (doivent être ignorés par detect_matching_subgroups)
        self._write_file(
            "data/maths-specif1_amc.csv",
            "id,nom,prenom\n1,ALLAIN-MAZE,Loucas\n2,BÉGOC,Zazie\n3,ANTHONIOZ,Claire\n",
        )
        self._write_file(
            "data/maths-specif1_amc_pronote.csv",
            "id,nom,prenom,Classe\n1,ALLAIN-MAZE,Loucas,1G1\n2,BÉGOC,Zazie,1G1\n3,ANTHONIOZ,Claire,1G5\n",
        )
        return {
            "g1": g1,
            "g2": g2,
            "merged_raw": merged_raw,
            "merged_amc": merged_amc,
            "merged_pronote": merged_pronote,
        }

    def test_detect_matching_subgroups_basic_and_threshold(self):
        fx = self._create_merged_fixture()
        # Ajouter un groupe avec 50% de recouvrement (< 80%) : doit être ignoré
        self._write_file(
            "data/partial_group.csv",
            "Élèves;Classe\n"
            "ALLAIN-MAZE Loucas;1G1\n"
            "INCONNU Paul;1G9\n",
        )
        # Ajouter un groupe avec 80% exact (4 sur 5) : doit être détecté
        self._write_file(
            "data/overlap_80.csv",
            "Élèves;Classe\n"
            "ALLAIN-MAZE Loucas;1G1\n"
            "ANTHONIOZ Claire;1G5\n"
            "BÉGOC Zazie;1G1\n"
            "BELEC MAINGANT Kemo;1G4\n",
        )

        found = detect_matching_subgroups(self.base_dir, "maths-specif")
        self.assertEqual(sorted(found.keys()), ["maths-specif1", "maths-specif2", "overlap_80"])
        self.assertEqual(found["maths-specif1"], fx["g1"])
        self.assertEqual(found["maths-specif2"], fx["g2"])

        # Un sous-groupe ne doit pas détecter la classe fusionnée (superset) comme sous-groupe
        sub_of_g1 = detect_matching_subgroups(self.base_dir, "maths-specif1")
        self.assertEqual(sub_of_g1, {})

        # Classe inexistante
        self.assertEqual(detect_matching_subgroups(self.base_dir, "inexistante"), {})

    def test_detect_matching_subgroups_on_real_repo_data(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if not os.path.exists(os.path.join(repo_root, "data", "maths-specif.csv")):
            self.skipTest("data/maths-specif.csv absent")
        found = detect_matching_subgroups(repo_root, "maths-specif")
        self.assertIn("maths-specif1", found)
        self.assertIn("maths-specif2", found)
        self.assertEqual(len(found), 2)

    def test_export_split_by_classe_format_absents_dedup_and_unassigned(self):
        self._write_file(
            "data/mix_amc_pronote.csv",
            "id,nom,prenom,Classe\n"
            "1,ALLAIN-MAZE,Loucas,1G1\n"
            "2,BÉGOC,Zazie,1G1\n"
            "3,BELEC MAINGANT,Kemo,1G4\n"
            "4,SANSCLASSE,Tom,\n",
        )
        pronote_csv = os.path.join(self.data_dir, "mix_amc_pronote.csv")

        results = {
            # Doublon pour élève 1 : copie 10 incomplète puis copie 11 complète -> copie 11 prioritaire
            10: {"student_id": "1", "grade": 10.0, "grade_max": 20.0, "is_complete": False},
            11: {"student_id": "1", "grade": 16.5, "grade_max": 20.0, "is_complete": True},
            # Élève 3 incomplet
            12: {"student_id": "3", "grade": 12.0, "grade_max": 20.0, "is_complete": False},
            # Copie non associée
            13: {"student_id": "UNMATCHED", "grade": 8.0, "grade_max": 20.0, "is_complete": True},
        }

        grader = Grader(grade_scale=20)
        res = grader.export_pronote_split(
            results,
            self.out_dir,
            students_pronote_csv=pronote_csv,
            split_by="classe",
            base_filename="notes_pronote",
        )

        self.assertEqual(res["mode"], "classe")
        # 1 élève sans Classe (id=4) + 1 copie UNMATCHED (copy 13) = 2
        self.assertEqual(res["unassigned_count"], 2)
        self.assertEqual(grader.last_pronote_unmatched, [13])

        by_label = {f["label"]: f for f in res["files"]}
        self.assertEqual(sorted(by_label.keys()), ["1G1", "1G4"])
        self.assertEqual(os.path.basename(by_label["1G1"]["path"]), "notes_pronote_1G1.csv")
        self.assertEqual(os.path.basename(by_label["1G4"]["path"]), "notes_pronote_1G4.csv")
        self.assertEqual(by_label["1G1"]["count"], 2)
        self.assertEqual(by_label["1G1"]["scored_count"], 1)
        self.assertEqual(by_label["1G1"]["absent_count"], 1)

        rows_1g1 = _read_pronote_csv(by_label["1G1"]["path"])
        self.assertEqual(rows_1g1[0], ["ID", "Nom", "Prénom", "Note", "Barème", "Remarque"])
        self.assertEqual(rows_1g1[1], ["1", "ALLAIN-MAZE", "Loucas", "16,5", "20", ""])
        self.assertEqual(rows_1g1[2], ["2", "BÉGOC", "Zazie", "Abs", "20", ""])

        rows_1g4 = _read_pronote_csv(by_label["1G4"]["path"])
        self.assertEqual(rows_1g4[1], ["3", "BELEC MAINGANT", "Kemo", "12", "20", "Incomplète"])

    def test_export_split_by_groups_explicit_and_auto(self):
        fx = self._create_merged_fixture()
        results = {
            1: {"student_id": "1", "grade": 15.0, "grade_max": 20.0, "is_complete": True},
            2: {"student_id": "2", "grade": 18.25, "grade_max": 20.0, "is_complete": True},
            # id=3 (BÉGOC Zazie) absent
            4: {"student_id": "4", "grade": 11.5, "grade_max": 20.0, "is_complete": True},
            5: {"student_id": "5", "grade": 14.0, "grade_max": 20.0, "is_complete": True},
        }

        # Mode auto infère base_dir + class_name="maths-specif" depuis students_pronote_csv dans data/
        res_auto = export_pronote_split(
            results,
            self.out_dir,
            students_pronote_csv=fx["merged_pronote"],
            split_by="auto",
            base_filename="notes_pronote.csv",  # vérifie le nettoyage du suffixe .csv
        )

        self.assertEqual(res_auto["mode"], "groups")
        self.assertEqual(res_auto["unassigned_count"], 0)
        by_label = {f["label"]: f for f in res_auto["files"]}
        self.assertEqual(sorted(by_label.keys()), ["maths-specif1", "maths-specif2"])
        self.assertEqual(os.path.basename(by_label["maths-specif1"]["path"]), "notes_pronote_maths-specif1.csv")
        self.assertEqual(os.path.basename(by_label["maths-specif2"]["path"]), "notes_pronote_maths-specif2.csv")
        self.assertEqual(by_label["maths-specif1"]["count"], 3)
        self.assertEqual(by_label["maths-specif2"]["count"], 2)

        rows_g1 = _read_pronote_csv(by_label["maths-specif1"]["path"])
        # 1 header + 2 présents + 1 absent
        self.assertEqual(len(rows_g1), 4)
        notes_g1 = {r[1]: r[3] for r in rows_g1[1:]}
        self.assertEqual(notes_g1["ALLAIN-MAZE"], "15")
        self.assertEqual(notes_g1["ANTHONIOZ"], "18,25")
        self.assertEqual(notes_g1["BÉGOC"], "Abs")

        rows_g2 = _read_pronote_csv(by_label["maths-specif2"]["path"])
        notes_g2 = {r[1]: r[3] for r in rows_g2[1:]}
        self.assertEqual(notes_g2["BELEC MAINGANT"], "11,5")
        self.assertEqual(notes_g2["BOURGOIN"], "14")

        # Mode groups explicite avec seulement g1 : les 2 élèves de g2 deviennent unassigned
        out_explicit = os.path.join(self.out_dir, "explicit")
        res_exp = export_pronote_split(
            results,
            out_explicit,
            students_pronote_csv=fx["merged_pronote"],
            split_by="groups",
            source_group_csvs={"grpA": fx["g1"]},
            base_filename="ds1",
        )
        self.assertEqual(res_exp["mode"], "groups")
        self.assertEqual(len(res_exp["files"]), 1)
        self.assertEqual(os.path.basename(res_exp["files"][0]["path"]), "ds1_grpA.csv")
        self.assertEqual(res_exp["unassigned_count"], 2)

    def test_export_split_auto_fallbacks_to_classe_and_single(self):
        # 1) Pas de sous-groupes, mais 2 classes distinctes -> fallback sur "classe"
        spe_csv = self._write_file(
            "data/1ereSpe1_amc_pronote.csv",
            "id,nom,prenom,Classe\n"
            "1,ALPHA,Alice,1G1\n"
            "2,BETA,Bob,1G2\n",
        )
        results = {
            1: {"student_id": "1", "grade": 14.0, "grade_max": 20.0, "is_complete": True},
            2: {"student_id": "2", "grade": 17.0, "grade_max": 20.0, "is_complete": True},
        }
        res_cls = export_pronote_split(
            results,
            os.path.join(self.out_dir, "spe"),
            students_pronote_csv=spe_csv,
            split_by="auto",
        )
        self.assertEqual(res_cls["mode"], "classe")
        self.assertEqual([f["label"] for f in res_cls["files"]], ["1G1", "1G2"])
        self.assertEqual(res_cls["unassigned_count"], 0)

        # 2) Ni sous-groupes ni colonne Classe -> fallback "single"
        simple_csv = self._write_file(
            "data/seconde5_amc.csv",
            "id,nom,prenom\n"
            "1,ALPHA,Alice\n"
            "2,BETA,Bob\n",
        )
        res_single = export_pronote_split(
            results,
            os.path.join(self.out_dir, "simple"),
            students_pronote_csv=simple_csv,
            split_by="auto",
        )
        self.assertEqual(res_single["mode"], "single")
        self.assertEqual(len(res_single["files"]), 1)
        self.assertEqual(os.path.basename(res_single["files"][0]["path"]), "notes_pronote.csv")
        self.assertEqual(res_single["files"][0]["count"], 2)

    def test_enriches_classe_when_given_amc_csv(self):
        fx = self._create_merged_fixture()
        results = {
            1: {"student_id": "1", "grade": 12.0, "grade_max": 20.0, "is_complete": True},
            4: {"student_id": "4", "grade": 19.0, "grade_max": 20.0, "is_complete": True},
        }
        # On passe _amc.csv (sans colonne Classe) en mode "classe" : enrichi depuis _amc_pronote.csv
        res = export_pronote_split(
            results,
            os.path.join(self.out_dir, "enriched"),
            students_pronote_csv=fx["merged_amc"],
            split_by="classe",
        )
        self.assertEqual(res["mode"], "classe")
        self.assertEqual([f["label"] for f in res["files"]], ["1G1", "1G3", "1G4", "1G5"])
        self.assertEqual(res["unassigned_count"], 0)

    def test_invalid_split_by_raises_value_error(self):
        with self.assertRaises(ValueError):
            export_pronote_split({}, self.out_dir, split_by="invalid_mode")

    def test_build_pronote_clipboard_column(self):
        from core.grader import Grader

        csv_path = self._write_file(
            "data/classe_clip.csv",
            "id,nom,prenom\n"
            "1,ALPHA,Alice\n"
            "2,BETA,Bob\n"
            "3,GAMMA,Chloe\n",
        )
        scores = {
            10: {"student_id": "1", "grade": 4.5, "grade_max": 5.0, "is_complete": True},
            11: {"student_id": "3", "grade": 3.0, "grade_max": 5.0, "is_complete": False},
        }
        res = Grader().build_pronote_clipboard_column(scores, csv_path)
        self.assertEqual(res["text"], "4,5\nAbs\n")
        self.assertEqual(res["total"], 3)
        self.assertEqual(res["present"], 1)
        self.assertEqual(res["absent"], 1)
        self.assertEqual(res["incomplete"], ["GAMMA Chloe"])
        self.assertEqual(res["first_label"], "ALPHA Alice (4,5)")
        self.assertEqual(res["last_label"], "GAMMA Chloe (vide)")


if __name__ == "__main__":
    unittest.main()
