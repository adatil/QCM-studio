"""Banque de démonstration ``demo/`` (lot 6a.4) : lint, classe fictive et compilation d'un catalogue.

Le catalogue est compilé avec le moteur autonome ``core/qcm_engine.sty`` (Auto Multiple Choice
n'est pas nécessaire) dans ``tmp_path`` : aucun fichier n'est écrit dans le dossier du code.
Le test est ignoré proprement si ``pdflatex`` ou un paquet LaTeX requis est absent.
"""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.roster import read_roster
from utils.linter import RE_ELEMENT, RE_QUESTION, check_file, strip_latex_comments

DEMO = ROOT / "demo"
BANQUE = DEMO / "banque"
CSV_DEMO = DEMO / "data" / "classe-demo.csv"

# (niveau/matière, thème) — le thème est aussi le nom du groupe \element{…}
THEMES = (
    ("2nde/snt", "snt-web"),
    ("1ere/nsi", "nsi-listes"),
    ("2nde/maths/automatismes", "maths-automatismes"),  # domaine « automatismes » des maths
)
TEX_FILES = [BANQUE / lvl_subj / f"{theme}.tex" for lvl_subj, theme in THEMES]
REQUIRED_STY = ("tkz-tab.sty", "qrcode.sty", "zref-savepos.sty", "eso-pic.sty", "listings.sty", "csvsimple.sty")


def _ids(path: Path) -> list[str]:
    return [qid for _mult, qid in RE_QUESTION.findall(strip_latex_comments(path.read_text(encoding="utf-8")))]


# --------------------------------------------------------------------------- banque


def test_demo_bank_layout():
    assert sorted(p.relative_to(BANQUE) for p in BANQUE.rglob("*.tex")) == sorted(
        p.relative_to(BANQUE) for p in TEX_FILES
    )
    for (lvl_subj, theme), path in zip(THEMES, TEX_FILES, strict=True):
        subject = lvl_subj.split("/")[1]
        if subject in ("snt", "nsi"):
            assert theme.startswith(f"{subject}-"), "préfixe de matière obligatoire (CLAUDE.md, règle 5)"
        text = path.read_text(encoding="utf-8")
        assert text.startswith("% SPDX-License-Identifier: CC-BY-SA-4.0\n")
        assert "© 2026 Anthony Datil et contributeurs" in text
        assert set(RE_ELEMENT.findall(strip_latex_comments(text))) == {theme}
        assert "\\clubsuit" not in text


def test_demo_bank_passes_linter_script():
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "linter.py"), "--banque", str(BANQUE)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Scanned 3 files, 29 questions." in res.stdout
    assert "WARNINGS" not in res.stdout


@pytest.mark.parametrize("path", TEX_FILES, ids=lambda p: p.stem)
def test_demo_file_has_no_error_nor_warning(path):
    errors, warnings, ids = check_file(str(path))
    assert errors == [] and warnings == []
    assert 8 <= len(ids) <= 10


def test_demo_ids_are_unique_and_do_not_clash_with_main_bank():
    demo_ids = [qid for path in TEX_FILES for qid in _ids(path)]
    assert len(demo_ids) == len(set(demo_ids))
    assert all("_" not in qid and qid.startswith("demo-") for qid in demo_ids)
    main_ids = {qid for path in (ROOT / "src" / "questions").rglob("*.tex") for qid in _ids(path)}
    assert not set(demo_ids) & main_ids


def test_demo_bank_covers_all_question_kinds():
    text = "\n".join(p.read_text(encoding="utf-8") for p in TEX_FILES)
    for needle in (
        "\\begin{question}",
        "\\begin{questionmult}",
        "\\begin{tikzpicture}",
        "\\tkzTabInit",
        "\\codeSNT{",
        "\\reponsecourte{",
        "\\qcmoucourt{",
    ):
        assert needle in text, needle


def test_demo_snippets_exist_and_are_valid_python():
    for path in TEX_FILES:
        for name in re.findall(r"\\codeSNT\{([^}]+)\}", path.read_text(encoding="utf-8")):
            snippet = path.parent / "snippets" / f"{name}.py"
            assert snippet.is_file(), snippet
            compile(snippet.read_text(encoding="utf-8"), str(snippet), "exec")


# --------------------------------------------------------------------------- classe fictive


def test_demo_csv_is_valid_and_fictitious():
    raw = CSV_DEMO.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(raw.decode("utf-8").splitlines(), delimiter=","))
    assert rows[0] == ["id", "nom", "prenom"]
    body = rows[1:]
    assert len(body) == 12
    for i, (sid, nom, prenom) in enumerate(body, start=1):
        assert sid == str(i)
        assert nom == f"Démo {i:02d}" and prenom == "Élève"

    students = read_roster(CSV_DEMO, sort=False)
    assert [s["id"] for s in students] == [str(i) for i in range(1, 13)]
    assert all(s["nom"].startswith("DÉMO ") and s["prenom"] == "Élève" for s in students)


def test_demo_csv_is_not_git_ignored():
    """``data/`` est ignoré partout : la classe démo doit faire l'objet d'une exception."""
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("git indisponible")
    res = subprocess.run(
        ["git", "check-ignore", "-q", str(CSV_DEMO.relative_to(ROOT))], cwd=ROOT, capture_output=True
    )
    assert res.returncode == 1, "demo/data/classe-demo.csv ne doit pas être ignoré par Git"


def test_demo_licence_files():
    licence = (DEMO / "LICENSE-CC-BY-SA-4.0.txt").read_text(encoding="utf-8")
    assert licence.startswith("Creative Commons Attribution-ShareAlike 4.0 International")
    readme = (DEMO / "README.md").read_text(encoding="utf-8")
    assert "© 2026 Anthony Datil et contributeurs — CC-BY-SA-4.0" in readme


# --------------------------------------------------------------------------- catalogue compilé


def _require_latex() -> None:
    if shutil.which("pdflatex") is None:
        pytest.skip("pdflatex absent")
    kpsewhich = shutil.which("kpsewhich")
    if kpsewhich is None:
        return
    for sty in REQUIRED_STY:
        res = subprocess.run([kpsewhich, sty], capture_output=True, text=True, timeout=30)
        if not res.stdout.strip():
            pytest.skip(f"paquet LaTeX absent : {sty}")


def _catalogue_tex(short_mode: bool) -> str:
    inputs = "\n".join(f"\\input{{banque/{lvl}/{theme}.tex}}" for lvl, theme in THEMES)
    body = []
    for lvl, theme in THEMES:
        body += [
            f"\\section*{{Thème : {theme}}}",
            r"\begin{multicols}{2}",
            f"\\renewcommand{{\\snippetpath}}{{banque/{lvl}/snippets}}\\insertgroup{{{theme}}}",
            r"\end{multicols}",
        ]
    mode = r"\setShortAnswerMode" if short_mode else ""
    return "\n".join(
        [
            r"\documentclass[a4paper]{article}",
            r"\input{src/preamble.tex}",
            r"\usepackage{core/qcm_engine}",
            r"\setupAMCShared",
            r"\geometry{a4paper, hmargin=1.2cm, top=2cm, bottom=1.8cm}",
            r"\parindent=0pt",
            inputs,
            r"\begin{document}",
            mode,
            r"\setProfessorSolution",
            r"{\Large\bfseries Catalogue de démonstration QCM Studio}\par",
            *body,
            r"\end{document}",
            "",
        ]
    )


@pytest.mark.parametrize("short_mode", [False, True], ids=["qcm", "reponses-courtes"])
def test_demo_catalogue_compiles_outside_code_dir(tmp_path, short_mode):
    _require_latex()
    build = tmp_path / "build"
    build.mkdir()
    for name, target in (("core", ROOT / "core"), ("src", ROOT / "src"), ("banque", BANQUE)):
        (build / name).symlink_to(target, target_is_directory=True)
    (build / "catalogue_demo.tex").write_text(_catalogue_tex(short_mode), encoding="utf-8")

    res = subprocess.run(
        ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "catalogue_demo.tex"],
        cwd=build,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=180,
    )
    log_file = build / "catalogue_demo.log"
    log = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else res.stdout
    assert res.returncode == 0, log[-3000:]
    pdf = build / "catalogue_demo.pdf"
    assert pdf.is_file() and pdf.stat().st_size > 0

    fitz = pytest.importorskip("fitz")
    with fitz.open(pdf) as doc:
        text = "".join(page.get_text() for page in doc)
    assert "Q29." in text and "Q30." not in text  # les 29 questions sont insérées
    assert "Bonjour" in text  # extrait \codeSNT trouvé via \snippetpath
