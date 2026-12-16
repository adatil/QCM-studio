"""Tests du filtre par difficulté (% diff: 1..5) dans /conception et le tirage aléatoire."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from web.app import create_app


def test_conception_filters_questions_and_random_draw_by_difficulty(tmp_path: Path) -> None:
    qdir = tmp_path / "banque" / "2nde" / "maths"
    qdir.mkdir(parents=True)
    (qdir / "algebre.tex").write_text(
        "% Banque algebre\n"
        "% niveaux: 2nde\n\n"
        "\\element{algebre}{\n"
        "  \\begin{question}{alg-d1}\n"
        "    % diff: 1\n"
        "    Facile ?\n"
        "    \\begin{choices}\\correctchoice{1}\\wrongchoice{2}\\end{choices}\n"
        "  \\end{question}\n"
        "}\n\n"
        "\\element{algebre}{\n"
        "  \\begin{question}{alg-d3}\n"
        "    % diff: 3\n"
        "    Moyen ?\n"
        "    \\begin{choices}\\correctchoice{3}\\wrongchoice{4}\\end{choices}\n"
        "  \\end{question}\n"
        "}\n",
        encoding="utf-8",
    )
    token = "test-conception-diff"
    app = create_app(base_dir=tmp_path, session_token=token, allow_testserver=True, preview_dir=tmp_path / "_prev")
    client = TestClient(app)
    client.headers["X-AMC-Token"] = token

    r_all = client.get(
        "/api/conception/questions",
        params={"level": "2nde", "subject": "maths", "theme": "algebre", "answer_format": "qcm"},
    )
    assert r_all.status_code == 200
    assert [q["id"] for q in r_all.json()["questions"]] == ["alg-d1", "alg-d3"]

    r_d3 = client.get(
        "/api/conception/questions",
        params={
            "level": "2nde",
            "subject": "maths",
            "theme": "algebre",
            "answer_format": "qcm",
            "diff": "3",
        },
    )
    assert r_d3.status_code == 200
    assert [q["id"] for q in r_d3.json()["questions"]] == ["alg-d3"]

    r_draw = client.post(
        "/api/conception/tirage",
        json={
            "level": "2nde",
            "subject": "maths",
            "theme_counts": {"algebre": 5},
            "answer_format": "qcm",
            "diff": "1",
        },
    )
    assert r_draw.status_code == 200, r_draw.text
    assert [q["id"] for q in r_draw.json()["questions"]] == ["alg-d1"]
