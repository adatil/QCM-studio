"""Tests du corrigé détaillé (IA) pour Pronote depuis l'écran Conception (Web)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

import core.detailed_solution as ds
from web import security
from web.app import create_app
from web.routers import privacy as privacy_module
from web.services import conception_service as svc
from web.services.conception_service import ConceptionError

TOKEN = "jeton-de-test-corrige-detaille-0123456789"
EVAL_ID = "2ndeA~2026-12-01_automatismes"
PDF_NAME = "corrige_detaille_2ndeA_maths.pdf"
TEX_NAME = "corrige_detaille_2ndeA_maths.tex"
FAKE_TEX = "\\documentclass{article}\n\\input{src/preamble.tex}\n\\begin{document}Corrigé\\end{document}\n"


class FakeReporter:
    def __init__(self) -> None:
        self.updates: list[tuple[float, str]] = []

    def update(self, pct, message="", **data):
        self.updates.append((pct, message))

    def log(self, line, level="info"):
        pass

    def cancelled(self):
        return False


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch):
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: None)


@pytest.fixture
def base(tmp_path) -> Path:
    root = tmp_path / "espace"
    (root / "src" / "questions" / "2nde" / "maths").mkdir(parents=True)
    eval_dir = root / "evaluations" / "2ndeA" / "2026-12-01_automatismes"
    eval_dir.mkdir(parents=True)
    (eval_dir / "source.tex").write_text("% sujet\n", encoding="utf-8")
    (eval_dir / "meta.json").write_text(
        json.dumps({"classe": "2ndeA", "subject": "maths", "level": "2nde"}), encoding="utf-8"
    )
    # Dossier d'évaluation sans sujet généré : ignoré par la liste
    (root / "evaluations" / "2ndeA" / "vide").mkdir()
    return root


@pytest.fixture
def fake_ai(monkeypatch):
    calls: list[dict] = []

    def fake_generate(eval_dir, **kwargs):
        calls.append({"eval_dir": eval_dir, **kwargs})
        if kwargs.get("on_status_callback"):
            kwargs["on_status_callback"]("Rédaction IA…")
        return {"tex_code": FAKE_TEX, "engine_info": "Faux moteur", "missing_qids": ["q3"], "solutions": {}}

    def fake_compile(base_dir, tex_code, eval_dir, classe, subject):
        assert (classe, subject) == ("2ndeA", "maths")
        pdf = Path(eval_dir) / PDF_NAME
        pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        (Path(eval_dir) / TEX_NAME).write_text(tex_code, encoding="utf-8")
        return {"pdf_path": str(pdf), "eval_pdf_path": str(pdf), "eval_tex_path": "", "pdf_name": PDF_NAME}

    monkeypatch.setattr(ds, "generate_detailed_solution_tex", fake_generate)
    monkeypatch.setattr(ds, "compile_detailed_solution_tex", fake_compile)
    return calls


@pytest.fixture
def app(base, tmp_path):
    return create_app(
        base_dir=base, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "apercus"
    )


@pytest.fixture
def client(app):
    with TestClient(app, headers={security.TOKEN_HEADER: TOKEN}) as c:
        yield c


def _wait(app, resp):
    assert resp.status_code == 202, resp.text
    job = app.state.job_manager.get(resp.json()["job_id"])
    assert job.wait(20)
    return job


def test_list_generated_evaluations_only_with_source(base):
    evals = svc.list_generated_evaluations(base)
    assert evals == [{"id": EVAL_ID, "label": "2ndeA · 2026-12-01_automatismes", "has_detailed": ""}]


def test_conception_page_shows_detailed_panel(client):
    html = client.get("/conception").text
    assert "Corrigé détaillé Pronote (IA)" in html
    assert f'value="{EVAL_ID}"' in html


def test_generate_detailed_solution_job(app, client, fake_ai):
    payload = {"engine": "claude", "detail_level": "concis", "explain_distractors": True, "custom_instructions": "  unités  "}
    job = _wait(app, client.post(f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille", json=payload))
    assert job.error is None, job.error
    assert job.result["ok"] is True
    assert job.result["pdf_name"] == PDF_NAME
    assert job.result["missing_qids"] == ["q3"]
    assert fake_ai[0]["engine"] == "claude"
    assert fake_ai[0]["detail_level"] == "concis"
    assert fake_ai[0]["explain_distractors"] is True
    assert fake_ai[0]["custom_instructions"] == "unités"
    # Appel distant journalisé (sans contenu)
    assert [e["fournisseur"] for e in app.state.privacy_state.journal()] == ["claude"]

    read = client.get(f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille").json()
    assert read["has_pdf"] is True and read["tex"] == FAKE_TEX
    pdf = client.get(f"/api/conception/evaluations/{EVAL_ID}/pdf/detaille")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert svc.list_generated_evaluations(app.state.base_dir)[0]["has_detailed"] == "1"


def test_detailed_solution_respects_local_only(app, client, fake_ai):
    app.state.privacy_state.lock_local_only()
    resp = client.post(f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille", json={"engine": "agy"})
    assert resp.status_code == 403
    assert fake_ai == []
    assert app.state.privacy_state.journal() == []


def test_detailed_solution_local_engine_not_journaled(app, client, fake_ai):
    app.state.privacy_state.lock_local_only()
    job = _wait(app, client.post(f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille", json={"engine": "ollama"}))
    assert job.result["ok"] is True
    assert app.state.privacy_state.journal() == []


@pytest.mark.parametrize(
    ("eval_id", "status"),
    [("2ndeA~inconnue", 404), ("2ndeA~vide", 400), ("..~etc", 400), ("_x~y", 400)],
)
def test_detailed_solution_invalid_eval(client, fake_ai, eval_id, status):
    resp = client.post(f"/api/conception/evaluations/{eval_id}/corrige-detaille", json={"engine": "ollama"})
    assert resp.status_code == status
    assert fake_ai == []


def test_detailed_solution_rejects_bad_options(client, fake_ai):
    url = f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille"
    assert client.post(url, json={"engine": "inconnu"}).status_code == 422
    assert client.post(url, json={"detail_level": "roman"}).status_code == 422
    assert client.post(url, json={"custom_instructions": "x" * 501}).status_code == 422


def test_recompile_edited_tex(app, client, fake_ai):
    url = f"/api/conception/evaluations/{EVAL_ID}/corrige-detaille/recompiler"
    job = _wait(app, client.post(url, json={"tex": FAKE_TEX.replace("Corrigé", "Corrigé relu")}))
    assert job.result == {"ok": True, "eval_id": EVAL_ID, "pdf_name": PDF_NAME}
    assert fake_ai == []  # aucune IA relancée
    tex = (app.state.base_dir / "evaluations" / "2ndeA" / "2026-12-01_automatismes" / TEX_NAME).read_text(encoding="utf-8")
    assert "Corrigé relu" in tex


@pytest.mark.parametrize(
    "danger",
    [r"\immediate\write18{rm -rf ~}", r"\input{/etc/passwd}", r"\input{../../secret}", r"\input /etc/passwd", r"\openin5=x",
     r"\openout3=f", r"\read16 to \x", r"\write1{x}"],
)
def test_recompile_rejects_dangerous_tex(base, danger, monkeypatch):
    def must_not_compile(*args, **kwargs):
        raise AssertionError("le filtre aurait dû refuser avant toute compilation")

    monkeypatch.setattr(ds, "compile_detailed_solution_tex", must_not_compile)
    with pytest.raises(ConceptionError, match="interdite"):
        svc.recompile_detailed_solution_job(FakeReporter(), base, eval_id=EVAL_ID, tex=FAKE_TEX + danger)


def test_compile_error_is_readable(base, monkeypatch):
    def failing(*args, **kwargs):
        raise RuntimeError("! Undefined control sequence.\nl.12 \\truc\n")

    monkeypatch.setattr(ds, "compile_detailed_solution_tex", failing)
    with pytest.raises(ConceptionError, match="Compilation LaTeX du corrigé détaillé impossible"):
        svc.recompile_detailed_solution_job(FakeReporter(), base, eval_id=EVAL_ID, tex=FAKE_TEX)
