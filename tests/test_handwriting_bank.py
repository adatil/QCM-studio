import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.name_recognizer import (
    save_handwriting_sample,
    load_handwriting_bank,
    compute_visual_name_similarity,
    _build_reference_contact_sheet,
    ocr_batch_vision_names,
    associate_copies,
)


def _make_handwritten_crop(text, shift_x=0, shift_y=0, width=360, height=90):
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    cv2.putText(
        img,
        text,
        (20 + shift_x, 58 + shift_y),
        cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,
        1.1,
        (25, 25, 25),
        2,
        cv2.LINE_AA,
    )
    return img


class TestHandwritingBank(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_save_dedup_rotation_and_load(self):
        blank = np.full((80, 300, 3), 255, dtype=np.uint8)
        self.assertIsNone(save_handwriting_sample(self.base_dir, "maths-specif", "1", blank))

        c1 = _make_handwritten_crop("DUPONT Alice", shift_x=0)
        p1 = save_handwriting_sample(self.base_dir, "maths-specif", "1", c1, max_samples=2)
        self.assertIsNotNone(p1)
        # Même image -> dédupliquée
        p1_dup = save_handwriting_sample(self.base_dir, "maths-specif", "1", c1, max_samples=2)
        self.assertEqual(p1, p1_dup)

        time.sleep(0.01)
        c2 = _make_handwritten_crop("DUPONT Alice", shift_x=4)
        save_handwriting_sample(self.base_dir, "maths-specif", "1", c2, max_samples=2)
        time.sleep(0.01)
        c3 = _make_handwritten_crop("DUPONT Alice", shift_x=8)
        save_handwriting_sample(self.base_dir, "maths-specif", "1", c3, max_samples=2)

        bank = load_handwriting_bank(self.base_dir, "maths-specif")
        self.assertIn("1", bank)
        self.assertEqual(len(bank["1"]), 2)

        filtered = load_handwriting_bank(self.base_dir, "maths-specif", student_ids=["99"])
        self.assertEqual(filtered, {})

    def test_visual_similarity_distinguishes_same_vs_different_handwriting(self):
        ref = _make_handwritten_crop("ALLAIN-MAZE", shift_x=0)
        same_shifted = _make_handwritten_crop("ALLAIN-MAZE", shift_x=5, shift_y=2)
        different = _make_handwritten_crop("ZOE", shift_x=0)

        sim_same = compute_visual_name_similarity(same_shifted, ref)
        sim_diff = compute_visual_name_similarity(different, ref)
        self.assertGreater(sim_same, 70.0)
        self.assertGreater(sim_same, sim_diff + 20.0)

    def test_reference_sheet_passed_to_vision_cli(self):
        students = [
            {"id": "1", "nom": "DUPONT", "prenom": "Alice"},
            {"id": "2", "nom": "MARTIN", "prenom": "Léo"},
        ]
        ref_crop = _make_handwritten_crop("DUPONT Alice")
        bank = {"1": [ref_crop]}

        sheet, sids = _build_reference_contact_sheet(students, bank)
        self.assertIsNotNone(sheet)
        self.assertEqual(sids, ["1"])

        seen = {}

        def _fake_vision(prompt, tmp_dir, **kwargs):
            seen["prompt"] = prompt
            seen["files"] = sorted(os.listdir(tmp_dir))
            return json.dumps([{"cell": "C01", "ocr_text": "DUPONT Alice", "student_id": "1", "confidence": 96}]), "mock"

        with patch("core.short_answer_grader._run_vision_cli", side_effect=_fake_vision):
            res = ocr_batch_vision_names(
                [("copy1", _make_handwritten_crop("DUPONT Alice", shift_x=3))],
                students,
                engine="auto",
                agy_model="gemini-3.8-flash-high",
                handwriting_bank=bank,
            )

        self.assertEqual(res["copy1"]["student_id"], "1")
        self.assertIn("names_reference_sheet.png", seen["files"])
        self.assertIn("names_reference_sheet.png", seen["prompt"])

    def test_associate_copies_uses_visual_bank_when_ocr_empty(self):
        csv_path = os.path.join(self.base_dir, "students.csv")
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("id,nom,prenom\n1,DUPONT,Alice\n2,ZOE,Lea\n")

        ref_dupont = _make_handwritten_crop("DUPONT Alice")
        ref_zoe = _make_handwritten_crop("ZOE Lea")
        bank = {"1": [ref_dupont], "2": [ref_zoe]}

        scan_results = {
            "copy_1": {
                "student_id": "",
                "name_crop": _make_handwritten_crop("DUPONT Alice", shift_x=3),
            }
        }
        with patch("core.name_recognizer.ocr_tesseract", return_value=""):
            out = associate_copies(scan_results, csv_path, use_ai_fallback=False, handwriting_bank=bank)

        self.assertEqual(out["copy_1"]["student_id"], "1")
        self.assertGreaterEqual(out["copy_1"]["association"]["confidence"], 55.0)


if __name__ == "__main__":
    unittest.main()
