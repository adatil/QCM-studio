"""Lot 4 — parité Tkinter : doutes QCM, association des noms, absents & rattrapage, remédiation.

Tous les tests travaillent dans ``tmp_path`` (aucun accès aux vraies données) ; les
compilations LaTeX (rattrapage, remédiation) sont remplacées par des doubles de test.
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from core.project_lock import ProjectLock
from core.session_store import load_session, save_session
from web.app import create_app

TOKEN = "test-lot4-token"
EVAL_ID = "2nde~2026-12-04_ds1"
FAKE_PDF = b"%PDF-1.4\n% faux PDF de test\n%%EOF\n"


def _png(size: tuple[int, int], color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    return buf.getvalue()


def _box(rid: int, correct: int, status: str, x: int) -> dict[str, Any]:
    return {
        "copy": 1,
        "page": 1,
        "qid": "q2",
        "rid": rid,
        "is_multi": 0,
        "correct": correct,
        "fill": 0.1,
        "status": status,
        "is_checked": status == "CHECKED",
        "bbox": (x, 400, 47, 47),
    }


def _create_evaluation(tmp_path: Path) -> Path:
    eval_dir = tmp_path / "evaluations" / "2nde" / "2026-12-04_ds1"
    eval_dir.mkdir(parents=True)
    (eval_dir / "meta.json").write_text(
        json.dumps({"classe": "2nde", "subject": "maths", "date": "2026-12-04", "paper_format": "A4"}),
        encoding="utf-8",
    )
    (eval_dir / "students.csv").write_text(
        "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n", encoding="utf-8"
    )
    # Page réduite (1/4 de la résolution OMR) pour vérifier la remise à l'échelle des bbox
    page = _png((620, 877), (245, 245, 245))
    scan_results = {
        "1": {
            "student_id": "1",
            "association": {"status": "AUTO", "confidence": 97.0, "ocr_text": "dupont"},
            "pages": {1: page},
            "answers": {"q2": ["A"]},
            "boxes": [
                _box(0, 1, "CHECKED", 300),
                _box(1, 0, "AMBIGUOUS", 380),
                _box(2, 0, "UNCHECKED", 460),
            ],
            "short_answers": [],
        },
        "2": {
            "student_id": "",
            "association": {"status": "UNMATCHED", "confidence": 12.0, "ocr_text": "???"},
            "pages": {1: page},
            "name_crop": np.full((40, 200, 3), 200, dtype=np.uint8),
            "boxes": [
                {**_box(0, 1, "UNCHECKED", 300), "copy": 2},
                {**_box(1, 0, "CHECKED", 380), "copy": 2},
                {**_box(2, 0, "UNCHECKED", 460), "copy": 2},
            ],
            "short_answers": [],
        },
    }
    q_ok = {"q2": {"points": 1.0, "max": 1.0, "is_correct": True, "missing": False, "type": "qcm"}}
    q_ko = {"q2": {"points": 0.0, "max": 1.0, "is_correct": False, "missing": False, "type": "qcm"}}
    payload = {
        "scan_results": scan_results,
        "all_scores": {
            "1": {
                "student_id": "1",
                "copy_id": 1,
                "questions": q_ok,
                "total_points": 1.0,
                "total_possible": 1.0,
                "grade": 20.0,
                "grade_max": 20.0,
                "note_20": 20.0,
                "is_complete": True,
            },
            "2": {
                "student_id": "",
                "copy_id": 2,
                "questions": q_ko,
                "total_points": 0.0,
                "total_possible": 1.0,
                "grade": 0.0,
                "grade_max": 20.0,
                "note_20": 0.0,
                "is_complete": True,
            },
        },
        "scoring_mode": "mz1",
        "grade_scale": 20.0,
    }
    save_session(str(eval_dir), payload, prune=True)
    return eval_dir


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    eval_dir = _create_evaluation(tmp_path)
    app = create_app(
        base_dir=tmp_path,
        session_token=TOKEN,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
    )
    return {
        "client": TestClient(app),
        "headers": {"X-AMC-Token": TOKEN},
        "eval_dir": eval_dir,
        "tmp_path": tmp_path,
    }


def _api(suffix: str = "") -> str:
    return f"/api/correction/evaluations/{EVAL_ID}{suffix}"


def _is_webp(content: bytes) -> bool:
    return content[:4] == b"RIFF" and content[8:12] == b"WEBP"


def _assert_strict_csp(html: str) -> None:
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    assert "http://" not in html and "https://" not in html


# --------------------------------------------------------------------------- sécurité & CSP


def test_new_endpoints_require_token(env) -> None:
    client = env["client"]
    for path in (
        _api("/doutes"),
        _api("/doutes/1/q2.webp"),
        _api("/noms"),
        _api("/noms/2/entete.webp"),
        _api("/absents"),
        _api("/rattrapage.pdf"),
        "/api/suivi/classes/2nde/remediation.pdf",
    ):
        assert client.get(path).status_code == 403, path
    for path, body in (
        (_api("/doutes/1/q2"), {"letters": ["A"]}),
        (_api("/noms/2"), {"student_id": "3"}),
        (_api("/rattrapage"), {}),
        ("/api/suivi/classes/2nde/remediation", {"skills": ["fractions"]}),
    ):
        assert client.post(path, json=body).status_code == 403, path


@pytest.mark.parametrize(
    ("page", "markers"),
    [
        ("/correction", ("Doutes QCM", "Associer noms", "Absents", "/static/css/parity.css")),
        ("/suivi", ("Générer fiche de remédiation", "/static/css/parity.css", "Groupes de besoins",
                    "Générer le lot PDF", "Variantes IA")),
    ],
)
def test_pages_strict_csp(env, page: str, markers: tuple[str, ...]) -> None:
    resp = env["client"].get(page, headers=env["headers"])
    assert resp.status_code == 200
    assert "script-src 'self'" in resp.headers["content-security-policy"]
    html = resp.text
    _assert_strict_csp(html)
    for marker in markers:
        assert marker in html
    assert "DUPONT" not in html


def test_parity_assets_are_static_and_csp_safe(env) -> None:
    client = env["client"]
    css = client.get("/static/css/parity.css")
    assert css.status_code == 200
    for script in ("/static/js/correction.js", "/static/js/tracking.js"):
        js = client.get(script)
        assert js.status_code == 200
        assert not re.search(r"\beval\s*\(", js.text)
        assert "new Function" not in js.text
        assert "innerHTML" not in js.text


# --------------------------------------------------------------------------- doutes QCM


def test_list_doubts_anonymous_then_named(env) -> None:
    client, headers = env["client"], env["headers"]
    r = client.get(_api("/doutes"), headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 1
    assert data["relevant_count"] == 1
    item = data["items"][0]
    assert item["copy_id"] == "1"
    assert item["qid"] == "q2"
    assert item["available_letters"] == ["A", "B", "C"]
    assert item["checked_letters"] == ["A"]
    assert item["ambiguous_letters"] == ["B"]
    assert item["affects_score"] is True
    assert item["has_crop"] is True
    assert item["student_name"] is None
    assert "DUPONT" not in r.text

    named = client.get(_api("/doutes?noms=1"), headers=headers).json()
    assert named["items"][0]["student_name"] == "DUPONT Alice"


def test_doubt_crop_is_webp(env) -> None:
    r = env["client"].get(_api("/doutes/1/q2.webp"), headers=env["headers"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert _is_webp(r.content)
    img = Image.open(io.BytesIO(r.content))
    assert img.width < 620 and img.height < 877  # extrait, pas la page entière

    assert env["client"].get(_api("/doutes/1/q9.webp"), headers=env["headers"]).status_code == 404


def test_resolve_doubt_rescores_and_persists(env) -> None:
    client, headers, eval_dir = env["client"], env["headers"], env["eval_dir"]
    pages_before = sorted(p.name for p in (eval_dir / "pages").iterdir())

    r = client.post(_api("/doutes/1/q2"), headers=headers, json={"letters": ["a", "B"]})
    assert r.status_code == 200
    assert r.json()["count"] == 0

    payload, _src = load_session(str(eval_dir), with_blobs=False)
    copy = payload["scan_results"]["1"]
    boxes = sorted((b for b in copy["boxes"] if b["qid"] == "q2"), key=lambda b: b["rid"])
    assert [b["is_checked"] for b in boxes] == [True, True, False]
    assert all(b["status"] in ("CHECKED", "UNCHECKED") for b in boxes)
    assert copy["answers"]["q2"] == ["A", "B"]
    score = payload["all_scores"]["1"]
    assert score["questions"]["q2"]["points"] == 0.0  # mz1 : B est faux → 0
    assert score["note_20"] == 0.0
    assert score["grade"] == 0.0
    assert sorted(p.name for p in (eval_dir / "pages").iterdir()) == pages_before
    assert not (eval_dir / ".amc_studio.lock").exists()


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/doutes/1/q2", {"letters": ["Z"]}, 400),
        ("/doutes/1/q2", {"letters": ["AB"]}, 400),
        ("/doutes/1/q2", {"letters": "A"}, 400),
        ("/doutes/1/q2", {"letters": ["A"], "extra": 1}, 400),
        ("/doutes/1/q9", {"letters": ["A"]}, 404),
        ("/doutes/99/q2", {"letters": ["A"]}, 404),
        ("/doutes/1/q!2", {"letters": ["A"]}, 400),
    ],
)
def test_resolve_doubt_invalid_inputs(env, path: str, body: dict[str, Any], status: int) -> None:
    r = env["client"].post(_api(path), headers=env["headers"], json=body)
    assert r.status_code == status


def test_resolve_doubt_locked_by_tkinter_returns_409(env) -> None:
    client, headers, eval_dir = env["client"], env["headers"], env["eval_dir"]
    with ProjectLock(eval_dir, owner="tkinter"):
        r = client.post(_api("/doutes/1/q2"), headers=headers, json={"letters": ["A"]})
    assert r.status_code == 409
    assert "tkinter" in r.json()["detail"]
    assert str(eval_dir) not in r.json()["detail"]
    # Rien n'a été modifié
    payload, _src = load_session(str(eval_dir), with_blobs=False)
    assert any(b["status"] == "AMBIGUOUS" for b in payload["scan_results"]["1"]["boxes"])


# --------------------------------------------------------------------------- association des noms


def test_list_name_associations(env) -> None:
    r = env["client"].get(_api("/noms"), headers=env["headers"])
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    assert data["associated_count"] == 1
    assert data["unmatched_count"] == 1
    by_copy = {c["copy_id"]: c for c in data["copies"]}
    assert by_copy["1"]["student_id"] == "1"
    assert by_copy["1"]["student_name"] == "DUPONT Alice"
    assert by_copy["1"]["confidence"] == 97.0
    assert by_copy["2"]["associated"] is False
    assert by_copy["2"]["has_header_crop"] is True
    assert [st["id"] for st in data["students"]] == ["1", "2", "3"]
    assert data["students"][0]["copy_ids"] == ["1"]


def test_list_name_associations_pronote_raw_csv(env) -> None:
    (env["eval_dir"] / "students.csv").write_text(
        "Élèves;Classe de rattachement\nDUPONT Alice;2nde7\nMARTIN Bob;2nde7\n",
        encoding="utf-8",
    )
    r = env["client"].get(_api("/noms"), headers=env["headers"])
    assert r.status_code == 200
    data = r.json()
    assert [st["label"] for st in data["students"]] == ["DUPONT Alice", "MARTIN Bob"]
    by_copy = {c["copy_id"]: c for c in data["copies"]}
    assert by_copy["1"]["student_name"] == "DUPONT Alice"


@pytest.mark.parametrize("copy_id", ["1", "2"])
def test_name_header_webp(env, copy_id: str) -> None:
    # Copie 2 : name_crop ; copie 1 : repli sur le haut de la page 1
    r = env["client"].get(_api(f"/noms/{copy_id}/entete.webp"), headers=env["headers"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert _is_webp(r.content)


def test_associate_then_dissociate_copy(env) -> None:
    client, headers, eval_dir = env["client"], env["headers"], env["eval_dir"]

    r = client.post(_api("/noms/2"), headers=headers, json={"student_id": "3"})
    assert r.status_code == 200
    data = r.json()
    copy2 = next(c for c in data["copies"] if c["copy_id"] == "2")
    assert copy2["associated"] is True and copy2["student_id"] == "3"
    assert "warning" not in data

    payload, _src = load_session(str(eval_dir), with_blobs=False)
    assert payload["scan_results"]["2"]["student_id"] == "3"
    assert payload["scan_results"]["2"]["association"]["status"] == "MANUAL"
    assert payload["all_scores"]["2"]["student_id"] == "3"
    assoc = json.loads((eval_dir / "name_associations.json").read_text(encoding="utf-8"))
    assert assoc["2"]["student_id"] == "3"

    # Doublon signalé (sans blocage)
    r_dup = client.post(_api("/noms/2"), headers=headers, json={"student_id": "1"})
    assert r_dup.status_code == 200
    assert "copie #1" in r_dup.json()["warning"]

    r_un = client.post(_api("/noms/2"), headers=headers, json={"student_id": ""})
    assert r_un.status_code == 200
    payload, _src = load_session(str(eval_dir), with_blobs=False)
    assert payload["scan_results"]["2"]["student_id"] == ""
    assoc = json.loads((eval_dir / "name_associations.json").read_text(encoding="utf-8"))
    assert "2" not in assoc


@pytest.mark.parametrize(
    ("copy_id", "body", "status"),
    [
        ("2", {"student_id": "99"}, 400),
        ("2", {"student_id": "../x"}, 400),
        ("2", {"student_id": 3}, 400),
        ("2", {}, 200),
        ("42", {"student_id": "3"}, 404),
    ],
)
def test_associate_invalid_inputs(env, copy_id: str, body: dict[str, Any], status: int) -> None:
    r = env["client"].post(_api(f"/noms/{copy_id}"), headers=env["headers"], json=body)
    assert r.status_code == status


def test_associate_locked_returns_409(env) -> None:
    with ProjectLock(env["eval_dir"], owner="tkinter"):
        r = env["client"].post(_api("/noms/2"), headers=env["headers"], json={"student_id": "3"})
    assert r.status_code == 409


# --------------------------------------------------------------------------- absents & rattrapage


def test_list_missing_students(env) -> None:
    r = env["client"].get(_api("/absents"), headers=env["headers"])
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    assert [st["id"] for st in data["missing"]] == ["2", "3"]
    assert data["roster_count"] == 3
    assert data["present_count"] == 1


def test_generate_makeup_pdf_with_mock(env, monkeypatch) -> None:
    client, headers, eval_dir = env["client"], env["headers"], env["eval_dir"]
    calls: list[tuple[str, list[dict[str, str]], str]] = []

    def fake_makeup(eval_dir_arg: str, absent_students: list[dict[str, str]], base_dir_arg: str) -> dict:
        assert (Path(eval_dir_arg) / ".amc_studio.lock").exists()  # appelé sous ProjectLock
        calls.append((eval_dir_arg, absent_students, base_dir_arg))
        out = Path(eval_dir_arg) / "exports" / "rattrapage"
        out.mkdir(parents=True, exist_ok=True)
        pdf = out / f"sujet_rattrapage_{len(absent_students)}abs.pdf"
        pdf.write_bytes(FAKE_PDF)
        return {"pdf": str(pdf), "pdf_2up": None, "first_copy_id": 3, "last_copy_id": 4, "count": 2}

    monkeypatch.setattr("core.evaluation_manager.generate_absent_makeup_pdf", fake_makeup)

    assert client.get(_api("/rattrapage.pdf"), headers=headers).status_code == 404

    r = client.post(_api("/rattrapage"), headers=headers, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["filename"] == "sujet_rattrapage_2abs.pdf"
    assert body["download_url"].endswith("/rattrapage.pdf")

    assert len(calls) == 1
    assert Path(calls[0][0]) == eval_dir.resolve()
    assert [st["id"] for st in calls[0][1]] == ["2", "3"]
    assert Path(calls[0][2]) == env["tmp_path"].resolve()
    assert not (eval_dir / ".amc_studio.lock").exists()

    r_pdf = client.get(body["download_url"], headers=headers)
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
    assert r_pdf.content.startswith(b"%PDF")


def test_generate_makeup_failure_and_lock(env, monkeypatch) -> None:
    client, headers = env["client"], env["headers"]

    def failing(*_args: Any) -> dict:
        raise RuntimeError("Échec compilation pdflatex rattrapage : /chemin/secret")

    monkeypatch.setattr("core.evaluation_manager.generate_absent_makeup_pdf", failing)
    r = client.post(_api("/rattrapage"), headers=headers, json={})
    assert r.status_code == 422
    assert "/chemin/secret" not in r.json()["detail"]

    with ProjectLock(env["eval_dir"], owner="tkinter"):
        assert client.post(_api("/rattrapage"), headers=headers, json={}).status_code == 409


def test_makeup_without_absents_is_rejected(env, monkeypatch) -> None:
    client, headers = env["client"], env["headers"]
    monkeypatch.setattr(
        "core.evaluation_manager.generate_absent_makeup_pdf",
        lambda *_a: pytest.fail("ne doit pas être appelé"),
    )
    (env["eval_dir"] / "students.csv").write_text("id,nom,prenom\n1,DUPONT,Alice\n", encoding="utf-8")
    assert client.get(_api("/absents"), headers=headers).json()["count"] == 0
    assert client.post(_api("/rattrapage"), headers=headers, json={}).status_code == 400


# --------------------------------------------------------------------------- remédiation (Suivi)


@pytest.fixture
def remediation_env(env, monkeypatch) -> dict[str, Any]:
    eval_dir = env["eval_dir"]
    calls: list[dict[str, Any]] = []

    def fake_skills(base_dir: str, classe: str, subject_filter: str | None = None) -> dict[str, Any]:
        return {
            "classe": classe,
            "skills": [
                {"skill_id": "fractions", "rate": 30.0, "attempts": 6, "theme": "nombres",
                 "subject": "maths", "qids": ["fractions-1"]},
                {"skill_id": "equations", "rate": 55.0, "attempts": 6, "theme": "algebre",
                 "subject": "maths", "qids": ["equations-2"]},
            ],
            "student_ids": [],
            "student_labels": [],
            "matrix": np.zeros((0, 2)),
            "weakest_skills": [],
            "latest_eval_dir": str(eval_dir),
        }

    def fake_sheet(base_dir, eval_dir_arg, classe, subject, target_skills, nb_questions=6,
                   answer_format="short") -> dict[str, Any]:
        calls.append(
            {
                "eval_dir": eval_dir_arg,
                "classe": classe,
                "subject": subject,
                "skills": target_skills,
                "nb": nb_questions,
                "format": answer_format,
            }
        )
        out = Path(eval_dir_arg) / "exports" / "remediation"
        out.mkdir(parents=True, exist_ok=True)
        pdf = out / "fiche_remediation_2nde_2026-12-04_1000.pdf"
        corrige = out / "fiche_remediation_2nde_2026-12-04_1000_corrige.pdf"
        pdf.write_bytes(FAKE_PDF)
        corrige.write_bytes(FAKE_PDF + b"% corrige\n")
        return {"pdf": str(pdf), "corrige_pdf": str(corrige), "out_dir": str(out), "count": nb_questions,
                "skills": [s["skill_id"] for s in target_skills]}

    monkeypatch.setattr("web.services.tracking_service.tracker.collect_class_skills_tracking", fake_skills)
    monkeypatch.setattr("core.remediation_generator.generate_remediation_sheet", fake_sheet)
    return {**env, "calls": calls}


def test_remediation_generates_and_downloads(remediation_env) -> None:
    client, headers, calls = remediation_env["client"], remediation_env["headers"], remediation_env["calls"]

    assert client.get("/api/suivi/classes/2nde/remediation.pdf", headers=headers).status_code == 404

    r = client.post(
        "/api/suivi/classes/2nde/remediation",
        headers=headers,
        json={"skills": ["fractions", "equations", "fractions"], "nb_questions": 8, "answer_format": "qcm"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["download_url"] == "/api/suivi/classes/2nde/remediation.pdf"

    assert len(calls) == 1
    call = calls[0]
    assert Path(call["eval_dir"]) == remediation_env["eval_dir"].resolve()
    assert call["classe"] == "2nde"
    assert call["nb"] == 8 and call["format"] == "qcm"
    assert [s["skill_id"] for s in call["skills"]] == ["fractions", "equations"]
    assert call["skills"][0]["theme"] == "nombres"
    assert call["skills"][0]["qids"] == ["fractions-1"]

    r_pdf = client.get(body["download_url"], headers=headers)
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
    assert r_pdf.content == FAKE_PDF

    r_cor = client.get(body["corrige_url"], headers=headers)
    assert r_cor.status_code == 200
    assert b"corrige" in r_cor.content


@pytest.mark.parametrize(
    ("classe", "body", "status"),
    [
        ("2nde", {"skills": []}, 400),
        ("2nde", {"skills": ["fractions"], "nb_questions": 99}, 400),
        ("2nde", {"skills": ["fractions"], "nb_questions": "six"}, 400),
        ("2nde", {"skills": ["fractions"], "answer_format": "docx"}, 400),
        ("2nde", {"skills": ["frac tions!"]}, 400),
        ("2nde", {"skills": ["fractions"], "inconnu": True}, 400),
        ("2nde", {"skills": ["inconnue"]}, 404),
        ("..x", {"skills": ["fractions"]}, 400),
        ("Terminale", {"skills": ["fractions"]}, 404),
    ],
)
def test_remediation_invalid_inputs(remediation_env, classe: str, body: dict[str, Any], status: int) -> None:
    r = remediation_env["client"].post(
        f"/api/suivi/classes/{classe}/remediation", headers=remediation_env["headers"], json=body
    )
    assert r.status_code == status
    assert remediation_env["calls"] == []


def test_remediation_invalid_json_body(remediation_env) -> None:
    r = remediation_env["client"].post(
        "/api/suivi/classes/2nde/remediation",
        headers={**remediation_env["headers"], "Content-Type": "application/json"},
        content=b"{pas du json",
    )
    assert r.status_code == 400


def test_remediation_generation_failure_returns_422(remediation_env, monkeypatch) -> None:
    def failing(*_args: Any, **_kwargs: Any) -> dict:
        raise RuntimeError("Impossible de trouver des questions compatibles dans la banque.")

    monkeypatch.setattr("core.remediation_generator.generate_remediation_sheet", failing)
    r = remediation_env["client"].post(
        "/api/suivi/classes/2nde/remediation",
        headers=remediation_env["headers"],
        json={"skills": ["fractions"]},
    )
    assert r.status_code == 422
    assert "questions compatibles" in r.json()["detail"]


def test_remediation_groups_and_lot_require_token(env) -> None:
    client = env["client"]
    assert client.get("/api/suivi/classes/2nde/remediation/groupes").status_code == 403
    assert client.get("/api/suivi/classes/2nde/remediation/lots/lot-20261204-100000-abcdef/lot.zip").status_code == 403
    for suffix, body in (("/lot", {}), ("/apercu", {"skill_ids": ["x"]}), ("/ia", {"qid": "q2"})):
        assert client.post(f"/api/suivi/classes/2nde/remediation{suffix}", json=body).status_code == 403


def test_remediation_lot_unknown_file_is_404(env) -> None:
    r = env["client"].get(
        "/api/suivi/classes/2nde/remediation/lots/lot-20261204-100000-abcdef/lot.zip", headers=env["headers"]
    )
    assert r.status_code == 404
