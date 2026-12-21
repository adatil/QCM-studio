# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests pour subjects.json, le gabarit Vrai/Faux et les QCM sur document partagé."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from core import bank_levels, bank_subjects
from web.app import create_app

TOKEN = "jeton-de-test-subjects-0123456789"


def _make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    bank = tmp_path / "banque"
    (bank / "2nde" / "maths").mkdir(parents=True)
    (bank / "2nde" / "maths" / "calcul.tex").write_text(
        "\\element{calcul}{\n"
        "  \\begin{question}{calc-01}\n"
        "    $1+1=$\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{2}\n"
        "      \\wrongchoice{3}\n"
        "    \\end{choices}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("QCM_STUDIO_HOME", str(tmp_path))
    app = create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "_previews")
    client = TestClient(app)
    client.headers.update({"X-AMC-Token": TOKEN})
    return client, bank


def test_bank_subjects_unit_and_is_subject_root(tmp_path: Path) -> None:
    bank = tmp_path / "banque"
    bank.mkdir()

    item = bank_subjects.upsert_subject(bank, "Biologie Cellulaire", "Biologie cellulaire")
    assert item == {"slug": "biologie-cellulaire", "label": "Biologie cellulaire"}
    assert (bank / "subjects.json").is_file()

    custom_dir = bank / "biologie-cellulaire"
    custom_dir.mkdir()
    assert bank_levels.is_subject_root(custom_dir) is True

    # Mise à jour du libellé
    bank_subjects.upsert_subject(bank, "biologie-cellulaire", "Bio cellulaire")
    loaded = bank_subjects.load_custom_subjects(bank)
    assert loaded == [{"slug": "biologie-cellulaire", "label": "Bio cellulaire"}]

    assert bank_subjects.delete_subject(bank, "biologie-cellulaire") is True
    assert bank_subjects.delete_subject(bank, "biologie-cellulaire") is False
    assert bank_subjects.load_custom_subjects(bank) == []


def test_api_subjects_crud_and_facets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, bank = _make_client(tmp_path, monkeypatch)

    r_list = client.get("/api/banque/matieres")
    assert r_list.status_code == 200
    assert any(s["slug"] == "maths" for s in r_list.json()["subjects"])

    r_add = client.post(
        "/api/banque/matieres",
        json={"slug": "economie-droit", "label": "Économie & Droit"},
    )
    assert r_add.status_code == 200
    assert r_add.json()["subject"] == {"slug": "economie-droit", "label": "Économie & Droit"}
    assert (bank / "subjects.json").is_file()

    r_facets = client.get("/api/banque/facettes")
    assert r_facets.status_code == 200
    assert "economie-droit" in r_facets.json()["subjects"]

    r_del = client.delete("/api/banque/matieres/economie-droit")
    assert r_del.status_code == 200
    assert client.delete("/api/banque/matieres/economie-droit").status_code == 404


def test_api_shared_document_creates_linked_questions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, bank = _make_client(tmp_path, monkeypatch)

    payload = {
        "doc_title": "Article 1er de 1789",
        "doc_text": "Les hommes naissent et demeurent libres et égaux en droits.",
        "doc_id": "ddhc-1789",
        "new_file": {"level": "2nde", "subject": "histoire-geo", "theme": "hg-ddhc"},
        "questions": [
            {
                "qtype": "qcm",
                "stem": "En quelle année ce texte a-t-il été proclamé ?",
                "choices": [
                    {"text": "1789", "correct": True},
                    {"text": "1799", "correct": False},
                ],
            },
            {
                "qtype": "qcm",
                "stem": "Les citoyens sont égaux en droits.",
                "choices": [
                    {"text": "Vrai", "correct": True},
                    {"text": "Faux", "correct": False},
                ],
            },
            {
                "qtype": "short",
                "stem": "Citez un des deux adjectifs qualifiant les hommes.",
                "short_answers": ["libres", "égaux"],
            },
        ],
    }
    res = client.post("/api/banque/document-partage", json=payload)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["ok"] is True
    assert data["count"] == 3
    assert data["qids"] == ["ddhc-1789-q1", "ddhc-1789-q2", "ddhc-1789-q3"]
    assert data["relpath"] == "2nde/histoire-geo/hg-ddhc.tex"

    tex_path = bank / "2nde" / "histoire-geo" / "hg-ddhc.tex"
    assert tex_path.is_file()
    content = tex_path.read_text(encoding="utf-8")
    assert "\\begin{question}{ddhc-1789-q1}" in content
    assert "\\begin{question}{ddhc-1789-q2}" in content
    assert "\\begin{question}{ddhc-1789-q3}" in content
    assert "Article 1er de 1789" in content

    # Doublon d'identifiant refusé
    res_dup = client.post("/api/banque/document-partage", json=payload)
    assert res_dup.status_code == 400

    # Vérifie que studio.db voit les 3 questions
    r_search = client.get("/api/banque/questions?theme=hg-ddhc")
    assert r_search.status_code == 200
    assert len(r_search.json()["questions"]) == 3


def _shared_payload(**overrides: object) -> dict:
    payload: dict = {
        "doc_title": "Extrait",
        "doc_text": "Texte support : la Révolution française commence en 1789.",
        "doc_id": "doc-rev",
        "new_file": {"level": "2nde", "subject": "histoire-geo", "theme": "hg-revolution"},
        "questions": [
            {"qtype": "qcm", "stem": "Année ?", "choices": [{"text": "1789", "correct": True}, {"text": "1815", "correct": False}]},
            {"qtype": "qcm", "stem": "Pays ?", "choices": [{"text": "France", "correct": True}, {"text": "Espagne", "correct": False}]},
            {"qtype": "short", "stem": "Siècle ?", "short_answers": ["XVIIIe"]},
        ],
    }
    payload.update(overrides)
    return payload


def test_shared_document_is_embedded_in_every_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.latex_engine import extract_balanced_block

    client, bank = _make_client(tmp_path, monkeypatch)
    res = client.post("/api/banque/document-partage", json=_shared_payload())
    assert res.status_code == 200, res.text
    content = (bank / "2nde" / "histoire-geo" / "hg-revolution.tex").read_text(encoding="utf-8")
    blocks = []
    pos = 0
    while (start := content.find("\\element{", pos)) >= 0:
        _, after_theme = extract_balanced_block(content, start + len("\\element"))
        body, pos = extract_balanced_block(content, after_theme)
        blocks.append(body)
    assert len(blocks) == 3
    # Un tirage aléatoire peut choisir n'importe quelle question : chacune porte le document.
    for body in blocks:
        assert "la Révolution française commence en 1789" in body
        assert "Extrait" in body


@pytest.mark.parametrize("doc_id", ["mauvais_id", "dyn-reserve"])
def test_shared_document_invalid_id_returns_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc_id: str
) -> None:
    client, bank = _make_client(tmp_path, monkeypatch)
    res = client.post("/api/banque/document-partage", json=_shared_payload(doc_id=doc_id))
    assert res.status_code == 400, res.text
    assert not (bank / "2nde" / "histoire-geo" / "hg-revolution.tex").exists()


@pytest.mark.parametrize("doc_id", ["a_b", "x" * 118])
def test_shared_document_service_raises_bank_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc_id: str
) -> None:
    from web.services import bank_service

    _client, _bank = _make_client(tmp_path, monkeypatch)
    payload = _shared_payload(doc_id=doc_id)  # 118 + « -q3 » > 120 caractères
    with pytest.raises(bank_service.BankError):
        bank_service.save_shared_document(
            tmp_path,
            doc_text=payload["doc_text"],
            questions=payload["questions"],
            doc_id=payload["doc_id"],
            new_file=payload["new_file"],
        )


def test_subjects_json_is_world_readable(tmp_path: Path) -> None:
    import os
    import stat

    bank = tmp_path / "banque"
    bank.mkdir()
    old_umask = os.umask(0o022)
    try:
        bank_subjects.upsert_subject(bank, "Physique", "Physique")
    finally:
        os.umask(old_umask)
    mode = stat.S_IMODE((bank / "subjects.json").stat().st_mode)
    assert mode == 0o644
