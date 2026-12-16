"""Tests du parcours « QCM express depuis un cours » avec enrichissement de la banque."""

from __future__ import annotations

import io
import re
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
fitz = pytest.importorskip("fitz")
pptx = pytest.importorskip("pptx")

from fastapi.testclient import TestClient

from core import ai_service, bank_levels, course_extractor, studio_db
from core.course_extractor import CourseExtractError
from core.progress import NullProgressReporter
from web import security
from web.app import create_app
from web.routers.privacy import PrivacyState
from web.services import express_qcm_service as svc
from web.services.conception_service import AIRemoteBlockedError, ConceptionError

TOKEN = "jeton-express-qcm-0123456789"


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    xml_paras = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{xml_paras}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return buf.getvalue()


def _make_odt_bytes(paragraphs: list[str]) -> bytes:
    xml_paras = "".join(f"<text:p>{p}</text:p>" for p in paragraphs)
    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        f"<office:body><office:text>{xml_paras}</office:text></office:body></office:document-content>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("content.xml", content_xml.encode("utf-8"))
    return buf.getvalue()


def _make_pptx_bytes(slides: list[str]) -> bytes:
    prs = pptx.Presentation()
    blank = prs.slide_layouts[1]
    for idx, body in enumerate(slides, start=1):
        slide = prs.slides.add_slide(blank)
        slide.shapes.title.text = f"Chapitre {idx}"
        slide.placeholders[1].text = body
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src" / "questions" / "2nde" / "maths").mkdir(parents=True)
    (root / "src" / "questions" / "2nde" / "maths" / "equations.tex").write_text(
        "% Banque equations\n"
        "\\element{equations}{\n"
        "  \\begin{question}{eq-01}\n"
        "    Résoudre $x + 1 = 3$.\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{2}\n"
        "      \\wrongchoice{4}\n"
        "    \\end{choices}\n"
        "  \\end{question}\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "data").mkdir(parents=True)
    (root / "data" / "2ndeA.csv").write_text("id,nom,prenom\n101,DUPONT,Alice\n", encoding="utf-8")
    return root


# --------------------------------------------------------------------------- course_extractor


def test_course_extractor_formats_and_theme_slug() -> None:
    assert course_extractor.suggest_theme_slug("Cours_Équations_2026.pdf") == "cours-equations-2026-q"
    assert course_extractor.suggest_theme_slug("Optique & Ondes.tex") == "optique-ondes"

    txt = course_extractor.extract_text_from_bytes(
        "cours.txt", "Chapitre 1 : Les vecteurs du plan et leurs propriétés.".encode()
    )
    assert "vecteurs du plan" in txt["text"]

    md = course_extractor.extract_text_from_bytes(
        "fiche.md", "# Fonctions\n\nUne fonction affine s'écrit $f(x) = ax + b$.".encode()
    )
    assert "fonction affine" in md["text"]

    tex = course_extractor.extract_text_from_bytes(
        "vecteurs.tex",
        (
            "\\documentclass{article}\n\\usepackage{amsmath}\n"
            "% commentaire secret à retirer\n"
            "\\begin{document}\n"
            "% commentaire dans le corps\n"
            "Définition : Un vecteur est défini par sa direction, son sens et sa norme.\n"
            "\\end{document}\n"
        ).encode(),
    )
    assert "documentclass" not in tex["text"]
    assert "commentaire" not in tex["text"]
    assert "direction, son sens" in tex["text"]

    html = course_extractor.extract_text_from_bytes(
        "page.html",
        b"<html><head><style>body{color:red}</style><script>alert(1)</script></head>"
        b"<body><h1>Les atomes</h1><p>Un atome est constitue d'un noyau et d'electrons.</p></body></html>",
    )
    assert "alert" not in html["text"] and "color:red" not in html["text"]
    assert "noyau et d'electrons" in html["text"]

    pdf = course_extractor.extract_text_from_bytes(
        "ondes.pdf",
        _make_pdf_bytes("La frequence f est l'inverse de la periode T : f = 1 / T."),
    )
    assert "frequence" in pdf["text"]

    docx = course_extractor.extract_text_from_bytes(
        "cellule.docx",
        _make_docx_bytes(["La cellule eucaryote possède un noyau délimité par une enveloppe."]),
    )
    assert "eucaryote" in docx["text"]

    odt = course_extractor.extract_text_from_bytes(
        "histoire.odt",
        _make_odt_bytes(["En 1789, la Révolution française abolit les privilèges féodaux."]),
    )
    assert "Révolution française" in odt["text"]

    pptx_res = course_extractor.extract_text_from_bytes(
        "slides.pptx",
        _make_pptx_bytes(["La loi d'Ohm relie la tension U et l'intensité I : U = R * I."]),
    )
    assert "loi d'Ohm" in pptx_res["text"]


def test_course_extractor_guards(tmp_path: Path) -> None:
    # PDF scanné sans texte
    with pytest.raises(CourseExtractError, match="scan image"):
        course_extractor.extract_text_from_bytes("scan.pdf", _make_pdf_bytes(""))

    # Extension interdite
    with pytest.raises(CourseExtractError, match="Format non pris en charge"):
        course_extractor.extract_text_from_bytes("archive.exe", b"MZ" + b"x" * 100)

    # Trop volumineux
    with pytest.raises(CourseExtractError, match="trop volumineux"):
        course_extractor.extract_text_from_bytes(
            "gros.txt", b"a" * (course_extractor.MAX_COURSE_FILE_BYTES + 1)
        )

    # Garde zip-bomb DOCX
    huge_buf = io.BytesIO()
    with zipfile.ZipFile(huge_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"A" * (course_extractor.MAX_ZIP_UNCOMPRESSED + 100))
    with pytest.raises(CourseExtractError, match="trop volumineuse"):
        course_extractor.extract_text_from_bytes("bomb.docx", huge_buf.getvalue())

    # Troncature propre
    long_text = "Paragraphe de cours sur la thermodynamique.\n\n" * 60
    res = course_extractor.extract_text_from_raw(long_text, max_chars=250)
    assert res["truncated"] is True
    assert res["char_count"] <= 250

    # Anti path-traversal sur le dossier de cours local
    courses = tmp_path / "cours"
    courses.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("Donnees sensibles hors dossier de cours.", encoding="utf-8")
    with pytest.raises(CourseExtractError):
        course_extractor.extract_text_from_course_relpath(courses, "../secret.txt")
    with pytest.raises(CourseExtractError):
        course_extractor.extract_text_from_course_relpath(courses, str(outside))


# --------------------------------------------------------------------------- express_qcm_service


def test_check_express_request_validation_and_rgpd(workspace: Path) -> None:
    locked = PrivacyState()
    locked.lock_local_only()
    with pytest.raises(AIRemoteBlockedError):
        svc.check_express_request(
            workspace, locked, level="2nde", subject="maths", theme="vecteurs", engine="claude"
        )
    ok_local = svc.check_express_request(
        workspace, locked, level="2nde", subject="maths", theme="vecteurs", engine="ollama"
    )
    assert ok_local["engine"] == "ollama"
    assert ok_local["anonymous_mode"] is True  # aucune classe fournie -> anonyme auto

    unlocked = PrivacyState()
    # Dossier de niveau rangé par matière (legacy) refusé
    legacy_lvl = workspace / "src" / "questions" / "legacy"
    legacy_lvl.mkdir(parents=True)
    (legacy_lvl / "a.tex").write_text("% a\n", encoding="utf-8")
    with pytest.raises(ConceptionError):
        svc.check_express_request(workspace, unlocked, level="legacy", subject="maths", theme="test")


def test_run_express_qcm_job_enriches_bank_and_builds_pdf(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ai_calls: list[str] = []

    def fake_ai(prompt: str, **kwargs):
        ai_calls.append(prompt)
        if len(ai_calls) == 1:
            return (
                "\\element{optique-ondes}{\n"
                "  \\begin{question}{optique-ondes-01}\n"
                "    % skill: Célérité d'une onde\n"
                "    Quelle est la relation entre $v$, $\\lambda$ et $T$ ?\n"
                "    \\begin{choices}\n"
                "      \\correctchoice{$v = \\frac{\\lambda}{T}$}\n"
                "      \\wrongchoice{$v = \\lambda \\times T$}\n"
                "      \\wrongchoice{$v = \\frac{T}{\\lambda}$}\n"
                "    \\end{choices}\n"
                "  \\end{question}\n"
                "}\n\n"
                "\\element{optique-ondes}{\n"
                "  \\begin{question}{optique-ondes-02}\n"
                "    % skill: Période et fréquence\n"
                "    Question sans bonne réponse pour tester le rejet.\n"
                "    \\begin{choices}\n"
                "      \\wrongchoice{Faux 1}\n"
                "      \\wrongchoice{Faux 2}\n"
                "    \\end{choices}\n"
                "  \\end{question}\n"
                "}\n",
                "MockAI (local)",
            )
        return (
            "\\element{optique-ondes}{\n"
            "  \\begin{question}{optique-ondes-02}\n"
            "    % skill: Fréquence\n"
            "    % format:short\n"
            "    Calculer la fréquence pour $T = 0{,}5\\text{ s}$.\n"
            "    \\reponsecourte{$2\\text{ Hz}$}\n"
            "  \\end{question}\n"
            "}\n",
            "MockAI (local)",
        )

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr("core.compiler.find_pdflatex", lambda: None)

    def fake_generate_eval(reporter, base_dir, **kwargs):
        reporter.update(100, "OK")
        return {
            "ok": True,
            "eval_id": "2ndeA~optique-ondes",
            "eval_name": "optique-ondes",
            "subject_pdf": True,
            "corrige_pdf": True,
            "errors": [],
        }

    monkeypatch.setattr("web.services.conception_service.generate_evaluation_job", fake_generate_eval)

    privacy = PrivacyState()

    # 1er passage : crée un nouveau thème + une nouvelle matière (physique), applique % diff: 2, génère le PDF
    res1 = svc.run_express_qcm_job(
        NullProgressReporter(),
        workspace,
        privacy,
        course_context="Une onde se propage à la célérité v = lambda / T.",
        source_name="optique_ondes.pdf",
        source_chars=52,
        truncated=False,
        level="2nde",
        subject="physique",
        theme="optique-ondes",
        count=2,
        answer_format="qcm",
        diff="2",
        engine="auto",
        validate=False,
        classe="2ndeA",
        build_pdf=True,
    )
    assert res1["ok"] is True
    assert res1["theme_created"] is True
    assert res1["relpath"] == "2nde/physique/optique-ondes.tex"
    assert len(res1["saved"]) == 1
    assert res1["saved"][0]["id"] == "optique-ondes-01"
    assert len(res1["rejected"]) == 1
    assert res1["evaluation"]["ok"] is True

    tex_path = workspace / "src" / "questions" / "2nde" / "physique" / "optique-ondes.tex"
    assert tex_path.is_file()
    content1 = tex_path.read_text(encoding="utf-8")
    assert "% skill: Célérité d'une onde" in content1
    assert "% diff: 2" in content1
    assert "EXTRAIT DU COURS" in ai_calls[0]

    # Vérifier que studio.db est rafraîchi
    db = studio_db.open_db(workspace)
    assert db is not None
    rows = db.query_questions(level="2nde", subject="physique", theme="optique-ondes")
    assert [r["qid"] for r in rows] == ["optique-ondes-01"]

    # 2e passage sur le même thème en mode réponses courtes sans PDF : complète le fichier sans doublon
    res2 = svc.run_express_qcm_job(
        NullProgressReporter(),
        workspace,
        privacy,
        course_context="La fréquence vaut f = 1 / T en hertz.",
        source_name="Extrait collé",
        source_chars=38,
        truncated=False,
        level="2nde",
        subject="physique",
        theme="optique-ondes",
        count=1,
        answer_format="short",
        engine="auto",
        validate=False,
        build_pdf=False,
    )
    assert res2["ok"] is True
    assert res2["theme_created"] is False
    assert res2["evaluation"] is None
    assert [q["id"] for q in res2["saved"]] == ["optique-ondes-02"]
    assert len(bank_levels.theme_blocks(workspace / "src" / "questions", "2nde", "physique", "optique-ondes")) == 2


# --------------------------------------------------------------------------- FastAPI & CSP


def test_express_routes_and_conception_csp(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    courses_dir = tmp_path / "mes_cours"
    (courses_dir / "seconde" / "maths").mkdir(parents=True)
    (courses_dir / "seconde" / "maths" / "cours_vecteurs.tex").write_text(
        "Un vecteur est caractérisé par une direction, un sens et une norme.", encoding="utf-8"
    )
    monkeypatch.setattr(ai_service, "get_courses_dir", lambda: str(courses_dir))

    def fake_ai(prompt: str, **kwargs):
        return (
            "\\element{cours-vecteurs}{\n"
            "  \\begin{question}{cours-vecteurs-01}\n"
            "    % skill: Définition d'un vecteur\n"
            "    Qu'est-ce qui caractérise un vecteur ?\n"
            "    \\begin{choices}\n"
            "      \\correctchoice{Direction, sens et norme}\n"
            "      \\wrongchoice{Uniquement sa longueur}\n"
            "    \\end{choices}\n"
            "  \\end{question}\n"
            "}\n",
            "MockAI",
        )

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr("core.compiler.find_pdflatex", lambda: None)

    app = create_app(
        base_dir=workspace,
        session_token=TOKEN,
        allow_testserver=True,
        preview_dir=tmp_path / "preview",
        config_dir=tmp_path / "cfg",
    )
    client = TestClient(app)
    client.cookies.set(security.COOKIE_NAME, TOKEN)

    # 1. CSP stricte & Alpine CSP sur /conception
    page = client.get("/conception")
    assert page.status_code == 200
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp
    html = page.text
    assert "⚡ QCM express" in html
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    for directive in re.findall(r'(?<![a-z-])(?:x-[a-z:.-]+|@[a-z.:0-9-]+|:[a-z-]+)="([^"]*)"', html):
        assert re.fullmatch(r"[\w.]*( in [\w.]+)?", directive), directive

    js = client.get("/static/js/app.js")
    assert js.status_code == 200
    assert "innerHTML" not in js.text and "eval(" not in js.text and "new Function" not in js.text

    # 2. Liste des cours locaux : pas de chemin absolu hôte exposé
    cours_resp = client.get("/api/conception/express/cours", params={"level": "2nde", "subject": "maths"})
    assert cours_resp.status_code == 200
    cours_data = cours_resp.json()
    assert cours_data["configured"] is True
    assert len(cours_data["courses"]) == 1
    assert cours_data["courses"][0]["relpath"] == "seconde/maths/cours_vecteurs.tex"
    assert str(courses_dir) not in cours_resp.text

    # 3. Erreur si aucun support fourni
    empty_resp = client.post(
        "/api/conception/express",
        data={"level": "2nde", "subject": "maths"},
    )
    assert empty_resp.status_code == 400

    # 4. Path traversal refusé sur course_relpath
    trav_resp = client.post(
        "/api/conception/express",
        data={"level": "2nde", "subject": "maths", "course_relpath": "../secret.txt"},
    )
    assert trav_resp.status_code == 400

    # 5. Verrou RGPD local uniquement -> 403 sur moteur distant
    app.state.privacy_state.lock_local_only()
    rgpd_resp = client.post(
        "/api/conception/express",
        data={
            "level": "2nde",
            "subject": "maths",
            "course_text": "Un vecteur possède une direction, un sens et une norme.",
            "engine": "claude",
        },
    )
    assert rgpd_resp.status_code == 403
    app.state.privacy_state._local_only = False

    # 6. Upload d'un fichier .txt -> génération -> enrichissement banque
    upload_resp = client.post(
        "/api/conception/express",
        data={
            "level": "2nde",
            "subject": "maths",
            "count": "1",
            "validate_latex": "false",
            "build_pdf": "false",
        },
        files={
            "course_file": (
                "Cours Vecteurs.txt",
                b"Un vecteur est caracterise par une direction, un sens et une norme.",
                "text/plain",
            )
        },
    )
    assert upload_resp.status_code == 202, upload_resp.text
    job_id = upload_resp.json()["job_id"]
    assert upload_resp.json()["theme"] == "cours-vecteurs"

    deadline = time.monotonic() + 5.0
    job_data = {}
    while time.monotonic() < deadline:
        job_data = client.get(f"/api/jobs/{job_id}").json()
        if job_data.get("status") in ("done", "error"):
            break
        time.sleep(0.05)

    assert job_data["status"] == "done", job_data
    job_obj = app.state.job_manager.get(job_id)
    assert job_obj is not None
    result = job_obj.result
    assert result["ok"] is True
    assert result["theme"] == "cours-vecteurs"
    assert (workspace / "src" / "questions" / "2nde" / "maths" / "cours-vecteurs.tex").is_file()



def test_review_only_and_finalize_flow(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_ai(prompt: str, **kwargs):
        return (
            "\\element{energie-meca}{\n"
            "  \\begin{question}{energie-meca-01}\n"
            "    % skill: Énergie cinétique\n"
            "    Quelle est la formule de l'énergie cinétique ?\n"
            "    \\begin{choices}\n"
            "      \\correctchoice{$E_c = \\frac{1}{2}mv^2$}\n"
            "      \\wrongchoice{$E_c = mv$}\n"
            "    \\end{choices}\n"
            "  \\end{question}\n"
            "}\n\n"
            "\\element{energie-meca}{\n"
            "  \\begin{question}{energie-meca-02}\n"
            "    % skill: Unité d'énergie\n"
            "    Quelle est l'unité SI de l'énergie ?\n"
            "    \\begin{choices}\n"
            "      \\correctchoice{Le joule (J)}\n"
            "      \\wrongchoice{Le watt (W)}\n"
            "    \\end{choices}\n"
            "  \\end{question}\n"
            "}\n",
            "MockAI",
        )

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr("core.compiler.find_pdflatex", lambda: None)

    # 1. Service review_only=True : aucune écriture dans la banque
    privacy = PrivacyState()
    rev = svc.run_express_qcm_job(
        NullProgressReporter(),
        workspace,
        privacy,
        course_context="L'énergie cinétique vaut Ec = 1/2 m v^2 en joules.",
        source_name="energie.txt",
        source_chars=52,
        truncated=False,
        level="2nde",
        subject="physique",
        theme="energie-meca",
        count=2,
        review_only=True,
        validate=False,
    )
    assert rev["ok"] is True and rev["review_only"] is True
    assert len(rev["cards"]) == 2
    assert rev["cards"][0]["skill"] == "Énergie cinétique"
    assert rev["cards"][0]["valid"] is True
    assert len(rev["cards"][0]["correct"]) == 1 and len(rev["cards"][0]["wrong"]) == 1
    assert not (workspace / "src" / "questions" / "2nde" / "physique" / "energie-meca.tex").exists()

    # 2. API 2 étapes : POST /api/conception/express (review_only=true) -> POST /finaliser
    app = create_app(
        base_dir=workspace,
        session_token=TOKEN,
        allow_testserver=True,
        preview_dir=tmp_path / "preview",
        config_dir=tmp_path / "cfg",
    )
    client = TestClient(app)
    client.cookies.set(security.COOKIE_NAME, TOKEN)

    gen_resp = client.post(
        "/api/conception/express",
        data={
            "level": "2nde",
            "subject": "physique",
            "theme": "energie-meca",
            "course_text": "L'énergie cinétique vaut Ec = 1/2 m v^2 en joules.",
            "count": "2",
            "validate_latex": "false",
            "review_only": "true",
        },
    )
    assert gen_resp.status_code == 202
    job_id = gen_resp.json()["job_id"]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = client.get(f"/api/jobs/{job_id}").json().get("status")
        if st in ("done", "error"):
            break
        time.sleep(0.05)
    gen_res = app.state.job_manager.get(job_id).result
    assert gen_res["review_only"] is True and len(gen_res["cards"]) == 2

    # L'enseignant ne garde que la 2e question et la retouche légèrement
    edited_latex = gen_res["cards"][1]["latex"].replace("Le watt (W)", "Le newton (N)")
    fin_resp = client.post(
        "/api/conception/express/finaliser",
        json={
            "level": "2nde",
            "subject": "physique",
            "theme": "energie-meca",
            "diff": "2",
            "cards": [{"id": gen_res["cards"][1]["id"], "latex": edited_latex}],
            "build_pdf": False,
        },
    )
    assert fin_resp.status_code == 202, fin_resp.text
    fin_id = fin_resp.json()["job_id"]
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = client.get(f"/api/jobs/{fin_id}").json().get("status")
        if st in ("done", "error"):
            break
        time.sleep(0.05)
    fin_res = app.state.job_manager.get(fin_id).result
    assert fin_res["ok"] is True
    assert [q["id"] for q in fin_res["saved"]] == ["energie-meca-02"]

    tex_file = workspace / "src" / "questions" / "2nde" / "physique" / "energie-meca.tex"
    assert tex_file.is_file()
    content = tex_file.read_text(encoding="utf-8")
    assert "energie-meca-02" in content and "Le newton (N)" in content
    assert "energie-meca-01" not in content
    assert "% diff: 2" in content

    db = studio_db.open_db(workspace)
    assert db is not None
    assert [r["qid"] for r in db.query_questions(level="2nde", subject="physique", theme="energie-meca")] == [
        "energie-meca-02"
    ]
