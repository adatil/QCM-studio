"""Tests de l'écran Gestion des classes (/classes) : CRUD, import CSV Pronote, sécurité."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from web.app import create_app


@pytest.fixture
def env(tmp_path: Path):
    token = "test-classes-token"
    app = create_app(
        base_dir=tmp_path,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
    )
    client = TestClient(app)
    headers = {"X-AMC-Token": token}
    return {"client": client, "headers": headers, "tmp_path": tmp_path}


def test_classes_requires_token(env) -> None:
    client = env["client"]
    assert client.get("/classes").status_code == 403
    assert client.get("/api/classes").status_code == 403


def test_classes_page_strict_csp_and_no_student_names(env) -> None:
    client, headers, tmp_path = env["client"], env["headers"], env["tmp_path"]
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "2nde7.csv").write_text("id;nom;prenom\n1;DUPONT;Alice\n", encoding="utf-8")

    resp = client.get("/classes", headers=headers)
    assert resp.status_code == 200
    html = resp.text
    assert "http://" not in html and "https://" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert "DUPONT" not in html


def test_import_pronote_csv_list_edit_and_delete(env) -> None:
    client, headers, tmp_path = env["client"], env["headers"], env["tmp_path"]

    # 1. Import CSV Pronote (séparateur ;)
    csv_bytes = "Nom;Prénom\ndupont;jean-luc\nMARTIN;sophie\n".encode()
    r_imp = client.post(
        "/api/classes/importer",
        headers=headers,
        files={"file": ("pronote.csv", csv_bytes, "text/csv")},
        data={"classe": "2nde7", "level": "2nde", "subject": "automatismes"},
    )
    assert r_imp.status_code == 201
    created = r_imp.json()
    assert created["name"] == "2nde7"
    assert created["level"] == "2nde"
    assert created["subject"] == "maths"  # automatismes = domaine des maths, pas une matière
    assert len(created["students"]) == 2
    assert created["students"][0]["nom"] == "DUPONT"
    assert created["students"][0]["prenom"] == "Jean-Luc"

    # Vérifier la persistance compatible Tkinter (data/2nde7.csv + data/classes_meta.json)
    assert (tmp_path / "data" / "2nde7.csv").is_file()
    meta = json.loads((tmp_path / "data" / "classes_meta.json").read_text(encoding="utf-8"))
    assert meta["2nde7"]["level"] == "2nde"

    # 2. Listing + détail
    r_list = client.get("/api/classes", headers=headers)
    assert r_list.status_code == 200
    assert r_list.json()["classes"][0]["student_count"] == 2

    # 3. Mise à jour (ajout d'un 3e élève)
    students = created["students"] + [{"id": None, "nom": "curie", "prenom": "marie"}]
    r_put = client.put(
        "/api/classes/2nde7",
        headers=headers,
        json={"level": "2nde", "subject": "snt", "students": students},
    )
    assert r_put.status_code == 200
    assert len(r_put.json()["students"]) == 3
    assert r_put.json()["subject"] == "snt"

    # 4. Suppression
    r_del = client.delete("/api/classes/2nde7", headers=headers)
    assert r_del.status_code == 200
    assert not (tmp_path / "data" / "2nde7.csv").exists()


@pytest.mark.parametrize("bad_name", ["..secret", "bad..name", "2nde_amc", "2nde_pronote"])
def test_invalid_class_name_rejected(env, bad_name: str) -> None:
    r = env["client"].get(f"/api/classes/{bad_name}", headers=env["headers"])
    assert r.status_code == 400
