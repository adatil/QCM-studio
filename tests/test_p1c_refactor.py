#!/usr/bin/env python3
"""Tests du lot P1c : pipeline de correction sans Tk, CLI d'IA communes, helpers CSV."""

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import ai_cli, session_store  # noqa: E402
from core import correction_pipeline as cp
from utils import csv_helper as ch  # noqa: E402


# ---------------------------------------------------------------------------
# Outils
# ---------------------------------------------------------------------------
def _page_jpeg():
    img = np.full((600, 500, 3), 245, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    return enc


def _box(qid, rid, correct, checked):
    return {
        "copy": 1, "page": 1, "qid": qid, "rid": rid, "is_multi": 0,
        "correct": 1 if correct else 0, "fill": 0.5 if checked else 0.0,
        "status": "CHECKED" if checked else "UNCHECKED", "is_checked": checked,
        "bbox": (40 + 60 * rid, 100, 47, 47),
    }


class FakeEngine:
    """Remplace OMREngine : renvoie des résultats de scan préfabriqués."""

    scan_results = {}
    orphans = []
    duplicates = []

    def __init__(self, layout_csv, paper_format="A4"):
        self.layout_csv = layout_csv
        self.paper_format = paper_format
        self.boxes = [b for c in self.scan_results.values() for b in c.get("boxes", [])]
        self.short_zones = []
        self.last_orphan_pages = list(self.orphans)
        self.last_duplicate_pages = list(self.duplicates)

    def process_pdf(self, scan_pdf_path, already_seen_pages=None):
        seen = set(already_seen_pages or ())
        return {
            cid: data for cid, data in self.scan_results.items()
            if not any((cid, p) in seen for p in data.get("pages_unwarped", {}))
        }


def _short(qid="s1"):
    """Réponse courte au format produit par OMREngine.read_short_answers."""
    return {"copy": 1, "page": 1, "qid": qid, "status": "PENDING", "is_blank": False,
            "bbox": (20, 300, 300, 80), "crop_png": None}


def _make_eval(root):
    ev = os.path.join(root, "evaluations", "c1", "2026-12-01_maths")
    for sub in ("scans", "copies_corrigees", "exports"):
        os.makedirs(os.path.join(ev, sub))
    with open(os.path.join(ev, "students.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "nom", "prenom"])
        w.writerow(["1", "DUPONT", "Jean"])
        w.writerow(["2", "MARTIN", "Léa"])
    with open(os.path.join(ev, "layout.csv"), "w", encoding="utf-8") as f:
        f.write("copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n")
    from core.evaluation_manager import get_evaluation_paths
    return {"dir": ev, "classe": "c1", "paths": get_evaluation_paths(ev)}


def _copy(student_id, checked_correct=True):
    return {
        "student_id": student_id,
        "exam": "E",
        "pages_unwarped": {1: _page_jpeg()},
        "boxes": [_box("q1", 1, True, checked_correct), _box("q1", 2, False, not checked_correct)],
        "short_answers": [],
        "name_crop": None,
    }


# ---------------------------------------------------------------------------
# core/correction_pipeline.py
# ---------------------------------------------------------------------------
class TestPipelineHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_saved_short_grades_only_validated(self):
        scan = {1: {"short_answers": [{"qid": "s1", "status": "PENDING"}, {"qid": "s2", "status": "PENDING"}]}}
        saved = {"1": {
            "s1": {"status": "VALIDATED", "is_correct": True, "points": None, "ai_latex": "2"},
            "s2": {"status": "AUTO_CORRECT", "is_correct": True},
        }}
        self.assertEqual(cp.apply_saved_short_grades(scan, saved), 1)
        s1, s2 = scan[1]["short_answers"]
        self.assertEqual((s1["status"], s1["points"], s1["ai_latex"]), ("VALIDATED", 1.0, "2"))
        self.assertEqual(s2["status"], "PENDING")

    def test_name_associations_round_trip_and_unmatched_removal(self):
        path = os.path.join(self.root, "name_associations.json")
        scan = {
            1: {"student_id": "7", "association": {"status": "MANUAL", "confidence": 100}},
            2: {"student_id": "3", "association": {"status": "QR"}},  # QR : jamais persisté
        }
        cp.save_name_associations(path, scan)
        self.assertEqual(set(cp.load_saved_name_associations(path)), {"1"})
        cp.save_name_associations(path, {1: {"student_id": "", "association": {"status": "UNMATCHED"}}})
        self.assertEqual(cp.load_saved_name_associations(path), {})

    def test_name_associations_fallback_on_session(self):
        ev = os.path.join(self.root, "ev")
        os.makedirs(ev)
        session_store.save_session(ev, {"scan_results": {
            4: {"student_id": "9", "association": {"status": "AUTO", "confidence": 95.0}, "name_crop": None},
        }, "all_scores": {}})
        saved = cp.load_saved_name_associations(os.path.join(ev, "absent.json"), ev)
        self.assertEqual(saved["4"]["student_id"], "9")
        scan = {4: {"student_id": "ANON-4"}, 5: {"student_id": "2"}}
        self.assertEqual(cp.restore_saved_name_associations(scan, saved), 1)
        self.assertEqual(scan[4]["student_id"], "9")

    def test_save_short_grades_merges(self):
        path = os.path.join(self.root, "sg.json")
        cp.save_short_grades(path, {1: {"short_answers": [{"qid": "s1", "status": "VALIDATED", "is_correct": True}]}})
        cp.save_short_grades(path, {2: {"short_answers": [{"qid": "s1", "status": "DOUBT"}]}})
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(set(data), {"1", "2"})
        self.assertEqual(data["1"]["s1"]["points"], 1.0)
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_no_tkinter_dependency(self):
        with open(cp.__file__, encoding="utf-8") as f:
            self.assertNotIn("tkinter", f.read())


class TestRunFullCorrection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.ev = _make_eval(self.root)
        self.status = []
        FakeEngine.orphans = []
        FakeEngine.duplicates = []

    def tearDown(self):
        self.tmp.cleanup()

    def _ctx(self, **kw):
        base = dict(
            base_dir=self.root,
            layout_csv=self.ev["paths"]["layout"],
            active_eval=self.ev,
            scoring_mode="mz1",
            short_ai_choice=("manual", ""),
            class_name="c1",
            on_status=self.status.append,
        )
        base.update(kw)
        return cp.CorrectionContext(**base)

    def test_full_pipeline_scores_annotates_and_exports(self):
        FakeEngine.scan_results = {1: _copy("1", True), 2: _copy("2", False)}
        with patch.object(cp, "OMREngine", FakeEngine), redirect_stdout(io.StringIO()):
            res = cp.run_full_correction(self._ctx(), "scan.pdf")
        self.assertEqual(res["all_scores"][1]["total_points"], 1.0)
        self.assertEqual(res["all_scores"][2]["total_points"], 0.0)
        self.assertEqual(res["ai_warnings"], [])
        self.assertEqual(self.status, [])  # aucune copie anonyme -> pas d'OCR des noms
        for cid in (1, 2):
            self.assertTrue(os.path.exists(os.path.join(
                self.ev["paths"]["copies_dir"], f"copie_{cid}_corrige.pdf")))
        self.assertTrue(os.path.exists(self.ev["paths"]["pronote_csv"]))
        self.assertEqual(res["stats"], cp.Grader(scoring_mode="mz1").compute_class_statistics(res["all_scores"]))
        self.assertTrue(res["stats"])

    def test_anonymous_copy_uses_local_name_ocr_with_fallback(self):
        FakeEngine.scan_results = {1: _copy("", True)}
        calls = []

        def fake_associate(copies, csv_path, **kw):
            calls.append(kw)
            if kw.get("use_ai_fallback"):
                raise RuntimeError("ollama indisponible")
            for c in copies.values():
                c["student_id"] = "2"
                c["association"] = {"status": "AUTO", "confidence": 80.0}

        with patch.object(cp, "OMREngine", FakeEngine), \
                patch.object(cp, "associate_copies", side_effect=fake_associate), \
                redirect_stdout(io.StringIO()):
            res = cp.run_full_correction(self._ctx(use_name_ai=True), "scan.pdf")
        # RGPD : toujours le moteur local, puis repli sans IA
        self.assertEqual((calls[0]["ai_engine"], calls[0]["agy_model"]), cp.NAME_AI_ENGINE)
        self.assertFalse(calls[1]["use_ai_fallback"])
        self.assertTrue(any("glm-ocr" in w for w in res["ai_warnings"]))
        self.assertEqual(res["scan_results"][1]["student_id"], "2")
        self.assertEqual(self.status, ["Reconnaissance des noms manuscrits (OCR + IA Vision)..."])
        with open(self.ev["paths"]["name_associations"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["1"]["student_id"], "2")

    def test_short_answer_precorrection_receives_progress_callback(self):
        copy = _copy("1", True)
        copy["short_answers"] = [_short()]
        FakeEngine.scan_results = {1: copy}
        progress = []

        def fake_grade(scan, ak, engine, agy_model, on_progress, skip_validated):
            on_progress(1, 1, "s1")
            scan[1]["short_answers"][0].update(status="AUTO_CORRECT", is_correct=True)
            return ["avertissement IA"]

        ctx = self._ctx(short_ai_choice=("agy", "m"), on_ai_progress=lambda *a: progress.append(a))
        with patch.object(cp, "OMREngine", FakeEngine), \
                patch.object(cp, "grade_evaluation_short_answers", side_effect=fake_grade), \
                redirect_stdout(io.StringIO()):
            res = cp.run_full_correction(ctx, "scan.pdf")
        self.assertEqual(progress, [(1, 1, "s1")])
        self.assertEqual(res["ai_warnings"], ["avertissement IA"])
        with open(self.ev["paths"]["short_grades"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["1"]["s1"]["status"], "AUTO_CORRECT")

    def test_manual_mode_never_calls_ai(self):
        copy = _copy("1", True)
        copy["short_answers"] = [_short()]
        FakeEngine.scan_results = {1: copy}
        with patch.object(cp, "OMREngine", FakeEngine), \
                patch.object(cp, "grade_evaluation_short_answers") as grade, \
                redirect_stdout(io.StringIO()):
            cp.run_full_correction(self._ctx(short_ai_choice=("manual", "")), "scan.pdf")
        grade.assert_not_called()

    def test_no_copies_raises(self):
        FakeEngine.scan_results = {}
        with patch.object(cp, "OMREngine", FakeEngine):
            with self.assertRaises(cp.NoCopiesDetected):
                cp.run_full_correction(self._ctx(), "scan.pdf")

    def test_incremental_scan_merges_and_reports_empty(self):
        FakeEngine.scan_results = {1: _copy("1", True)}
        with patch.object(cp, "OMREngine", FakeEngine), redirect_stdout(io.StringIO()):
            first = cp.run_full_correction(self._ctx(), "scan.pdf")
            # Même scan : tout est déjà vu -> résultat vide
            empty = cp.run_incremental_scan(self._ctx(), "scan.pdf", first["scan_results"], [],
                                            first["all_scores"], first["answer_key"])
            self.assertEqual(empty, {"empty": True, "duplicates": 0})
            # Nouvelle copie 2
            FakeEngine.scan_results = {1: _copy("1", True), 2: _copy("2", False)}
            merged = cp.run_incremental_scan(self._ctx(), "scan2.pdf", first["scan_results"], [],
                                             first["all_scores"], first["answer_key"])
        self.assertEqual(merged["summary"]["added"], 1)
        self.assertEqual(set(merged["all_scores"]), {1, 2})


# ---------------------------------------------------------------------------
# core/ai_cli.py
# ---------------------------------------------------------------------------
def _completed(code=0, out="", err=""):
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)


class TestAiCli(unittest.TestCase):
    def setUp(self):
        p1 = patch.object(ai_cli, "cli_available", return_value=True)
        p1.start()
        self.addCleanup(p1.stop)

    def test_agy_never_bypasses_permissions(self):
        with patch.object(ai_cli.subprocess, "run", return_value=_completed(0, "ok")) as run:
            self.assertEqual(ai_cli.run_agy("p", model="m", read_dirs=("/tmp",)), "ok")
        cmd = run.call_args.args[0]
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertIn("--sandbox", cmd)
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], "/tmp")

    def test_claude_without_read_dirs_has_no_tools(self):
        with patch.object(ai_cli.subprocess, "run", return_value=_completed(0, "```latex\nX\n```")) as run:
            out = ai_cli.run_claude("prompt", strip_fences=True)
        self.assertEqual(out, "X")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[-2:], ["--tools", ""])
        self.assertEqual(run.call_args.kwargs["input"], "prompt")

    def test_claude_with_read_dirs_only_read_tool(self):
        with patch.object(ai_cli.subprocess, "run", return_value=_completed(0, "r")) as run:
            ai_cli.run_claude("prompt-secret-123", read_dirs=("/data/tmp",))
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1], "Read")
        self.assertEqual(run.call_args.kwargs["cwd"], "/data/tmp")
        # Prompt via stdin, jamais en argument (visible dans `ps`)
        self.assertNotIn("prompt-secret-123", cmd)
        self.assertEqual(run.call_args.kwargs["input"], "prompt-secret-123")

    def test_errors_and_timeout(self):
        with patch.object(ai_cli.subprocess, "run", return_value=_completed(1, "", "boom")):
            with self.assertRaises(ai_cli.AICliError) as cm:
                ai_cli.run_claude("p")
        self.assertEqual(cm.exception.returncode, 1)
        with patch.object(ai_cli.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            with self.assertRaises(ai_cli.AICliTimeout):
                ai_cli.run_agy("p", model="m")
        with patch.object(ai_cli.subprocess, "run", return_value=_completed(0, "  ", "")):
            with self.assertRaises(ai_cli.AICliError):
                ai_cli.run_agy("p", model="m")

    def test_fallback_rules(self):
        self.assertTrue(ai_cli.should_fallback_to_agy(ai_cli.AICliTimeout("t")))
        self.assertTrue(ai_cli.should_fallback_to_agy(ai_cli.AICliError("x", returncode=1)))
        self.assertTrue(ai_cli.should_fallback_to_agy(RuntimeError("Rate limit reached")))
        self.assertFalse(ai_cli.should_fallback_to_agy(ai_cli.AICliError("invalid", returncode=2)))

    def test_run_with_fallback(self):
        status = []
        with patch.object(ai_cli, "run_claude", side_effect=ai_cli.AICliError("x", returncode=1)), \
                patch.object(ai_cli, "run_agy", return_value="agy-out"):
            out, label = ai_cli.run_with_fallback("p", agy_model="m", on_status=status.append)
        self.assertEqual(out, "agy-out")
        self.assertIn("Secours auto", label)
        self.assertEqual(len(status), 1)
        with patch.object(ai_cli, "run_claude", side_effect=ai_cli.AICliError("bad", returncode=2)), \
                patch.object(ai_cli, "run_agy") as agy:
            with self.assertRaises(ai_cli.AICliError):
                ai_cli.run_with_fallback("p", agy_model="m")
            agy.assert_not_called()

    def test_callers_delegate_to_ai_cli(self):
        from core import ai_service, short_answer_grader

        with patch.object(ai_cli, "run_with_fallback", return_value=("out", "lbl")) as rwf:
            self.assertEqual(short_answer_grader._run_vision_cli("p", "/tmp/x", engine="claude"), ("out", "lbl"))
            self.assertEqual(rwf.call_args.kwargs["read_dirs"], ("/tmp/x",))
            ai_service.run_unified_ai_generation("p", engine="agy", agy_model="m")
            self.assertTrue(rwf.call_args.kwargs["strip_fences"])
        self.assertIs(ai_service.get_claude_cli_path, ai_cli.get_claude_cli_path)
        self.assertIs(short_answer_grader.get_agy_cli_path, ai_cli.get_agy_cli_path)

    def test_dead_cloud_function_removed(self):
        from core import name_recognizer

        self.assertFalse(hasattr(name_recognizer, "ocr_claude_vision"))


# ---------------------------------------------------------------------------
# utils/csv_helper.py (helpers factorisés)
# ---------------------------------------------------------------------------
class TestCsvHelpers(unittest.TestCase):
    def test_normalizers_and_aliases(self):
        from core import grader, name_recognizer

        self.assertEqual(ch.normalize_text("  Élodie-Marie  d'ARC "), "elodie marie d arc")
        self.assertEqual(ch.norm_student_key("LE GOFF Anaïs"), ("anais", "goff", "le"))
        self.assertEqual(ch.normalize_key("Anaïs LE GOFF"), ch.normalize_key("le goff, ANAIS"))
        self.assertEqual(ch.normalize_key("Æby Søren"), "sørenæby")  # lettres Unicode conservées, mots triés
        self.assertIs(name_recognizer.normalize_text, ch.normalize_text)
        self.assertEqual(grader._norm_student_key("Zoé ABC"), ch.norm_student_key("Zoé ABC"))

    def test_split_full_name_styles(self):
        self.assertEqual(ch.split_full_name("DUPONT DE LA Tour Jean-Marc"), ("DUPONT DE LA", "Tour Jean-Marc"))
        self.assertEqual(ch.split_full_name("DUPONT"), ("INCONNU", "DUPONT"))
        self.assertEqual(ch.split_full_name("DUPONT", style="display"), ("DUPONT", ""))
        self.assertEqual(ch.split_full_name("DUPONT 2 Jean"), ("DUPONT 2", "Jean"))
        self.assertEqual(ch.split_full_name("DUPONT 2 Jean", style="display"), ("DUPONT", "2 Jean"))
        self.assertEqual(ch.split_full_name('"  "'), ("", ""))

    def test_find_student_columns(self):
        cols = ch.find_student_columns(["id", "Nom de famille", "Prénom 1", "Classe", "x"])
        self.assertEqual((cols["id"], cols["nom"], cols["prenom"], cols["classe"]), (0, 1, 2, 3))
        cols = ch.find_student_columns(["Nom complet", "Né(e) le"], full_name_aware=True)
        self.assertEqual((cols["nom"], cols["full"]), (-1, 0))
        self.assertEqual(ch.find_student_columns(["Nom complet"])["nom"], 0)
        self.assertEqual(ch.find_student_columns(["Nom", "Nom"], first_match=True)["nom"], 0)
        self.assertEqual(ch.find_student_columns(["Nom", "Nom"])["nom"], 1)

    def test_read_csv_rows_encodings(self):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "c.csv")
            with open(p, "w", encoding="cp1252", newline="") as f:
                f.write("Nom;Prénom\r\nO’BRIEN;Zoé\r\n\r\n")
            header, rows, delim = ch.read_csv_rows(p)
            self.assertEqual((header, rows, delim), (["Nom", "Prénom"], [["O’BRIEN", "Zoé"]], ";"))
            self.assertEqual(ch.read_csv_rows(os.path.join(td, "absent.csv")), ([], [], ";"))

    def test_readers_share_the_same_parsing(self):
        from core.grader import _read_students_csv
        from core.name_recognizer import load_students

        with tempfile.TemporaryDirectory() as td:
            amc = os.path.join(td, "students.csv")
            with open(amc, "w", encoding="utf-8") as f:
                f.write("id,nom,prenom\n3,DUPONT,Jean\n")
            raw = os.path.join(td, "raw.csv")
            with open(raw, "w", encoding="utf-8") as f:
                f.write("Élèves;Classe\nDUPONT Jean;2A\n")
            self.assertEqual(load_students(amc)[0]["norm_prenom"], "jean")
            self.assertEqual(load_students(raw), [])  # format AMC strict
            st = _read_students_csv(raw)[0]
            self.assertEqual((st["nom"], st["prenom"], st["classe"], st["id"]), ("DUPONT", "Jean", "2A", "1"))
            from core.classes import parse_students_from_csv

            studs, meta = parse_students_from_csv(raw)
            self.assertEqual((studs[0]["nom"], meta["sep"]), ("DUPONT", ";"))


if __name__ == "__main__":
    unittest.main()
