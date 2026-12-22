# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests de l'écran Banque (/banque) : explorateur studio.db, éditeur Question ↔ LaTeX, sécurité.

Tout se passe dans ``tmp_path`` : jamais la banque réelle, ``data/``, ``evaluations/`` ni ``projets/``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from core import studio_db
from web.app import NAV_ITEMS, create_app
from web.routers import privacy as privacy_module
from web.services import bank_service as svc
from web.services import conception_service as conception_svc
from web.services import question_ai_service as ai_svc

TOKEN = "jeton-de-test-banque-0123456789"

ROME_TEX = r"""% Banque de questions — Rome antique

\element{hg-rome}{
  \begin{question}{hg-rome-01}
    % skill: Situer un événement
    % diff: 2
    En quelle année la tradition situe-t-elle la fondation de Rome ?
    \begin{choices}
      \correctchoice{753 av. J.-C.}
      \wrongchoice{1492}
    \end{choices}
  \end{question}}

\element{hg-rome}{
  \begin{question}{hg-rome-02}
    Quel fleuve traverse Rome ?
    \reponsecourte{Le Tibre}
  \end{question}}

\element{hg-rome}{
  \begin{question}{hg-rome-03}
    \qcmoucourt{Le premier empereur est :}{Nommer le premier empereur :}
    \begin{choices}
      \correctchoice{Auguste}
      \wrongchoice{Néron}
    \end{choices}
  \end{question}}
"""

AUTO_TEX = r"""% niveaux: 2nde, 1ere

\element{fractions}{
  \begin{questionmult}{auto-frac-01}
    % skill: Fractions
    Lesquels valent $0{,}5$ ?
    \begin{choices}
      \correctchoice{$\dfrac{1}{2}$}
      \correctchoice{$\dfrac{2}{4}$}
      \wrongchoice{$\dfrac{1}{5}$}
    \end{choices}
  \end{questionmult}}
"""


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch):
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: None)


@pytest.fixture
def base(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    hg = ws / "banque" / "2nde" / "hg"
    hg.mkdir(parents=True)
    (hg / "hg-rome.tex").write_text(ROME_TEX, encoding="utf-8")
    (ws / "banque" / "1ere" / "nsi" / "snippets").mkdir(parents=True)
    auto = ws / "banque" / "maths" / "automatismes"  # matière maths, domaine automatismes
    auto.mkdir(parents=True)
    (auto / "fractions.tex").write_text(AUTO_TEX, encoding="utf-8")
    (tmp_path / "secret.tex").write_text(ROME_TEX, encoding="utf-8")
    return ws


@pytest.fixture
def client(base: Path, tmp_path: Path) -> TestClient:
    app = create_app(base_dir=base, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "_previews")
    test_client = TestClient(app)
    test_client.headers.update({"X-AMC-Token": TOKEN})
    return test_client


def _visual(**kw) -> dict:
    question = {
        "id": "hg-rome-10",
        "theme": "ignore",
        "qtype": "qcm",
        "stem": "Qui a fondé **Rome** ? 100 % sûr & a_b",
        "choices": [{"text": "Romulus", "correct": True}, {"text": "César", "correct": False}],
        "short_answers": [],
        "skill": "Connaître les origines de Rome",
        "levels": ["2nde"],
        "diff": 1,
    }
    question.update(kw)
    return question


# --------------------------------------------------------------------------- page, navigation & CSP


def test_nav_contains_banque_and_requires_token(base: Path, tmp_path: Path) -> None:
    assert ("banque", "Banque") == NAV_ITEMS[1][:2]
    anon = TestClient(create_app(base_dir=base, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "p"))
    assert anon.get("/banque").status_code == 403
    assert anon.get("/api/banque/facettes").status_code == 403
    assert anon.post("/api/banque/question", json={"mode": "visual"}).status_code == 403


def test_bank_page_strict_csp(client: TestClient) -> None:
    resp = client.get("/banque")
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp
    html = resp.text
    assert 'href="/banque"' in html and 'aria-current="page"' in html
    assert '<script src="/static/js/bank.js"></script>' in html
    assert 'x-data="bankManager"' in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    assert "http://" not in html and "https://" not in html
    # Alpine CSP : directives réduites à des noms de propriétés / méthodes (aucune expression)
    for directive in re.findall(r'(?:x-[a-z:.-]+|@[a-z.:0-9-]+|:[a-z-]+)="([^"]*)"', html):
        assert re.fullmatch(r"[\w.]*( in [\w.]+)?", directive), directive


def test_bank_assets_are_csp_safe(client: TestClient) -> None:
    js = client.get("/static/js/bank.js")
    assert js.status_code == 200
    assert not re.search(r"\beval\s*\(", js.text)
    assert "new Function" not in js.text
    assert "innerHTML" not in js.text and "outerHTML" not in js.text
    assert "insertAdjacentHTML" not in js.text and "document.write" not in js.text
    css = client.get("/static/css/components.css").text
    assert ".bank-page" in css and ".bank-choice" in css


# --------------------------------------------------------------------------- explorateur


def test_facets_and_multi_criteria_search(client: TestClient) -> None:
    facets = client.get("/api/banque/facettes").json()
    assert {"2nde", "1ere"} <= set(facets["levels"])
    assert {"hg", "maths"} <= set(facets["subjects"])
    assert "automatismes" not in facets["subjects"]  # domaine des maths, pas une matière
    assert {"Situer un événement", "Fractions"} <= {s["label"] for s in facets["skills"]}
    assert "2nde/hg/hg-rome.tex" in {f["relpath"] for f in facets["files"]}
    assert facets["diff_range"] == [1, 2, 3, 4, 5]

    def ids(**params) -> list[str]:
        resp = client.get("/api/banque/questions", params=params)
        assert resp.status_code == 200, resp.text
        return [q["qid"] for q in resp.json()["questions"]]

    assert set(ids()) == {"hg-rome-01", "hg-rome-02", "hg-rome-03", "auto-frac-01"}
    assert set(ids(level="1ere")) == {"auto-frac-01"}
    assert set(ids(subject="hg")) == {"hg-rome-01", "hg-rome-02", "hg-rome-03"}
    assert ids(theme="fractions") == ["auto-frac-01"]
    assert ids(skill="situer un événement") == ["hg-rome-01"]
    assert ids(diff="2") == ["hg-rome-01"]
    assert ids(qformat="questionmult") == ["auto-frac-01"]
    short = set(ids(qformat="short"))  # compatibilité réponse courte (comme /conception)
    assert {"hg-rome-02", "hg-rome-03"} <= short and "auto-frac-01" not in short
    assert set(ids(qformat="qcm")) == {"hg-rome-01", "hg-rome-03"}
    assert ids(q="fleuve") == ["hg-rome-02"]
    assert set(ids(no_skill="true")) == {"hg-rome-02", "hg-rome-03"}
    row = client.get("/api/banque/questions", params={"q": "fleuve"}).json()["questions"][0]
    assert row["relpath"] == "2nde/hg/hg-rome.tex" and row["skill"] == ""


def test_facets_cascade_by_subject_and_level(client: TestClient) -> None:
    f_hg = client.get("/api/banque/facettes", params={"subject": "hg"}).json()
    assert f_hg["levels"] == ["2nde"]
    assert [t["theme"] for t in f_hg["themes"]] == ["hg-rome"]
    assert [s["label"] for s in f_hg["skills"]] == ["Situer un événement"]

    f_1ere = client.get("/api/banque/facettes", params={"level": "1ere"}).json()
    assert f_1ere["subjects"] == ["maths"]
    assert f_1ere["themes"] == [{"subject": "maths", "domain": "automatismes", "theme": "fractions"}]
    assert f_1ere["skills"] == [{"label": "Fractions", "count": 1}]


@pytest.mark.parametrize(
    "params",
    [{"subject": "../x"}, {"theme": "a/b"}, {"limit": 0}, {"qformat": "pdf"}, {"skill": "x" * 300}],
)
def test_search_rejects_invalid_params(client: TestClient, params: dict) -> None:
    assert client.get("/api/banque/questions", params=params).status_code in (400, 422)


def test_search_without_index_is_a_clean_error(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv(studio_db.DISABLE_ENV, "0")
    resp = client.get("/api/banque/questions")
    assert resp.status_code == 400
    assert "studio.db" in resp.json()["detail"]["message"]


# --------------------------------------------------------------------------- lecture d'une question


def test_get_question_visual_raw_and_preview(client: TestClient) -> None:
    simple = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"}).json()
    assert simple["visual"]["qtype"] == "qcm" and simple["raw_reason"] is None
    assert simple["meta"] == {"skill": "Situer un événement", "levels": [], "diff": 2, "diff_raw": "2"}
    assert simple["preview"] == {"level": "2nde", "subject": "hg", "theme": "hg-rome", "id": "hg-rome-01"}

    short = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-02"}).json()
    assert short["visual"]["short_answers"] == ["Le Tibre"]

    complex_ = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-03"}).json()
    assert complex_["visual"] is None and "qcmoucourt" in complex_["raw_reason"]
    assert complex_["latex"].startswith(r"\element{hg-rome}{")

    shared = client.get(
        "/api/banque/question", params={"relpath": "maths/automatismes/fractions.tex", "qid": "auto-frac-01"}
    ).json()
    assert shared["layout"] == "subject" and shared["preview"]["level"] == "2nde"


@pytest.mark.parametrize(
    "relpath",
    ["../secret.tex", "/etc/passwd", "2nde/hg/../../../secret.tex", "2nde/hg/hg-rome.txt",
     "1ere/nsi/snippets/x.tex", "2nde\\hg\\hg-rome.tex", ".git/x.tex"],
)
def test_get_question_path_traversal_refused(client: TestClient, relpath: str) -> None:
    resp = client.get("/api/banque/question", params={"relpath": relpath, "qid": "hg-rome-01"})
    assert resp.status_code == 400


def test_convert_and_analyse_endpoints(client: TestClient) -> None:
    ok = client.post("/api/banque/convertir", json=_visual(theme="hg-rome")).json()
    assert ok["ok"] and r"\textbf{Rome}" in ok["latex"] and r"100 \% sûr \& a\_b" in ok["latex"]
    bad = client.post("/api/banque/convertir", json=_visual(choices=[{"text": "seul", "correct": True}])).json()
    assert not bad["ok"] and any("deux choix" in e for e in bad["errors"])
    back = client.post("/api/banque/analyser", json={"latex": ok["latex"]}).json()
    assert back["visual"]["stem"] == _visual()["stem"] and back["raw_reason"] is None
    raw = client.post("/api/banque/analyser", json={"latex": r"\element{x}{\begin{question}{a}\qcmoucourt{a}{b}\end{question}}"}).json()
    assert raw["visual"] is None and raw["raw_reason"]


# --------------------------------------------------------------------------- écriture


def test_create_question_visual_in_existing_file(client: TestClient, base: Path) -> None:
    path = base / "banque" / "2nde" / "hg" / "hg-rome.tex"
    before = path.read_text(encoding="utf-8")
    resp = client.post("/api/banque/question", json={"mode": "visual", "relpath": "2nde/hg/hg-rome.tex", "question": _visual()})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["created"] and data["qid"] == "hg-rome-10" and data["relpath"] == "2nde/hg/hg-rome.tex"
    after = path.read_text(encoding="utf-8")
    assert after.startswith(before.rstrip())
    assert "\\element{hg-rome}{\n  \\begin{question}{hg-rome-10}" in after
    assert "% origine: editeur" in after and "% skill: Connaître les origines de Rome" in after
    assert data["preview"] == {"level": "2nde", "subject": "hg", "theme": "hg-rome", "id": "hg-rome-10"}
    # studio.db rafraîchi immédiatement : la question est trouvable par compétence
    found = client.get("/api/banque/questions", params={"skill": "Connaître les origines de Rome"}).json()
    assert [q["qid"] for q in found["questions"]] == ["hg-rome-10"]
    # La loupe de /conception sait résoudre la question (sans compiler)
    selection = conception_svc.resolve_selection(base, "2nde", "hg", [{"theme": "hg-rome", "id": "hg-rome-10"}])
    assert "hg-rome-10" in selection["hg-rome"][0][1]
    # Identifiant déjà pris : refus
    again = client.post("/api/banque/question", json={"mode": "visual", "relpath": "2nde/hg/hg-rome.tex", "question": _visual()})
    assert again.status_code == 400 and "déjà utilisé" in again.json()["detail"]["message"]


def test_create_question_in_new_file(client: TestClient, base: Path) -> None:
    payload = {
        "mode": "visual",
        "new_file": {"level": "2nde", "subject": "svt", "theme": "svt-cellule"},
        "question": _visual(id="svt-cell-01", qtype="short", choices=[], short_answers=["la cellule", "cellule"], stem="Unité du vivant ?"),
    }
    resp = client.post("/api/banque/question", json=payload)
    assert resp.status_code == 200, resp.text
    path = base / "banque" / "2nde" / "svt" / "svt-cellule.tex"
    content = path.read_text(encoding="utf-8")
    assert content.startswith("% Banque de questions — Svt cellule")
    assert r"\element{svt-cellule}{" in content and r"\reponsecourte{la cellule}" in content
    assert resp.json()["created_file"] is True
    assert "svt" in client.get("/api/banque/facettes").json()["subjects"]


@pytest.mark.parametrize(
    "new_file",
    [
        {"level": "..", "subject": "svt", "theme": "svt-x"},
        {"level": "2nde", "subject": "snippets", "theme": "svt-x"},
        {"level": "2nde", "subject": "svt", "theme": "svt_x"},
        {"level": "2nde", "subject": "svt", "theme": "svt-chap2"},
        {"level": "maths", "subject": "svt", "theme": "svt-x"},
    ],
)
def test_create_in_invalid_new_file_refused(client: TestClient, base: Path, new_file: dict) -> None:
    resp = client.post("/api/banque/question", json={"mode": "visual", "new_file": new_file, "question": _visual(id="svt-x-01")})
    assert resp.status_code in (400, 422)
    assert not (base / "banque" / "2nde" / "svt").exists()


def test_edit_question_visual_keeps_rest_of_file(client: TestClient, base: Path) -> None:
    path = base / "banque" / "2nde" / "hg" / "hg-rome.tex"
    loaded = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"}).json()
    question = loaded["visual"]
    question["stem"] = "Date de la fondation **légendaire** de Rome ?"
    question["levels"] = ["2nde", "1ere"]
    question["diff"] = 3
    resp = client.post(
        "/api/banque/question",
        json={"mode": "visual", "relpath": "2nde/hg/hg-rome.tex", "original_qid": "hg-rome-01", "question": question},
    )
    assert resp.status_code == 200, resp.text
    content = path.read_text(encoding="utf-8")
    assert r"\textbf{légendaire}" in content and "% niveaux: 2nde, 1ere" in content and "% diff: 3" in content
    assert "% origine" not in content  # question écrite à la main : pas d'origine inventée
    assert content.count(r"\begin{question}{hg-rome-01}") == 1
    assert r"\qcmoucourt{Le premier empereur est :}" in content and r"\reponsecourte{Le Tibre}" in content
    assert [q["qid"] for q in client.get("/api/banque/questions", params={"diff": "3"}).json()["questions"]] == ["hg-rome-01"]
    # L'identifiant d'une question existante ne change pas
    question["id"] = "hg-rome-99"
    refused = client.post(
        "/api/banque/question",
        json={"mode": "visual", "relpath": "2nde/hg/hg-rome.tex", "original_qid": "hg-rome-01", "question": question},
    )
    assert refused.status_code == 400 and "identifiant" in refused.json()["detail"]["message"].lower()


def test_edit_question_raw_with_metadata(client: TestClient, base: Path) -> None:
    path = base / "banque" / "2nde" / "hg" / "hg-rome.tex"
    loaded = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-03"}).json()
    latex = loaded["latex"].replace("Néron", "Caligula")
    resp = client.post(
        "/api/banque/question",
        json={
            "mode": "raw",
            "relpath": "2nde/hg/hg-rome.tex",
            "original_qid": "hg-rome-03",
            "latex": latex,
            "meta": {"skill": "Connaître les empereurs", "levels": ["2nde"], "diff": 4},
        },
    )
    assert resp.status_code == 200, resp.text
    content = path.read_text(encoding="utf-8")
    assert r"\wrongchoice{Caligula}" in content and "Néron" not in content
    block = content[content.index(r"\begin{question}{hg-rome-03}") :]
    assert block.index("% skill: Connaître les empereurs") < block.index(r"\qcmoucourt")
    assert "% niveaux: 2nde" in block and "% diff: 4" in block
    # Remplacement (et non ajout) des tags lors d'une seconde édition
    resp = client.post(
        "/api/banque/question",
        json={
            "mode": "raw",
            "relpath": "2nde/hg/hg-rome.tex",
            "original_qid": "hg-rome-03",
            "latex": resp.json()["latex"],
            "meta": {"skill": "", "levels": [], "diff": None},
        },
    )
    assert resp.status_code == 200
    block = path.read_text(encoding="utf-8").split(r"\begin{question}{hg-rome-03}")[1]
    assert "% skill" not in block and "% niveaux" not in block and "% diff" not in block


@pytest.mark.parametrize(
    ("latex", "fragment"),
    [
        (r"\element{hg-rome}{\begin{question}{hg-rome-20}\input{/etc/passwd}\reponsecourte{x}\end{question}}", "interdite"),
        (r"\element{hg-rome}{\begin{question}{hg-rome-20}\write18{ls}\reponsecourte{x}\end{question}}", "interdite"),
        (r"\element{autre}{\begin{question}{hg-rome-20}Q\reponsecourte{x}\end{question}}", "element"),
        ("\\element{hg-rome}{\n\\begin{question}{hg_rome_20}\nQ\n\\reponsecourte{x}\n\\end{question}}", "identifiant"),
        ("\\element{hg-rome}{\n\\begin{question}{hg-rome-20}\nQ sans réponse\n\\end{question}}", "linter"),
    ],
)
def test_raw_save_rejects_dangerous_or_invalid_blocks(client: TestClient, base: Path, latex: str, fragment: str) -> None:
    path = base / "banque" / "2nde" / "hg" / "hg-rome.tex"
    before = path.read_text(encoding="utf-8")
    resp = client.post("/api/banque/question", json={"mode": "raw", "relpath": "2nde/hg/hg-rome.tex", "latex": latex})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert fragment.lower() in (detail["message"] + " ".join(detail["errors"])).lower()
    assert path.read_text(encoding="utf-8") == before
    assert "pdflatex" not in resp.text.lower() and ".log" not in resp.text


def test_linter_rule8_blocks_nsi_get_method(client: TestClient, base: Path) -> None:
    nsi = base / "banque" / "1ere" / "nsi" / "nsi-dicos.tex"
    nsi.write_text("", encoding="utf-8")
    question = _visual(id="nsi-dico-01", stem="Que renvoie `d.get('a')` ?", levels=[], skill="")
    resp = client.post("/api/banque/question", json={"mode": "visual", "relpath": "1ere/nsi/nsi-dicos.tex", "question": question})
    assert resp.status_code == 400
    assert any(".get()" in e for e in resp.json()["detail"]["errors"])
    assert nsi.read_text(encoding="utf-8") == ""


def test_visual_save_validation_errors_are_readable(client: TestClient) -> None:
    resp = client.post(
        "/api/banque/question",
        json={"mode": "visual", "relpath": "2nde/hg/hg-rome.tex", "question": _visual(stem="", choices=[])},
    )
    assert resp.status_code == 400
    errors = resp.json()["detail"]["errors"]
    assert any("énoncé" in e.lower() for e in errors) and any("deux choix" in e for e in errors)


def test_save_requires_target(client: TestClient) -> None:
    resp = client.post("/api/banque/question", json={"mode": "visual", "question": _visual()})
    assert resp.status_code == 400


def test_service_uses_active_bank_root_only(base: Path, tmp_path: Path) -> None:
    """Les écritures restent dans ``bank_root(base)`` ; rien n'est créé ailleurs."""
    result = svc.save_question(base, mode="visual", relpath="2nde/hg/hg-rome.tex", question=_visual(id="hg-rome-30"))
    assert result["ok"]
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.tex"))
    assert written == ["secret.tex", "ws/banque/2nde/hg/hg-rome.tex", "ws/banque/maths/automatismes/fractions.tex"]
    assert not list((base / "banque").rglob("*.tmp"))


# --------------------------------------------------------------------------- code Python (```python ↔ \codeSNT)

PY_CODE = "def tarif(n):\n    if n <= 10:\n        return 5 * n\n    else:\n        return 4 * n + 10\n"
NSI_TARGET = {"level": "1ere", "subject": "nsi", "theme": "nsi-code"}


def _code_question(**kw) -> dict:
    stem = "On considère la fonction :\n```python\n" + PY_CODE + "```\nQue renvoie `tarif(12)` ?"
    data = _visual(id="nsi-code-01", stem=stem, skill="", levels=[])
    data["choices"] = [{"text": "$58$", "correct": True}, {"text": "$60$", "correct": False}]
    data.update(kw)
    return data


def test_visual_code_block_writes_snippet_and_reopens_with_indentation(client: TestClient, base: Path) -> None:
    snippets = base / "banque" / "1ere" / "nsi" / "snippets"
    conv = client.post("/api/banque/convertir", json=_code_question()).json()
    assert conv["ok"] and conv["snippets"] == {"nsi-code-01": PY_CODE}
    assert not (snippets / "nsi-code-01.py").exists()  # l'aperçu n'écrit rien

    resp = client.post("/api/banque/question", json={"mode": "visual", "new_file": NSI_TARGET, "question": _code_question()})
    assert resp.status_code == 200, resp.text
    assert (snippets / "nsi-code-01.py").read_text(encoding="utf-8") == PY_CODE
    tex = (base / "banque" / "1ere" / "nsi" / "nsi-code.tex").read_text(encoding="utf-8")
    assert "\\codeSNT{nsi-code-01}" in tex and "return" not in tex

    params = {"relpath": "1ere/nsi/nsi-code.tex", "qid": "nsi-code-01"}
    loaded = client.get("/api/banque/question", params=params).json()
    assert loaded["visual"] is not None, loaded["raw_reason"]
    assert "```python\n" + PY_CODE + "```" in loaded["visual"]["stem"]
    assert loaded["snippets"] == {"nsi-code-01": PY_CODE}

    # Édition : le code modifié remplace le snippet (indentation toujours exacte)
    new_code = PY_CODE.replace("4 * n + 10", "4 * n + 12")
    edited = dict(loaded["visual"], stem=loaded["visual"]["stem"].replace("4 * n + 10", "4 * n + 12"))
    body = {"mode": "visual", "relpath": "1ere/nsi/nsi-code.tex", "original_qid": "nsi-code-01", "question": edited}
    resp = client.post("/api/banque/question", json=body)
    assert resp.status_code == 200, resp.text
    assert (snippets / "nsi-code-01.py").read_text(encoding="utf-8") == new_code


def test_shared_snippet_is_never_overwritten(client: TestClient, base: Path) -> None:
    nsi = base / "banque" / "1ere" / "nsi"
    (nsi / "snippets" / "nsi-commun.py").write_text("x = 1\n", encoding="utf-8")
    (nsi / "nsi-autre.tex").write_text(
        "\\element{nsi-autre}{\n  \\begin{question}{nsi-autre-01}\n    Valeur ?\n    \\codeSNT{nsi-commun}\n"
        "    \\begin{choices}\n      \\correctchoice{1}\n      \\wrongchoice{2}\n    \\end{choices}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )
    question = _code_question(stem="Valeur ?\n```python nsi-commun\nx = 2\n```")
    resp = client.post("/api/banque/question", json={"mode": "visual", "new_file": NSI_TARGET, "question": question})
    assert resp.status_code == 400
    assert "nsi-autre.tex" in resp.json()["detail"]["message"]
    assert (nsi / "snippets" / "nsi-commun.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (nsi / "nsi-code.tex").exists()
    # Même code que le snippet partagé : réutilisation acceptée sans réécriture
    same = _code_question(stem="Valeur ?\n```python nsi-commun\nx = 1\n```")
    resp = client.post("/api/banque/question", json={"mode": "visual", "new_file": NSI_TARGET, "question": same})
    assert resp.status_code == 200, resp.text


def test_linter_rule8_checks_code_block_before_any_write(client: TestClient, base: Path) -> None:
    question = _code_question(stem="Que vaut `s` ?\n```python\nL = [1, 2, 3]\ns = L[0:2]\n```")
    resp = client.post("/api/banque/question", json={"mode": "visual", "new_file": NSI_TARGET, "question": question})
    assert resp.status_code == 400
    errors = " ".join(resp.json()["detail"]["errors"]).lower()
    assert "slicing" in errors or "découpage" in errors
    assert not (base / "banque" / "1ere" / "nsi" / "snippets" / "nsi-code-01.py").exists()
    assert not (base / "banque" / "1ere" / "nsi" / "nsi-code.tex").exists()


def test_raw_mode_codesnt_needs_code_and_round_trips(client: TestClient, base: Path) -> None:
    latex = (
        "\\element{nsi-code}{\n  \\begin{question}{nsi-code-02}\n    Que renvoie l'appel ?\n"
        "    \\codeSNT{nsi-code-02}\n    \\begin{choices}\n      \\correctchoice{58}\n      \\wrongchoice{60}\n"
        "    \\end{choices}\n  \\end{question}}"
    )
    missing = client.post("/api/banque/question", json={"mode": "raw", "new_file": NSI_TARGET, "latex": latex})
    assert missing.status_code == 400 and "introuvable" in missing.json()["detail"]["message"]

    # Retour vers l'éditeur visuel : le code « en attente » est relu avec son indentation
    pending = {"latex": latex, "theme": "nsi-code", "snippets": {"nsi-code-02": PY_CODE}}
    analysed = client.post("/api/banque/analyser", json=pending).json()
    assert analysed["visual"] and "        return 5 * n" in analysed["visual"]["stem"]

    extra = {"nsi-code-02": PY_CODE, "inutile": "x = 1"}
    resp = client.post("/api/banque/question", json={"mode": "raw", "new_file": NSI_TARGET, "latex": latex, "snippets": extra})
    assert resp.status_code == 200, resp.text
    snippets = base / "banque" / "1ere" / "nsi" / "snippets"
    assert (snippets / "nsi-code-02.py").read_text(encoding="utf-8") == PY_CODE
    assert not (snippets / "inutile.py").exists()  # seuls les \codeSNT du bloc sont écrits
    # Analyse depuis le fichier de la banque (sans code en attente)
    from_disk = {"latex": latex, "theme": "nsi-code", "relpath": "1ere/nsi/nsi-code.tex"}
    assert client.post("/api/banque/analyser", json=from_disk).json()["visual"] is not None


@pytest.mark.parametrize("name", ["../evil", "a_b", "a/b", ".cache"])
def test_raw_mode_rejects_bad_snippet_names(client: TestClient, base: Path, name: str) -> None:
    body = {"mode": "raw", "relpath": "2nde/hg/hg-rome.tex", "latex": "\\element{hg-rome}{}", "snippets": {name: "x = 1"}}
    resp = client.post("/api/banque/question", json=body)
    assert resp.status_code in (400, 422)
    assert not list(base.rglob("evil*")) and not list(base.rglob("a_b*"))


# --------------------------------------------------------------------------- générateur IA (/banque)

LISTES_TEX = r"""
\element{nsi-listes}{
  \begin{question}{nsi-listes-01}
    Que vaut \texttt{len([1, 2, 3])} ?
    \begin{choices}
      \correctchoice{3}
      \wrongchoice{2}
    \end{choices}
  \end{question}}
"""

AI_OUTPUT = r"""
\element{nsi-listes}{
  \begin{question}{nsi-listes-01}
    Que renvoie \texttt{len([4, 5])} ?
    \begin{choices}
      \correctchoice{2}
      \wrongchoice{1}
      \wrongchoice{9}
    \end{choices}
  \end{question}}

\element{nsi-listes}{
  \begin{question}{nsi-listes-99}
    Quel est l'indice du premier élément d'une liste ?
    \begin{choices}
      \correctchoice{0}
      \wrongchoice{1}
      \wrongchoice{-1}
    \end{choices}
  \end{question}}
"""

AI_REQUEST = {
    "topic": "longueur d'une liste",
    "level": "1ere",
    "subject": "nsi",
    "theme": "nsi-listes",
    "count": 2,
    "engine": "claude",
    "validate_latex": False,
}

NEW_BLOCK = (
    "\\element{nsi-listes}{\n  \\begin{question}{nsi-listes-10}\n    Que vaut \\texttt{len([])} ?\n"
    "    \\begin{choices}\n      \\correctchoice{0}\n      \\wrongchoice{1}\n    \\end{choices}\n"
    "  \\end{question}}"
)


def _job_kwargs(**overrides) -> dict:
    """Arguments de ``generate_ai_questions_job`` (``validate_latex`` est un champ de l'API seulement)."""
    kwargs = {k: v for k, v in AI_REQUEST.items() if k != "validate_latex"}
    kwargs.update(overrides)
    return kwargs


class _Reporter:
    def update(self, *_a, **_k) -> None:
        pass

    def log(self, *_a, **_k) -> None:
        pass

    def cancelled(self) -> bool:
        return False


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line and not line.startswith(":"):
                key, _, value = line.partition(":")
                fields[key] = value.lstrip(" ")
        if "event" in fields:
            events.append({"event": fields["event"], "data": json.loads(fields["data"])})
    return events


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def nsi(base: Path) -> Path:
    folder = base / "banque" / "1ere" / "nsi"
    (folder / "nsi-listes.tex").write_text(LISTES_TEX, encoding="utf-8")
    return folder


@pytest.fixture
def fake_ai(monkeypatch) -> list[dict]:
    from core import ai_service

    calls: list[dict] = []

    def fake(prompt, engine="auto", agy_model=None, timeout_seconds=120, on_status_callback=None):
        calls.append({"prompt": prompt, "engine": engine})
        return AI_OUTPUT, f"Faux moteur {engine}"

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake)
    return calls


def _run_ai_job(client: TestClient, payload: dict) -> dict:
    resp = client.post("/api/banque/ia/generer", json=payload)
    assert resp.status_code == 202, resp.text
    assert resp.headers["cache-control"] == "no-store"
    jid = resp.json()["job_id"]
    assert client.app.state.job_manager.get(jid).wait(20)
    events = _parse_sse(client.get(f"/api/jobs/{jid}/events").text)
    assert events[-1]["event"] == "done", events[-1]
    return events[-1]["data"]["result"]


def test_bank_page_has_ai_generator_with_engine_guard(client: TestClient) -> None:
    html = client.get("/banque").text
    assert "✨ Générer IA" in html and 'x-ref="aiEngine"' in html and 'x-ref="aiTopicInput"' in html
    for engine in ("auto", "ollama", "albert", "claude", "agy"):
        assert f'<option value="{engine}"' in html
    # Moteurs distants marqués pour le verrou « local uniquement » ; Ollama jamais marqué distant.
    assert re.search(r'<option value="claude" data-remote="1"', html)
    assert not re.search(r'<option value="ollama"[^>]*data-remote', html)
    assert 'max="50"' in html and 'maxlength="300"' in html
    assert "Aucune donnée d'élève" in html
    js = client.get("/static/js/bank.js").text
    assert "/api/banque/ia/generer" in js and "/api/banque/ia/enregistrer" in js
    assert "/api/confidentialite/etat" in js and "/api/conception/ia/" not in js


def test_ai_generate_cards_writes_nothing(client: TestClient, base: Path, nsi: Path, fake_ai: list) -> None:
    before = _snapshot(base / "banque")
    result = _run_ai_job(client, AI_REQUEST)
    assert result["ok"] is True
    ids = [c["id"] for c in result["cards"]]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert "nsi-listes-01" not in ids, "un identifiant déjà présent dans la banque doit être renuméroté"
    for card in result["cards"]:
        assert card["latex"].startswith("\\element{nsi-listes}{") and card["valid"] is True and card["preview"]
    assert fake_ai[0]["engine"] == "claude" and "longueur d'une liste" in fake_ai[0]["prompt"]
    journal = client.app.state.privacy_state.journal()
    assert journal and journal[-1]["fournisseur"] == "claude"
    assert _snapshot(base / "banque") == before, "la génération ne doit rien écrire dans la banque"


def test_ai_generate_respects_local_only(client: TestClient, nsi: Path, fake_ai: list, monkeypatch) -> None:
    state = client.app.state.privacy_state
    state.lock_local_only()
    for engine in ("claude", "agy", "albert", "auto", "mistral", "openai"):
        resp = client.post("/api/banque/ia/generer", json={**AI_REQUEST, "engine": engine})
        assert resp.status_code in (400, 403), engine
        if engine in ("claude", "agy", "albert", "auto"):
            assert resp.status_code == 403 and "local" in resp.json()["detail"].lower()
    assert not fake_ai, "aucun appel distant ne doit partir en mode local verrouillé"
    with pytest.raises(conception_svc.AIRemoteBlockedError):
        ai_svc.generate_ai_questions_job(_Reporter(), client.app.state.base_dir, state, **_job_kwargs(engine="claude"))
    monkeypatch.setattr(ai_svc, "_run_ollama_generation", lambda prompt, timeout=0: AI_OUTPUT)
    result = _run_ai_job(client, {**AI_REQUEST, "engine": "ollama"})
    assert result["ok"] is True and len(result["cards"]) == 2
    assert not fake_ai and state.journal() == []


def test_ai_generate_validation(client: TestClient, nsi: Path) -> None:
    post = client.post
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "count": 51}).status_code == 422
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "engine": "gpt"}).status_code == 422
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "topic": ""}).status_code == 422
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "topic": "x" * 301}).status_code == 422
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "pirate": 1}).status_code == 422
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "theme": "../x"}).status_code == 400
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "level": ".."}).status_code == 400
    assert post("/api/banque/ia/generer", json={**AI_REQUEST, "subject": "inconnue"}).status_code == 400


def test_ai_generate_batches_and_normalizes_theme(client: TestClient, nsi: Path, monkeypatch) -> None:
    prompts: list[str] = []

    def fake_ollama(prompt, timeout=0):
        idx = len(prompts)
        prompts.append(prompt)
        return "\n".join(
            f"\\element{{calcul-litteral}}{{\\begin{{question}}{{calc-lit-{idx}-{i}}} Question lot {idx} num {i} ? "
            "\\begin{choices}\\correctchoice{A}\\wrongchoice{B}\\end{choices}\\end{question}}"
            for i in range(6)
        )

    monkeypatch.setattr(ai_svc, "_run_ollama_generation", fake_ollama)
    payload = {**AI_REQUEST, "theme": "Calcul littéral", "count": 12, "engine": "ollama"}
    result = _run_ai_job(client, payload)
    assert result["ok"] is True and len(result["cards"]) == 12 and len(prompts) == 2
    assert {c["theme"] for c in result["cards"]} == {"calcul-litteral"}
    assert "Question lot 0 num 0" in prompts[1], "le lot 2 doit connaître les questions du lot 1"


def test_ai_generate_sandbox_validation_flags_invalid_cards(client: TestClient, nsi: Path, fake_ai, monkeypatch) -> None:
    from core import ai_service, compiler

    seen: list[str] = []

    def fake_sandbox(base_dir, latex, theme, short_answer_mode=False):
        seen.append(latex)
        ok = "indice" not in latex
        return ok, None if ok else "! Undefined control sequence."

    monkeypatch.setattr(compiler, "find_pdflatex", lambda: "/usr/bin/pdflatex")
    monkeypatch.setattr(ai_service, "validate_questions_sandbox", fake_sandbox)
    result = ai_svc.generate_ai_questions_job(
        _Reporter(), client.app.state.base_dir, None, validate=True, **_job_kwargs(engine="claude")
    )
    assert len(seen) == 2
    assert [c["valid"] for c in result["cards"]] == [True, False]
    assert result["cards"][0]["error"] is None and "Undefined control sequence" in result["cards"][1]["error"]


def test_ai_save_goes_through_editor_validation_and_index(client: TestClient, base: Path, nsi: Path) -> None:
    payload = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "latex": NEW_BLOCK}
    resp = client.post("/api/banque/ia/enregistrer", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True and data["qid"] == "nsi-listes-10" and data["relpath"] == "1ere/nsi/nsi-listes.tex"
    assert data["created"] is True and data["created_file"] is False
    assert data["preview"] == {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "id": "nsi-listes-10"}
    content = (nsi / "nsi-listes.tex").read_text(encoding="utf-8")
    assert "nsi-listes-01" in content and content.rstrip().endswith("\\end{question}}")
    # studio.db rafraîchi : la question est immédiatement trouvable dans l'explorateur
    found = client.get("/api/banque/questions", params={"q": "nsi-listes-10"}).json()["questions"]
    assert [q["qid"] for q in found] == ["nsi-listes-10"]
    # puis ré-ouvrable dans l'éditeur
    opened = client.get("/api/banque/question", params={"relpath": data["relpath"], "qid": data["qid"]})
    assert opened.status_code == 200
    # doublon d'identifiant refusé
    assert client.post("/api/banque/ia/enregistrer", json=payload).status_code == 400

    # Thème absent : fichier créé dans la banque active
    block = NEW_BLOCK.replace("nsi-listes", "nsi-tuples").replace("-10", "-01")
    created = client.post("/api/banque/ia/enregistrer", json={**payload, "theme": "nsi-tuples", "latex": block})
    assert created.status_code == 200, created.text
    assert created.json()["created_file"] is True and (nsi / "nsi-tuples.tex").is_file()
    assert not list(nsi.glob(".*.tmp"))


def test_ai_save_runs_linter_rule8(client: TestClient, base: Path, nsi: Path) -> None:
    before = _snapshot(base / "banque")
    block = NEW_BLOCK.replace("Que vaut \\texttt{len([])} ?", "Que renvoie \\texttt{d.get('a')} ?")
    resp = client.post(
        "/api/banque/ia/enregistrer", json={"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "latex": block}
    )
    assert resp.status_code == 400
    assert _snapshot(base / "banque") == before


@pytest.mark.parametrize(
    ("override", "block"),
    [
        ({"theme": "../../secret"}, NEW_BLOCK),
        ({"theme": "..\\secret"}, NEW_BLOCK),
        ({"subject": "snippets"}, NEW_BLOCK),
        ({"level": "../.."}, NEW_BLOCK),
        ({}, NEW_BLOCK.replace("\\element{nsi-listes}", "\\element{nsi-web}")),
        ({}, NEW_BLOCK.replace("nsi-listes-10", "nsi_listes_10")),
        ({}, NEW_BLOCK.replace("nsi-listes-10", "dyn-pirate")),
        ({}, NEW_BLOCK.replace("Que vaut", "\\input{/etc/passwd} Que vaut")),
        ({}, NEW_BLOCK.replace("Que vaut", "\\immediate\\write18{rm -rf x} Que vaut")),
        ({}, NEW_BLOCK[:-1]),
        ({}, NEW_BLOCK + "\n" + NEW_BLOCK.replace("-10", "-11")),
        ({}, "\\begin{question}{nsi-listes-12} Sans element \\end{question}"),
    ],
)
def test_ai_save_rejects_invalid(client: TestClient, base: Path, nsi: Path, override: dict, block: str) -> None:
    before = _snapshot(base / "banque")
    payload = {"level": "1ere", "subject": "nsi", "theme": "nsi-listes", "latex": block, **override}
    resp = client.post("/api/banque/ia/enregistrer", json=payload)
    assert resp.status_code in (400, 422), resp.text
    assert _snapshot(base / "banque") == before


def test_ai_endpoints_require_token(base: Path, tmp_path: Path) -> None:
    anon = TestClient(create_app(base_dir=base, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "p"))
    assert anon.post("/api/banque/ia/generer", json=AI_REQUEST).status_code == 403
    assert anon.post("/api/banque/ia/enregistrer", json={}).status_code == 403


# --------------------------------------------------------------------------- cycle de vie, lots & thèmes


def test_facets_include_file_question_counts(client: TestClient) -> None:
    resp = client.get("/api/banque/facettes")
    assert resp.status_code == 200
    by_rel = {f["relpath"]: f for f in resp.json()["files"]}
    assert by_rel["2nde/hg/hg-rome.tex"]["count"] == 3
    assert by_rel["maths/automatismes/fractions.tex"]["count"] == 1


def test_delete_question_updates_file_and_index(client: TestClient, base: Path) -> None:
    resp = client.delete("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-02"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["remaining"] == 2
    content = (base / "banque" / "2nde" / "hg" / "hg-rome.tex").read_text(encoding="utf-8")
    assert "hg-rome-02" not in content
    assert "hg-rome-01" in content and "hg-rome-03" in content

    q_res = client.get("/api/banque/questions", params={"theme": "hg-rome"})
    assert [q["qid"] for q in q_res.json()["questions"]] == ["hg-rome-01", "hg-rome-03"]

    missing = client.delete("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "inconnu"})
    assert missing.status_code == 400


def test_duplicate_question_same_file_and_cross_folder_snippet(client: TestClient, base: Path) -> None:
    r1 = client.post(
        "/api/banque/question/dupliquer",
        json={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["qid"] == "hg-rome-01-copie"

    r2 = client.post(
        "/api/banque/question/dupliquer",
        json={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["qid"] == "hg-rome-01-copie-2"

    # Question avec snippet Python -> duplication vers un autre dossier
    nsi_dir = base / "banque" / "1ere" / "nsi"
    (nsi_dir / "snippets" / "exo_demo.py").write_text("x = 42\n", encoding="utf-8")
    (nsi_dir / "nsi-algo.tex").write_text(
        "\\element{nsi-algo}{\n"
        "  \\begin{question}{nsi-algo-01}\n"
        "    Que vaut $x$ ?\n"
        "    \\codeSNT{exo_demo}\n"
        "    \\reponsecourte{42}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )
    r3 = client.post(
        "/api/banque/question/dupliquer",
        json={
            "relpath": "1ere/nsi/nsi-algo.tex",
            "qid": "nsi-algo-01",
            "target_relpath": "2nde/hg/hg-rome.tex",
        },
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["relpath"] == "2nde/hg/hg-rome.tex"
    assert (base / "banque" / "2nde" / "hg" / "snippets" / "exo_demo.py").is_file()
    rome_txt = (base / "banque" / "2nde" / "hg" / "hg-rome.tex").read_text(encoding="utf-8")
    assert r"\element{hg-rome}{" in rome_txt and "nsi-algo-01-copie" in rome_txt


def test_move_question_preserves_qid_and_copies_assets(client: TestClient, base: Path) -> None:
    # Même fichier refusé
    same = client.post(
        "/api/banque/question/deplacer",
        json={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01", "target_relpath": "2nde/hg/hg-rome.tex"},
    )
    assert same.status_code == 400

    # Question avec snippet Python + image \snippetpath/...
    nsi_dir = base / "banque" / "1ere" / "nsi"
    (nsi_dir / "snippets" / "algo_mv.py").write_text("a = 1\n", encoding="utf-8")
    (nsi_dir / "snippets" / "fig_mv.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (nsi_dir / "nsi-mv.tex").write_text(
        "\\element{nsi-mv}{\n"
        "  \\begin{question}{nsi-mv-01}\n"
        "    Observer \\includegraphics[width=0.5\\linewidth]{\\snippetpath/fig_mv.png}\n"
        "    \\codeSNT{algo_mv}\n"
        "    \\reponsecourte{1}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )

    mv = client.post(
        "/api/banque/question/deplacer",
        json={
            "relpath": "1ere/nsi/nsi-mv.tex",
            "qid": "nsi-mv-01",
            "new_file": {"level": "2nde", "subject": "hg", "theme": "hg-empire"},
        },
    )
    assert mv.status_code == 200, mv.text
    assert mv.json()["to_relpath"] == "2nde/hg/hg-empire.tex"
    assert mv.json()["qid"] == "nsi-mv-01"
    dst_dir = base / "banque" / "2nde" / "hg"
    assert (dst_dir / "snippets" / "algo_mv.py").is_file()
    assert (dst_dir / "snippets" / "fig_mv.png").read_bytes() == b"\x89PNG\r\n\x1a\nfake"
    assert r"\element{hg-empire}{" in (dst_dir / "hg-empire.tex").read_text(encoding="utf-8")
    assert "nsi-mv-01" not in (nsi_dir / "nsi-mv.tex").read_text(encoding="utf-8")


def test_bulk_questions_tag_move_and_delete(client: TestClient, base: Path) -> None:
    # Tag partiel : modifie skill et diff sans écraser les autres métadonnées
    r_tag = client.post(
        "/api/banque/questions/lot",
        json={
            "action": "tag",
            "items": [
                {"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"},
                {"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-02"},
            ],
            "set_skill": True,
            "skill": "Repères chronologiques",
            "set_diff": False,
            "set_levels": False,
        },
    )
    assert r_tag.status_code == 200, r_tag.text
    q1 = client.get("/api/banque/question", params={"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"}).json()
    assert q1["meta"]["skill"] == "Repères chronologiques"
    assert q1["meta"]["diff"] == 2  # préservé

    # Move par lot vers un nouveau thème
    r_move = client.post(
        "/api/banque/questions/lot",
        json={
            "action": "move",
            "items": [
                {"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-01"},
                {"relpath": "2nde/hg/hg-rome.tex", "qid": "hg-rome-02"},
            ],
            "new_file": {"level": "2nde", "subject": "hg", "theme": "hg-lot"},
        },
    )
    assert r_move.status_code == 200, r_move.text
    assert r_move.json()["count"] == 2
    assert "hg-rome-01" in (base / "banque" / "2nde" / "hg" / "hg-lot.tex").read_text(encoding="utf-8")

    # Delete par lot
    r_del = client.post(
        "/api/banque/questions/lot",
        json={
            "action": "delete",
            "items": [
                {"relpath": "2nde/hg/hg-lot.tex", "qid": "hg-rome-01"},
                {"relpath": "2nde/hg/hg-lot.tex", "qid": "hg-rome-02"},
            ],
        },
    )
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["count"] == 2


def test_rename_merge_and_delete_theme(client: TestClient, base: Path) -> None:
    # Créer un thème vide ou avec questions puis renommer
    r_ren = client.post(
        "/api/banque/theme/renommer",
        json={"relpath": "2nde/hg/hg-rome.tex", "new_theme": "hg-republique"},
    )
    assert r_ren.status_code == 200, r_ren.text
    assert r_ren.json()["new_relpath"] == "2nde/hg/hg-republique.tex"
    assert not (base / "banque" / "2nde" / "hg" / "hg-rome.tex").exists()
    assert r"\element{hg-republique}{" in (base / "banque" / "2nde" / "hg" / "hg-republique.tex").read_text(
        encoding="utf-8"
    )

    # Refuser suppression d'un thème non vide
    r_del_nonempty = client.delete("/api/banque/theme", params={"relpath": "2nde/hg/hg-republique.tex"})
    assert r_del_nonempty.status_code == 400

    # Fusionner vers un second thème sans supprimer la source -> vide la source
    (base / "banque" / "2nde" / "hg" / "hg-cible.tex").write_text("% Banque — Cible\n", encoding="utf-8")
    r_merge = client.post(
        "/api/banque/theme/fusionner",
        json={
            "source_relpath": "2nde/hg/hg-republique.tex",
            "target_relpath": "2nde/hg/hg-cible.tex",
            "delete_source": False,
        },
    )
    assert r_merge.status_code == 200, r_merge.text
    assert r_merge.json()["moved"] == 3
    assert "hg-rome-01" in (base / "banque" / "2nde" / "hg" / "hg-cible.tex").read_text(encoding="utf-8")

    # Maintenant la source est vide -> suppression réussit
    r_del_empty = client.delete("/api/banque/theme", params={"relpath": "2nde/hg/hg-republique.tex"})
    assert r_del_empty.status_code == 200, r_del_empty.text
    assert not (base / "banque" / "2nde" / "hg" / "hg-republique.tex").exists()


# --------------------------------------------------------------------------- Lot 2 : aperçu temps réel & loupe brouillon


def test_bank_page_exposes_katex_ribbon_toolbar_and_live_preview(client: TestClient) -> None:
    resp = client.get("/banque")
    assert resp.status_code == 200
    html = resp.text
    assert "/static/vendor/katex/katex.min.css" in html
    assert "/static/vendor/katex/katex.min.js" in html
    assert "bank-ribbon" in html
    assert 'role="toolbar"' in html
    assert "bank-live" in html


def test_draft_loupe_endpoint_and_security(
    client: TestClient, base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: dict[str, object] = {}

    def _fake_draft_loupe(reporter, base_dir, preview_dir, latex, **kwargs):
        called["latex"] = latex
        called["kwargs"] = kwargs
        return {"rev": "abc123", "ok": True, "page_count": 1, "errors": [], "log": "", "mode": "minimal"}

    monkeypatch.setattr(conception_svc, "compile_draft_loupe", _fake_draft_loupe)

    ok_resp = client.post(
        "/api/banque/loupe-brouillon",
        json={
            "mode": "visual",
            "relpath": "2nde/hg/hg-rome.tex",
            "question": {
                "id": "hg-rome-brouillon",
                "theme": "hg-rome",
                "qtype": "qcm",
                "stem": "Calculer $\\dfrac{1}{2} + \\dfrac{1}{2}$.",
                "choices": [{"text": "1", "correct": True}, {"text": "2", "correct": False}],
            },
        },
    )
    assert ok_resp.status_code == 202, ok_resp.text
    assert "job_id" in ok_resp.json()

    bad_visual = client.post(
        "/api/banque/loupe-brouillon",
        json={
            "mode": "visual",
            "question": {"id": "q1", "theme": "hg-rome", "qtype": "qcm", "stem": "", "choices": []},
        },
    )
    assert bad_visual.status_code == 400

    for bad_cmd in (r"\input{/etc/passwd}", r"\immediate\write18{id}"):
        bad_raw = client.post(
            "/api/banque/loupe-brouillon",
            json={
                "mode": "raw",
                "theme": "hg-rome",
                "latex": (
                    "\\element{hg-rome}{\\begin{question}{q-bad}"
                    f"{bad_cmd} Q?"
                    "\\begin{choices}\\correctchoice{a}\\wrongchoice{b}\\end{choices}\\end{question}}"
                ),
            },
        )
        assert bad_raw.status_code == 400

    anon = TestClient(create_app(base_dir=base, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "p"))
    assert anon.post("/api/banque/loupe-brouillon", json={"mode": "raw", "latex": "x"}).status_code == 403


def test_compile_draft_loupe_rejects_forbidden_command(base: Path, tmp_path: Path) -> None:
    class _DummyReporter:
        def update(self, *_a) -> None:
            pass

        def cancelled(self) -> bool:
            return False

    with pytest.raises(conception_svc.ConceptionError):
        conception_svc.compile_draft_loupe(
            _DummyReporter(),
            base,
            tmp_path / "previews",
            r"\element{apercu}{\begin{question}{q1}\input{/etc/passwd}\begin{choices}\correctchoice{a}\end{choices}\end{question}}",
        )
