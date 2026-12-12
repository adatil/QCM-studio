"""Tests de l'écran Suivi Élèves (évolution, heatmap compétences, mode projection, export CSV)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from core.session_store import save_session
from web.app import create_app


def _create_fake_class_tracking(tmp_path: Path) -> str:
    """Crée une classe factice avec 2 évaluations corrigées dans ``tmp_path``."""
    classe = "2nde_test"
    classes_dir = tmp_path / "data" / "classes"
    classes_dir.mkdir(parents=True, exist_ok=True)
    roster_csv = "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n"
    (classes_dir / f"{classe}.csv").write_text(roster_csv, encoding="utf-8")

    answer_key = {
        "calc-01": {"qid": "calc-01", "theme": "calcul", "type": "qcm", "correct": ["A"], "points": 1.0},
        "frac-01": {"qid": "frac-01", "theme": "fractions", "type": "qcm", "correct": ["A"], "points": 1.0},
    }

    eval_specs = [
        (
            "2026-11-10_ds1",
            "DS1 Calcul",
            "2026-11-10",
            {
                "1": {
                    "student_id": "1",
                    "score": 16.0,
                    "max_score": 20.0,
                    "grade": 16.0,
                    "grade_max": 20.0,
                    "note_20": 16.0,
                    "remarque": "Très bon début",
                    "questions": {
                        "calc-01": {"points": 1.0, "max": 1.0},
                        "frac-01": {"points": 1.0, "max": 1.0},
                    },
                },
                "2": {
                    "student_id": "2",
                    "score": 14.0,
                    "max_score": 20.0,
                    "grade": 14.0,
                    "grade_max": 20.0,
                    "note_20": 14.0,
                    "remarque": "Confidentiel élève 2",
                    "questions": {
                        "calc-01": {"points": 1.0, "max": 1.0},
                        "frac-01": {"points": 0.0, "max": 1.0},
                    },
                },
            },
        ),
        (
            "2026-12-01_ds2",
            "DS2 Fractions",
            "2026-12-01",
            {
                "1": {
                    "student_id": "1",
                    "score": 18.0,
                    "max_score": 20.0,
                    "grade": 18.0,
                    "grade_max": 20.0,
                    "note_20": 18.0,
                    "remarque": "En progrès",
                    "questions": {
                        "calc-01": {"points": 1.0, "max": 1.0},
                        "frac-01": {"points": 1.0, "max": 1.0},
                    },
                },
                "2": {
                    "student_id": "2",
                    "score": 9.0,
                    "max_score": 20.0,
                    "grade": 9.0,
                    "grade_max": 20.0,
                    "note_20": 9.0,
                    "remarque": "Baisse à surveiller",
                    "questions": {
                        "calc-01": {"points": 0.5, "max": 1.0},
                        "frac-01": {"points": 0.0, "max": 1.0},
                    },
                },
            },
        ),
    ]

    for folder, name, date_str, scores in eval_specs:
        ev_dir = tmp_path / "evaluations" / classe / folder
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "meta.json").write_text(
            json.dumps(
                {"name": name, "classe": classe, "subject": "maths", "date": date_str},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (ev_dir / "students.csv").write_text(roster_csv, encoding="utf-8")
        (ev_dir / "answer_key.json").write_text(json.dumps(answer_key), encoding="utf-8")
        save_session(
            str(ev_dir),
            {
                "scan_results": {
                    cid: {"student_id": rec["student_id"], "answers": {}}
                    for cid, rec in scores.items()
                },
                "all_scores": scores,
                "answer_key": answer_key,
            },
            prune=True,
        )
    return classe


@pytest.fixture
def env(tmp_path: Path):
    classe = _create_fake_class_tracking(tmp_path)
    token = "test-tracking-token"
    app = create_app(
        base_dir=tmp_path,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
    )
    client = TestClient(app)
    headers = {"X-AMC-Token": token}
    return {"client": client, "headers": headers, "classe": classe}


def test_tracking_requires_token(env) -> None:
    client, classe = env["client"], env["classe"]
    for path in (
        "/suivi",
        "/api/suivi/classes",
        f"/api/suivi/classes/{classe}",
        f"/api/suivi/classes/{classe}/competences",
        f"/api/suivi/classes/{classe}/export.csv",
    ):
        assert client.get(path).status_code == 403


def test_tracking_page_strict_csp_and_no_student_names(env) -> None:
    resp = env["client"].get("/suivi", headers=env["headers"])
    assert resp.status_code == 200
    html = resp.text
    assert "http://" not in html and "https://" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert "DUPONT" not in html
    assert "MARTIN" not in html


def test_class_tracking_data_and_soft_alerts(env) -> None:
    client, headers, classe = env["client"], env["headers"], env["classe"]

    r_cls = client.get("/api/suivi/classes", headers=headers)
    assert r_cls.status_code == 200
    assert classe in r_cls.json()["classes"]

    r = client.get(f"/api/suivi/classes/{classe}", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["classe"] == classe
    assert data["eval_count"] == 2
    assert data["student_count"] == 3
    assert data["class_mean_20"] is not None

    by_name = {s["display_name"]: s for s in data["students"]}
    assert by_name["DUPONT Alice"]["trend_20"] == 2.0
    assert by_name["MARTIN Bruno"]["trend_20"] == -5.0
    assert by_name["CURIE Chloé"]["nb_abs"] == 2

    # Alertes douces : baisse de 5 pts pour Bruno + 2 absences pour Chloé
    alert_kinds = {a["kind"] for a in data["alerts"]}
    assert "drop" in alert_kinds
    assert "absences" in alert_kinds


def test_projection_mode_masks_names_and_remarks(env) -> None:
    client, headers, classe = env["client"], env["headers"], env["classe"]

    r = client.get(f"/api/suivi/classes/{classe}?projection=1", headers=headers)
    assert r.status_code == 200
    raw_text = r.text
    assert "DUPONT" not in raw_text
    assert "MARTIN" not in raw_text
    assert "Confidentiel" not in raw_text
    assert "Baisse à surveiller" not in raw_text

    data = r.json()
    assert data["projection"] is True
    assert all(s["display_name"].startswith("Élève #") for s in data["students"])


def test_skills_heatmap_json_safe_and_projection(env) -> None:
    client, headers, classe = env["client"], env["headers"], env["classe"]

    r = client.get(f"/api/suivi/classes/{classe}/competences", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert len(data["skills"]) == 2
    assert len(data["rows"]) >= 2
    # La compétence la plus fragile (frac-01) arrive en premier
    assert data["skills"][0]["skill_id"] == "frac-01"

    r_proj = client.get(f"/api/suivi/classes/{classe}/competences?projection=1", headers=headers)
    assert r_proj.status_code == 200
    assert "DUPONT" not in r_proj.text
    assert "MARTIN" not in r_proj.text


def test_export_csv_download(env) -> None:
    client, headers, classe = env["client"], env["headers"], env["classe"]
    r = client.get(f"/api/suivi/classes/{classe}/export.csv", headers=headers)
    assert r.status_code == 200
    assert "text/csv" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]
    assert "DUPONT" in r.text
    assert "Abs" in r.text


@pytest.mark.parametrize("bad_class", ["..secret", "bad..class", "inexistante"])
def test_invalid_class_rejected(env, bad_class: str) -> None:
    r = env["client"].get(f"/api/suivi/classes/{bad_class}", headers=env["headers"])
    assert r.status_code in (400, 404)


def test_class_questions_tracking_and_charts_markup(env) -> None:
    client, headers, classe = env["client"], env["headers"], env["classe"]

    r = client.get(f"/api/suivi/classes/{classe}/questions", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["classe"] == classe
    assert data["eval_count"] == 2
    assert data["question_count"] == 2
    by_qid = {q["qid"]: q for q in data["questions"]}
    assert set(by_qid) == {"frac-01", "calc-01"}
    assert by_qid["frac-01"]["eval_count"] == 2
    assert by_qid["frac-01"]["rate"] < by_qid["calc-01"]["rate"]
    # Aucun nom d'élève dans la réponse agrégée par question
    assert "DUPONT" not in r.text
    assert "MARTIN" not in r.text

    page = client.get("/suivi", headers=headers)
    assert page.status_code == 200
    for ref in ("distChart", "classEvolutionChart", "studentChart", "skillsChart", "questionsChart"):
        assert f'x-ref="{ref}"' in page.text
