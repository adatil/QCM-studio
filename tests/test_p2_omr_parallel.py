#!/usr/bin/env python3
"""Tests du lot P2 : OMR parallèle page par page et annulation par noircissement complet."""

import concurrent.futures
import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import pymupdf

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.grader import Grader  # noqa: E402
from core.omr_engine import (  # noqa: E402
    BOX_SIZE_PX,
    DPI,
    PAGE_H_PT,
    PAGE_H_PX,
    PAGE_W_PX,
    PAPER_SPECS,
    PARALLEL_MIN_PAGES,
    PT_TO_PX,
    SP_TO_PT,
    OMREngine,
)


def _quiet(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


def _box_coords_px(x_sp, y_sp):
    x_pt = x_sp / SP_TO_PT
    y_pt = y_sp / SP_TO_PT
    x_px = int(x_pt * PT_TO_PX)
    y_baseline_px = int((PAGE_H_PT - y_pt) * PT_TO_PX)
    y_px = y_baseline_px - int(2.75 / 25.4 * DPI)
    return x_px, y_px, BOX_SIZE_PX, BOX_SIZE_PX


def _draw_box_fill(page_bgr, bbox, ratio, ink=15):
    x, y, w, h = bbox
    m = 8
    inner_w = w - 2 * m
    inner_h = h - 2 * m
    cv2.rectangle(page_bgr, (x, y), (x + w - 1, y + h - 1), (60, 60, 60), 2)
    fill_h = int(round(inner_h * ratio))
    if fill_h > 0:
        cv2.rectangle(
            page_bgr,
            (x + m, y + m),
            (x + m + inner_w - 1, y + m + min(inner_h, fill_h) - 1),
            (ink, ink, ink),
            -1,
        )


def _draw_synthetic_scan_page(qr_payload, box_specs, fills_by_rid, include_markers=True):
    """Construit une page A4 synthétique à 300 DPI avec 4 mires rondes, un QR code et des cases."""
    img = np.full((PAGE_H_PX, PAGE_W_PX, 3), 248, dtype=np.uint8)

    if include_markers:
        spec = PAPER_SPECS["A4"]
        m_px = int(round(spec["marker_margin_mm"] / 25.4 * DPI))
        r_px = int(round(spec["marker_radius_mm"] / 25.4 * DPI))
        for cx, cy in (
            (m_px, m_px),
            (PAGE_W_PX - m_px, m_px),
            (PAGE_W_PX - m_px, PAGE_H_PX - m_px),
            (m_px, PAGE_H_PX - m_px),
        ):
            cv2.circle(img, (cx, cy), r_px, (10, 10, 10), -1)

    if qr_payload:
        encoder = cv2.QRCodeEncoder.create()
        qr_raw = encoder.encode(qr_payload)
        qr_scaled = cv2.resize(qr_raw, (320, 320), interpolation=cv2.INTER_NEAREST)
        qr_bgr = cv2.cvtColor(qr_scaled, cv2.COLOR_GRAY2BGR)
        # Placer dans le quart supérieur droit (en-tête lu en priorité par decode_qr)
        y0, x0 = 180, PAGE_W_PX - 560
        img[y0 : y0 + 320, x0 : x0 + 320] = qr_bgr

    for rid, x_sp, y_sp in box_specs:
        bbox = _box_coords_px(x_sp, y_sp)
        _draw_box_fill(img, bbox, fills_by_rid.get(rid, 0.0))

    return img


def _write_images_to_pdf(images_bgr, pdf_path):
    """Assemble des pages OpenCV BGR (300 DPI A4) dans un fichier PDF via PyMuPDF."""
    doc = pymupdf.open()
    page_w_pt = PAGE_W_PX * 72.0 / DPI
    page_h_pt = PAGE_H_PX * 72.0 / DPI
    try:
        for img_bgr in images_bgr:
            ok, encoded = cv2.imencode(".png", img_bgr)
            assert ok
            page = doc.new_page(width=page_w_pt, height=page_h_pt)
            page.insert_image(page.rect, stream=encoded.tobytes())
        doc.save(pdf_path)
    finally:
        doc.close()


class TestBlackoutCancel(unittest.TestCase):
    """Convention optionnelle « case entièrement noircie = annulée »."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.layout = os.path.join(self.tmp.name, "layout.csv")
        rows = [
            (1, 1, "q1", 1, 0, 1, 5_000_000, 40_000_000),
            (1, 1, "q1", 2, 0, 0, 5_000_000, 38_000_000),
            (1, 1, "q1", 3, 0, 0, 5_000_000, 36_000_000),
            (1, 1, "q1", 4, 0, 0, 5_000_000, 34_000_000),
        ]
        with open(self.layout, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["copy", "page", "qid", "rid", "is_multi", "correct", "x_sp", "y_sp"])
            writer.writerows(rows)
        self.page = np.full((PAGE_H_PX, PAGE_W_PX, 3), 245, dtype=np.uint8)

    def tearDown(self):
        self.tmp.cleanup()

    def _populate_boxes(self, engine, fills):
        bboxes = {b["rid"]: b["bbox"] for b in engine.read_checkboxes(self.page, 1, 1)}
        for rid, ratio in fills.items():
            _draw_box_fill(self.page, bboxes[rid], ratio)

    def test_default_disabled_keeps_full_blackout_as_checked(self):
        engine = OMREngine(self.layout)
        self.assertFalse(engine.allow_blackout_cancel)
        self._populate_boxes(engine, {1: 1.0, 2: 0.0, 3: 0.0, 4: 0.0})
        by_rid = {b["rid"]: b for b in engine.read_checkboxes(self.page, 1, 1)}
        self.assertEqual(by_rid[1]["status"], "CHECKED")
        self.assertTrue(by_rid[1]["is_checked"])
        self.assertGreaterEqual(by_rid[1]["dark_ratio"], 0.95)

    def test_blackout_cancel_marks_cancelled_and_unchecked(self):
        engine = OMREngine(self.layout, allow_blackout_cancel=True)
        self._populate_boxes(
            engine,
            {
                1: 0.55,  # cochée normalement -> CHECKED
                2: 1.00,  # entièrement noircie -> CANCELLED
                3: 0.10,  # trace légère -> AMBIGUOUS
                4: 0.00,  # vide -> UNCHECKED
            },
        )
        by_rid = {b["rid"]: b for b in engine.read_checkboxes(self.page, 1, 1)}
        self.assertEqual(by_rid[1]["status"], "CHECKED")
        self.assertTrue(by_rid[1]["is_checked"])
        self.assertEqual(by_rid[2]["status"], "CANCELLED")
        self.assertFalse(by_rid[2]["is_checked"])
        self.assertEqual(by_rid[3]["status"], "AMBIGUOUS")
        self.assertFalse(by_rid[3]["is_checked"])
        self.assertEqual(by_rid[4]["status"], "UNCHECKED")
        self.assertFalse(by_rid[4]["is_checked"])

    def test_cancelled_box_scored_as_unchecked_and_not_ambiguous(self):
        engine = OMREngine(self.layout, allow_blackout_cancel=True)
        # L'élève a coché la mauvaise réponse (rid=2), l'a entièrement noircie pour l'annuler,
        # puis a coché la bonne réponse (rid=1).
        self._populate_boxes(engine, {1: 0.55, 2: 1.00, 3: 0.0, 4: 0.0})
        boxes = engine.read_checkboxes(self.page, 1, 1)
        self.assertEqual(Grader.score_qcm_question(boxes, "mz1"), (1.0, 1.0))
        self.assertEqual(Grader.score_qcm_question(boxes, "standard"), (1.0, 1.0))
        self.assertEqual(Grader.get_relevant_ambiguous_boxes(boxes, "mz1"), [])

    def test_per_call_override_and_custom_threshold(self):
        engine = OMREngine(self.layout, allow_blackout_cancel=False)
        self._populate_boxes(engine, {1: 0.80, 2: 0.45, 3: 0.0, 4: 0.0})
        res = engine.read_checkboxes(
            self.page, 1, 1, allow_blackout_cancel=True, blackout_cancel_threshold=0.75
        )
        by_rid = {b["rid"]: b for b in res}
        self.assertEqual(by_rid[1]["status"], "CANCELLED")
        self.assertFalse(by_rid[1]["is_checked"])
        self.assertEqual(by_rid[2]["status"], "CHECKED")
        self.assertTrue(by_rid[2]["is_checked"])


class TestParallelProcessPdf(unittest.TestCase):
    """Parallélisation page par page de process_pdf avec ordre strict et repli séquentiel."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.layout_path = os.path.join(cls.tmp.name, "layout.csv")
        cls.pdf_5p_path = os.path.join(cls.tmp.name, "scan_5pages.pdf")
        cls.pdf_3p_path = os.path.join(cls.tmp.name, "scan_3pages.pdf")

        cls.box_specs = [
            (1, 5_000_000, 40_000_000),
            (2, 5_000_000, 38_000_000),
            (3, 5_000_000, 36_000_000),
        ]

        rows = []
        for copy_id in (1, 2, 3):
            for rid, x_sp, y_sp in cls.box_specs:
                rows.append((copy_id, 1, "q1", rid, 0, 1 if rid == 1 else 0, x_sp, y_sp))
        with open(cls.layout_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["copy", "page", "qid", "rid", "is_multi", "correct", "x_sp", "y_sp"])
            writer.writerows(rows)

        p1 = _draw_synthetic_scan_page("c:1|p:1|id:101|e:eval", cls.box_specs, {1: 0.55, 3: 1.0})
        p2 = _draw_synthetic_scan_page("c:2|p:1|id:102|e:eval", cls.box_specs, {2: 0.60})
        p3 = _draw_synthetic_scan_page("c:3|p:1|id:103|e:eval", cls.box_specs, {1: 0.50, 2: 0.50})
        # Page 4 : doublon de (copy=2, page=1) avec une coche différente -> doit être ignorée
        p4_dup = _draw_synthetic_scan_page("c:2|p:1|id:102|e:eval", cls.box_specs, {1: 0.60})
        # Page 5 : orpheline sans mires
        p5_orphan = _draw_synthetic_scan_page(None, [], {}, include_markers=False)

        _write_images_to_pdf([p1, p2, p3, p4_dup, p5_orphan], cls.pdf_5p_path)
        _write_images_to_pdf([p1, p2, p3], cls.pdf_3p_path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _assert_scan_results_equal(self, seq_res, par_res):
        self.assertEqual(list(seq_res.keys()), list(par_res.keys()))
        for copy_id in seq_res:
            s_entry = seq_res[copy_id]
            p_entry = par_res[copy_id]
            self.assertEqual(s_entry["student_id"], p_entry["student_id"])
            self.assertEqual(s_entry["exam"], p_entry["exam"])
            self.assertEqual(
                list(s_entry["pages_unwarped"].keys()),
                list(p_entry["pages_unwarped"].keys()),
            )
            self.assertEqual(len(s_entry["boxes"]), len(p_entry["boxes"]))
            for sb, pb in zip(s_entry["boxes"], p_entry["boxes"], strict=False):
                self.assertEqual(sb["qid"], pb["qid"])
                self.assertEqual(sb["rid"], pb["rid"])
                self.assertEqual(sb["status"], pb["status"])
                self.assertEqual(sb["is_checked"], pb["is_checked"])
                self.assertAlmostEqual(sb["fill"], pb["fill"], places=5)
                self.assertAlmostEqual(sb["dark_ratio"], pb["dark_ratio"], places=5)

    def test_parallel_matches_sequential_strictly(self):
        engine_seq = OMREngine(self.layout_path)
        engine_par = OMREngine(self.layout_path)

        cb_seq = []
        cb_par = []

        seq_res = _quiet(
            engine_seq.process_pdf,
            self.pdf_5p_path,
            max_workers=1,
            progress_callback=lambda done, total: cb_seq.append((done, total)),
        )
        par_res = _quiet(
            engine_par.process_pdf,
            self.pdf_5p_path,
            max_workers=2,
            progress_callback=lambda done, total: cb_par.append((done, total)),
        )

        self._assert_scan_results_equal(seq_res, par_res)
        self.assertEqual(list(par_res.keys()), [1, 2, 3])
        self.assertEqual(cb_seq, [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)])
        self.assertEqual(cb_par, cb_seq)

        # Doublons et orphelines strictement identiques et ordonnés
        self.assertEqual(engine_par.last_duplicate_pages, engine_seq.last_duplicate_pages)
        self.assertEqual(
            engine_par.last_duplicate_pages,
            [{"scan_page_idx": 4, "copy_id": 2, "page_num": 1}],
        )
        self.assertEqual(len(engine_par.last_orphan_pages), 1)
        self.assertEqual(engine_par.last_orphan_pages[0]["scan_page_idx"], 5)
        self.assertEqual(engine_par.last_orphan_pages[0]["reason"], "Mires introuvables")
        self.assertFalse(engine_par.last_orphan_pages[0]["has_markers"])

    def test_parallel_propagates_blackout_cancel_to_workers(self):
        engine = OMREngine(self.layout_path, allow_blackout_cancel=True)
        res = _quiet(engine.process_pdf, self.pdf_5p_path, max_workers=2)
        by_rid_c1 = {b["rid"]: b for b in res[1]["boxes"]}
        self.assertEqual(by_rid_c1[1]["status"], "CHECKED")
        self.assertTrue(by_rid_c1[1]["is_checked"])
        self.assertEqual(by_rid_c1[2]["status"], "UNCHECKED")
        self.assertEqual(by_rid_c1[3]["status"], "CANCELLED")
        self.assertFalse(by_rid_c1[3]["is_checked"])

    def test_parallel_activation_threshold_and_max_workers_one(self):
        self.assertEqual(PARALLEL_MIN_PAGES, 4)
        engine = OMREngine(self.layout_path)

        # < 4 pages : ne doit pas ouvrir de ProcessPoolExecutor
        with patch.object(
            concurrent.futures,
            "ProcessPoolExecutor",
            side_effect=AssertionError("Le pool ne doit pas être utilisé sous 4 pages"),
        ):
            res_3p = _quiet(engine.process_pdf, self.pdf_3p_path)
            self.assertEqual(list(res_3p.keys()), [1, 2, 3])

        # >= 4 pages avec max_workers=1 : forcé en séquentiel
        with patch.object(
            concurrent.futures,
            "ProcessPoolExecutor",
            side_effect=AssertionError("Le pool ne doit pas être utilisé avec max_workers=1"),
        ):
            res_5p_seq = _quiet(engine.process_pdf, self.pdf_5p_path, max_workers=1)
            self.assertEqual(list(res_5p_seq.keys()), [1, 2, 3])

        # >= 4 pages avec max_workers=None : doit utiliser ProcessPoolExecutor si >= 2 cœurs
        real_pool = concurrent.futures.ProcessPoolExecutor
        pool_calls = []

        def spy_pool(*args, **kwargs):
            pool_calls.append((args, kwargs))
            return real_pool(*args, **kwargs)

        with patch("os.cpu_count", return_value=4), patch.object(
            concurrent.futures, "ProcessPoolExecutor", side_effect=spy_pool
        ):
            res_auto = _quiet(engine.process_pdf, self.pdf_5p_path)
            self.assertEqual(list(res_auto.keys()), [1, 2, 3])
            self.assertEqual(len(pool_calls), 1)

    def test_parallel_pool_error_falls_back_to_sequential(self):
        engine_ref = OMREngine(self.layout_path)
        expected = _quiet(engine_ref.process_pdf, self.pdf_5p_path, max_workers=1)

        engine_fb = OMREngine(self.layout_path)
        cb_calls = []
        with patch.object(
            concurrent.futures,
            "ProcessPoolExecutor",
            side_effect=RuntimeError("ProcessPool indisponible"),
        ):
            actual = _quiet(
                engine_fb.process_pdf,
                self.pdf_5p_path,
                max_workers=2,
                progress_callback=lambda done, total: cb_calls.append((done, total)),
            )

        self._assert_scan_results_equal(expected, actual)
        self.assertEqual(cb_calls, [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)])
        self.assertEqual(engine_fb.last_duplicate_pages, engine_ref.last_duplicate_pages)
        self.assertEqual(len(engine_fb.last_orphan_pages), 1)


if __name__ == "__main__":
    unittest.main()
