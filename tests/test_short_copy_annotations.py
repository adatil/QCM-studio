#!/usr/bin/env python3
"""
Tests unitaires pour :
- Le placement sur le côté (jamais au-dessus) des annotations de réponses courtes dans Grader.annotate_page_image
- Le découpage avec marge de bordure dans OMREngine.read_short_answers
- Le style noir renforcé du cadre de réponse dans core/qcm_engine.sty
"""

import os
import sys
import numpy as np
import cv2

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.grader import Grader
from core.omr_engine import (
    NAME_CROP_PAD_BOTTOM_PX,
    NAME_CROP_PAD_LEFT_PX,
    NAME_CROP_PAD_RIGHT_PX,
    NAME_CROP_PAD_TOP_PX,
    OMREngine,
    PT_TO_PX,
    SHORT_CROP_PAD_BOTTOM_PX,
    SHORT_CROP_PAD_LEFT_PX,
    SHORT_CROP_PAD_RIGHT_PX,
    SHORT_CROP_PAD_TOP_PX,
    SP_TO_PT,
)


def test_short_annotation_placed_on_side_never_above():
    # Page blanche A5 (300 DPI : 1748 x 2480)
    img = np.full((2480, 1748, 3), 255, dtype=np.uint8)
    # Simuler du texte d'énoncé juste au-dessus du cadre (bande noire)
    img[620:655, 250:1150] = 0

    page_short = [
        {"qid": "q-ok", "page": 1, "bbox": (254, 678, 940, 118), "is_correct": True},
        {"qid": "q-ko", "page": 1, "bbox": (254, 920, 940, 118), "is_correct": False},
    ]
    answer_key = {
        "q-ko": {"expected_display": "Les antécédents de 4 par f sont -3 et 3 (deux solutions distinctes)"},
    }

    annotated = Grader.annotate_page_image(img, [], page_short, answer_key=answer_key)

    # 1. L'énoncé juste au-dessus du cadre q-ok doit être 100% intact (toujours noir)
    above_region = annotated[620:655, 250:1150]
    assert np.all(above_region == 0), "L'annotation a écrasé le texte au-dessus du cadre !"

    # 2. L'espace au-dessus de q-ko doit rester blanc (aucune écriture au-dessus)
    above_ko = annotated[860:910, 254:1194]
    assert np.all(above_ko == 255), "L'annotation de q-ko a écrit au-dessus du cadre !"

    # 3. Des pixels verts doivent apparaître à droite de q-ok
    right_ok = annotated[678:796, 1200:1700]
    green_pixels = np.sum((right_ok[:, :, 1] > 100) & (right_ok[:, :, 2] < 80))
    assert green_pixels > 50, f"Badge vert attendu à droite du cadre q-ok (trouvé {green_pixels} px)"

    # 4. Des pixels rouges doivent apparaître à droite de q-ko (0 pt + Attendu multi-lignes)
    right_ko = annotated[910:1060, 1200:1735]
    red_pixels = np.sum((right_ko[:, :, 2] > 140) & (right_ko[:, :, 1] < 80))
    assert red_pixels > 200, f"Badge + attendu rouge attendus à droite de q-ko (trouvé {red_pixels} px)"
    print("[OK] test_short_annotation_placed_on_side_never_above")


def test_short_annotation_fallback_below_if_no_right_space():
    img = np.full((1200, 1400, 3), 255, dtype=np.uint8)
    # Cadre allant presque jusqu'au bord droit (x+w = 1340, reste seulement 40 px)
    page_short = [
        {"qid": "q-wide", "page": 1, "bbox": (200, 300, 1140, 110), "is_correct": False},
    ]
    answer_key = {"q-wide": {"expected_display": "42"}}

    annotated = Grader.annotate_page_image(img, [], page_short, answer_key=answer_key)

    # Jamais au-dessus du cadre
    assert np.all(annotated[240:294, 200:1340] == 255), "Le fallback ne doit jamais écrire au-dessus du cadre !"
    # Bien en dessous du cadre
    below_region = annotated[415:520, 190:900]
    red_pixels = np.sum((below_region[:, :, 2] > 140) & (below_region[:, :, 1] < 80))
    assert red_pixels > 80, f"Le fallback doit écrire sous le cadre (trouvé {red_pixels} px)"
    print("[OK] test_short_annotation_fallback_below_if_no_right_space")


def test_qcm_engine_sty_frame_visibility():
    sty_path = os.path.join(BASE_DIR, "core", "qcm_engine.sty")
    with open(sty_path, "r", encoding="utf-8") as f:
        content = f.read()
    assert r"\draw[color=black, line width=1.1pt] (0,0) rectangle (\qcm@boxwidth, #1);" in content
    print("[OK] test_qcm_engine_sty_frame_visibility")


def test_omr_crop_keeps_border_margin():
    engine = OMREngine.__new__(OMREngine)
    engine.page_w_pt = 419.53
    engine.page_h_pt = 595.28
    engine.page_w_px = int(round(engine.page_w_pt * PT_TO_PX))
    engine.page_h_px = int(round(engine.page_h_pt * PT_TO_PX))

    left, top, w, h = 250, 600, 900, 118
    right, bottom = left + w, top + h
    x0_sp = (left / PT_TO_PX) * SP_TO_PT
    x1_sp = (right / PT_TO_PX) * SP_TO_PT
    y1_sp = (engine.page_h_pt - (top / PT_TO_PX)) * SP_TO_PT
    y0_sp = (engine.page_h_pt - (bottom / PT_TO_PX)) * SP_TO_PT

    engine.short_zones = [{
        "copy": 1, "page": 1, "qid": "q1",
        "x0_sp": x0_sp, "y0_sp": y0_sp, "x1_sp": x1_sp, "y1_sp": y1_sp,
    }]

    img = np.full((engine.page_h_px, engine.page_w_px, 3), 255, dtype=np.uint8)
    # Dessiner un cadre noir exact sur la bordure
    cv2.rectangle(img, (left, top), (right, bottom), (0, 0, 0), 4)

    res = engine.read_short_answers(img, 1, 1)
    assert len(res) == 1
    crop = cv2.imdecode(res[0]["crop_png"], cv2.IMREAD_COLOR)
    expected_w = w + SHORT_CROP_PAD_LEFT_PX + SHORT_CROP_PAD_RIGHT_PX
    expected_h = h + SHORT_CROP_PAD_TOP_PX + SHORT_CROP_PAD_BOTTOM_PX
    # La découpe doit laisser une marge confortable autour du cadre pour voir les débordements manuscrits
    assert abs(crop.shape[1] - expected_w) <= 2, f"Largeur crop inattendue : {crop.shape[1]} vs {expected_w}"
    assert abs(crop.shape[0] - expected_h) <= 2, f"Hauteur crop inattendue : {crop.shape[0]} vs {expected_h}"
    # Et la détection de cadre vide doit ignorer la bordure
    assert res[0]["is_blank"] is True
    print("[OK] test_omr_crop_keeps_border_margin")


def test_omr_name_crop_keeps_margin():
    engine = OMREngine.__new__(OMREngine)
    engine.page_w_pt = 419.53
    engine.page_h_pt = 595.28
    engine.page_w_px = int(round(engine.page_w_pt * PT_TO_PX))
    engine.page_h_px = int(round(engine.page_h_pt * PT_TO_PX))

    left, top, w, h = 200, 300, 800, 90
    right, bottom = left + w, top + h
    x0_sp = (left / PT_TO_PX) * SP_TO_PT
    x1_sp = (right / PT_TO_PX) * SP_TO_PT
    y0_sp = (engine.page_h_pt - (top / PT_TO_PX)) * SP_TO_PT
    y1_sp = (engine.page_h_pt - (bottom / PT_TO_PX)) * SP_TO_PT

    engine.name_fields = {(1, 1): {0: (x0_sp, y0_sp), 1: (x1_sp, y1_sp)}}
    img = np.full((engine.page_h_px, engine.page_w_px, 3), 255, dtype=np.uint8)

    crop = engine.extract_name_crop(img, 1, 1)
    assert crop is not None
    expected_w = w + NAME_CROP_PAD_LEFT_PX + NAME_CROP_PAD_RIGHT_PX
    expected_h = h + NAME_CROP_PAD_TOP_PX + NAME_CROP_PAD_BOTTOM_PX
    assert abs(crop.shape[1] - expected_w) <= 2, f"Largeur name_crop inattendue : {crop.shape[1]} vs {expected_w}"
    assert abs(crop.shape[0] - expected_h) <= 2, f"Hauteur name_crop inattendue : {crop.shape[0]} vs {expected_h}"
    print("[OK] test_omr_name_crop_keeps_margin")


def test_grade_scale_raw_points_and_rescaled():
    import tempfile
    import csv as _csv

    copy_data = {
        "student_id": "101",
        "boxes": [],
        "short_answers": [
            {"qid": f"q{i}", "page": 1, "is_correct": (i <= 4), "status": "VALIDATED"}
            for i in range(1, 6)
        ],
        "pages_unwarped": {1: np.full((100, 100, 3), 255, dtype=np.uint8)},
    }

    # 1. Points bruts (grade_scale=None) : 5 questions -> note sur 5
    g_raw = Grader(scoring_mode="mz1", grade_scale=None)
    sc_raw = g_raw.score_copy(copy_data, copy_id=1)
    assert sc_raw["grade"] == 4.0 and sc_raw["grade_max"] == 5.0
    assert sc_raw["note_20"] == 16.0
    stats_raw = g_raw.compute_class_statistics({1: sc_raw})
    assert stats_raw["mean"] == 4.0 and stats_raw["grade_max"] == 5.0

    # 2. Ramené sur 20 (grade_scale=20)
    g_20 = Grader(scoring_mode="mz1", grade_scale=20)
    sc_20 = g_20.score_copy(copy_data, copy_id=1)
    assert sc_20["grade"] == 16.0 and sc_20["grade_max"] == 20.0
    stats_20 = g_20.compute_class_statistics({1: sc_20})
    assert stats_20["mean"] == 16.0 and stats_20["grade_max"] == 20.0

    # 3. Export Pronote sur 5 (avec un absent)
    with tempfile.TemporaryDirectory() as tmp:
        students_csv = os.path.join(tmp, "students.csv")
        out_csv = os.path.join(tmp, "pronote.csv")
        with open(students_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = _csv.writer(f)
            w.writerow(["id", "nom", "prenom"])
            w.writerow(["101", "DUPONT", "Alice"])
            w.writerow(["102", "MARTIN", "Bob"])
        g_raw.export_pronote_csv({1: sc_raw}, students_csv, out_csv)
        with open(out_csv, "r", encoding="utf-8-sig") as f:
            rows = list(_csv.reader(f, delimiter=";"))
        assert rows[1] == ["101", "DUPONT", "Alice", "4", "5", ""], f"Inattendu : {rows[1]}"
        assert rows[2] == ["102", "MARTIN", "Bob", "Abs", "5", ""], f"Inattendu : {rows[2]}"
    print("[OK] test_grade_scale_raw_points_and_rescaled")


def test_name_associations_preserved_on_recorrection():
    import tempfile
    import csv as _csv
    from core.correction_pipeline import restore_saved_name_associations
    from core.name_recognizer import associate_copies

    saved = {
        "10": {"student_id": "101", "status": "MANUAL", "ocr_text": "SEGALEN", "confidence": 100.0},
    }
    scan_results = {
        10: {"student_id": "", "name_crop": None},
        11: {"student_id": "", "name_crop": None},
        12: {"student_id": "102", "name_crop": None},  # QR déjà présent
    }

    n_restored = restore_saved_name_associations(scan_results, saved)
    assert n_restored == 1
    assert scan_results[10]["student_id"] == "101"
    assert scan_results[10]["association"]["status"] == "MANUAL"
    assert scan_results[12]["student_id"] == "102"

    # Vérifier que associate_copies conserve MANUAL (sans écraser par QR) et ne réassigne pas 101
    with tempfile.TemporaryDirectory() as tmp:
        students_csv = os.path.join(tmp, "students.csv")
        with open(students_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = _csv.writer(f)
            w.writerow(["id", "nom", "prenom"])
            w.writerow(["101", "SEGALEN", "Noeline"])
            w.writerow(["102", "MARTIN", "Bob"])
            w.writerow(["103", "DUPONT", "Alice"])
        associate_copies(scan_results, students_csv, use_ai_fallback=False)

    assert scan_results[10]["student_id"] == "101"
    assert scan_results[10]["association"]["status"] == "MANUAL"
    assert scan_results[12]["association"]["status"] == "QR"
    print("[OK] test_name_associations_preserved_on_recorrection")


def test_latex_to_plain_display_sets_and_symbols():
    from core.latex_engine import latex_to_plain_display

    assert latex_to_plain_display(r"$\{-4;4\}$") == "{-4;4}"
    assert latex_to_plain_display(r"$\left\{-3\,;\,3\right\}$") == "{-3 ; 3}"
    assert latex_to_plain_display(r"$\emptyset$") == "∅"
    assert latex_to_plain_display(r"$\dfrac{5}{12}$") == "5/12"
    assert latex_to_plain_display(r"$150\,\text{€}$") == "150 €"
    assert latex_to_plain_display(r"$22{,}5\,\%$") == "22,5 %"
    print("[OK] test_latex_to_plain_display_sets_and_symbols")


if __name__ == "__main__":
    test_short_annotation_placed_on_side_never_above()
    test_short_annotation_fallback_below_if_no_right_space()
    test_qcm_engine_sty_frame_visibility()
    test_omr_crop_keeps_border_margin()
    test_grade_scale_raw_points_and_rescaled()
    test_name_associations_preserved_on_recorrection()
    test_latex_to_plain_display_sets_and_symbols()
    print("\n=== TOUS LES TESTS SHORT COPY ANNOTATIONS SONT PASSÉS AVEC SUCCÈS ===")
