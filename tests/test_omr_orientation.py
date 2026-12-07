#!/usr/bin/env python3
"""Tests de détection automatique d'orientation (0°, 90°, 180°, 270°) et rotation manuelle 180°."""

import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.omr_engine import (  # noqa: E402
    BOX_SIZE_PX,
    DPI,
    PAGE_H_PT,
    PAGE_H_PX,
    PAGE_W_PX,
    PAPER_SPECS,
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


def _draw_page(qr_payload, box_specs, fills_by_rid):
    img = np.full((PAGE_H_PX, PAGE_W_PX, 3), 248, dtype=np.uint8)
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

    encoder = cv2.QRCodeEncoder.create()
    qr_raw = encoder.encode(qr_payload)
    qr_scaled = cv2.resize(qr_raw, (320, 320), interpolation=cv2.INTER_NEAREST)
    qr_bgr = cv2.cvtColor(qr_scaled, cv2.COLOR_GRAY2BGR)
    y0, x0 = 180, PAGE_W_PX - 560
    img[y0 : y0 + 320, x0 : x0 + 320] = qr_bgr

    for rid, x_sp, y_sp in box_specs:
        _draw_box_fill(img, _box_coords_px(x_sp, y_sp), fills_by_rid.get(rid, 0.0))

    return img


class TestOMROrientation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.layout_path = os.path.join(self.tmp.name, "layout.csv")
        self.box_specs = [
            (1, 5_000_000, 40_000_000),
            (2, 5_000_000, 38_000_000),
            (3, 5_000_000, 36_000_000),
        ]
        rows = [
            (1, 1, "q1", rid, 0, 1 if rid == 1 else 0, x_sp, y_sp)
            for rid, x_sp, y_sp in self.box_specs
        ]
        with open(self.layout_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["copy", "page", "qid", "rid", "is_multi", "correct", "x_sp", "y_sp"])
            writer.writerows(rows)
        self.engine = OMREngine(self.layout_path)
        self.upright_page = _draw_page("c:1|p:1|id:42|e:eval", self.box_specs, {1: 0.65})

    def tearDown(self):
        self.tmp.cleanup()

    def test_decode_qr_header_only_rejects_upside_down_page(self):
        upside_down = cv2.rotate(self.upright_page, cv2.ROTATE_180)
        # Sur une page à l'envers, le QR est en bas à gauche : header_only doit renvoyer None
        self.assertIsNone(self.engine.decode_qr(upside_down, header_only=True))
        # Mais en mode page entière (fallback), le QR reste lisible
        meta = self.engine.decode_qr(upside_down, header_only=False)
        self.assertIsNotNone(meta)
        self.assertEqual(meta.get("c"), "1")

    def test_auto_orient_handles_all_four_rotations(self):
        variants = [
            ("0°", self.upright_page),
            ("180°", cv2.rotate(self.upright_page, cv2.ROTATE_180)),
            ("90° horaire", cv2.rotate(self.upright_page, cv2.ROTATE_90_CLOCKWISE)),
            ("270° (anti-horaire)", cv2.rotate(self.upright_page, cv2.ROTATE_90_COUNTERCLOCKWISE)),
        ]
        for label, img in variants:
            with self.subTest(orientation=label):
                page_data = _quiet(self.engine._analyze_page_image, img, 0)
                self.assertEqual(page_data["kind"], "ok")
                self.assertEqual(page_data["copy_id"], 1)
                self.assertEqual(page_data["page_num"], 1)
                by_rid = {b["rid"]: b["status"] for b in page_data["page_boxes"]}
                self.assertEqual(by_rid[1], "CHECKED", f"Case 1 non détectée pour {label}")
                self.assertEqual(by_rid[2], "UNCHECKED", f"Case 2 faussement cochée pour {label}")
                self.assertEqual(by_rid[3], "UNCHECKED", f"Case 3 faussement cochée pour {label}")

    def test_rotate_copy_page_180_fixes_already_scanned_upside_down_copy(self):
        upside_down = cv2.rotate(self.upright_page, cv2.ROTATE_180)
        ok, enc_jpg = cv2.imencode(".jpg", upside_down, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        self.assertTrue(ok)

        scan_results = {
            1: {
                "student_id": "42",
                "exam": "eval",
                "pages_unwarped": {1: enc_jpg},
                "boxes": self.engine.read_checkboxes(upside_down, 1, 1),
                "short_answers": [],
                "name_crop": None,
            }
        }
        # Avant rotation : la case 1 n'est pas lue au bon endroit
        before = {b["rid"]: b["status"] for b in scan_results[1]["boxes"]}
        self.assertEqual(before[1], "UNCHECKED")

        # Après rotation manuelle 180° : la case 1 est correctement détectée
        self.engine.rotate_copy_page_180(scan_results, 1, 1)
        after = {b["rid"]: b["status"] for b in scan_results[1]["boxes"]}
        self.assertEqual(after[1], "CHECKED")
        self.assertEqual(after[2], "UNCHECKED")
        self.assertEqual(after[3], "UNCHECKED")

    def test_sheet_smaller_than_scan_canvas_with_3_or_4_markers(self):
        """Une feuille occupant ~70% du scan/photo doit être détectée (4 mires ou 3/4)."""
        small_w, small_h = 1748, 2480
        scaled_sheet = cv2.resize(self.upright_page, (small_w, small_h), interpolation=cv2.INTER_AREA)
        scale_f = small_h / float(self.upright_page.shape[0])
        for mask_tr in (False, True):
            with self.subTest(mask_tr=mask_tr):
                flatbed = np.full((3508, 2550, 3), 255, dtype=np.uint8)
                sheet = scaled_sheet.copy()
                if mask_tr:
                    # Masquer la mire supérieure droite (ex. coin abîmé/coupé)
                    m_px = int(12.0 / 25.4 * 300 * scale_f)
                    cv2.circle(sheet, (small_w - m_px, m_px), 45, (255, 255, 255), -1)
                flatbed[20 : 20 + small_h, 15 : 15 + small_w] = sheet

                res = self.engine._analyze_page_image(flatbed, 0)
                self.assertEqual(res["kind"], "ok")
                self.assertEqual(res["copy_id"], 1)
                self.assertEqual(res["page_num"], 1)
                statuses = {b["rid"]: b["status"] for b in res["page_boxes"]}
                self.assertEqual(statuses[1], "CHECKED")
                self.assertEqual(statuses[2], "UNCHECKED")
                self.assertEqual(statuses[3], "UNCHECKED")


if __name__ == "__main__":
    unittest.main()
