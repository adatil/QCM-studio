#!/usr/bin/env python3
"""
Tests d'intégration et unitaires pour le pack d'améliorations :
- Demi-points (0,5 pt) et regroupement des réponses identiques
- PDF fusionné des copies corrigées & Bilan de classe PDF
- Suivi par compétence (heatmap) et remédiation
- Gestion des évaluations (renommer, archiver, supprimer)
- Contrôle qualité avant impression (Preflight : 4 mires + QR + pages)
"""

import csv
import json
import os
import sys
import tempfile

import numpy as np
import pymupdf

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.evaluation_manager import (
    archive_evaluation,
    create_evaluation,
    delete_evaluation,
    rename_evaluation,
)
from core.grader import Grader
from core.preflight import run_preflight_check
from core.session_store import build_scores_payload, scores_json_path
from core.short_mosaic_helpers import (
    apply_same_answer_decision,
    get_short_answer_points,
    group_identical_answers,
)
from core.student_tracker import collect_class_skills_tracking


def test_half_points_and_grouping():
    items = [
        (1, {}, {"qid": "q1", "ai_latex": "-4", "is_correct": False, "status": "PENDING"}),
        (2, {}, {"qid": "q1", "ai_latex": "$-4$", "is_correct": False, "status": "PENDING"}),
        (3, {}, {"qid": "q1", "ai_latex": "4", "is_correct": False, "status": "PENDING"}),
        (4, {}, {"qid": "q1", "ai_latex": "", "is_correct": False, "status": "BLANK"}),
    ]
    groups = group_identical_answers(items, min_count=2)
    assert len(groups) == 1 and groups[0]["norm"] == "-4" and groups[0]["count"] == 2

    cnt, mod_ids = apply_same_answer_decision(items, "-4", points=0.5)
    assert cnt == 2 and mod_ids == {1, 2}
    assert get_short_answer_points(items[0][2]) == 0.5
    assert items[0][2]["is_correct"] is False
    assert items[0][2]["status"] == "VALIDATED"

    g = Grader(scoring_mode="mz1", grade_scale=None)
    sc = g.score_copy({
        "student_id": "1",
        "boxes": [],
        "short_answers": [
            {"qid": "q1", "page": 1, "points": 1.0, "is_correct": True},
            {"qid": "q2", "page": 1, "points": 0.5, "is_correct": False},
            {"qid": "q3", "page": 1, "points": 0.0, "is_correct": False},
        ],
        "pages_unwarped": {1: np.full((100, 100, 3), 255, dtype=np.uint8)},
    }, copy_id=1)
    assert sc["total_points"] == 1.5 and sc["grade"] == 1.5 and sc["grade_max"] == 3.0

    # Vérifier le rendu orange sur le côté pour 0,5 pt
    img = np.full((1000, 1748, 3), 255, dtype=np.uint8)
    ann = Grader.annotate_page_image(
        img, [], [{"qid": "q2", "page": 1, "bbox": (250, 400, 900, 118), "points": 0.5, "is_correct": False}],
        answer_key={"q2": {"expected_display": "-4"}},
    )
    right = ann[400:520, 1160:1700]
    orange_px = np.sum((right[:, :, 2] > 150) & (right[:, :, 1] > 60) & (right[:, :, 0] < 60))
    assert orange_px > 50, f"Badge orange attendu à droite pour 0,5 pt (trouvé {orange_px} px)"
    print("[OK] test_half_points_and_grouping")


def test_merged_pdf_and_class_report_pdf():
    with tempfile.TemporaryDirectory() as tmp:
        copies_dir = os.path.join(tmp, "copies")
        os.makedirs(copies_dir)
        for cid in (1, 2):
            d = pymupdf.open()
            p = d.new_page(width=419.53, height=595.28)
            p.insert_text((50, 50), f"Copie {cid}")
            d.save(os.path.join(copies_dir, f"copie_{cid}_corrige.pdf"))
            d.close()

        merged_out = os.path.join(tmp, "exports", "copies_corrigees_fusionnees.pdf")
        _, cnt = Grader.merge_annotated_pdfs(copies_dir, merged_out, ordered_copy_ids=[2, 1])
        assert cnt == 2 and os.path.exists(merged_out)
        mdoc = pymupdf.open(merged_out)
        assert len(mdoc) == 2
        mdoc.close()

        report_out = os.path.join(tmp, "exports", "bilan_classe.pdf")
        all_scores = {
            1: {"student_id": "101", "total_points": 4.0, "total_possible": 5.0, "grade": 4.0, "grade_max": 5.0, "note_20": 16.0, "is_complete": True, "questions": {"q1": {"is_correct": True}}},
            2: {"student_id": "102", "total_points": 2.5, "total_possible": 5.0, "grade": 2.5, "grade_max": 5.0, "note_20": 10.0, "is_complete": True, "questions": {"q1": {"is_correct": False}}},
        }
        stats = Grader(grade_scale=None).compute_class_statistics(all_scores)
        Grader.export_class_report_pdf(stats, all_scores, {"101": "DUPONT Alice", "102": "MARTIN Bob"}, report_out, eval_title="Test 2nde")
        assert os.path.exists(report_out)
        rdoc = pymupdf.open(report_out)
        assert len(rdoc) >= 2
        rdoc.close()
    print("[OK] test_merged_pdf_and_class_report_pdf")


def test_eval_management_lifecycle():
    with tempfile.TemporaryDirectory() as tmp:
        ev_dir = create_evaluation(tmp, "seconde7", "maths", level="2nde")
        assert os.path.isdir(ev_dir)
        renamed = rename_evaluation(ev_dir, "2026-12-02_test_renomme")
        assert os.path.isdir(renamed) and not os.path.exists(ev_dir)
        archived = archive_evaluation(renamed, tmp)
        assert os.path.isdir(archived) and "_archives" in archived and not os.path.exists(renamed)
        delete_evaluation(archived)
        assert not os.path.exists(archived)
    print("[OK] test_eval_management_lifecycle")


def _make_synthetic_corrected_eval(base_dir, classe="classe-test"):
    """Évaluation corrigée factice (meta.json, élèves, corrigé, scores.json) — jamais de vraies données."""
    ev_dir = create_evaluation(base_dir, classe, "maths", level="2nde")
    with open(os.path.join(ev_dir, "students.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "nom", "prenom"])
        w.writerow(["1", "ALPHA", "Test"])
        w.writerow(["2", "BETA", "Test"])
    with open(os.path.join(ev_dir, "answer_key.json"), "w", encoding="utf-8") as f:
        json.dump({"auto-calc-01": {"theme": "calcul"}, "auto-frac-01": {"theme": "fractions"}}, f)
    all_scores = {
        "1": {"student_id": "1", "questions": {
            "auto-calc-01": {"is_correct": True, "points": 1.0, "max": 1.0},
            "auto-frac-01": {"is_correct": False, "points": 0.0, "max": 1.0},
        }},
        "2": {"student_id": "2", "questions": {
            "auto-calc-01": {"is_correct": True, "points": 1.0, "max": 1.0},
            "auto-frac-01": {"is_correct": True, "points": 0.5, "max": 1.0},
        }},
    }
    with open(scores_json_path(ev_dir), "w", encoding="utf-8") as f:
        json.dump(build_scores_payload({"scoring_mode": "mz1", "all_scores": all_scores}), f)
    return ev_dir


def test_skills_tracking_and_preflight_on_synthetic_eval(tmp_path):
    base = str(tmp_path)
    _make_synthetic_corrected_eval(base)

    sdata = collect_class_skills_tracking(base, "classe-test")
    assert len(sdata["skills"]) == 2
    assert sdata["matrix"].shape == (2, 2)
    rates = {sk["skill_id"]: sk["rate"] for sk in sdata["skills"]}
    assert sorted(rates.values()) == [25.0, 100.0], rates

    # Preflight sur un PDF A5 vierge : pas de mires → erreurs bloquantes, et
    # layout.csv hétérogène → avertissement de débordement.
    pdf_path = os.path.join(base, "sujet_vierge.pdf")
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page(width=419.53, height=595.28)
    doc.save(pdf_path)
    doc.close()
    layout_path = os.path.join(base, "layout.csv")
    with open(layout_path, "w", encoding="utf-8") as f:
        f.write("copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n")
        f.write("1;1;q1;1;0;1;0;0\n1;2;q2;1;0;1;0;0\n2;1;q1;1;0;1;0;0\n")
    pf = run_preflight_check(pdf_path, layout_csv=layout_path, paper_format="A5")
    assert pf["ok"] is False
    assert pf["total_pages"] == 3 and pf["pages_checked"] == 3
    assert any("mires" in e for e in pf["errors"])
    assert any("hétérogène" in w for w in pf["warnings"])
    print("[OK] test_skills_tracking_and_preflight_on_synthetic_eval")


if __name__ == "__main__":
    import pathlib

    test_half_points_and_grouping()
    test_merged_pdf_and_class_report_pdf()
    test_eval_management_lifecycle()
    with tempfile.TemporaryDirectory() as _tmp:
        test_skills_tracking_and_preflight_on_synthetic_eval(pathlib.Path(_tmp))
    print("\n=== TOUS LES TESTS DU PACK D'AMÉLIORATIONS SONT PASSÉS AVEC SUCCÈS ===")
