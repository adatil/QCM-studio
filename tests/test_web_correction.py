"""Tests de l'écran Correction et de la mosaïque des réponses courtes."""

from __future__ import annotations

import base64
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.project_lock import ProjectLock
from core.session_store import load_session, save_session
from web.app import create_app


def _make_png_bytes(color: tuple[int, int, int] = (20, 80, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (48, 24), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _create_fake_evaluation(tmp_path: Path) -> tuple[Path, str]:
    """Crée une évaluation factice complète dans ``tmp_path`` (jamais le vrai evaluations/)."""
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-04_ds1"
    eval_dir.mkdir(parents=True, exist_ok=True)

    (eval_dir / "meta.json").write_text(
        json.dumps(
            {
                "name": "DS1 Automatismes",
                "classe": "2nde",
                "subject": "automatismes",
                "date": "2026-12-04",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    (eval_dir / "students.csv").write_text(
        "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n",
        encoding="utf-8",
    )

    crop1 = _make_png_bytes((20, 90, 170))
    crop2 = _make_png_bytes((180, 50, 40))
    extra_page = _make_png_bytes((240, 240, 240))

    answer_key = {
        "q1": {
            "qid": "q1",
            "type": "short",
            "statement": "Calculer 3/4 + 1/4",
            "expected": "1",
            "points": 1.0,
        },
        "q2": {
            "qid": "q2",
            "type": "qcm",
            "correct": ["A"],
            "points": 1.0,
        },
    }
    (eval_dir / "answer_key.json").write_text(
        json.dumps(answer_key, ensure_ascii=False),
        encoding="utf-8",
    )

    scan_results = {
        "1": {
            "student_id": "1",
            "student_name": "DUPONT Alice",
            "pages": {1: extra_page},
            "answers": {"q2": ["A"]},
            "short_answers": [
                {
                    "qid": "q1",
                    "status": "PENDING",
                    "points": None,
                    "is_correct": None,
                    "ai_latex": "1",
                    "ai_verdict": "OK",
                    "ai_confidence": 0.95,
                    "crop_png": base64.b64encode(crop1).decode("ascii"),
                }
            ],
        },
        "2": {
            "student_id": "2",
            "student_name": "MARTIN Bruno",
            "pages": {1: extra_page},
            "answers": {"q2": ["B"]},
            "short_answers": [
                {
                    "qid": "q1",
                    "status": "PENDING",
                    "points": None,
                    "is_correct": None,
                    "ai_latex": "1",
                    "ai_verdict": "OK",
                    "ai_confidence": 0.92,
                    "crop_png": base64.b64encode(crop2).decode("ascii"),
                }
            ],
        },
    }

    payload = {
        "scan_results": scan_results,
        "all_scores": {
            "1": {"score": 1.0, "max_score": 2.0, "note_20": 10.0, "student_name": "DUPONT Alice"},
            "2": {"score": 0.0, "max_score": 2.0, "note_20": 0.0, "student_name": "MARTIN Bruno"},
        },
        "answer_key": answer_key,
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    return eval_dir, "2nde~2026-12-04_ds1"


@pytest.fixture
def env(tmp_path: Path):
    eval_dir, eval_id = _create_fake_evaluation(tmp_path)
    token = "test-correction-token"
    app = create_app(
        base_dir=tmp_path,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
    )
    client = TestClient(app)
    headers = {"X-AMC-Token": token}
    return {
        "client": client,
        "headers": headers,
        "eval_dir": eval_dir,
        "eval_id": eval_id,
        "tmp_path": tmp_path,
    }


def test_correction_requires_token(env) -> None:
    client = env["client"]
    eval_id = env["eval_id"]
    for path in (
        "/correction",
        "/api/correction/evaluations",
        f"/api/correction/evaluations/{eval_id}",
        f"/api/correction/evaluations/{eval_id}/mosaique",
        f"/api/correction/evaluations/{eval_id}/pronote",
    ):
        assert client.get(path).status_code == 403


def test_correction_page_renders_strict_csp(env) -> None:
    resp = env["client"].get("/correction", headers=env["headers"])
    assert resp.status_code == 200
    html = resp.text
    assert "http://" not in html and "https://" not in html
    assert "<style" not in html.lower()
    assert not re.search(r'\sstyle\s*=', html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    # Aucun nom d'élève injecté dans le HTML initial
    assert "DUPONT" not in html
    assert "MARTIN" not in html


def test_evaluations_list_and_overview_anonymous_by_default(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]

    r_list = client.get("/api/correction/evaluations", headers=headers)
    assert r_list.status_code == 200
    evals = r_list.json()["evaluations"]
    assert len(evals) == 1
    assert evals[0]["id"] == eval_id
    assert evals[0]["locked"] is False

    # Par défaut, les noms d'élèves sont masqués (RGPD)
    r_anon = client.get(f"/api/correction/evaluations/{eval_id}", headers=headers)
    assert r_anon.status_code == 200
    data_anon = r_anon.json()
    assert len(data_anon["copies"]) == 2
    assert all(c["student_name"] is None for c in data_anon["copies"])
    assert "DUPONT" not in r_anon.text

    # Avec ?noms=1, les noms apparaissent à la demande
    r_named = client.get(f"/api/correction/evaluations/{eval_id}?noms=1", headers=headers)
    assert r_named.status_code == 200
    names = {c["student_name"] for c in r_named.json()["copies"]}
    assert "DUPONT Alice" in names
    assert "MARTIN Bruno" in names


def test_mosaic_and_webp_crop(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]

    r_qs = client.get(f"/api/correction/evaluations/{eval_id}/mosaique", headers=headers)
    assert r_qs.status_code == 200
    qs = r_qs.json()["questions"]
    assert len(qs) == 1
    assert qs[0]["qid"] == "q1"
    assert qs[0]["pending"] == 2

    r_m = client.get(f"/api/correction/evaluations/{eval_id}/mosaique/q1", headers=headers)
    assert r_m.status_code == 200
    mosaic = r_m.json()
    assert len(mosaic["items"]) == 2
    assert all(it["student_name"] is None for it in mosaic["items"])
    assert all(it["has_crop"] is True for it in mosaic["items"])
    # Les deux copies ont ai_latex == "1" -> 1 groupe IA de taille 2
    assert len(mosaic["groups"]) >= 1
    assert mosaic["groups"][0]["count"] == 2

    # Vignette WebP valide
    r_img = client.get(f"/api/correction/evaluations/{eval_id}/vignettes/1/q1.webp", headers=headers)
    assert r_img.status_code == 200
    assert r_img.headers["content-type"] == "image/webp"
    assert r_img.content[:4] == b"RIFF" and r_img.content[8:12] == b"WEBP"


def test_grade_batch_updates_session_and_preserves_pages(env) -> None:
    client, headers, eval_id, eval_dir = (
        env["client"],
        env["headers"],
        env["eval_id"],
        env["eval_dir"],
    )
    pages_dir = eval_dir / "pages"
    pages_before = sorted(p.name for p in pages_dir.iterdir()) if pages_dir.exists() else []

    r_grade = client.post(
        f"/api/correction/evaluations/{eval_id}/mosaique/q1/noter",
        headers=headers,
        json={"copy_ids": ["1"], "points": 1.0, "is_correct": True, "comment": "Très bien"},
    )
    assert r_grade.status_code == 200
    data = r_grade.json()
    by_copy = {str(it["copy_id"]): it for it in data["items"]}
    assert by_copy["1"]["validated"] is True
    assert by_copy["1"]["points"] == 1.0
    assert by_copy["1"]["comment"] == "Très bien"

    # Vérifier la persistance compatible Tkinter (statut VALIDATED + short_answers_grades.json + pages intactes)
    reloaded, _source = load_session(str(eval_dir), with_blobs=False)
    assert reloaded["scan_results"]["1"]["short_answers"][0]["status"] == "VALIDATED"
    assert (eval_dir / "short_answers_grades.json").is_file()
    if pages_before:
        pages_after = sorted(p.name for p in pages_dir.iterdir())
        assert pages_after == pages_before


def test_grade_group_marks_all_matching_copies(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]

    r = client.post(
        f"/api/correction/evaluations/{eval_id}/mosaique/q1/noter-groupe",
        headers=headers,
        json={"target_ai_latex": "1", "points": 1.0, "is_correct": True},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["updated_count"] == 2
    assert all(it["validated"] is True for it in body["mosaic"]["items"])


def test_lock_conflict_returns_409_without_leaking_path(env) -> None:
    client, headers, eval_id, eval_dir = (
        env["client"],
        env["headers"],
        env["eval_id"],
        env["eval_dir"],
    )
    with ProjectLock(eval_dir, owner="tkinter"):
        r = client.post(
            f"/api/correction/evaluations/{eval_id}/mosaique/q1/noter",
            headers=headers,
            json={"copy_ids": ["1"], "points": 1.0, "is_correct": True},
        )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "tkinter" in detail
    assert str(eval_dir) not in detail
    assert ".amc_studio.lock" not in detail


def test_pronote_tsv_includes_absents(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    r = client.get(f"/api/correction/evaluations/{eval_id}/pronote", headers=headers)
    assert r.status_code == 200
    text = r.text
    assert "DUPONT" in text
    assert "MARTIN" in text
    assert "CURIE" in text
    assert "Abs" in text


@pytest.mark.parametrize("bad_eval", ["..~secret", "2nde~..%2Fsecret", "bad..id", "inexistant~ds"])
def test_path_traversal_and_invalid_eval_rejected(env, bad_eval: str) -> None:
    r = env["client"].get(f"/api/correction/evaluations/{bad_eval}", headers=env["headers"])
    assert r.status_code in (400, 404)



def test_copy_viewer_pages_and_webp(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    r_pages = client.get(f"/api/correction/evaluations/{eval_id}/copies/1/pages", headers=headers)
    assert r_pages.status_code == 200
    assert r_pages.json()["pages"] == [1]

    r_img = client.get(f"/api/correction/evaluations/{eval_id}/copies/1/pages/1.webp", headers=headers)
    assert r_img.status_code == 200
    assert r_img.headers["content-type"] == "image/webp"
    assert r_img.content[:4] == b"RIFF" and r_img.content[8:12] == b"WEBP"


def _create_tkinter_like_evaluation(tmp_path: Path) -> str:
    """Évaluation au format réel Tkinter : pages sous ``pages_unwarped`` et réponses ``AUTO_*``."""
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-05_ds2"
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "meta.json").write_text(
        json.dumps({"name": "DS2", "classe": "2nde", "subject": "automatismes", "date": "2026-12-05"}),
        encoding="utf-8",
    )
    (eval_dir / "students.csv").write_text(
        "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n", encoding="utf-8"
    )
    buf = io.BytesIO()
    Image.new("RGB", (120, 160), color=(235, 235, 235)).save(buf, format="PNG")
    page = buf.getvalue()

    def short(status: str, points: float | None) -> dict:
        return {"qid": "q1", "status": status, "points": points, "is_correct": bool(points), "ai_latex": "1"}

    def score(sid: str, pts: float, status: str) -> dict:
        return {
            "student_id": sid,
            "grade": pts,
            "grade_max": 1.0,
            "note_20": pts * 20.0,
            "questions": {"q1": {"type": "short", "points": pts, "max": 1.0, "status": status}},
        }

    def copy(sid: str, pages: dict, sa: dict) -> dict:
        # Clé « pages_unwarped » (et non « pages ») comme dans les vraies sessions Tkinter
        return {"student_id": sid, "pages_unwarped": pages, "short_answers": [sa]}

    payload = {
        "scan_results": {
            1: copy("1", {1: page, 2: page}, short("AUTO_CORRECT", 1.0)),
            2: copy("2", {1: page}, short("AUTO_INCORRECT", 0.0)),
            3: copy("3", {1: page}, short("PENDING", None)),
        },
        "all_scores": {
            1: score("1", 1.0, "AUTO_CORRECT"),
            2: score("2", 0.0, "AUTO_INCORRECT"),
            3: score("3", 0.0, "PENDING"),
        },
        "scoring_mode": "mz1",
        "grade_scale": 1.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    # Décision enregistrée par Tkinter hors session : la copie 3 a été validée juste
    (eval_dir / "short_answers_grades.json").write_text(
        json.dumps({"3": {"q1": {"status": "VALIDATED", "is_correct": True, "points": 1.0, "ai_latex": "1"}}}),
        encoding="utf-8",
    )
    return "2nde~2026-12-05_ds2"


def test_tkinter_pages_unwarped_viewer_and_name_header(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])
    base = f"/api/correction/evaluations/{eval_id}"

    r_pages = client.get(f"{base}/copies/1/pages", headers=headers)
    assert r_pages.status_code == 200
    assert r_pages.json()["pages"] == [1, 2]

    for url in (f"{base}/copies/1/pages/2.webp", f"{base}/noms/1/entete.webp"):
        r_img = client.get(url, headers=headers)
        assert r_img.status_code == 200, url
        assert r_img.headers["content-type"] == "image/webp"
        assert r_img.content[:4] == b"RIFF" and r_img.content[8:12] == b"WEBP"

    assert client.get(f"{base}/copies/1/pages/3.webp", headers=headers).status_code == 404

    r_names = client.get(f"{base}/noms", headers=headers)
    assert r_names.status_code == 200
    assert all(c["has_header_crop"] for c in r_names.json()["copies"])


_VIEWER_PAGE_SIZE = (620, 877)  # A4 au quart de 300 DPI : échelle 0,25 sur les bbox


def _create_viewer_evaluation(tmp_path: Path) -> tuple[Path, str]:
    """Évaluation avec cases QCM (bbox) et zone de réponse courte, pour la visionneuse."""
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-06_ds3"
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "meta.json").write_text(
        json.dumps({"name": "DS3", "classe": "2nde", "date": "2026-12-06", "paper_format": "A4"}),
        encoding="utf-8",
    )
    (eval_dir / "students.csv").write_text(
        "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n", encoding="utf-8"
    )
    answer_key = {
        "q1": {"type": "short", "expected_display": "1"},
        "q2": {"type": "qcm", "correct": ["A"]},
    }
    (eval_dir / "answer_key.json").write_text(json.dumps(answer_key), encoding="utf-8")
    buf = io.BytesIO()
    Image.new("RGB", _VIEWER_PAGE_SIZE, color=(250, 250, 250)).save(buf, format="PNG")
    page = buf.getvalue()

    def boxes(checked: str) -> list[dict]:
        return [
            {
                "qid": "q2",
                "rid": i + 1,
                "page": 1,
                "bbox": [400, 600 + 120 * i, 60, 60],
                "correct": 1 if letter == "A" else 0,
                "is_checked": letter == checked,
                "status": "CHECKED" if letter == checked else "UNCHECKED",
            }
            for i, letter in enumerate("ABC")
        ]

    def short() -> dict:
        return {"qid": "q1", "page": 1, "bbox": [300, 1500, 1200, 300], "status": "PENDING", "ai_latex": "1"}

    def score(sid: str) -> dict:
        return {
            "student_id": sid,
            "grade": 0.0,
            "grade_max": 20.0,
            "note_20": 0.0,
            "total_possible": 2.0,
            "questions": {
                "q1": {"type": "short", "points": 0.0, "max": 1.0, "status": "PENDING"},
                "q2": {"type": "qcm", "points": 0.0, "max": 1.0, "is_correct": False},
            },
        }

    def copy(sid: str, checked: str) -> dict:
        return {
            "student_id": sid,
            "pages_unwarped": {1: page},
            "boxes": boxes(checked),
            "short_answers": [short()],
        }

    payload = {
        "scan_results": {1: copy("1", "B"), 2: copy("2", "C")},
        "all_scores": {1: score("1"), 2: score("2")},
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    return eval_dir, "2nde~2026-12-06_ds3"


def test_copy_detail_lists_qcm_and_short_items(env) -> None:
    client, headers = env["client"], env["headers"]
    _eval_dir, eval_id = _create_viewer_evaluation(env["tmp_path"])

    r = client.get(f"/api/correction/evaluations/{eval_id}/copies/1", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["copy_id"] == "1"
    assert data["anonymous_label"] == "Copie #1"
    assert data["student_name"] is None  # RGPD : anonyme par défaut
    assert "DUPONT" not in r.text
    assert data["pages"] == [1]
    assert data["score"] == 0.0 and data["max_score"] == 20.0

    (qcm,) = data["qcm_items"]
    assert qcm["qid"] == "q2"
    assert qcm["available_letters"] == ["A", "B", "C"]
    assert qcm["checked_letters"] == ["B"]
    assert qcm["correct_letters"] == ["A"]
    assert qcm["is_correct"] is False

    (sa,) = data["short_items"]
    assert sa["qid"] == "q1"
    assert sa["status"] == "PENDING"
    assert sa["max_points"] == 1.0
    assert sa["has_crop"] is False

    r_named = client.get(f"/api/correction/evaluations/{eval_id}/copies/1?noms=1", headers=headers)
    assert r_named.json()["student_name"] == "DUPONT Alice"

    assert client.get(f"/api/correction/evaluations/{eval_id}/copies/99", headers=headers).status_code == 404


def test_copy_page_annotated_and_rotated(env) -> None:
    client, headers = env["client"], env["headers"]
    _eval_dir, eval_id = _create_viewer_evaluation(env["tmp_path"])
    base = f"/api/correction/evaluations/{eval_id}/copies/1/pages/1.webp"

    def fetch(query: str) -> Image.Image:
        resp = client.get(f"{base}?{query}", headers=headers)
        assert resp.status_code == 200, query
        assert resp.headers["content-type"] == "image/webp"
        assert resp.content[:4] == b"RIFF" and resp.content[8:12] == b"WEBP"
        return Image.open(io.BytesIO(resp.content)).convert("RGB")

    raw = fetch("annotated=0&rotate=0")
    annotated = fetch("annotated=1&rotate=0")
    rotated = fetch("annotated=1&rotate=180")
    width, height = _VIEWER_PAGE_SIZE
    assert raw.size == annotated.size == rotated.size == (width, height)

    # Bord gauche du cadre de la réponse courte : x = 300 × 0,25, y ≈ 1600 × 0,25
    x, y = 76, 400
    assert sum(raw.getpixel((x, y))) > 700  # page brute : blanc
    assert sum(annotated.getpixel((x, y))) < 600  # cadre gris « non noté »
    assert sum(rotated.getpixel((width - 1 - x, height - 1 - y))) < 600  # même cadre après 180°

    bad = client.get(f"{base}?rotate=45", headers=headers)
    assert bad.status_code == 400


def test_copy_viewer_edit_qcm_rescores_and_respects_lock(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _create_viewer_evaluation(env["tmp_path"])
    url = f"/api/correction/evaluations/{eval_id}/copies/1/qcm/q2"

    r = client.post(url, headers=headers, json={"letters": ["A"]})
    assert r.status_code == 200
    data = r.json()
    (qcm,) = data["qcm_items"]
    assert qcm["checked_letters"] == ["A"]
    assert qcm["is_correct"] is True
    assert qcm["points"] == 1.0
    assert data["score"] == 10.0  # 1 point sur 2 → 10 / 20
    assert data["note_20"] == 10.0

    def checked_boxes() -> list[bool]:
        reloaded, _source = load_session(str(eval_dir), with_blobs=False)
        results = reloaded["scan_results"]
        copy = results.get(1) or results.get("1")
        return [b["is_checked"] for b in copy["boxes"]]

    assert checked_boxes() == [True, False, False]

    # Lettre inexistante → 400 ; question inconnue → 404
    assert client.post(url, headers=headers, json={"letters": ["E"]}).status_code == 400
    r_unknown = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/1/qcm/q9", headers=headers, json={"letters": []}
    )
    assert r_unknown.status_code == 404

    # Verrou détenu par Tkinter → 409, session inchangée
    with ProjectLock(eval_dir, owner="tkinter"):
        r_locked = client.post(url, headers=headers, json={"letters": ["B"]})
    assert r_locked.status_code == 409
    assert "tkinter" in r_locked.json()["detail"]
    assert checked_boxes() == [True, False, False]


def test_copy_viewer_grades_short_answer(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _create_viewer_evaluation(env["tmp_path"])

    r = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/2/courtes/q1", headers=headers, json={"points": 0.5}
    )
    assert r.status_code == 200
    data = r.json()
    (sa,) = data["short_items"]
    assert sa["status"] == "VALIDATED"
    assert sa["verdict"] == "partial"
    assert sa["points"] == 0.5
    assert data["score"] == 5.0  # 0,5 point sur 2 → 5 / 20
    assert (eval_dir / "short_answers_grades.json").is_file()

    bad = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/2/courtes/q1", headers=headers, json={"points": 2}
    )
    assert bad.status_code == 400


def test_overview_ai_pregraded_copies_are_not_flagged(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])

    r = client.get(f"/api/correction/evaluations/{eval_id}", headers=headers)
    assert r.status_code == 200
    data = r.json()
    by_copy = {c["copy_id"]: c for c in data["copies"]}
    assert by_copy["1"]["status"] == "pre_ia"
    assert by_copy["2"]["status"] == "pre_ia"
    assert by_copy["1"]["short_done"] == 1 and by_copy["1"]["short_auto"] == 1
    # short_answers_grades.json fusionné en lecture : la copie 3 est validée
    assert by_copy["3"]["status"] == "corrigee"
    assert by_copy["3"]["short_done"] == 1
    # Les réponses AUTO_* restent confirmables (compteur « à valider » inchangé)
    assert data["kpis"]["short_pending_count"] == 2
    assert data["kpis"]["short_auto_count"] == 2


def test_confirm_all_ai_endpoint(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    r = client.post(f"/api/correction/evaluations/{eval_id}/mosaique/confirmer-ia", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert "updated_count" in body
    assert "questions" in body


def test_confirm_ai_endpoint_scoped_by_qid(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])

    # Ajoute une seconde question q2 en AUTO_INCORRECT sur la copie 1
    eval_dir = env["tmp_path"] / "evaluations" / eval_id.replace("~", "/")
    session, _ = load_session(str(eval_dir))
    assert session is not None
    session["scan_results"][1]["short_answers"].append(
        {"qid": "q2", "status": "AUTO_INCORRECT", "is_correct": False, "points": 0.0, "max_points": 1.0}
    )
    session["all_scores"][1]["questions"]["q2"] = {
        "type": "short",
        "points": 0.0,
        "max": 1.0,
        "status": "AUTO_INCORRECT",
    }
    save_session(str(eval_dir), session, prune=True)

    # Confirmation ciblée sur q1 uniquement : q2 reste AUTO_INCORRECT
    r1 = client.post(
        f"/api/correction/evaluations/{eval_id}/mosaique/confirmer-ia",
        headers=headers,
        json={"qid": "q1"},
    )
    assert r1.status_code == 200
    assert r1.json()["updated_count"] == 2  # copie 1 (q1) + copie 2 (q1)

    after_q1, _ = load_session(str(eval_dir))
    assert after_q1 is not None
    by_qid_c1 = {sa["qid"]: sa for sa in after_q1["scan_results"][1]["short_answers"]}
    assert by_qid_c1["q1"]["status"] == "VALIDATED"
    assert by_qid_c1["q2"]["status"] == "AUTO_INCORRECT"

    # Confirmation globale (sans qid) : valide q2 restante
    r2 = client.post(
        f"/api/correction/evaluations/{eval_id}/mosaique/confirmer-ia",
        headers=headers,
        json={},
    )
    assert r2.status_code == 200
    assert r2.json()["updated_count"] == 1


def test_update_grade_scale_and_persistence(env) -> None:
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])

    # Passage sur /5 : toutes les notes sont recalculées sur 5 et evaluation.grade_scale vaut 5.0
    r5 = client.post(
        f"/api/correction/evaluations/{eval_id}/echelle",
        headers=headers,
        json={"grade_scale": 5},
    )
    assert r5.status_code == 200
    body5 = r5.json()
    assert body5["grade_scale"] == 5.0
    ov5 = body5["overview"]
    assert ov5["evaluation"]["grade_scale"] == 5.0
    assert ov5["kpis"]["grade_max"] == 5.0
    by_copy = {c["copy_id"]: c for c in ov5["copies"]}
    assert by_copy["1"]["score"] == 5.0
    assert by_copy["1"]["max_score"] == 5.0

    # Une action ultérieure (confirmation IA) ne doit pas faire repasser l'échelle sur /20
    r_ia = client.post(
        f"/api/correction/evaluations/{eval_id}/mosaique/confirmer-ia",
        headers=headers,
        json={},
    )
    assert r_ia.status_code == 200
    ov_after = client.get(f"/api/correction/evaluations/{eval_id}", headers=headers).json()
    assert ov_after["evaluation"]["grade_scale"] == 5.0
    assert ov_after["kpis"]["grade_max"] == 5.0

    # Passage en points bruts (grade_scale = None) : max_score = total_possible (1.0)
    r_raw = client.post(
        f"/api/correction/evaluations/{eval_id}/echelle",
        headers=headers,
        json={"grade_scale": None},
    )
    assert r_raw.status_code == 200
    ov_raw = r_raw.json()["overview"]
    assert ov_raw["evaluation"]["grade_scale"] is None
    assert ov_raw["kpis"]["grade_max"] == 1.0


def test_create_manual_copy_and_grade(env) -> None:
    """Saisie d'une copie sur feuille libre : création, notation QCM/courte et conservation des notes."""
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])
    eval_dir = env["tmp_path"] / "evaluations" / eval_id.replace("~", "/")
    (eval_dir / "answer_key.json").write_text(
        json.dumps({"q1": {"type": "short", "expected_latex": "1"}}),
        encoding="utf-8",
    )

    r = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/manuelle",
        headers=headers,
        json={"student_id": "3", "include_names": True},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    new_cid = body["copy_id"]
    assert new_cid == "4"
    assert body["overview"]["kpis"]["count"] == 4

    # La fiche de la nouvelle copie est accessible avec 0 page et la question courte en attente
    detail = client.get(f"/api/correction/evaluations/{eval_id}/copies/{new_cid}?noms=1", headers=headers).json()
    assert detail["pages"] == []
    assert detail["student_id"] == "3"
    assert len(detail["short_items"]) == 1
    assert detail["short_items"][0]["qid"] == "q1"

    # Saisie de la réponse textuelle -> pré-correction automatique (SymPy/équivalence)
    r_submit = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/{new_cid}/reponses",
        headers=headers,
        json={"short": {"q1": "1"}, "include_names": True},
    )
    assert r_submit.status_code == 200
    assert r_submit.json()["short_items"][0]["status"] == "AUTO_CORRECT"
    assert r_submit.json()["short_items"][0]["ai_latex"] == "1"

    r_wrong = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/{new_cid}/reponses",
        headers=headers,
        json={"short": {"q1": "99"}, "include_names": True},
    )
    assert r_wrong.status_code == 200
    assert r_wrong.json()["short_items"][0]["status"] == "AUTO_INCORRECT"

    # Notation finale de la réponse courte sur la copie feuille libre
    r_grade = client.post(
        f"/api/correction/evaluations/{eval_id}/copies/{new_cid}/courtes/q1",
        headers=headers,
        json={"points": 1.0},
    )
    assert r_grade.status_code == 200
    assert r_grade.json()["short_items"][0]["status"] == "VALIDATED"


def test_scan_pdf_rejects_non_pdf_file(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    r = client.post(
        f"/api/correction/evaluations/{eval_id}/scanner",
        headers=headers,
        files={"file": ("bad.txt", b"not a pdf", "text/plain")},
        data={"scoring_mode": "mz1", "grade_scale": "20"},
    )
    assert r.status_code == 400



def test_elea_manual_bundle_and_download(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    worksheet = (
        b"Identifiant,Nom complet,Adresse de courriel,Statut,Note,Note maximale\n"
        b"Participant 101,DUPONT Alice,alice@example.invalid,Aucun travail remis,,20\n"
        b"Participant 102,MARTIN Bruno,bruno@example.invalid,Aucun travail remis,,20\n"
    )

    r = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/bundle",
        headers=headers,
        files={"file": ("worksheet.csv", worksheet, "text/csv")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["csv_ready"] is True

    r_csv = client.get(f"/api/correction/evaluations/{eval_id}/elea/download/csv", headers=headers)
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "DUPONT Alice" in r_csv.text

    r_bad = client.get(f"/api/correction/evaluations/{eval_id}/elea/download/exe", headers=headers)
    assert r_bad.status_code == 400


def test_elea_bundle_with_semicolon_amc_csv(env) -> None:
    """Un students.csv au format Pronote/AMC (séparateur ';', sans colonne id) doit apparier les copies et générer le ZIP."""
    client, headers = env["client"], env["headers"]
    eval_id = _create_tkinter_like_evaluation(env["tmp_path"])
    eval_dir = env["tmp_path"] / "evaluations" / eval_id.replace("~", "/")
    (eval_dir / "students.csv").write_text(
        "Nom;Prénom\nDUPONT;Alice\nMARTIN;Bruno\nCURIE;Chloé\n",
        encoding="utf-8",
    )

    worksheet = (
        b"Identifiant,Nom complet,Adresse de courriel,Statut,Note,Note maximale\n"
        b"Participant 101,DUPONT Alice,alice@example.invalid,Aucun travail remis,,20\n"
        b"Participant 102,MARTIN Bruno,bruno@example.invalid,Aucun travail remis,,20\n"
        b"Participant 103,CURIE Chlo\xc3\xa9,chloe@example.invalid,Aucun travail remis,,20\n"
    )
    r = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/bundle",
        headers=headers,
        files={"file": ("worksheet.csv", worksheet, "text/csv")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["zip_ready"] is True
    assert body["summary"]["matched"] == 3
    assert body["summary"]["pdfs_added"] == 3
    assert body["summary"]["unmatched_copies"] == []


_ELEA_COURSE_URL = "https://elea.example.invalid/course/view.php?id=42#section-3"
_ELEA_ASSIGN_URL = "https://elea.example.invalid/mod/assign/view.php?id=777"
_ELEA_WORKSHEET = (
    "Identifiant,Nom complet,Adresse de courriel,Statut,Note,Note maximale\n"
    "Participant 101,DUPONT Alice,alice@example.invalid,Aucun travail remis,,5\n"
    "Participant 102,MARTIN Bruno,bruno@example.invalid,Aucun travail remis,,5\n"
)


def _prepare_elea_evaluation(tmp_path: Path, scoring_mode: str = "mz1") -> tuple[Path, str]:
    """Évaluation « visionneuse » notée sur 5, avec matière dans meta.json."""
    eval_dir, eval_id = _create_viewer_evaluation(tmp_path)
    payload, _source = load_session(str(eval_dir), with_blobs=True)
    for score in payload["all_scores"].values():
        score["grade_max"] = 5.0
    payload["grade_scale"] = 5.0
    payload["scoring_mode"] = scoring_mode
    save_session(str(eval_dir), payload)
    meta = json.loads((eval_dir / "meta.json").read_text(encoding="utf-8"))
    meta["subject"] = "automatismes"
    (eval_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return eval_dir, eval_id


def _run_job(client: TestClient, headers: dict, job_id: str) -> tuple[str, object]:
    job = client.app.state.job_manager.get(job_id)
    assert job is not None and job.wait(timeout=60)
    events = client.get(f"/api/jobs/{job_id}/events", headers=headers)
    assert events.status_code == 200
    return events.text, job.result


def test_elea_config_defaults(env) -> None:
    import datetime

    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _prepare_elea_evaluation(env["tmp_path"])
    meta = json.loads((eval_dir / "meta.json").read_text(encoding="utf-8"))
    meta["elea_url"] = _ELEA_COURSE_URL
    (eval_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    r = client.get(f"/api/correction/evaluations/{eval_id}/elea/config", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["default_url"] == _ELEA_COURSE_URL
    assert data["default_url_kind"] == "course"
    assert data["default_title"] == f"automatismes-{datetime.date.today().isoformat()}"
    assert data["default_max_grade"] == 5.0

    r_missing = client.get("/api/correction/evaluations/2nde~inexistant/elea/config", headers=headers)
    assert r_missing.status_code == 404


def test_elea_sync_rejects_non_elea_url(env) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    url = f"/api/correction/evaluations/{eval_id}/elea/sync"
    for target in ("https://example.com", "https://example.com/index.php?id=3", "ftp://elea.invalid/course/x"):
        r = client.post(url, headers=headers, json={"target_url": target, "create_title": "DS"})
        assert r.status_code == 400, target
    # URL de cours sans titre de devoir : refus immédiat
    r_no_title = client.post(url, headers=headers, json={"target_url": _ELEA_COURSE_URL})
    assert r_no_title.status_code == 400


def test_elea_sync_job_saves_url_and_builds_pdfs(env, monkeypatch) -> None:
    import zipfile

    from core import elea_client
    from web.services import correction_service as svc

    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _prepare_elea_evaluation(env["tmp_path"], scoring_mode="proportional")
    calls: list[dict] = []
    modes: list[str] = []

    def fake_sync(target_url, profile_dir, out_dir, build_bundle_fn, create_title=None, section=None,
                  max_grade=20.0, status_cb=None):
        calls.append({"url": target_url, "title": create_title, "section": section, "max": max_grade})
        out = Path(out_dir)
        worksheet = out / "elea_worksheet_dl.csv"
        worksheet.write_text(_ELEA_WORKSHEET, encoding="utf-8")
        bundle = build_bundle_fn(
            str(worksheet), str(out / "elea_notes_import.csv"), str(out / "elea_copies_feedback.zip")
        )
        if status_cb:
            status_cb("Envoi simulé")
        return {"assign_url": _ELEA_ASSIGN_URL, "bundle": bundle, "grades_summary": "2 notes modifiées"}

    real_grader = svc._elea_grader

    def spy_grader(scoring_mode, grade_scale):
        modes.append(scoring_mode)
        return real_grader(scoring_mode, grade_scale)

    monkeypatch.setattr(elea_client, "sync_to_elea", fake_sync)
    monkeypatch.setattr(svc, "_elea_grader", spy_grader)
    url = f"/api/correction/evaluations/{eval_id}/elea/sync"

    r = client.post(
        url, headers=headers, json={"target_url": _ELEA_COURSE_URL, "create_title": "DS3", "max_grade": 5}
    )
    assert r.status_code == 202
    events, result = _run_job(client, headers, r.json()["job_id"])
    assert "event: done" in events
    assert calls[0] == {"url": _ELEA_COURSE_URL, "title": "DS3", "section": "3", "max": 5.0}
    assert modes == ["proportional"]  # barème de la session, pas « mz1 » en dur
    assert result["matched"] == 2 and result["pdfs_added"] == 2
    assert result["assign_url"] == _ELEA_ASSIGN_URL and result["url_saved"] is True
    assert "DUPONT" not in json.dumps(result)

    # URL du devoir mémorisée dans meta.json (autres clés préservées)
    meta = json.loads((eval_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["elea_url"] == _ELEA_ASSIGN_URL
    assert meta["subject"] == "automatismes" and meta["name"] == "DS3"

    # PDF annotés générés automatiquement et présents dans le ZIP Éléa
    for copy_id in ("1", "2"):
        pdf = eval_dir / "copies_corrigees" / f"copie_{copy_id}_corrige.pdf"
        assert pdf.is_file() and pdf.read_bytes().startswith(b"%PDF")
    with zipfile.ZipFile(eval_dir / "elea_export" / "elea_copies_feedback.zip") as zf:
        names = zf.namelist()
    assert len(names) == 2
    assert all(n.endswith("_assignsubmission_file_copie_corrigee.pdf") for n in names)

    # URL de devoir : ni titre ni section transmis à Éléa
    r2 = client.post(
        url, headers=headers, json={"target_url": _ELEA_ASSIGN_URL, "create_title": "Ignoré", "section": "2"}
    )
    assert r2.status_code == 202
    events2, _result2 = _run_job(client, headers, r2.json()["job_id"])
    assert "event: done" in events2
    assert calls[1]["title"] is None and calls[1]["section"] is None


def test_elea_manual_bundle_generates_annotated_pdfs(env) -> None:
    import zipfile

    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _prepare_elea_evaluation(env["tmp_path"])
    copies_dir = eval_dir / "copies_corrigees"
    assert not copies_dir.exists()

    r = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/bundle",
        headers=headers,
        files={"file": ("worksheet.csv", _ELEA_WORKSHEET.encode("utf-8"), "text/csv")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["zip_ready"] is True
    assert body["summary"]["matched"] == 2
    assert body["summary"]["pdfs_added"] == 2
    pdfs = sorted(p.name for p in copies_dir.glob("*.pdf"))
    assert pdfs == ["copie_1_corrige.pdf", "copie_2_corrige.pdf"]
    with zipfile.ZipFile(eval_dir / "elea_export" / "elea_copies_feedback.zip") as zf:
        assert len(zf.namelist()) == 2

    # PDF à jour (plus récents que la session) : pas de régénération au second export
    mtimes = {p.name: p.stat().st_mtime_ns for p in copies_dir.glob("*.pdf")}
    r2 = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/bundle",
        headers=headers,
        files={"file": ("worksheet.csv", _ELEA_WORKSHEET.encode("utf-8"), "text/csv")},
    )
    assert r2.status_code == 200
    assert {p.name: p.stat().st_mtime_ns for p in copies_dir.glob("*.pdf")} == mtimes


# --------------------------------------------------------------------------- noms : apprentissage & reconnaissance


def _create_names_evaluation(tmp_path: Path) -> tuple[Path, str]:
    """Deux copies anonymes avec bandeau de nom + une copie identifiée par QR-code."""
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-07_ds4"
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "meta.json").write_text(
        json.dumps({"name": "DS4", "classe": "2nde", "date": "2026-12-07"}), encoding="utf-8"
    )
    (eval_dir / "students.csv").write_text(
        "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n", encoding="utf-8"
    )

    def copy(sid: str, status: str, ocr: str, crop: bytes | None) -> dict:
        return {
            "student_id": sid,
            "name_crop": crop,
            "association": {"status": status, "confidence": 100.0 if sid else 0.0, "ocr_text": ocr},
            "short_answers": [],
        }

    def score(sid: str) -> dict:
        return {
            "student_id": sid,
            "grade": 0.0,
            "grade_max": 20.0,
            "note_20": 0.0,
            "total_possible": 1.0,
            "questions": {"q2": {"type": "qcm", "points": 0.0, "max": 1.0, "is_correct": False}},
        }

    payload = {
        "scan_results": {
            1: copy("", "UNMATCHED", "DUPOMT Alise", _make_png_bytes((30, 30, 30))),
            2: copy("", "UNMATCHED", "", _make_png_bytes((60, 60, 60))),
            3: copy("3", "QR", "", None),
        },
        "all_scores": {1: score(""), 2: score(""), 3: score("3")},
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    return eval_dir, "2nde~2026-12-07_ds4"


def _session_copy(eval_dir: Path, copy_id: int) -> dict:
    reloaded, _source = load_session(str(eval_dir), with_blobs=True)
    results = reloaded["scan_results"]
    return results.get(copy_id) or results.get(str(copy_id))


def test_set_copy_student_learns_handwriting_sample_and_alias(env, monkeypatch) -> None:
    import numpy as np

    from core import correction_pipeline as cp
    from core.name_recognizer import load_name_aliases

    client, headers, tmp_path = env["client"], env["headers"], env["tmp_path"]
    eval_dir, eval_id = _create_names_evaluation(tmp_path)
    calls: list[tuple] = []

    def spy_sample(base_dir, class_name, student_id, crop_data, max_samples=3):
        calls.append((base_dir, class_name, student_id, crop_data))
        return str(Path(base_dir) / "data" / "handwriting_bank" / class_name / student_id / "sample.png")

    monkeypatch.setattr(cp, "save_handwriting_sample", spy_sample)
    url = f"/api/correction/evaluations/{eval_id}/noms"

    r = client.post(f"{url}/1", headers=headers, json={"student_id": "1"})
    assert r.status_code == 200
    body = r.json()
    assert body["learned"] == {"sample": True, "alias": True}
    ((base_dir, classe, sid, crop),) = calls
    assert Path(base_dir).resolve() == tmp_path.resolve()
    assert (classe, sid) == ("2nde", "1")
    assert isinstance(crop, np.ndarray) and crop.size > 0

    # Alias OCR mémorisé dans data/name_aliases.json (même fichier que Tkinter), cloisonné par classe
    assert (tmp_path / "data" / "name_aliases.json").is_file()
    assert "1" in load_name_aliases(str(tmp_path), class_name="2nde").values()
    assert _session_copy(eval_dir, 1)["association"]["status"] == "MANUAL"

    # Dissociation : aucun apprentissage
    r_off = client.post(f"{url}/1", headers=headers, json={"student_id": ""})
    assert r_off.status_code == 200
    assert r_off.json()["learned"] == {"sample": False, "alias": False}
    assert len(calls) == 1

    # Un échec de la banque d'écritures ne fait jamais échouer l'association
    def broken_sample(*_args, **_kwargs):
        raise RuntimeError("disque plein")

    monkeypatch.setattr(cp, "save_handwriting_sample", broken_sample)
    r_broken = client.post(f"{url}/2", headers=headers, json={"student_id": "2"})
    assert r_broken.status_code == 200
    assert r_broken.json()["learned"]["sample"] is False
    assert _session_copy(eval_dir, 2)["student_id"] == "2"


def test_smart_name_recognition_passes_bank_and_aliases(env, monkeypatch) -> None:
    import numpy as np

    from core import correction_pipeline as cp

    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _create_names_evaluation(env["tmp_path"])
    bank = {"2": ["échantillon"]}
    aliases = {"dupomt alise": "1"}
    seen: dict = {}
    samples: list[tuple] = []

    def fake_associate(scan_results, students_csv_path, use_ai_fallback=False, ai_engine="ollama",
                       handwriting_bank=None, aliases=None, pre_used_students=None, **_kwargs):
        seen.update(
            keys=sorted(str(k) for k in scan_results),
            csv=Path(students_csv_path).name,
            use_ai=use_ai_fallback,
            engine=ai_engine,
            bank=handwriting_bank,
            aliases=aliases,
            pre_used=set(pre_used_students or ()),
            crops_ok=all(isinstance(d["name_crop"], np.ndarray) for d in scan_results.values()),
        )
        for key, data in scan_results.items():
            if str(key) == "1":
                data["student_id"] = "1"
                data["association"] = {"status": "AUTO", "confidence": 95.0, "ocr_text": "DUPOMT Alise"}
        return scan_results

    monkeypatch.setattr(cp, "load_handwriting_bank", lambda base_dir, class_name, student_ids=None: bank)
    monkeypatch.setattr(cp, "load_name_aliases", lambda base_dir, class_name=None: aliases)
    monkeypatch.setattr(cp, "associate_copies", fake_associate)
    monkeypatch.setattr(cp, "save_handwriting_sample", lambda *a, **_k: samples.append(a) or "ok.png")

    url = f"/api/correction/evaluations/{eval_id}/noms/reconnaitre"
    r = client.post(url, headers=headers, json={"engine": "local_only"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert seen["keys"] == ["1", "2"]  # la copie QR n'est jamais relue
    assert seen["csv"] == "students.csv"
    assert seen["use_ai"] is False and seen["engine"] == "local_only"
    assert seen["bank"] is bank and seen["aliases"] is aliases
    assert seen["pre_used"] == {"3"}
    assert seen["crops_ok"] is True
    assert body["recognition"]["processed"] == 2 and body["recognition"]["updated"] == 1
    by_copy = {c["copy_id"]: c for c in body["copies"]}
    assert by_copy["1"]["student_id"] == "1" and by_copy["1"]["status"] == "AUTO"
    assert by_copy["2"]["associated"] is False

    # Apprentissage automatique des lectures sûres + persistance compatible Tkinter
    assert [(s[1], s[2]) for s in samples] == [("2nde", "1")]
    saved = _session_copy(eval_dir, 1)
    assert saved["student_id"] == "1" and saved["name_crop"] is not None
    reloaded, _source = load_session(str(eval_dir), with_blobs=False)
    scores = reloaded["all_scores"]
    assert (scores.get(1) or scores.get("1"))["student_id"] == "1"
    assoc_file = json.loads((eval_dir / "name_associations.json").read_text(encoding="utf-8"))
    assert assoc_file["1"]["student_id"] == "1"


def test_smart_name_recognition_rgpd_and_lock(env, monkeypatch) -> None:
    from core import correction_pipeline as cp

    client, headers = env["client"], env["headers"]
    eval_dir, eval_id = _create_names_evaluation(env["tmp_path"])
    called: list[str] = []
    monkeypatch.setattr(cp, "associate_copies", lambda *_a, ai_engine="ollama", **_k: called.append(ai_engine))
    url = f"/api/correction/evaluations/{eval_id}/noms/reconnaitre"
    privacy = client.app.state.privacy_state

    assert client.post(url, headers=headers, json={"engine": "claude"}).status_code == 400

    # Tout moteur distant est strictement interdit pour les noms d'élèves (local ou manuel uniquement)
    r_albert = client.post(url, headers=headers, json={"engine": "albert"})
    assert r_albert.status_code == 403
    assert called == []

    # Moteur local autorisé (même en mode « local uniquement »)
    privacy.lock_local_only()
    r_ollama = client.post(url, headers=headers, json={"engine": "ollama"})
    assert r_ollama.status_code == 200
    assert called == ["ollama"]

    # Verrou détenu par Tkinter → 409, aucune lecture
    with ProjectLock(eval_dir, owner="tkinter"):
        r_locked = client.post(url, headers=headers, json={"engine": "ollama"})
    assert r_locked.status_code == 409
    assert "tkinter" in r_locked.json()["detail"]
    assert called == ["ollama"]


def test_scan_pdf_forwards_name_ocr_choice(env, monkeypatch) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    submitted: list[dict] = []

    def fake_submit(func, *args, label="", **kwargs):
        submitted.append({"func": func.__name__, "kwargs": kwargs})
        return "job-test"

    monkeypatch.setattr(client.app.state.job_manager, "submit", fake_submit)
    for flag, expected in (("1", True), ("0", False)):
        r = client.post(
            f"/api/correction/evaluations/{eval_id}/scanner",
            headers=headers,
            files={"file": ("scans.pdf", b"%PDF-1.4\n%fake\n", "application/pdf")},
            data={"scoring_mode": "mz1", "grade_scale": "20", "use_name_ai": flag},
        )
        assert r.status_code == 202
        assert submitted[-1]["func"] == "run_scan_job"
        assert submitted[-1]["kwargs"]["use_name_ai"] is expected


def test_run_scan_job_incremental_preserves_session_and_unique_pdfs(env, monkeypatch) -> None:
    from core import correction_pipeline as cp
    from web.services import correction_service as svc

    eval_dir = env["eval_dir"]
    eval_id = env["eval_id"]
    base_dir = env["tmp_path"]
    (eval_dir / "layout.csv").write_text("page,copy_id\n", encoding="utf-8")

    class _DummyReporter:
        def __init__(self) -> None:
            self.logs: list[str] = []

        def update(self, _pct: int, _msg: str) -> None:
            pass

        def log(self, msg: str) -> None:
            self.logs.append(msg)

    inc_calls: list[dict] = []
    full_calls: list[str] = []

    def fake_incremental(ctx, extra_pdf, existing_results, existing_orphans, existing_scores, existing_answer_key=None, fallback_paths=None):
        inc_calls.append({"extra_pdf": extra_pdf, "existing_keys": sorted(existing_results.keys())})
        merged = dict(existing_results)
        merged["3"] = {"student_id": "3", "student_name": "CURIE Chloé", "pages": {}, "qcm": {}, "short_answers": {}}
        merged_scores = dict(existing_scores)
        merged_scores["3"] = {"student_id": "3", "total": 2.0, "max": 2.0}
        return {
            "scan_results": merged,
            "all_scores": merged_scores,
            "stats": {},
            "orphan_pages": list(existing_orphans),
            "answer_key": existing_answer_key or {},
        }

    def fake_full(ctx, pdf_path):
        full_calls.append(pdf_path)
        return {"scan_results": {}, "all_scores": {}, "stats": {}, "orphan_pages": [], "answer_key": {}}

    monkeypatch.setattr(cp, "run_incremental_scan", fake_incremental)
    monkeypatch.setattr(cp, "run_full_correction", fake_full)
    monkeypatch.setattr(cp, "save_short_grades", lambda *_a, **_k: None)

    res1 = svc.run_scan_job(
        _DummyReporter(),
        base_dir,
        eval_id,
        b"%PDF-1.4\n%scan1\n",
        filename="scans.pdf",
        scoring_mode="mz1",
        mode="auto",
    )
    assert full_calls == []
    assert len(inc_calls) == 1
    assert inc_calls[0]["existing_keys"] == ["1", "2"]
    assert res1["mode"] == "incremental"
    assert res1["copies_count"] == 3
    assert (eval_dir / "scans_web" / "scans.pdf").is_file()

    # Un 2e upload portant le même nom ne doit pas écraser scans.pdf
    res2 = svc.run_scan_job(
        _DummyReporter(),
        base_dir,
        eval_id,
        b"%PDF-1.4\n%scan2\n",
        filename="scans.pdf",
        scoring_mode="mz1",
        mode="auto",
    )
    assert res2["mode"] == "incremental"
    assert (eval_dir / "scans_web" / "scans.pdf").read_bytes() == b"%PDF-1.4\n%scan1\n"
    assert (eval_dir / "scans_web" / "scans_2.pdf").read_bytes() == b"%PDF-1.4\n%scan2\n"

    # Si run_incremental_scan signale uniquement des doublons (empty=True), la session reste intacte
    monkeypatch.setattr(cp, "run_incremental_scan", lambda *_a, **_k: {"empty": True, "duplicates": 2})
    res3 = svc.run_scan_job(
        _DummyReporter(),
        base_dir,
        eval_id,
        b"%PDF-1.4\n%scan3\n",
        filename="scans.pdf",
        scoring_mode="mz1",
        mode="auto",
    )
    assert res3["empty"] is True
    assert res3["duplicates"] == 2
    assert res3["copies_count"] == 3


def test_run_scan_job_replace_calls_full_correction(env, monkeypatch) -> None:
    from core import correction_pipeline as cp
    from web.services import correction_service as svc

    eval_dir = env["eval_dir"]
    eval_id = env["eval_id"]
    base_dir = env["tmp_path"]
    (eval_dir / "layout.csv").write_text("page,copy_id\n", encoding="utf-8")

    class _DummyReporter:
        def update(self, _pct: int, _msg: str) -> None:
            pass

        def log(self, _msg: str) -> None:
            pass

    inc_calls: list[str] = []
    full_calls: list[str] = []
    monkeypatch.setattr(cp, "run_incremental_scan", lambda *_a, **_k: inc_calls.append("inc") or {})
    monkeypatch.setattr(
        cp,
        "run_full_correction",
        lambda _ctx, pdf_path: full_calls.append(pdf_path)
        or {"scan_results": {}, "all_scores": {}, "stats": {}, "orphan_pages": [], "answer_key": {}},
    )
    monkeypatch.setattr(cp, "save_short_grades", lambda *_a, **_k: None)

    res = svc.run_scan_job(
        _DummyReporter(),
        base_dir,
        eval_id,
        b"%PDF-1.4\n%replace\n",
        filename="scans.pdf",
        scoring_mode="mz1",
        mode="replace",
    )
    assert inc_calls == []
    assert len(full_calls) == 1
    assert res["mode"] == "full"


def test_scan_pdf_rejects_invalid_mode_and_forwards_replace(env, monkeypatch) -> None:
    client, headers, eval_id = env["client"], env["headers"], env["eval_id"]
    submitted: list[dict] = []

    def fake_submit(func, *args, label="", **kwargs):
        submitted.append({"func": func.__name__, "kwargs": kwargs})
        return "job-mode"

    monkeypatch.setattr(client.app.state.job_manager, "submit", fake_submit)

    r_bad = client.post(
        f"/api/correction/evaluations/{eval_id}/scanner",
        headers=headers,
        files={"file": ("scans.pdf", b"%PDF-1.4\n%fake\n", "application/pdf")},
        data={"scoring_mode": "mz1", "mode": "bogus"},
    )
    assert r_bad.status_code == 400

    r_ok = client.post(
        f"/api/correction/evaluations/{eval_id}/scanner",
        headers=headers,
        files={"file": ("scans.pdf", b"%PDF-1.4\n%fake\n", "application/pdf")},
        data={"scoring_mode": "mz1", "mode": "replace"},
    )
    assert r_ok.status_code == 202
    assert submitted[-1]["kwargs"]["mode"] == "replace"


def test_elea_export_reports_missing_students_without_leaking_names_in_sse(env, monkeypatch) -> None:
    """Signale les copies notées absentes du CSV Éléa, sans fuiter de nom élève dans le résultat SSE."""
    from core import elea_client

    client, headers = env["client"], env["headers"]
    _eval_dir, eval_id = _prepare_elea_evaluation(env["tmp_path"])

    worksheet_only_alice = (
        b"Identifiant,Nom complet,Adresse de courriel,Statut,Note,Note maximale\n"
        b"Participant 101,DUPONT Alice,alice@example.invalid,Aucun travail remis,,20\n"
    )
    r_man = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/bundle",
        headers=headers,
        files={"file": ("worksheet.csv", worksheet_only_alice, "text/csv")},
    )
    assert r_man.status_code == 200, r_man.text
    summary = r_man.json()["summary"]
    assert summary["matched"] == 1
    assert summary["missing_from_elea_copies"] == ["2"]
    assert summary["missing_from_elea"][0]["name"] == "MARTIN Bruno"

    def fake_sync(target_url, profile_dir, out_dir, build_bundle_fn, **_kwargs):
        out = Path(out_dir)
        ws = out / "elea_ws.csv"
        ws.write_bytes(worksheet_only_alice)
        bundle = build_bundle_fn(str(ws), str(out / "elea_notes_import.csv"), str(out / "elea_copies_feedback.zip"))
        return {"assign_url": _ELEA_ASSIGN_URL, "bundle": bundle, "grades_summary": "1 note modifiée"}

    monkeypatch.setattr(elea_client, "sync_to_elea", fake_sync)
    r_sync = client.post(
        f"/api/correction/evaluations/{eval_id}/elea/sync",
        headers=headers,
        json={"target_url": _ELEA_ASSIGN_URL, "max_grade": 20},
    )
    assert r_sync.status_code == 202
    _events, result = _run_job(client, headers, r_sync.json()["job_id"])
    assert result["missing_from_elea_copies"] == ["2"]
    assert result["missing_from_elea_count"] == 1
    assert "MARTIN" not in json.dumps(result)
    assert "DUPONT" not in json.dumps(result)

