#!/usr/bin/env python3
"""Tests de core/session_store.py (lot P1b) : sessions JSON versionnées + pages/ + scores.json."""

import csv
import io
import json
import os
import pickle
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import session_store as ss  # noqa: E402


def _jpeg(seed, size=(60, 80)):
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, size=(*size, 3), dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    return enc


def _png(seed):
    img = np.full((20, 40), seed % 255, dtype=np.uint8)
    ok, enc = cv2.imencode(".png", img)
    assert ok
    return enc


def _make_eval_dir(root, name="2026-11-30_maths"):
    ev = os.path.join(root, "evaluations", "seconde7", name)
    os.makedirs(os.path.join(ev, "scans"))
    with open(os.path.join(ev, "scans", "scan.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 fake")
    with open(os.path.join(ev, "layout.csv"), "w", encoding="utf-8") as f:
        f.write("copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n")
    return ev


def _make_payload(ev):
    """Payload au format historique, avec les mêmes types que les vraies sessions."""
    return {
        "version": 1,
        "scan_pdf": os.path.join(ev, "scans", "scan.pdf"),
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
        "scan_results": {
            1: {
                "student_id": "3",
                "exam": "E1",
                "pages_unwarped": {1: _jpeg(1), 2: _jpeg(2)},
                "boxes": [
                    {"qid": "q1", "rid": 1, "fill": np.float64(0.42), "status": "CHECKED",
                     "is_checked": True, "bbox": (10, 20, 47, 47)},
                ],
                "short_answers": [
                    {"qid": "s1", "crop_png": _png(7), "bbox": (1, 2, 3, 4),
                     "status": "VALIDATED", "is_correct": True, "confidence": float("nan")},
                ],
                "name_crop": _png(3),
                "association": {"status": "AUTO", "candidates": [("3", {"score": 91.0})]},
            },
            2: {
                "student_id": "",
                "pages_unwarped": {1: _jpeg(1)},  # même image que copie 1 page 1 (dédupliquée)
                "boxes": [],
                "short_answers": [],
                "name_crop": None,
            },
        },
        "orphan_pages": [{"scan_page_idx": 5, "reason": "QR code illisible",
                          "image_jpg": _jpeg(9), "has_markers": True}],
        "all_scores": {
            1: {"student_id": "3", "grade": 15.0, "grade_max": 20.0, "note_20": 15.0,
                "total_points": 3.0, "total_possible": 4.0, "is_complete": True,
                "questions": {"auto-calc-01": {"points": 1.0, "max": 1.0, "is_correct": True}}},
        },
        "stats": {"mean": 15.0, "question_success_rates": {"auto-calc-01": 100.0}},
        "answer_key": {"auto-calc-01": {"theme": "calcul", "constraints": {}}},
        "active_correction_paths": {
            "dir": ev,
            "layout": os.path.join(ev, "layout.csv"),
            "students": os.path.join(ev, "students.csv"),
            "outside": "/opt/ailleurs/fichier.csv",
        },
        "tags": {"a", "b"},
    }


def _assert_deep_equal(tc, a, b, path="root"):
    if isinstance(a, np.ndarray):
        tc.assertIsInstance(b, np.ndarray, path)
        tc.assertEqual(a.dtype, b.dtype, path)
        tc.assertTrue(np.array_equal(a, b), path)
        return
    # Les scalaires NumPy deviennent des scalaires Python en JSON (valeur identique)
    if isinstance(a, np.generic):
        a = a.item()
    if isinstance(b, np.generic):
        b = b.item()
    tc.assertEqual(type(a), type(b), f"{path}: {type(a)} != {type(b)}")
    if isinstance(a, dict):
        tc.assertEqual(set(a), set(b), path)
        for k in a:
            _assert_deep_equal(tc, a[k], b[k], f"{path}.{k}")
    elif isinstance(a, (list, tuple)):
        tc.assertEqual(len(a), len(b), path)
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            _assert_deep_equal(tc, x, y, f"{path}[{i}]")
    elif isinstance(a, float) and a != a:
        tc.assertTrue(b != b, path)  # NaN
    else:
        tc.assertEqual(a, b, path)


class SessionStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.ev = _make_eval_dir(self.root)

    def tearDown(self):
        self.tmp.cleanup()


class TestRoundTrip(SessionStoreTestCase):
    def test_full_round_trip_with_jpeg_blobs(self):
        payload = _make_payload(self.ev)
        stats = ss.save_session(self.ev, payload)
        # 2 JPEG pages distinctes (1 dédupliquée) + crop PNG + nom PNG + orpheline JPEG
        self.assertEqual(stats["written"], 5)

        loaded, source = ss.load_session(self.ev)
        self.assertEqual(source, "json")
        for key in ("scan_results", "orphan_pages", "all_scores", "stats", "answer_key",
                    "scoring_mode", "grade_scale", "scan_pdf", "active_correction_paths", "tags"):
            _assert_deep_equal(self, payload[key], loaded[key], key)
        # Les images décodées restent exploitables par OpenCV
        img = cv2.imdecode(loaded["scan_results"][1]["pages_unwarped"][1], cv2.IMREAD_COLOR)
        self.assertEqual(img.shape, (60, 80, 3))
        self.assertTrue(loaded["scan_results"][1]["pages_unwarped"][1].flags.writeable)

    def test_layout_and_schema(self):
        ss.save_session(self.ev, _make_payload(self.ev))
        with open(ss.session_json_path(self.ev), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["schema_version"], ss.SCHEMA_VERSION)
        raw = json.dumps(doc)
        self.assertNotIn("\\u00ff\\u00d8", raw)  # aucun binaire dans le JSON
        pages = os.listdir(ss.pages_dir_path(self.ev))
        self.assertTrue(all(n.endswith((".jpg", ".png")) for n in pages), pages)
        self.assertEqual(sum(n.endswith(".jpg") for n in pages), 3)
        # Pas de fichier temporaire résiduel
        self.assertFalse([n for n in os.listdir(self.ev) if n.startswith(".tmp_")])
        # Chemins internes stockés en relatif
        self.assertEqual(doc["session"]["scan_pdf"], {"__path__": "scans/scan.pdf", "base": "eval"})
        self.assertEqual(
            doc["session"]["active_correction_paths"]["outside"],
            {"__path__": "/opt/ailleurs/fichier.csv", "base": "abs"},
        )

    def test_unsupported_schema_or_corruption_raises(self):
        ss.save_session(self.ev, _make_payload(self.ev))
        path = ss.session_json_path(self.ev)
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        doc["schema_version"] = 999
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        with self.assertRaises(ss.SessionStoreError):
            ss.load_session(self.ev)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{tronqué")
        with self.assertRaises(ss.SessionStoreError):
            ss.load_session(self.ev)

    def test_missing_blob_raises(self):
        ss.save_session(self.ev, _make_payload(self.ev))
        pdir = ss.pages_dir_path(self.ev)
        os.remove(os.path.join(pdir, sorted(os.listdir(pdir))[0]))
        with self.assertRaises(ss.SessionStoreError):
            ss.load_session(self.ev)

    def test_unknown_type_is_rejected(self):
        payload = _make_payload(self.ev)
        payload["bad"] = object()
        with self.assertRaises(TypeError):
            ss.save_session(self.ev, payload)

    def test_no_session(self):
        self.assertFalse(ss.has_session(self.ev))
        self.assertEqual(ss.load_session(self.ev), (None, None))
        self.assertIsNone(ss.load_scores(self.ev))


class TestNoRewriteOfExistingJpeg(SessionStoreTestCase):
    def test_incremental_save_does_not_rewrite_images(self):
        payload = _make_payload(self.ev)
        ss.save_session(self.ev, payload)
        pdir = ss.pages_dir_path(self.ev)
        before = {n: os.stat(os.path.join(pdir, n)).st_mtime_ns for n in os.listdir(pdir)}

        time.sleep(0.02)
        # Sauvegarde incrémentale : une levée de doute ne change aucune image
        payload["scan_results"][1]["boxes"][0]["is_checked"] = False
        with patch.object(ss, "_atomic_write_bytes", wraps=ss._atomic_write_bytes) as spy:
            stats = ss.save_session(self.ev, payload)
        written_paths = [c.args[0] for c in spy.call_args_list]
        self.assertEqual(stats["written"], 0)
        self.assertEqual(stats["reused"], 6)
        self.assertFalse([p for p in written_paths if os.sep + ss.PAGES_DIR + os.sep in p])
        self.assertEqual(
            {n: os.stat(os.path.join(pdir, n)).st_mtime_ns for n in os.listdir(pdir)}, before
        )
        loaded, _ = ss.load_session(self.ev)
        self.assertFalse(loaded["scan_results"][1]["boxes"][0]["is_checked"])

    def test_new_page_written_and_unreferenced_pruned(self):
        payload = _make_payload(self.ev)
        ss.save_session(self.ev, payload)
        payload["orphan_pages"] = []  # orpheline rattachée/supprimée
        payload["scan_results"][2]["pages_unwarped"][2] = _jpeg(42)  # nouvelle page
        stats = ss.save_session(self.ev, payload)
        self.assertEqual(stats["written"], 1)
        self.assertEqual(stats["pruned"], 1)
        loaded, _ = ss.load_session(self.ev)
        self.assertEqual(loaded["orphan_pages"], [])
        self.assertIn(2, loaded["scan_results"][2]["pages_unwarped"])


class TestScoresJsonAndTracker(SessionStoreTestCase):
    def test_scores_json_is_light(self):
        ss.save_session(self.ev, _make_payload(self.ev))
        size_scores = os.path.getsize(ss.scores_json_path(self.ev))
        self.assertLess(size_scores, 4096)
        with open(ss.scores_json_path(self.ev), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["schema_version"], ss.SCHEMA_VERSION)
        self.assertNotIn("scan_results", doc)
        self.assertNotIn("__blob__", json.dumps(doc))
        store = ss.load_scores(self.ev)
        self.assertEqual(store["source"], "scores_json")
        self.assertEqual(store["all_scores"][1]["grade"], 15.0)  # clés entières restaurées

    def test_load_scores_fallbacks(self):
        ss.save_session(self.ev, _make_payload(self.ev))
        os.remove(ss.scores_json_path(self.ev))
        store = ss.load_scores(self.ev)
        self.assertEqual(store["source"], "json")
        self.assertEqual(store["all_scores"][1]["note_20"], 15.0)

    def _setup_tracker_env(self):
        base = self.root
        with open(os.path.join(self.ev, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"classe": "seconde7", "subject": "maths", "level": "2nde",
                       "name": os.path.basename(self.ev), "date": "2026-11-30"}, f)
        with open(os.path.join(self.ev, "students.csv"), "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["id", "nom", "prenom"])
            w.writerow(["3", "DUPONT", "Jean"])
            w.writerow(["4", "MARTIN", "Léa"])
        with open(os.path.join(self.ev, "answer_key.json"), "w", encoding="utf-8") as f:
            json.dump({"auto-calc-01": {"theme": "calcul"}}, f)
        return base

    def test_tracker_reads_scores_json_without_loading_session(self):
        from core import student_tracker

        base = self._setup_tracker_env()
        ss.save_session(self.ev, _make_payload(self.ev))
        with patch.object(ss, "load_session", side_effect=AssertionError("session complète lue")), \
                patch.object(ss, "_load_legacy_pickle", side_effect=AssertionError("pickle lu")), \
                redirect_stdout(io.StringIO()):
            tracking = student_tracker.collect_class_tracking(base, "seconde7")
            skills = student_tracker.collect_class_skills_tracking(base, "seconde7")
        self.assertIsNotNone(tracking)
        flat = json.dumps(tracking, default=str)
        self.assertIn("DUPONT", flat)
        self.assertIn("15", flat)
        self.assertEqual(skills["student_ids"], ["3"])
        self.assertEqual(skills["matrix"].shape, (1, 1))
        self.assertEqual(float(skills["matrix"][0, 0]), 100.0)


class TestRenameResilience(SessionStoreTestCase):
    def test_rename_evaluation_keeps_session_valid(self):
        from core.evaluation_manager import rename_evaluation

        with open(os.path.join(self.ev, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"name": os.path.basename(self.ev)}, f)
        ss.save_session(self.ev, _make_payload(self.ev))
        new_dir = rename_evaluation(self.ev, "2026-11-30_maths_renommee")
        self.assertFalse(os.path.exists(self.ev))

        loaded, source = ss.load_session(new_dir)
        self.assertEqual(source, "json")
        self.assertEqual(loaded["scan_pdf"], os.path.join(new_dir, "scans", "scan.pdf"))
        self.assertTrue(os.path.exists(loaded["scan_pdf"]))
        self.assertEqual(loaded["active_correction_paths"]["dir"], new_dir)
        self.assertEqual(loaded["active_correction_paths"]["layout"], os.path.join(new_dir, "layout.csv"))
        self.assertEqual(loaded["active_correction_paths"]["outside"], "/opt/ailleurs/fichier.csv")
        self.assertEqual(len(loaded["scan_results"][1]["pages_unwarped"]), 2)

    def test_status_detects_new_session(self):
        from core.evaluation_manager import get_evaluation_paths, get_evaluation_status

        self.assertFalse(get_evaluation_status(self.ev)["has_session"])
        ss.save_session(self.ev, _make_payload(self.ev))
        self.assertTrue(get_evaluation_status(self.ev)["has_session"])
        paths = get_evaluation_paths(self.ev)
        self.assertEqual(paths["session_file"], os.path.join(self.ev, "session.json"))
        self.assertEqual(paths["legacy_session_file"], os.path.join(self.ev, "correction_session.pkl"))


class TestLegacyPickleFallback(SessionStoreTestCase):
    def _write_legacy(self, payload):
        path = ss.legacy_pickle_path(self.ev)
        with open(path, "wb") as f:
            pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
        return path

    def test_legacy_pickle_is_read_and_never_modified(self):
        payload = _make_payload(self.ev)
        path = self._write_legacy(payload)
        before = (os.path.getsize(path), os.stat(path).st_mtime_ns)

        self.assertTrue(ss.has_session(self.ev))
        loaded, source = ss.load_session(self.ev)
        self.assertEqual(source, "legacy_pickle")
        _assert_deep_equal(self, payload["scan_results"], loaded["scan_results"])
        store = ss.load_scores(self.ev)
        self.assertEqual(store["source"], "legacy_pickle")
        self.assertEqual(store["all_scores"][1]["grade"], 15.0)
        light, _ = ss.load_session(self.ev, with_blobs=False)
        self.assertIsNone(light["scan_results"][1]["pages_unwarped"][1])

        self.assertEqual((os.path.getsize(path), os.stat(path).st_mtime_ns), before)
        self.assertFalse(os.path.exists(ss.session_json_path(self.ev)))
        self.assertFalse(os.path.exists(ss.pages_dir_path(self.ev)))

    def test_legacy_absolute_paths_remapped_after_rename(self):
        from core.evaluation_manager import rename_evaluation

        self._write_legacy(_make_payload(self.ev))  # chemins absolus vers l'ancien nom
        new_dir = rename_evaluation(self.ev, "renommee")
        loaded, source = ss.load_session(new_dir)
        self.assertEqual(source, "legacy_pickle")
        self.assertEqual(loaded["scan_pdf"], os.path.join(new_dir, "scans", "scan.pdf"))
        self.assertEqual(loaded["active_correction_paths"]["layout"], os.path.join(new_dir, "layout.csv"))

    def test_json_takes_priority_and_save_keeps_legacy(self):
        legacy = _make_payload(self.ev)
        legacy["scoring_mode"] = "standard"
        path = self._write_legacy(legacy)
        mtime = os.stat(path).st_mtime_ns
        ss.save_session(self.ev, _make_payload(self.ev))  # migration au fil de l'eau
        loaded, source = ss.load_session(self.ev)
        self.assertEqual(source, "json")
        self.assertEqual(loaded["scoring_mode"], "mz1")
        self.assertEqual(os.stat(path).st_mtime_ns, mtime)  # ancien fichier intact

    def test_corrupted_legacy_pickle(self):
        with open(ss.legacy_pickle_path(self.ev), "wb") as f:
            f.write(b"pas un pickle")
        with self.assertRaises(ss.SessionStoreError):
            ss.load_session(self.ev)
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(ss.load_scores(self.ev))


class TestPathHelpers(unittest.TestCase):
    def test_encode_decode_path(self):
        ev = os.path.join(os.sep, "x", "eval")
        enc = ss.encode_path(os.path.join(ev, "scans", "a.pdf"), ev)
        self.assertEqual(enc, {"__path__": "scans/a.pdf", "base": "eval"})
        self.assertEqual(ss.decode_path(enc, "/y/new"), os.path.join("/y/new", "scans", "a.pdf"))
        self.assertEqual(ss.decode_path(ss.encode_path(ev, ev), "/y/new"), "/y/new")
        # Un dossier voisin au nom préfixé n'est pas « dedans »
        enc2 = ss.encode_path(os.path.join(os.sep, "x", "eval_bis", "a.pdf"), ev)
        self.assertEqual(enc2["base"], "abs")


if __name__ == "__main__":
    unittest.main()
