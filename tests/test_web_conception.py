"""Tests de l'écran Conception : banque de questions, anti path-traversal, aperçu PDF → WebP."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pymupdf = pytest.importorskip("pymupdf")
pytest.importorskip("PIL")

from fastapi.testclient import TestClient

from web import security
from web.app import create_app
from web.routers import privacy as privacy_module
from web.services import conception_service as svc
from web.services.conception_service import ConceptionError

TOKEN = "jeton-de-test-conception-0123456789"

LISTES_TEX = r"""
\element{nsi-listes}{
  \begin{question}{nsi-listes-01}
    Que vaut \texttt{len([1, 2, 3])} ?
    \begin{reponses}
      \bonne{3}
      \mauvaise{2}
    \end{reponses}
  \end{question}}

\element{nsi-listes}{
  \begin{questionmult}{nsi-listes-02}
    Cochez les listes vides.
    \begin{reponses}
      \bonne{\texttt{[]}}
      \mauvaise{\texttt{[0]}}
    \end{reponses}
  \end{questionmult}}

\element{nsi-listes}{
  \begin{question}{nsi-listes-03}
    Combien vaut $2+2$ ?
    \reponsecourte{4}
  \end{question}}
"""

WEB_TEX = r"""
\element{nsi-web}{
  \begin{question}{nsi-web-01}
    Quel protocole sert à afficher une page Web ?
    \begin{reponses}
      \bonne{HTTP}
      \mauvaise{SMTP}
    \end{reponses}
  \end{question}}
"""

SNT_TEX = r"""
\element{internet}{
  \begin{question}{snt-internet-01}
    Que signifie IP ?
    \begin{reponses}
      \bonne{Internet Protocol}
      \mauvaise{Internal Page}
    \end{reponses}
  \end{question}}
"""


class FakeReporter:
    def __init__(self) -> None:
        self.updates: list[tuple[float, str]] = []
        self.logs: list[str] = []

    def update(self, pct, message="", **data):
        self.updates.append((pct, message))

    def log(self, line, level="info"):
        self.logs.append(line)

    def cancelled(self):
        return False


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch):
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: None)


@pytest.fixture
def bank(tmp_path) -> Path:
    base = tmp_path / "projet"
    nsi = base / "src" / "questions" / "1ere" / "nsi"
    (nsi / "snippets").mkdir(parents=True)
    (nsi / "snippets" / "exemple.py").write_text("print('ok')\n", encoding="utf-8")
    (nsi / "nsi-listes.tex").write_text(LISTES_TEX, encoding="utf-8")
    (nsi / "nsi-web.tex").write_text(WEB_TEX, encoding="utf-8")
    (nsi / "ancien.tex.bak").write_text(WEB_TEX, encoding="utf-8")
    (base / "src" / "questions" / "1ere" / "maths").mkdir()
    snt = base / "src" / "questions" / "2nde" / "snt"
    snt.mkdir(parents=True)
    (snt / "internet.tex").write_text(SNT_TEX, encoding="utf-8")
    # Fichier « secret » hors de la banque : ne doit jamais être atteignable.
    (base / "src" / "secret.tex").write_text(WEB_TEX, encoding="utf-8")
    (tmp_path / "secret.tex").write_text(WEB_TEX, encoding="utf-8")
    return base


@pytest.fixture
def preview_dir(tmp_path) -> Path:
    return tmp_path / "apercus"


@pytest.fixture
def app(bank, preview_dir):
    return create_app(base_dir=bank, session_token=TOKEN, allow_testserver=True, preview_dir=preview_dir)


@pytest.fixture
def client(app):
    with TestClient(app, headers={security.TOKEN_HEADER: TOKEN}) as c:
        yield c


def _write_pdf(path: Path, pages: int = 2) -> None:
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=200, height=280)
        page.insert_text((20, 40), f"Page {index + 1}")
    doc.save(str(path))
    doc.close()


@pytest.fixture
def fake_latex(monkeypatch, preview_dir):
    """Remplace pdflatex : écrit un vrai PDF de 2 pages dans le dossier de compilation."""
    calls: list[dict] = []

    def fake(cmd, cwd, timeout=None):
        cwd_path = Path(cwd)
        assert cwd_path.resolve().is_relative_to(preview_dir.resolve())
        tex = (cwd_path / cmd[-1]).read_text(encoding="utf-8")
        calls.append({"cmd": cmd, "cwd": cwd_path, "tex": tex})
        _write_pdf(cwd_path / "preview.pdf", pages=2)
        (cwd_path / "preview.log").write_text("Output written on preview.pdf (2 pages)\n", encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr(svc, "run_latex_compilation", fake)
    return calls


@pytest.fixture
def failing_latex(monkeypatch):
    def fake(cmd, cwd, timeout=None):
        log = (
            "This is pdfTeX\n"
            "! Undefined control sequence.\n"
            "l.42 \\commandeinconnue\n"
            "                       {x}\n"
            "Here is how much of TeX's memory you used:\n"
        )
        (Path(cwd) / "preview.log").write_text(log, encoding="utf-8")
        return 1, "", ""

    monkeypatch.setattr(svc, "run_latex_compilation", fake)


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            key, _, value = line.partition(":")
            fields[key] = value.lstrip(" ")
        if "event" in fields:
            events.append({"event": fields["event"], "data": json.loads(fields["data"])})
    return events


def _compile(client, app, questions, **extra) -> tuple[str, list[dict]]:
    payload = {"level": "1ere", "subject": "nsi", "questions": questions, **extra}
    resp = client.post("/api/conception/compiler", json=payload)
    assert resp.status_code == 202, resp.text
    jid = resp.json()["job_id"]
    assert app.state.job_manager.get(jid).wait(20)
    events = _parse_sse(client.get(f"/api/jobs/{jid}/events").text)
    return jid, events


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


SELECTION = [
    {"theme": "nsi-listes", "id": "nsi-listes-01"},
    {"theme": "nsi-web", "id": "nsi-web-01"},
    {"theme": "nsi-listes", "id": "nsi-listes-02"},
]


# --------------------------------------------------------------------------- service : banque


def test_list_levels_subjects_themes(bank):
    assert svc.list_levels(bank) == ["1ere", "2nde"]
    assert svc.list_subjects(bank, "1ere") == ["maths", "nsi"]
    assert svc.list_subjects(bank, "2nde") == ["snt"]
    themes = svc.list_themes(bank, "1ere", "nsi")
    assert [t["id"] for t in themes] == ["nsi-listes", "nsi-web"]
    assert themes[0] == {
        "id": "nsi-listes", "name": "Nsi listes", "question_count": 3, "domain": "", "domain_name": "",
    }
    assert themes[1]["question_count"] == 1
    # Dossier maths vide : seuls les générateurs du domaine « automatismes » des maths apparaissent.
    maths = svc.list_themes(bank, "1ere", "maths")
    assert maths and {t["domain"] for t in maths} == {"automatismes"}
    assert {t["domain_name"] for t in maths} == {"Automatismes"}


def test_list_levels_without_bank(tmp_path):
    assert svc.list_levels(tmp_path) == []


def test_list_questions_qcm_and_short(bank):
    qcm = svc.list_questions(bank, "1ere", "nsi", "nsi-listes")
    assert [q["id"] for q in qcm] == ["nsi-listes-01", "nsi-listes-02", "nsi-listes-03"]
    assert all(q["theme"] == "nsi-listes" for q in qcm)
    assert "len" in qcm[0]["preview_text"] and "\\" not in qcm[0]["preview_text"]
    assert "\\begin{question}{nsi-listes-01}" in qcm[0]["latex"]
    assert [q["compatible"] for q in qcm] == [True, True, False]
    assert [q["multiple"] for q in qcm] == [False, True, False]

    short = svc.list_questions(bank, "1ere", "nsi", "nsi-listes", answer_format="short")
    assert [q["compatible"] for q in short] == [True, False, True]
    with pytest.raises(ConceptionError):
        svc.list_questions(bank, "1ere", "nsi", "nsi-listes", answer_format="pdf")


@pytest.mark.parametrize(
    ("level", "subject", "theme"),
    [
        ("..", "nsi", "nsi-listes"),
        ("../..", "nsi", "nsi-listes"),
        ("1ere/../1ere", "nsi", "nsi-listes"),
        ("1ere", "..", "secret"),
        ("1ere", "../../..", "secret"),
        ("1ere", "nsi/..", "nsi-listes"),
        ("1ere", "snippets", "x"),
        ("1ere", "nsi", "../../../secret"),
        ("1ere", "nsi", "..\\secret"),
        ("1ere", "nsi", "/etc/passwd"),
        ("1ere", "nsi", ""),
        ("inconnu", "nsi", "nsi-listes"),
        ("1ere", "nsi", "absent"),
    ],
)
def test_path_traversal_and_unknown_are_rejected(bank, level, subject, theme):
    with pytest.raises(ConceptionError):
        svc.list_questions(bank, level, subject, theme)


@pytest.mark.parametrize("level", ["..", "../..", "/etc", "a/b", ".cache", ""])
def test_list_subjects_rejects_traversal(bank, level):
    with pytest.raises(ConceptionError):
        svc.list_subjects(bank, level)


def test_list_themes_rejects_traversal(bank):
    with pytest.raises(ConceptionError):
        svc.list_themes(bank, "1ere", "..")
    with pytest.raises(ConceptionError):
        svc.list_themes(bank, "..", "questions")


def test_get_preview_page_path_validation(tmp_path):
    path = svc.get_preview_page_path(tmp_path, "abcdef0123456789", 3)
    assert path == tmp_path / "abcdef0123456789" / "page_3.webp"
    for rev in ("../../etc", "ABCDEF0123", "abc", "abcdef01/../x", ""):
        with pytest.raises(ConceptionError):
            svc.get_preview_page_path(tmp_path, rev, 1)
    for page in (0, -1, True, "1"):
        with pytest.raises(ConceptionError):
            svc.get_preview_page_path(tmp_path, "abcdef0123456789", page)


def test_resolve_selection_rejects_unknown_and_bad_ids(bank):
    selection = svc.resolve_selection(bank, "1ere", "nsi", [*SELECTION, SELECTION[0]])
    assert list(selection) == ["nsi-listes", "nsi-web"]
    assert [qid for qid, _ in selection["nsi-listes"]] == ["nsi-listes-01", "nsi-listes-02"]
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "1ere", "nsi", [{"theme": "nsi-web", "id": "absente"}])
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "1ere", "nsi", [{"theme": "nsi-web", "id": "a}b"}])
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "1ere", "nsi", [{"theme": "../secret", "id": "nsi-web-01"}])


# --------------------------------------------------------------------------- service : compilation


def test_compile_preview_minimal_document_and_webp(bank, preview_dir, fake_latex):
    before = _snapshot(bank)
    reporter = FakeReporter()
    result = svc.compile_preview_pdf(reporter, bank, preview_dir, "1ere", "nsi", SELECTION)

    assert result["ok"] is True
    assert result["page_count"] == 2
    assert result["mode"] == "minimal"
    rev_dir = preview_dir / result["rev"]
    for n in (1, 2):
        data = (rev_dir / f"page_{n}.webp").read_bytes()
        assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    assert not list(rev_dir.glob("build-*")), "le dossier de compilation doit être nettoyé"
    assert reporter.updates[-1][0] == 100

    tex = fake_latex[0]["tex"]
    assert "core/qcm_engine" in tex
    non_comment = "\n".join(line for line in tex.splitlines() if not line.lstrip().startswith("%"))
    assert "automultiplechoice" not in non_comment
    assert "\\element{nsi-listes}" in tex and "\\element{nsi-web}" in tex
    assert "nsi-listes-03" not in tex
    assert "\\begin{multicols}{2}" in tex
    assert _snapshot(bank) == before, "la banque src/ ne doit jamais être modifiée"


def test_compile_preview_separated_workspace_uses_app_template(tmp_path: Path, monkeypatch, preview_dir, fake_latex):
    """En mode portable/séparé (workspace != app), l'aperçu retrouve main.template.tex via app_file."""
    ws = tmp_path / "workspace"
    banque = ws / "banque" / "1ere" / "nsi"
    banque.mkdir(parents=True)
    (banque / "nsi-demo.tex").write_text(
        "\\element{nsi-demo}{\n\\begin{question}{demo1} Question ?\n"
        "\\begin{choices}\\correctchoice{A}\\wrongchoice{B}\\end{choices}\n\\end{question}\n}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("QCM_STUDIO_HOME", str(ws))
    result = svc.compile_preview_pdf(
        FakeReporter(),
        ws,
        preview_dir,
        "1ere",
        "nsi",
        [{"theme": "nsi-demo", "id": "demo1"}],
    )
    assert result["ok"] is True
    assert result["mode"] == "amc"
    tex = fake_latex[0]["tex"]
    assert "core/qcm_engine" in tex
    non_comment = "\n".join(line for line in tex.splitlines() if not line.lstrip().startswith("%"))
    assert "automultiplechoice" not in non_comment


def test_compile_preview_is_cached_by_content(bank, preview_dir, fake_latex):
    first = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION)
    second = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION)
    assert first["rev"] == second["rev"]
    assert len(fake_latex) == 1
    other = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION, columns=1)
    assert other["rev"] != first["rev"]
    assert "multicols" not in fake_latex[-1]["tex"]


def test_compile_preview_uses_project_template_when_present(bank, preview_dir, fake_latex):
    (bank / "src" / "preamble.tex").write_text("% préambule de test\n", encoding="utf-8")
    (bank / "main.template.tex").write_text(
        "\\documentclass[a4paper]{article}\n"
        "\\input{src/preamble.tex}\n"
        "\\IfFileExists{questions_imports.tex}{\\input{questions_imports.tex}}{}\n"
        "\\providecommand{\\targetthemes}{maths/1}\n"
        "\\providecommand{\\anonymousmode}{0}\n"
        "\\providecommand{\\anonymouscopies}{30}\n"
        "\\begin{document}\n\\end{document}\n",
        encoding="utf-8",
    )
    result = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION)
    assert result["ok"] is True and result["mode"] == "amc"
    tex = fake_latex[0]["tex"]
    assert "% préambule de test" in tex
    assert "\\providecommand{\\anonymousmode}{1}" in tex
    assert "\\providecommand{\\anonymouscopies}{1}" in tex
    assert "\\element{MANUALnsi-listes}" in tex


def test_compile_preview_latex_error_is_reported(bank, preview_dir, failing_latex):
    result = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION)
    assert result["ok"] is False
    assert result["page_count"] == 0
    assert result["errors"][0].startswith("! Undefined control sequence.")
    assert "l.42" in result["errors"][0]
    assert "pdfTeX" in result["log"]
    assert not list((preview_dir / result["rev"]).glob("*.webp"))


def test_compile_preview_missing_pdflatex(bank, preview_dir, monkeypatch):
    def missing(cmd, cwd, timeout=None):
        raise FileNotFoundError("pdflatex")

    monkeypatch.setattr(svc, "run_latex_compilation", missing)
    result = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", SELECTION)
    assert result["ok"] is False
    assert "pdflatex" in result["errors"][0]


def test_compile_preview_rejects_empty_selection(bank, preview_dir):
    with pytest.raises(ConceptionError):
        svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", [])


# --------------------------------------------------------------------------- API


def test_conception_page_renders_without_inline_code(client):
    resp = client.get("/conception")
    assert resp.status_code == 200
    html = resp.text
    assert 'x-data="conception"' in html
    assert 'value="1ere"' in html and 'value="nsi"' in html
    # 1re matière ayant des thèmes : maths (générateurs), regroupés sous le domaine « Automatismes »
    assert '<p class="theme-domain"' in html and "Automatismes" in html
    assert "Calcul numerique" in html
    assert "Compiler l" in html
    assert "<style" not in html
    assert "style=" not in html
    assert "http://" not in html and "https://" not in html
    assert html.count("<script") == html.count("<script src=")
    assert 'aria-current="page"' in html


def test_conception_page_with_empty_bank(tmp_path):
    app = create_app(
        base_dir=tmp_path, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "p"
    )
    with TestClient(app, headers={security.TOKEN_HEADER: TOKEN}) as c:
        resp = c.get("/conception")
    assert resp.status_code == 200
    assert "Aucun niveau" in resp.text


def test_api_requires_token(app):
    with TestClient(app) as c:
        assert c.get("/api/conception/matieres", params={"level": "1ere"}).status_code == 403
        assert c.post("/api/conception/compiler", json={}).status_code == 403


def test_api_subjects_json_and_htmx(client):
    data = client.get("/api/conception/matieres", params={"level": "1ere"}).json()
    assert data == {"level": "1ere", "subjects": ["maths", "nsi"]}

    resp = client.get("/api/conception/matieres", params={"level": "1ere"}, headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert '<option value="nsi"' in resp.text
    assert resp.headers["hx-trigger-after-settle"] == "amc-subjects-loaded"


def test_api_themes_and_questions(client):
    themes = client.get("/api/conception/themes", params={"level": "1ere", "subject": "nsi"}).json()["themes"]
    assert [t["id"] for t in themes] == ["nsi-listes", "nsi-web"]

    frag = client.get(
        "/api/conception/themes", params={"level": "1ere", "subject": "nsi"}, headers={"HX-Request": "true"}
    ).text
    assert 'name="theme" value="nsi-listes"' in frag
    assert 'hx-swap-oob="true"' in frag

    params = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "answer_format": "qcm"}
    data = client.get("/api/conception/questions", params=params).json()
    assert [q["id"] for q in data["questions"]] == ["nsi-listes-01", "nsi-listes-02", "nsi-listes-03"]

    html = client.get("/api/conception/questions", params=params, headers={"HX-Request": "true"}).text
    assert 'data-key="nsi-listes::nsi-listes-01"' in html
    assert "question-item--incompatible" in html
    assert "\\begin{question}{nsi-listes-01}" in html
    assert "style=" not in html and "<script" not in html

    empty = client.get("/api/conception/questions", params={"level": "1ere", "subject": "nsi"}).json()
    assert empty["questions"] == []


@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("/api/conception/matieres", {"level": "../.."}),
        ("/api/conception/themes", {"level": "1ere", "subject": ".."}),
        ("/api/conception/themes", {"level": "..", "subject": "questions"}),
        ("/api/conception/questions", {"level": "1ere", "subject": "nsi", "theme": "../../secret"}),
        (
            "/api/conception/questions",
            {"level": "1ere", "subject": "nsi", "theme": "nsi-web", "answer_format": "x"},
        ),
    ],
)
def test_api_rejects_traversal(client, url, params):
    resp = client.get(url, params=params)
    assert resp.status_code == 400
    assert "secret" not in resp.text


def test_api_compile_validation(client):
    base = {"level": "1ere", "subject": "nsi"}
    assert client.post("/api/conception/compiler", json={**base, "questions": []}).status_code == 422
    bad_level = {"level": "..", "subject": "nsi", "questions": SELECTION}
    assert client.post("/api/conception/compiler", json=bad_level).status_code == 400
    unknown = {**base, "questions": [{"theme": "nsi-web", "id": "inconnue"}]}
    assert client.post("/api/conception/compiler", json=unknown).status_code == 400
    bad_format = {**base, "questions": SELECTION, "answer_format": "pdf"}
    assert client.post("/api/conception/compiler", json=bad_format).status_code == 422


def test_api_compile_sse_meta_and_webp(app, client, fake_latex):
    jid, events = _compile(client, app, SELECTION)
    names = [e["event"] for e in events]
    assert names[-1] == "done"
    assert "progress" in names
    result = events[-1]["data"]["result"]
    rev = result["rev"]
    assert result["ok"] is True

    meta = client.get(f"/api/conception/apercu/{rev}/meta").json()
    assert meta["rev"] == rev
    assert meta["ok"] is True
    assert meta["page_count"] == 2
    assert meta["errors"] == []

    page = client.get(f"/api/conception/apercu/{rev}/pages/1.webp")
    assert page.status_code == 200
    assert page.headers["content-type"] == "image/webp"
    assert "immutable" in page.headers["cache-control"]
    assert page.headers["cache-control"].startswith("private")
    assert page.content[:4] == b"RIFF" and page.content[8:12] == b"WEBP"

    assert client.get(f"/api/conception/apercu/{rev}/pages/3.webp").status_code == 404
    assert client.get(f"/api/conception/apercu/{rev}/pages/0.webp").status_code == 404
    assert client.get("/api/conception/apercu/deadbeefdeadbeef/meta").status_code == 404
    assert client.get("/api/conception/apercu/..%2F..%2Fetc/meta").status_code == 404

    panel = client.get(f"/api/conception/apercu/{rev}/meta", headers={"HX-Request": "true"}).text
    assert f"/api/conception/apercu/{rev}/pages/2.webp" in panel


def test_api_compile_htmx_triggers_job_event(client, fake_latex):
    resp = client.post(
        "/api/conception/compiler",
        json={"level": "1ere", "subject": "nsi", "questions": SELECTION},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 202
    trigger = json.loads(resp.headers["hx-trigger"])
    assert trigger["amc:job"]["id"] == resp.json()["job_id"]


def test_api_compile_latex_error(app, client, failing_latex):
    _jid, events = _compile(client, app, SELECTION, is_solution=True)
    assert events[-1]["event"] == "done"
    rev = events[-1]["data"]["result"]["rev"]

    meta = client.get(f"/api/conception/apercu/{rev}/meta").json()
    assert meta["ok"] is False
    assert meta["page_count"] == 0
    assert meta["errors"][0].startswith("! Undefined control sequence.")

    panel = client.get(f"/api/conception/apercu/{rev}/meta", headers={"HX-Request": "true"})
    assert panel.status_code == 200
    assert "Erreurs LaTeX" in panel.text
    assert "Undefined control sequence" in panel.text
    assert client.get(f"/api/conception/apercu/{rev}/pages/1.webp").status_code == 404


# --------------------------------------------------------------------------- loupe (question seule)

LOUPE = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "id": "nsi-listes-02"}


def test_find_cached_loupe_service(bank, preview_dir, fake_latex):
    args = (bank, preview_dir, "1ere", "nsi", "nsi-listes", "nsi-listes-02")
    assert svc.find_cached_loupe(*args) is None

    result = svc.compile_question_loupe(FakeReporter(), *args)
    assert result["ok"] is True
    assert result["question_id"] == "nsi-listes-02" and result["theme"] == "nsi-listes"

    cached = svc.find_cached_loupe(*args)
    assert cached is not None and cached["rev"] == result["rev"]
    assert svc.find_cached_loupe(*args, is_solution=True) is None

    (preview_dir / result["rev"] / "page_1.webp").unlink()
    assert svc.find_cached_loupe(*args) is None, "cache incomplet : pas de page 1"
    for bad in ("../secret", "..", "/etc/passwd"):
        with pytest.raises(ConceptionError):
            svc.find_cached_loupe(bank, preview_dir, "1ere", "nsi", bad, "nsi-listes-02")


def test_api_loupe_compiles_then_hits_cache(app, client, fake_latex):
    resp = client.post("/api/conception/loupe", json=LOUPE)
    assert resp.status_code == 202, resp.text
    data = resp.json()
    assert data["cached"] is False
    jid = data["job_id"]
    assert app.state.job_manager.get(jid).wait(20)

    events = _parse_sse(client.get(f"/api/jobs/{jid}/events").text)
    assert events[-1]["event"] == "done"
    result = events[-1]["data"]["result"]
    assert result["ok"] is True
    assert result["question_id"] == "nsi-listes-02"
    rev = result["rev"]

    tex = fake_latex[0]["tex"]
    assert "nsi-listes-02" in tex
    assert "nsi-listes-01" not in tex and "nsi-web-01" not in tex
    assert "multicols" not in tex, "la loupe est toujours en 1 colonne"
    assert "Thème :" not in tex

    page = client.get(f"/api/conception/apercu/{rev}/pages/1.webp")
    assert page.status_code == 200
    assert page.content[:4] == b"RIFF" and page.content[8:12] == b"WEBP"

    second = client.post("/api/conception/loupe", json=LOUPE)
    assert second.status_code == 200
    assert second.json() == {
        "cached": True,
        "ok": True,
        "rev": rev,
        "page_count": 2,
        "question_id": "nsi-listes-02",
        "theme": "nsi-listes",
    }
    assert len(fake_latex) == 1, "le 2e appel ne doit pas recompiler"

    other = client.post("/api/conception/loupe", json={**LOUPE, "is_solution": True})
    assert other.status_code == 202
    assert app.state.job_manager.get(other.json()["job_id"]).wait(20)
    assert len(fake_latex) == 2


def test_api_loupe_htmx_triggers_job_event(app, client, fake_latex):
    resp = client.post("/api/conception/loupe", json=LOUPE, headers={"HX-Request": "true"})
    assert resp.status_code == 202
    trigger = json.loads(resp.headers["hx-trigger"])
    assert trigger["amc:job"]["id"] == resp.json()["job_id"]
    assert app.state.job_manager.get(resp.json()["job_id"]).wait(20)


@pytest.mark.parametrize(
    "override",
    [
        {"level": ".."},
        {"level": "../.."},
        {"subject": "../../.."},
        {"subject": "snippets"},
        {"theme": "../../secret"},
        {"theme": "..\\secret"},
        {"theme": "/etc/passwd"},
        {"id": "a}b"},
        {"id": "../x"},
        {"id": "absente"},
    ],
)
def test_api_loupe_rejects_traversal(client, fake_latex, preview_dir, override):
    resp = client.post("/api/conception/loupe", json={**LOUPE, **override})
    assert resp.status_code == 400
    assert "secret" not in resp.text
    assert not fake_latex
    assert not any(preview_dir.iterdir())


def test_api_loupe_validation(client):
    assert client.post("/api/conception/loupe", json={**LOUPE, "answer_format": "pdf"}).status_code == 422
    assert client.post("/api/conception/loupe", json={**LOUPE, "id": ""}).status_code == 422
    missing = {k: v for k, v in LOUPE.items() if k != "theme"}
    assert client.post("/api/conception/loupe", json=missing).status_code == 422


def test_api_loupe_requires_token(app):
    with TestClient(app) as c:
        assert c.post("/api/conception/loupe", json=LOUPE).status_code == 403


def test_conception_loupe_ui_without_inline_code(client):
    html = client.get("/conception").text
    assert 'class="content content--fluid"' in html
    assert "Sujet complet" in html and "Loupe question" in html
    assert "Loupe auto au clic" in html and 'x-ref="loupeAuto"' in html
    assert "🔎 Aperçu loupe" in html and '@click="loupeActive"' in html
    assert 'role="tablist"' in html
    assert "<style" not in html and "style=" not in html
    assert html.count("<script") == html.count("<script src=")
    assert "onclick" not in html.lower()

    params = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "answer_format": "qcm"}
    frag = client.get("/api/conception/questions", params=params, headers={"HX-Request": "true"}).text
    assert frag.count("question-item__loupe") == 3
    assert "style=" not in frag and "<script" not in frag and "onclick" not in frag.lower()


# --------------------------------------------------------------------------- questions dynamiques 🎲


class FakeTemplate:
    """Générateur dynamique minimal (interface de ``core.generators.QuestionTemplate``)."""

    def __init__(self, tid: str, theme: str) -> None:
        self.id = tid
        self.levels = ["1ere"]
        self.subject = "nsi"
        self.theme = theme
        self.title = "Somme aléatoire"
        self.preview_pattern = "Calculer a + 1"

    def is_compatible(self, answer_format="qcm"):
        return True

    def render_latex_block(self, rng, qid_override=None, seen_signatures=None):
        a = rng.randint(1, 9)
        return (
            f"  \\begin{{question}}{{{self.id}}}\n    Combien vaut ${a}+1$ ?\n"
            f"    \\begin{{choices}}\n      \\correctchoice{{{a + 1}}}\n      \\wrongchoice{{{a}}}\n"
            "    \\end{choices}\n  \\end{question}"
        )


@pytest.fixture
def fake_dynamic(monkeypatch):
    templates = [FakeTemplate("dyn-nsi-somme", "nsi-listes"), FakeTemplate("dyn-nsi-seul", "nsi-dyn")]

    def get_templates(level=None, subject=None, theme=None, answer_format=None):
        return [
            t
            for t in templates
            if (not level or level in t.levels)
            and (not subject or subject == t.subject)
            and (not theme or theme == t.theme)
        ]

    monkeypatch.setattr(svc, "get_templates", get_templates)
    monkeypatch.setattr(svc, "get_template_by_id", lambda qid: next((t for t in templates if t.id == qid), None))
    return templates


def test_list_themes_and_questions_include_dynamic(bank, fake_dynamic):
    themes = {t["id"]: t["question_count"] for t in svc.list_themes(bank, "1ere", "nsi")}
    assert themes == {"nsi-dyn": 1, "nsi-listes": 4, "nsi-web": 1}

    questions = svc.list_questions(bank, "1ere", "nsi", "nsi-listes")
    assert [q["id"] for q in questions][-1] == "dyn-nsi-somme"
    dyn = questions[-1]
    assert dyn["dynamic"] is True and dyn["compatible"] is True
    assert "Somme aléatoire" in dyn["preview_text"]
    assert "\\begin{question}{dyn-nsi-somme}" in dyn["latex"]
    assert all(q["dynamic"] is False for q in questions[:-1])

    only_dyn = svc.list_questions(bank, "1ere", "nsi", "nsi-dyn")
    assert [q["id"] for q in only_dyn] == ["dyn-nsi-seul"]
    # Même graine : aperçu stable (cache d'aperçu cohérent).
    assert svc.list_questions(bank, "1ere", "nsi", "nsi-dyn")[0]["latex"] == only_dyn[0]["latex"]
    assert all(not q["dynamic"] for q in svc.list_questions(bank, "1ere", "nsi", "nsi-web"))


def test_real_generators_are_listed(bank):
    themes = svc.list_themes(bank, "1ere", "maths")
    assert themes, "les générateurs core.generators (maths › automatismes) doivent apparaître"
    assert all(t["domain"] == "automatismes" for t in themes)
    first = themes[0]["id"]
    questions = svc.list_questions(bank, "1ere", "maths", first)
    assert questions and all(q["dynamic"] and q["id"].startswith("dyn-") for q in questions)
    chosen = [{"theme": first, "id": questions[0]["id"]}]
    selection = svc.resolve_selection(bank, "1ere", "maths", chosen)
    assert "\\begin{question" in selection[first][0][1]


def test_resolve_selection_and_compile_with_dynamic(bank, preview_dir, fake_latex, fake_dynamic):
    selected = [*SELECTION, {"theme": "nsi-listes", "id": "dyn-nsi-somme"}]
    selection = svc.resolve_selection(bank, "1ere", "nsi", selected)
    assert [qid for qid, _ in selection["nsi-listes"]][-1] == "dyn-nsi-somme"
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "1ere", "nsi", [{"theme": "nsi-web", "id": "dyn-nsi-somme"}])
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "1ere", "nsi", [{"theme": "nsi-listes", "id": "dyn-inconnu"}])

    result = svc.compile_preview_pdf(FakeReporter(), bank, preview_dir, "1ere", "nsi", selected)
    assert result["ok"] is True
    assert "\\begin{question}{dyn-nsi-somme}" in fake_latex[0]["tex"]


def test_api_questions_dynamic_badge(client, fake_dynamic):
    params = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "answer_format": "qcm"}
    html = client.get("/api/conception/questions", params=params, headers={"HX-Request": "true"}).text
    assert html.count("badge-dyn") == 1
    assert 'data-key="nsi-listes::dyn-nsi-somme"' in html
    assert "style=" not in html and "<script" not in html


# --------------------------------------------------------------------------- tirage aléatoire


def _draw(client, **extra):
    payload = {"level": "1ere", "subject": "nsi", "theme_counts": {"nsi-listes": 2}, **extra}
    return client.post("/api/conception/tirage", json=payload)


def test_pick_random_questions_service(bank, fake_dynamic):
    picked = svc.pick_random_questions(bank, "1ere", "nsi", {"nsi-listes": 10, "nsi-web": 1}, seed=3)
    assert [(q["theme"], q["id"]) for q in picked] == [
        ("nsi-listes", "nsi-listes-01"),
        ("nsi-listes", "nsi-listes-02"),
        ("nsi-listes", "dyn-nsi-somme"),
        ("nsi-web", "nsi-web-01"),
    ], "seules les questions compatibles, sans doublon, dans l'ordre de la banque"
    short = svc.pick_random_questions(bank, "1ere", "nsi", {"nsi-listes": 10}, answer_format="short")
    assert "nsi-listes-03" in [q["id"] for q in short]
    for bad in ({"../secret": 1}, {"nsi-listes": -1}, {"nsi-listes": 51}, {}):
        with pytest.raises(ConceptionError):
            svc.pick_random_questions(bank, "1ere", "nsi", bad)
    with pytest.raises(ConceptionError):
        svc.pick_random_questions(bank, "1ere", "nsi", {"nsi-listes": 1}, bank_source="cloud")


def test_api_tirage_respects_count_and_source(client, fake_dynamic):
    resp = _draw(client)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["requested"] == 2 and data["drawn"] == 2
    ids = [q["id"] for q in data["questions"]]
    assert len(set(ids)) == 2
    assert set(ids) <= {"nsi-listes-01", "nsi-listes-02", "dyn-nsi-somme"}
    assert all({"theme", "id", "preview_text", "latex", "dynamic"} <= set(q) for q in data["questions"])

    static = _draw(client, theme_counts={"nsi-listes": 5}, bank_source="static").json()["questions"]
    assert [q["id"] for q in static] == ["nsi-listes-01", "nsi-listes-02"]
    assert not any(q["dynamic"] for q in static)

    dynamic = _draw(client, theme_counts={"nsi-listes": 5, "nsi-web": 3}, bank_source="dynamic").json()
    assert [q["id"] for q in dynamic["questions"]] == ["dyn-nsi-somme"]
    assert dynamic["questions"][0]["dynamic"] is True

    assert _draw(client, bank_source="cloud").status_code == 422
    assert _draw(client, theme_counts={"../../secret": 1}).status_code == 400
    assert _draw(client, level="..").status_code == 400


def test_resolve_generated_pdf_uses_pdf_key_fallback(tmp_path: Path, monkeypatch):
    eval_dir = tmp_path / "evaluations" / "seconde7" / "2026-12-08_auto"
    eval_dir.mkdir(parents=True)
    sujet_pdf = eval_dir / "sujet_seconde7_auto.pdf"
    sujet_pdf.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(
        "core.evaluation_manager.get_evaluation_paths",
        lambda _d: {"pdf": str(sujet_pdf), "corrige": str(eval_dir / "corrige.pdf")},
    )
    resolved = svc.resolve_generated_pdf(tmp_path, "seconde7~2026-12-08_auto", "sujet")
    assert resolved == sujet_pdf


def test_api_generate_forwards_manual_ab_targets(client, app, monkeypatch):
    captured = {}

    def fake_generate(base_dir, **kwargs):
        captured.update(kwargs)
        return {
            "ok": True,
            "eval_id": "1ereSpe1~2026-12-08_ab",
            "eval_name": "2026-12-08_ab",
            "subject_pdf": True,
            "corrige_pdf": True,
            "errors": [],
        }

    monkeypatch.setattr(svc, "generate_evaluation", fake_generate)
    resp = client.post(
        "/api/conception/generer",
        json={
            "classe": "1ereSpe1",
            "level": "1ere",
            "subject": "nsi",
            "questions": [
                {"theme": "nsi-listes", "id": "nsi-listes-01", "ab": "A"},
                {"theme": "nsi-listes", "id": "nsi-listes-02", "ab": "B"},
            ],
            "two_versions": True,
            "anonymous_mode": True,
        },
    )
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert app.state.job_manager.get(job_id).wait(20)
    assert captured["two_versions"] is True
    assert captured["manual_ab_targets"] == {"nsi-listes": {"nsi-listes-01": "A", "nsi-listes-02": "B"}}


def test_generate_evaluation_uses_workspace_banque_and_ab_targets(tmp_path: Path, monkeypatch):
    """generate_evaluation lit bien workspace/banque/ et inclut A+B, A et B dans les deux versions."""
    from core.generation import generate_evaluation

    ws = tmp_path / "QCM-Studio"
    banque = ws / "banque" / "2nde" / "maths" / "automatismes"  # domaine des maths
    banque.mkdir(parents=True)
    (banque / "calc-test.tex").write_text(
        "\n".join(
            f"\\element{{calc-test}}{{\n\\begin{{question}}{{q-{i}}} Q{i} ?\n"
            "\\begin{choices}\\correctchoice{1}\\wrongchoice{2}\\end{choices}\n\\end{question}\n}"
            for i in range(1, 5)
        ),
        encoding="utf-8",
    )
    captured_tex = []

    def fake_compile(cmd, cwd=None, **_kwargs):
        tex_name = cmd[-1]
        p = Path(cwd) / tex_name
        if tex_name == "main.tex":
            captured_tex.append(p.read_text(encoding="utf-8"))
        Path(cwd, tex_name.replace(".tex", ".pdf")).write_bytes(b"%PDF-1.4\n")
        return 0, "", ""

    monkeypatch.setenv("QCM_STUDIO_HOME", str(ws))
    monkeypatch.setattr("core.generation.run_latex_compilation", fake_compile)
    res = generate_evaluation(
        ws,
        classe="anonyme",
        level="2nde",
        subject="maths",
        selected_data=[("calc-test", ["q-1", "q-2", "q-3", "q-4"])],
        anonymous_mode=True,
        two_versions=True,
        manual_ab_targets={"calc-test": {"q-3": "A", "q-4": "B"}},
    )
    assert res["ok"] is True
    tex = captured_tex[0]
    assert "\\providecommand{\\targetsubject}{maths}" in tex
    assert "\\providecommand{\\targetdomain}{automatismes}" in tex
    # q-1 et q-2 (A+B) doivent être dans -A ET dans -B ; q-3 dans -A ; q-4 dans -B
    assert tex.count("\\begin{question}{q-1}") == 2
    assert tex.count("\\begin{question}{q-2}") == 2
    assert tex.count("\\begin{question}{q-3}") == 1
    assert tex.count("\\begin{question}{q-4}") == 1


def test_anonymous_copies_uses_class_size_plus_two(tmp_path, monkeypatch):
    """En mode copies anonymes avec une classe de 35 élèves, on génère 35+2=37 copies (pas 30)."""
    from core.generation import generate_evaluation

    ws = tmp_path / "ws_anon35"
    qdir = ws / "src" / "questions" / "2nde" / "maths"
    qdir.mkdir(parents=True)
    (qdir / "calc.tex").write_text(
        "\\element{calc}{\n"
        "  \\begin{question}{q-1} Q1 \\begin{choices}\\correctchoice{A}\\wrongchoice{B}\\end{choices}\\end{question}\n"
        "}\n",
        encoding="utf-8",
    )
    roster = ws / "1erespe1.csv"
    rows = ["Nom;Prénom"] + [f"ELEVE{i};Prenom{i}" for i in range(1, 36)]
    roster.write_text("\n".join(rows) + "\n", encoding="utf-8")

    captured_tex = []

    def fake_compile(cmd, cwd=None, **_kwargs):
        tex_name = cmd[-1]
        p = Path(cwd) / tex_name
        if tex_name == "main.tex":
            captured_tex.append(p.read_text(encoding="utf-8"))
        Path(cwd, tex_name.replace(".tex", ".pdf")).write_bytes(b"%PDF-1.4\n")
        return 0, "", ""

    monkeypatch.setenv("QCM_STUDIO_HOME", str(ws))
    monkeypatch.setattr("core.generation.run_latex_compilation", fake_compile)
    res = generate_evaluation(
        ws,
        classe="1erespe1",
        level="2nde",
        subject="maths",
        selected_data=[("calc", ["q-1"])],
        students_csv=roster,
        anonymous_mode=True,
    )
    assert res["ok"] is True
    assert "\\providecommand{\\anonymouscopies}{37}" in captured_tex[0]


def test_conception_page_has_draw_controls_and_links_to_bank(client):
    html = client.get("/conception").text
    assert "🎲 Tirer au sort" in html and 'x-ref="drawSource"' in html and 'x-ref="drawCount"' in html
    assert "Dynamiques 🎲" in html and "Statiques" in html
    # La création / génération IA de questions vit dans /banque : simple lien sobre ici.
    assert '<a class="btn btn--sm btn--ghost" href="/banque"' in html and "Gérer / créer des questions" in html
    assert 'x-ref="aiEngine"' not in html and "openAi" not in html and "ai-modal__body" not in html
    # Le corrigé détaillé (IA) reste dans /conception, avec le sélecteur de moteur partagé.
    assert 'x-ref="detEngine"' in html
    for engine in ("auto", "ollama", "albert", "claude", "agy"):
        assert f'<option value="{engine}"' in html
    assert "theme-item__draw" in html
    assert "<style" not in html and "style=" not in html
    assert html.count("<script") == html.count("<script src=")
    assert "onclick" not in html.lower()
    assert 'x-ref="hideAskedCheck"' in html


def test_api_tirage_excludes_asked_qids(client, bank):
    resp = client.post(
        "/api/conception/tirage",
        json={
            "level": "1ere",
            "subject": "nsi",
            "theme_counts": {"nsi-listes": 5},
            "answer_format": "qcm",
            "exclude_qids": ["nsi-listes-01"],
        },
    )
    assert resp.status_code == 200, resp.text
    ids = [q["id"] for q in resp.json()["questions"]]
    assert "nsi-listes-01" not in ids
    assert "nsi-listes-02" in ids


def test_api_update_question_levels(client, bank):
    r1 = client.patch(
        "/api/conception/question/niveaux",
        json={
            "level": "1ere",
            "subject": "nsi",
            "theme": "nsi-listes",
            "qid": "nsi-listes-01",
            "levels": ["2nde", "1ere", "Terminale"],
        },
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["levels"] == ["2nde", "1ere", "Terminale"]
    assert "% niveaux: 2nde, 1ere, Terminale" in d1["latex"]

    # Vérifie que la question apparaît maintenant aussi en 2nde
    q_2nde = client.get("/api/conception/questions?level=2nde&subject=nsi&theme=nsi-listes")
    assert q_2nde.status_code == 200, q_2nde.text
    assert any(q["id"] == "nsi-listes-01" for q in q_2nde.json()["questions"])

    # Mise à jour d'un tag existant
    r2 = client.patch(
        "/api/conception/question/niveaux",
        json={
            "level": "1ere",
            "subject": "nsi",
            "theme": "nsi-listes",
            "qid": "nsi-listes-01",
            "levels": ["1ere"],
        },
    )
    assert r2.status_code == 200
    assert "% niveaux: 1ere\n" in r2.json()["latex"] or r2.json()["latex"].endswith("% niveaux: 1ere")

    # Liste vide refusée
    r_bad = client.patch(
        "/api/conception/question/niveaux",
        json={
            "level": "1ere",
            "subject": "nsi",
            "theme": "nsi-listes",
            "qid": "nsi-listes-01",
            "levels": [],
        },
    )
    assert r_bad.status_code == 422


def test_conception_no_longer_exposes_question_generation(client, bank):
    """Les APIs de génération / enregistrement IA de questions sont servies par /banque uniquement."""
    before = _snapshot(bank)
    payload = {"topic": "listes", "level": "1ere", "subject": "nsi", "theme": "nsi-listes", "engine": "ollama"}
    assert client.post("/api/conception/ia/generer", json=payload).status_code in (404, 405)
    save = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "latex": "\\element{nsi-listes}{}"}
    assert client.post("/api/conception/ia/enregistrer", json=save).status_code in (404, 405)
    assert _snapshot(bank) == before
    js = client.get("/static/js/app.js").text
    assert "/api/conception/ia/" not in js and "generateAi" not in js


def test_generate_evaluation_keeps_identical_dynamic_questions_in_corrige(tmp_path: Path, monkeypatch):
    """main.tex et corrige.tex partagent la même graine : les questions dynamiques sont identiques."""
    import re

    from core.generation import generate_evaluation
    from core.latex_engine import build_answer_key_from_latex

    ws = tmp_path / "ws_dyn_corrige"
    (ws / "banque" / "2nde" / "maths" / "automatismes").mkdir(parents=True)
    captured: dict[str, str] = {}

    def fake_compile(cmd, cwd=None, **_kwargs):
        tex_name = cmd[-1]
        p = Path(cwd) / tex_name
        captured[tex_name] = p.read_text(encoding="utf-8")
        Path(cwd, tex_name.replace(".tex", ".pdf")).write_bytes(b"%PDF-1.4\n")
        return 0, "", ""

    monkeypatch.setenv("QCM_STUDIO_HOME", str(ws))
    monkeypatch.setattr("core.generation.run_latex_compilation", fake_compile)

    res = generate_evaluation(
        ws,
        classe="anonyme",
        level="2nde",
        subject="automatismes",
        selected_data=[("calcul-numerique", ["dyn-calc-frac-add"])],
        answer_format="short",
        paper_format="A4",
        two_versions=True,
        anonymous_mode=True,
    )
    assert res["ok"] is True
    assert "main.tex" in captured and "corrige.tex" in captured

    seed_main = re.search(r"\\providecommand\{\\qcmseed\}\{(\d+)\}", captured["main.tex"])
    seed_corr = re.search(r"\\providecommand\{\\qcmseed\}\{(\d+)\}", captured["corrige.tex"])
    assert seed_main is not None and seed_corr is not None
    assert seed_main.group(1) == seed_corr.group(1)

    ak_main = build_answer_key_from_latex(captured["main.tex"], short_answer_mode=True)
    ak_corr = build_answer_key_from_latex(captured["corrige.tex"], short_answer_mode=True)
    assert ak_main == ak_corr
