"""Fin Phase 5, lot B : pages orphelines, pré-correction IA (mosaïque), PDF annotés fusionnés.

Toutes les données sont créées dans ``tmp_path`` (jamais le vrai dossier ``evaluations/``).
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.project_lock import ProjectLock
from core.session_store import load_session, save_session
from web.app import create_app
from web.services import correction_service as svc

EVAL_ID = "2nde~2026-12-07_ds4"
PAGE_SIZE = (620, 877)  # A4 au quart de 300 DPI


def _image_bytes(fmt: str, color: tuple[int, int, int], size: tuple[int, int] = PAGE_SIZE) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format=fmt)
    return buf.getvalue()


def _as_u8(data: bytes) -> np.ndarray:
    """Image encodée sous la forme produite par ``OMREngine`` (tableau ``uint8`` 1D)."""
    return np.frombuffer(data, dtype=np.uint8).copy()


def _create_evaluation(tmp_path: Path) -> Path:
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-07_ds4"
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "meta.json").write_text(
        json.dumps({"name": "DS4", "classe": "2nde", "date": "2026-12-07", "paper_format": "A4"}),
        encoding="utf-8",
    )
    (eval_dir / "students.csv").write_text("id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n", encoding="utf-8")
    (eval_dir / "answer_key.json").write_text(
        json.dumps({"q1": {"type": "short", "expected_latex": "42"}, "q2": {"type": "qcm", "correct": ["A"]}}),
        encoding="utf-8",
    )
    page = _image_bytes("PNG", (250, 250, 250))

    def copy(sid: str, color: tuple[int, int, int]) -> dict[str, Any]:
        return {
            "student_id": sid,
            "pages_unwarped": {1: page},
            "boxes": [
                {
                    "qid": "q2",
                    "rid": i + 1,
                    "page": 1,
                    "bbox": [400, 600 + 120 * i, 60, 60],
                    "correct": 1 if letter == "A" else 0,
                    "is_checked": letter == "A",
                    "status": "CHECKED" if letter == "A" else "UNCHECKED",
                }
                for i, letter in enumerate("ABC")
            ],
            "short_answers": [
                {
                    "qid": "q1",
                    "page": 1,
                    "bbox": [300, 1500, 1200, 300],
                    "status": "PENDING",
                    "crop_png": _as_u8(_image_bytes("PNG", color, (60, 30))),
                }
            ],
        }

    def score(sid: str) -> dict[str, Any]:
        return {
            "student_id": sid,
            "grade": 10.0,
            "grade_max": 20.0,
            "note_20": 10.0,
            "total_possible": 2.0,
            "questions": {
                "q1": {"type": "short", "points": 0.0, "max": 1.0, "status": "PENDING"},
                "q2": {"type": "qcm", "points": 1.0, "max": 1.0, "is_correct": True},
            },
        }

    payload = {
        "scan_results": {1: copy("1", (10, 60, 160)), 2: copy("2", (160, 40, 30))},
        "all_scores": {1: score("1"), 2: score("2")},
        "orphan_pages": [
            {
                "scan_page_idx": 3,
                "reason": "QR code illisible",
                "image_jpg": _as_u8(_image_bytes("JPEG", (230, 230, 230))),
                "has_markers": True,
            },
            {
                "scan_page_idx": 5,
                "reason": "QR code corrompu",
                "image_jpg": _as_u8(_image_bytes("JPEG", (200, 220, 240))),
                "has_markers": True,
            },
        ],
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    return eval_dir


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    eval_dir = _create_evaluation(tmp_path)
    token = "test-lot-b-token"
    app = create_app(base_dir=tmp_path, session_token=token, allow_testserver=True, preview_dir=tmp_path / "_prev")
    return {
        "app": app,
        "client": TestClient(app),
        "headers": {"X-AMC-Token": token},
        "eval_dir": eval_dir,
        "base": f"/api/correction/evaluations/{EVAL_ID}",
    }


def _wait_job(app: Any, job_id: str) -> Any:
    job = app.state.job_manager.get(job_id)
    assert job is not None
    assert job.wait(60), "tâche de fond non terminée"
    return job


def _session(eval_dir: Path) -> dict[str, Any]:
    payload, _source = load_session(str(eval_dir), with_blobs=False)
    return payload


def _is_webp(content: bytes) -> bool:
    return content[:4] == b"RIFF" and content[8:12] == b"WEBP"


# --------------------------------------------------------------------------- pages orphelines


def test_orphans_listing_and_webp(env) -> None:
    client, headers, base = env["client"], env["headers"], env["base"]

    r = client.get(f"{base}/orphelines", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    assert [o["index"] for o in data["orphans"]] == [0, 1]
    assert data["orphans"][0] == {"index": 0, "page_num": 3, "reason": "QR code illisible", "has_image": True}
    assert {c["copy_id"]: c["pages"] for c in data["copies"]} == {"1": [1], "2": [1]}
    assert {c["copy_id"]: c["student_name"] for c in data["copies"]} == {"1": "DUPONT Alice", "2": "MARTIN Bruno"}

    r_img = client.get(f"{base}/orphelines/1.webp", headers=headers)
    assert r_img.status_code == 200
    assert r_img.headers["content-type"] == "image/webp"
    assert _is_webp(r_img.content)

    assert client.get(f"{base}/orphelines/9.webp", headers=headers).status_code == 404
    assert client.get(f"{base}/orphelines", headers={}).status_code == 403


def test_assign_orphan_attaches_page_and_removes_orphan(env) -> None:
    client, headers, base, eval_dir = env["client"], env["headers"], env["base"], env["eval_dir"]

    r = client.post(f"{base}/orphelines/0/rattacher", headers=headers, json={"copy_id": "1", "page_num": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["count"] == 1
    assert body["orphans"][0]["page_num"] == 5  # l'orpheline restante est réindexée en 0
    assert body["assigned"] == {"copy_id": "1", "page_num": 2, "omr_read": False}

    session = _session(eval_dir)
    assert sorted(session["scan_results"][1]["pages_unwarped"]) == [1, 2]
    assert len(session["orphan_pages"]) == 1

    r_pages = client.get(f"{base}/copies/1/pages", headers=headers)
    assert r_pages.json()["pages"] == [1, 2]
    r_img = client.get(f"{base}/copies/1/pages/2.webp?annotated=0", headers=headers)
    assert r_img.status_code == 200 and _is_webp(r_img.content)

    # Page déjà présente → 400 ; numéro de page hors bornes → 400 ; index inconnu → 404
    dup = client.post(f"{base}/orphelines/0/rattacher", headers=headers, json={"copy_id": "1", "page_num": 2})
    assert dup.status_code == 400
    bad = client.post(f"{base}/orphelines/0/rattacher", headers=headers, json={"copy_id": "1", "page_num": 99})
    assert bad.status_code == 400
    missing = client.post(f"{base}/orphelines/7/rattacher", headers=headers, json={"copy_id": "1", "page_num": 3})
    assert missing.status_code == 404
    assert len(_session(eval_dir)["orphan_pages"]) == 1


def test_assign_orphan_respects_project_lock(env) -> None:
    client, headers, base, eval_dir = env["client"], env["headers"], env["base"], env["eval_dir"]
    with ProjectLock(eval_dir, owner="tkinter"):
        r = client.post(f"{base}/orphelines/0/rattacher", headers=headers, json={"copy_id": "2", "page_num": 2})
    assert r.status_code == 409
    assert "tkinter" in r.json()["detail"]
    session = _session(eval_dir)
    assert len(session["orphan_pages"]) == 2
    assert sorted(session["scan_results"][2]["pages_unwarped"]) == [1]


def test_assign_orphan_creates_missing_copy(env) -> None:
    client, headers, base, eval_dir = env["client"], env["headers"], env["base"], env["eval_dir"]
    r = client.post(
        f"{base}/orphelines/1/rattacher",
        headers=headers,
        json={"copy_id": 7, "page_num": 1, "rotate": 180, "student_id": "3"},
    )
    assert r.status_code == 200, r.text
    results = _session(eval_dir)["scan_results"]
    assert 7 in results  # même type de clé (int) que les copies existantes
    assert sorted(results[7]["pages_unwarped"]) == [1]
    assert results[7]["student_id"] == "3"
    assert r.json()["assigned"]["rotate"] == 180


def test_orphan_rotate_webp_and_dismiss(env) -> None:
    client, headers, base, eval_dir = env["client"], env["headers"], env["base"], env["eval_dir"]
    # Noms d'élèves exposés dans /orphelines
    listing = client.get(f"{base}/orphelines", headers=headers)
    assert listing.status_code == 200
    data = listing.json()
    assert any(c.get("student_name") for c in data["copies"])
    assert "unassigned_students" in data

    # Prévisualisation pivotée 180°
    rot_ok = client.get(f"{base}/orphelines/0.webp?rotate=180", headers=headers)
    assert rot_ok.status_code == 200
    assert rot_ok.headers["content-type"] == "image/webp"
    assert client.get(f"{base}/orphelines/0.webp?rotate=45", headers=headers).status_code == 400

    # Ignorer une page blanche / inutile
    rem = client.post(f"{base}/orphelines/0/ignorer", headers=headers, json={})
    assert rem.status_code == 200, rem.text
    assert rem.json()["count"] == 1
    assert len(_session(eval_dir)["orphan_pages"]) == 1

    # Rattacher l'orpheline restante comme nouvelle copie inerte puis activer la notation via /relire
    att = client.post(f"{base}/orphelines/0/rattacher", headers=headers, json={"copy_id": "9", "page_num": 1})
    assert att.status_code == 200, att.text
    (eval_dir / "layout.csv").write_text(
        "copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n"
        "9;1;q1;SHORT;0;1;100000;200000\n"
        "10;1;q2;SHORT;0;1;100000;200000\n",
        encoding="utf-8",
    )
    rel = client.post(f"{base}/copies/9/relire", headers=headers, json={})
    assert rel.status_code == 200, rel.text
    body = rel.json()
    assert body["ok"] is True
    assert [it["qid"] for it in body["short_items"]] == ["q1"]

    # Supprimer cette copie de la session
    deleted = client.post(f"{base}/copies/9/supprimer", headers=headers, json={})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted_copy_id"] == "9"
    assert 9 not in _session(eval_dir)["scan_results"] and "9" not in _session(eval_dir)["scan_results"]


# --------------------------------------------------------------------------- pré-correction IA


def _fake_grader(calls: list[dict[str, Any]]):
    def fake(scan_results, answer_key, **kwargs):
        calls.append({"engine": kwargs.get("engine"), "target_qids": kwargs.get("target_qids")})
        assert answer_key["q1"]["expected_latex"] == "42"
        for data in scan_results.values():
            for sa in data["short_answers"]:
                assert isinstance(sa["crop_png"], np.ndarray)
                sa.update(
                    status="AUTO_CORRECT", is_correct=True, points=1.0, ai_latex="42", confidence=95.0, reason="ok"
                )
        if kwargs.get("on_progress"):
            kwargs["on_progress"](1, 1, "q1")
        return []

    return fake


def test_mosaic_ai_job_updates_session(env, monkeypatch) -> None:
    client, headers, base, eval_dir, app = env["client"], env["headers"], env["base"], env["eval_dir"], env["app"]
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("core.correction_pipeline.grade_evaluation_short_answers", _fake_grader(calls))

    r = client.post(f"{base}/mosaique/precorriger-ia", headers=headers, json={"engine": "ollama"})
    assert r.status_code == 202
    job = _wait_job(app, r.json()["job_id"])
    assert job.status == "done", job.error
    assert job.result["updated"] == 2 and job.result["eligible"] == 2
    assert calls == [{"engine": "ollama", "target_qids": None}]

    session = _session(eval_dir)
    sa = session["scan_results"][1]["short_answers"][0]
    assert sa["status"] == "AUTO_CORRECT" and sa["ai_latex"] == "42"
    assert session["all_scores"][1]["questions"]["q1"]["points"] == 1.0
    grades = json.loads((eval_dir / "short_answers_grades.json").read_text(encoding="utf-8"))
    assert grades["1"]["q1"]["status"] == "AUTO_CORRECT"
    # Les crops restent des images (blobs) après sauvegarde
    blobs = load_session(str(eval_dir), with_blobs=True)[0]
    assert isinstance(blobs["scan_results"][1]["short_answers"][0]["crop_png"], np.ndarray)
    # Ollama est local : aucun appel distant journalisé
    assert app.state.privacy_state.journal() == []


def test_mosaic_ai_local_only_blocks_remote_engines(env, monkeypatch) -> None:
    client, headers, base, app = env["client"], env["headers"], env["base"], env["app"]
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("core.correction_pipeline.grade_evaluation_short_answers", _fake_grader(calls))

    # Distant autorisé : l'appel est journalisé dans le tableau de bord RGPD
    r = client.post(f"{base}/mosaique/precorriger-ia", headers=headers, json={"engine": "albert"})
    assert r.status_code == 202
    assert _wait_job(app, r.json()["job_id"]).status == "done"
    assert [e["fournisseur"] for e in app.state.privacy_state.journal()] == ["albert"]

    app.state.privacy_state.lock_local_only()
    for engine in ("albert", "auto", "claude", "agy"):
        blocked = client.post(f"{base}/mosaique/precorriger-ia", headers=headers, json={"engine": engine})
        assert blocked.status_code == 403, engine
        assert "local" in blocked.json()["detail"]
    assert client.post(f"{base}/mosaique/precorriger-ia", headers=headers, json={"engine": "gpt"}).status_code == 400
    assert len(calls) == 1

    with pytest.raises(svc.CorrectionForbiddenError):
        svc.check_ai_engine_allowed(app.state.privacy_state, "auto")
    assert svc.check_ai_engine_allowed(app.state.privacy_state, "ollama") == "ollama"


def test_mosaic_ai_job_lock_conflict(env, monkeypatch) -> None:
    client, headers, base, eval_dir, app = env["client"], env["headers"], env["base"], env["eval_dir"], env["app"]
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("core.correction_pipeline.grade_evaluation_short_answers", _fake_grader(calls))
    with ProjectLock(eval_dir, owner="tkinter"):
        r = client.post(f"{base}/mosaique/precorriger-ia", headers=headers, json={})
        assert r.status_code == 202
        job = _wait_job(app, r.json()["job_id"])
    assert job.status == "error"
    assert calls == []
    assert _session(eval_dir)["scan_results"][1]["short_answers"][0]["status"] == "PENDING"


# --------------------------------------------------------------------------- PDF annotés fusionnés


def _merge(env: dict[str, Any], **body: Any) -> Any:
    r = env["client"].post(f"{env['base']}/copies/fusionner-pdf", headers=env["headers"], json=body)
    assert r.status_code == 202
    assert r.json()["download_url"].endswith("/copies/fusionnees.pdf")
    job = _wait_job(env["app"], r.json()["job_id"])
    assert job.status == "done", job.error
    return job.result


def test_merged_pdf_rendered_from_session(env) -> None:
    client, headers, base = env["client"], env["headers"], env["base"]
    assert client.get(f"{base}/copies/fusionnees.pdf", headers=headers).status_code == 404

    result = _merge(env)
    assert result["source"] == "session"
    assert result["copies"] == 2 and result["pages"] == 2

    r = client.get(f"{base}/copies/fusionnees.pdf", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
    with pymupdf.open(stream=r.content, filetype="pdf") as doc:
        assert doc.page_count == 2
    assert (env["eval_dir"] / "exports" / svc.MERGED_PDF_NAME).is_file()


def test_merged_pdf_reuses_fresh_copies_corrigees(env) -> None:
    copies_dir = env["eval_dir"] / "copies_corrigees"
    copies_dir.mkdir()
    future = time.time() + 60
    for copy_id, pages in (("10", 1), ("2", 2)):
        with pymupdf.open() as doc:
            for _ in range(pages):
                doc.new_page()
            path = copies_dir / f"copie_{copy_id}_corrige.pdf"
            doc.save(str(path))
        os.utime(path, (future, future))

    result = _merge(env)
    assert result["source"] == "copies_corrigees"
    assert result["copies"] == 2 and result["pages"] == 3

    # « Régénérer » ignore copies_corrigees/ et repart de la session
    regenerated = _merge(env, regenerate=True)
    assert regenerated["source"] == "session" and regenerated["pages"] == 2
