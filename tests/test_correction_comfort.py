"""Tests de confort en correction : QR code niveau H, indice OCR orphelines, diff Pronote ↔ Éléa."""

from __future__ import annotations

import io
import json
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from core import elea_client, omr_engine
from core.grader import Grader
from core.session_store import save_session
from web.app import create_app


def _jpeg_bytes(size: tuple[int, int] = (400, 500)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(245, 245, 245)).save(buf, format="JPEG")
    return buf.getvalue()


def test_qcm_engine_uses_error_correction_level_h() -> None:
    sty = Path("core/qcm_engine.sty").read_text(encoding="utf-8")
    assert "\\qrcode[height=1.45cm,level=H]" in sty
    assert "\\qrcode[height=1.8cm,level=H]" in sty
    assert "level=Q" not in sty


def test_extract_copy_page_hint_ocr_parses_copie_and_page(monkeypatch) -> None:
    class FakeOCR:
        def __call__(self, _crop):
            return [([[0, 0], [10, 0], [10, 10], [0, 10]], "Copie 16 -- Page 16", 0.99)], None

    monkeypatch.setattr(omr_engine, "_get_orphan_hint_ocr", lambda: FakeOCR())
    img = np.full((600, 450, 3), 255, dtype=np.uint8)
    cid, pnum = omr_engine.extract_copy_page_hint_ocr(img)
    assert cid == "16"
    assert pnum == 16


def test_list_orphan_pages_exposes_orphan_hints_without_altering_item_shape(tmp_path: Path, monkeypatch) -> None:
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-16_ds"
    eval_dir.mkdir(parents=True)
    (eval_dir / "meta.json").write_text(json.dumps({"name": "DS", "classe": "2nde"}), encoding="utf-8")
    (eval_dir / "students.csv").write_text("id,nom,prenom\n1,DUPONT,Alice\n", encoding="utf-8")
    raw_u8 = np.frombuffer(_jpeg_bytes(), dtype=np.uint8).copy()
    save_session(
        str(eval_dir),
        {
            "scan_results": {},
            "all_scores": {},
            "orphan_pages": [{"scan_page_idx": 4, "reason": "QR code illisible", "image_jpg": raw_u8}],
        },
        prune=True,
    )

    monkeypatch.setattr(omr_engine, "extract_copy_page_hint_ocr", lambda _img: ("16", 16))
    token = "tok-hint"
    app = create_app(base_dir=tmp_path, session_token=token, allow_testserver=True, preview_dir=tmp_path / "_prev")
    client = TestClient(app)

    r = client.get("/api/correction/evaluations/2nde~2026-12-16_ds/orphelines", headers={"X-AMC-Token": token})
    assert r.status_code == 200
    data = r.json()
    assert data["orphans"][0] == {"index": 0, "page_num": 4, "reason": "QR code illisible", "has_image": True}
    assert data["orphan_hints"] == {"0": {"copy_id": "16", "page_num": 16}}


def test_elea_export_reports_elea_only_participants_without_sse_pii(tmp_path: Path, monkeypatch) -> None:
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-16_elea"
    eval_dir.mkdir(parents=True)
    (eval_dir / "meta.json").write_text(json.dumps({"name": "DS", "classe": "2nde"}), encoding="utf-8")
    (eval_dir / "students.csv").write_text("id,nom,prenom\n1,DUPONT,Alice\n", encoding="utf-8")
    copies_dir = eval_dir / "copies_corrigees"
    copies_dir.mkdir()
    (copies_dir / "copie_1_corrige.pdf").write_bytes(b"%PDF-1.4\n")

    save_session(
        str(eval_dir),
        {
            "scan_results": {1: {"student_id": "1", "pages_unwarped": {1: np.frombuffer(_jpeg_bytes(), dtype=np.uint8)}}},
            "all_scores": {
                1: {
                    "student_id": "1",
                    "total_points": 4.0,
                    "total_possible": 5.0,
                    "grade": 4.0,
                    "grade_max": 5.0,
                    "note_20": 16.0,
                    "is_complete": True,
                    "questions": {},
                }
            },
        },
        prune=True,
    )

    ws_csv = tmp_path / "elea_ws.csv"
    ws_csv.write_text(
        "Identifiant,Nom complet,Adresse de courriel,Statut,Note,Note maximale\n"
        "Participant 101,Alice DUPONT,alice@example.invalid,Aucun travail remis,,5\n"
        "Participant 102,Elena BALASA,elena@example.invalid,Aucun travail remis,,5\n",
        encoding="utf-8",
    )

    grader = Grader(grade_scale=5.0)
    summary = grader.export_elea_bundle(
        all_scores={1: {"student_id": "1", "total_points": 4.0, "total_possible": 5.0, "is_complete": True}},
        students_csv_path=str(eval_dir / "students.csv"),
        elea_worksheet_csv_path=str(ws_csv),
        copies_dir=str(copies_dir),
        output_csv_path=str(tmp_path / "out.csv"),
        output_zip_path=str(tmp_path / "out.zip"),
    )
    assert summary["elea_only_count"] == 1
    assert summary["elea_only_participants"][0]["name"] == "Elena BALASA"

    token = "tok-elea"
    app = create_app(base_dir=tmp_path, session_token=token, allow_testserver=True, preview_dir=tmp_path / "_prev")
    client = TestClient(app)

    def fake_sync(target_url, profile_dir, out_dir, build_bundle_fn, **_kwargs):
        out = Path(out_dir)
        ws = out / "ws.csv"
        ws.write_text(ws_csv.read_text(encoding="utf-8"), encoding="utf-8")
        bundle = build_bundle_fn(str(ws), str(out / "elea_notes_import.csv"), str(out / "elea_copies_feedback.zip"))
        return {"assign_url": "https://elea.example.invalid/mod/assign/view.php?id=99", "bundle": bundle}

    monkeypatch.setattr(elea_client, "sync_to_elea", fake_sync)
    r = client.post(
        "/api/correction/evaluations/2nde~2026-12-16_elea/elea/sync",
        headers={"X-AMC-Token": token},
        json={"target_url": "https://elea.example.invalid/mod/assign/view.php?id=99", "max_grade": 5},
    )
    assert r.status_code == 202
    job = app.state.job_manager.get(r.json()["job_id"])
    assert job is not None and job.wait(30)
    assert job.result["elea_only_count"] == 1
    assert "BALASA" not in json.dumps(job.result)
