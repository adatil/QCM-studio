"""Tests Phase 7.2 & 7.4 : Import/Export CSV/Aiken/GIFT, upload d'images, partage de thèmes (.zip)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from core.question_import_export import (
    export_questions_csv,
    parse_aiken,
    parse_gift,
    parse_questions_csv,
    sanitize_csv_cell,
)
from core.question_model import Choice, Question
from web.app import create_app


def _make_bank_env(tmp_path: Path) -> tuple[TestClient, Path]:
    bank_dir = tmp_path / "banque" / "2nde" / "maths"
    bank_dir.mkdir(parents=True)
    (bank_dir / "calcul-base.tex").write_text(
        "% Banque de questions — Calcul base\n"
        "% niveaux: 2nde\n\n"
        "\\element{calcul-base}{\n"
        "  \\begin{question}{calc-exist-1}\n"
        "    % skill: Addition\n"
        "    % diff: 1\n"
        "    Calculer $1 + 1$.\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{2}\n"
        "      \\wrongchoice{3}\n"
        "    \\end{choices}\n"
        "  \\end{question}\n"
        "}\n",
        encoding="utf-8",
    )
    token = "test-bank-io"
    app = create_app(base_dir=tmp_path, session_token=token, allow_testserver=True, preview_dir=tmp_path / "_prev")
    client = TestClient(app)
    client.headers["X-AMC-Token"] = token
    return client, bank_dir


def test_csv_formula_sanitization_and_roundtrip() -> None:
    assert sanitize_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert sanitize_csv_cell("+cmd|'/C calc'!A0") == "'+cmd|'/C calc'!A0"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@evil") == "'@evil"

    q = Question(
        id="q-csv-1",
        theme="calcul-base",
        qtype="qcm",
        stem="=1+1 vaut ?",
        choices=(Choice("2", True), Choice("-3", False)),
        skill="Calcul",
        levels=("2nde",),
        diff=2,
    )
    csv_str = export_questions_csv([q])
    assert "'=1+1 vaut ?" in csv_str
    assert "';'-3" not in csv_str  # le séparateur reste intact, la cellule est protégée
    parsed, errors = parse_questions_csv(csv_str.encode("utf-8"), default_theme="calcul-base")
    assert errors == []
    assert len(parsed) == 1
    assert parsed[0].id == "q-csv-1"
    assert parsed[0].stem == "=1+1 vaut ?"
    assert parsed[0].choices[1].text == "-3"


def test_parse_aiken_and_gift() -> None:
    aiken_src = (
        "Quelle est la capitale de la France ?\n"
        "A. Lyon\n"
        "B. Paris\n"
        "C. Marseille\n"
        "ANSWER: B\n"
    )
    qs_a, errs_a = parse_aiken(aiken_src, theme="geo")
    assert errs_a == []
    assert len(qs_a) == 1
    assert qs_a[0].qtype == "qcm"
    assert qs_a[0].choices[1].correct is True

    gift_src = (
        "::gift-tf:: La Terre est ronde. {TRUE}\n\n"
        "::gift-short:: Combien font $2 + 3$ ? {=5 =cinq}\n\n"
        "::gift-multi:: Nombres pairs : {~%50%2 ~%50%4 ~%-50%3}\n"
    )
    qs_g, errs_g = parse_gift(gift_src, theme="culture")
    assert errs_g == []
    assert [q.qtype for q in qs_g] == ["qcm", "short", "questionmult"]
    assert qs_g[1].short_answers == ["5", "cinq"]


def test_bank_import_export_csv_and_aiken_endpoints(tmp_path: Path) -> None:
    client, bank_dir = _make_bank_env(tmp_path)

    r_tpl = client.get("/api/banque/import/gabarit.csv")
    assert r_tpl.status_code == 200
    assert "text/csv" in r_tpl.headers["content-type"]

    r_exp = client.get("/api/banque/export/csv", params={"theme": "calcul-base"})
    assert r_exp.status_code == 200
    assert "calc-exist-1" in r_exp.text

    aiken_bytes = (
        b"Combien font 3 x 3 ?\nA. 6\nB. 9\nANSWER: B\n"
    )
    r_prev = client.post(
        "/api/banque/import/apercu",
        data={"fmt": "aiken", "relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("quiz.txt", aiken_bytes, "text/plain")},
    )
    assert r_prev.status_code == 200, r_prev.text
    assert r_prev.json()["count"] == 1

    r_imp = client.post(
        "/api/banque/import/appliquer",
        data={"fmt": "aiken", "relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("quiz.txt", aiken_bytes, "text/plain")},
    )
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["imported_count"] == 1
    assert "Combien font 3 x 3 ?" in (bank_dir / "calcul-base.tex").read_text(encoding="utf-8")


def test_bank_image_upload_validates_strips_exif_and_warns_contrast(tmp_path: Path) -> None:
    client, bank_dir = _make_bank_env(tmp_path)

    # 1. Rejet magic bytes invalides
    r_bad = client.post(
        "/api/banque/image",
        data={"relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("evil.png", b"NOT_A_PNG", "image/png")},
    )
    assert r_bad.status_code == 400

    # 2. Image JPEG pâle (avertissement N&B attendu + EXIF retiré)
    buf = io.BytesIO()
    Image.new("RGB", (240, 120), color=(215, 215, 215)).save(buf, format="JPEG")
    r_img = client.post(
        "/api/banque/image",
        data={"relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("Mon Schéma.jpg", buf.getvalue(), "image/jpeg")},
    )
    assert r_img.status_code == 200, r_img.text
    body = r_img.json()
    assert body["filename"] == "mon-schema.png"
    assert "\\includegraphics" in body["latex_snippet"]
    assert body["warnings"]  # contraste faible détecté
    assert (bank_dir / "snippets" / "mon-schema.png").is_file()

    # 3. PDF 1 page OK, PDF 2 pages refusé
    doc1 = pymupdf.open()
    doc1.new_page(width=300, height=200)
    pdf1_bytes = doc1.tobytes()
    doc1.close()
    r_pdf1 = client.post(
        "/api/banque/image",
        data={"relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("fig.pdf", pdf1_bytes, "application/pdf")},
    )
    assert r_pdf1.status_code == 200, r_pdf1.text
    assert r_pdf1.json()["filename"] == "fig.png"

    doc2 = pymupdf.open()
    doc2.new_page()
    doc2.new_page()
    pdf2_bytes = doc2.tobytes()
    doc2.close()
    r_pdf2 = client.post(
        "/api/banque/image",
        data={"relpath": "2nde/maths/calcul-base.tex"},
        files={"file": ("multi.pdf", pdf2_bytes, "application/pdf")},
    )
    assert r_pdf2.status_code == 400


def test_theme_zip_export_and_import_detects_duplicates(tmp_path: Path) -> None:
    client, bank_dir = _make_bank_env(tmp_path)
    (bank_dir / "snippets").mkdir()
    (bank_dir / "snippets" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (bank_dir / "calcul-base.tex").write_text(
        (bank_dir / "calcul-base.tex").read_text(encoding="utf-8")
        + "\n\\element{calcul-base}{\n  \\begin{question}{calc-fig-2}\n"
        "    Voir : \\includegraphics{\\snippetpath/fig.png}\n"
        "    \\begin{choices}\\correctchoice{A}\\wrongchoice{B}\\end{choices}\n"
        "  \\end{question}\n}\n",
        encoding="utf-8",
    )

    r_zip = client.get("/api/banque/theme/export", params={"relpath": "2nde/maths/calcul-base.tex"})
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
        names = set(zf.namelist())
    assert "calcul-base.tex" in names
    assert "snippets/fig.png" in names

    # Ré-import du même .zip dans un autre thème : toutes les questions sont déjà présentes -> 400 doublons
    r_dup = client.post(
        "/api/banque/theme/import",
        data={"level": "2nde", "subject": "maths", "theme": "autre-theme"},
        files={"file": ("calcul-base.zip", r_zip.content, "application/zip")},
    )
    assert r_dup.status_code == 400

    # Import d'un .zip avec une nouvelle question dans un nouveau thème -> 200
    buf_new = io.BytesIO()
    with zipfile.ZipFile(buf_new, "w") as zf:
        zf.writestr(
            "partage.tex",
            "\\element{partage}{\n"
            "  \\begin{question}{partage-q1}\n"
            "    Combien font $4 + 5$ ?\n"
            "    \\begin{choices}\\correctchoice{9}\\wrongchoice{8}\\end{choices}\n"
            "  \\end{question}\n"
            "}\n",
        )
    r_ok = client.post(
        "/api/banque/theme/import",
        data={"level": "2nde", "subject": "maths", "theme": "partage"},
        files={"file": ("partage.zip", buf_new.getvalue(), "application/zip")},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["imported_count"] == 1
    assert (bank_dir / "partage.tex").is_file()
