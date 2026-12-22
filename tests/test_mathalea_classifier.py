# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du classement automatique et du pré-remplissage de compétence MathALÉA."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from core import mathalea_classifier
from web.app import create_app

TOKEN = "jeton-de-test-classifier-0123456789"

SAMPLE_FILES = [
    {"relpath": "2nde/maths/automatismes/calcul-numerique.tex", "layout": "by_level", "level_home": "2nde", "subject": "maths", "domain": "automatismes", "theme": "calcul-numerique"},
    {"relpath": "2nde/maths/automatismes/evolutions-variations.tex", "layout": "by_level", "level_home": "2nde", "subject": "maths", "domain": "automatismes", "theme": "evolutions-variations"},
    {"relpath": "2nde/maths/automatismes/probabilites.tex", "layout": "by_level", "level_home": "2nde", "subject": "maths", "domain": "automatismes", "theme": "probabilites"},
    {"relpath": "2nde/maths/automatismes/proportions-pourcentages.tex", "layout": "by_level", "level_home": "2nde", "subject": "maths", "domain": "automatismes", "theme": "proportions-pourcentages"},
    {"relpath": "1ere/maths/second-degre.tex", "layout": "by_level", "level_home": "1ere", "subject": "maths", "domain": "", "theme": "second-degre"},
    {"relpath": "Terminale/maths-complementaires/suites.tex", "layout": "by_level", "level_home": "Terminale", "subject": "maths-complementaires", "domain": "", "theme": "suites"},
    {"relpath": "3eme/histoire/divers.tex", "layout": "by_level", "level_home": "3eme", "subject": "histoire", "domain": "", "theme": "divers"},
    {"relpath": "2nde/snt/python.tex", "layout": "by_level", "level_home": "2nde", "subject": "snt", "domain": "", "theme": "python"},
]


def test_suggest_target_matches_existing_bank_files() -> None:
    s1 = mathalea_classifier.suggest_target(
        {
            "ref": "2A-N2-2",
            "titre": "Effectuer un calcul complexe avec des fractions",
            "theme_code": "2A-N2",
            "theme_label": "Effectuer des opérations entre des fractions simples",
            "bank_level": "2nde",
        },
        SAMPLE_FILES,
    )
    assert s1["matched"] is True
    assert s1["relpath"] == "2nde/maths/automatismes/calcul-numerique.tex"

    s2 = mathalea_classifier.suggest_target(
        {
            "ref": "2A-E3-2",
            "titre": "Calculer un taux d'évolution entre deux grandeurs",
            "theme_code": "2A-E3",
            "theme_label": "Calculer un taux d'évolution, l'exprimer en pourcentage",
            "bank_level": "2nde",
        },
        SAMPLE_FILES,
    )
    assert s2["matched"] is True
    assert s2["relpath"] == "2nde/maths/automatismes/evolutions-variations.tex"

    s3 = mathalea_classifier.suggest_target(
        {
            "ref": "2P20-flash3",
            "titre": "Lire une probabilité à partir d'un arbre",
            "theme_code": "2P20",
            "theme_label": "Calculer avec une probabilité conditionnelle",
            "bank_level": "2nde",
        },
        SAMPLE_FILES,
    )
    assert s3["matched"] is True
    assert s3["relpath"] == "2nde/maths/automatismes/probabilites.tex"

    s4 = mathalea_classifier.suggest_target(
        {
            "ref": "TS-S01",
            "titre": "Étudier une suite géométrique",
            "theme_code": "TS",
            "theme_label": "Suites numériques",
            "bank_level": "Terminale",
        },
        SAMPLE_FILES,
    )
    assert s4["matched"] is True
    assert s4["relpath"] == "Terminale/maths-complementaires/suites.tex"


def test_suggest_target_never_matches_non_math_files_and_reuses_skill() -> None:
    s = mathalea_classifier.suggest_target(
        {
            "ref": "2I10-1",
            "titre": "Comprendre une boucle Python",
            "theme_code": "2I1",
            "theme_label": "Algorithmique et Python",
            "bank_level": "2nde",
        },
        SAMPLE_FILES,
        existing_skills=["Lire une boucle Python simple", "Dériver un polynôme"],
    )
    assert s["matched"] is False
    assert s["relpath"] == ""
    assert s["subject"] == "maths"
    assert s["theme"] == "algorithmique"
    assert s["skill"] == "Lire une boucle Python simple"


def test_api_mathalea_suggest_and_save_into_existing_file_with_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank = tmp_path / "banque"
    auto_dir = bank / "2nde" / "maths" / "automatismes"
    auto_dir.mkdir(parents=True)
    target_tex = auto_dir / "calcul-numerique.tex"
    target_tex.write_text(
        "\\element{calcul-numerique}{\n"
        "  \\begin{question}{cn-01}\n"
        "    % skill: Calculer avec des fractions\n"
        "    $1+1=$\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{2}\n"
        "      \\wrongchoice{3}\n"
        "    \\end{choices}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("QCM_STUDIO_HOME", str(tmp_path))
    app = create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "_p")
    client = TestClient(app)
    client.headers.update({"X-AMC-Token": TOKEN})

    r_sug = client.post(
        "/api/banque/mathalea/suggerer",
        json={
            "ref": "2A-N2-2",
            "titre": "Calculer avec des fractions simples",
            "theme_code": "2A-N2",
            "theme_label": "Fractions",
            "bank_level": "2nde",
        },
    )
    assert r_sug.status_code == 200, r_sug.text
    sug = r_sug.json()
    assert sug["matched"] is True
    assert sug["relpath"] == "2nde/maths/automatismes/calcul-numerique.tex"
    assert sug["skill"] == "Calculer avec des fractions"

    raw_block = (
        "\\element{autre-nom}{\n"
        "  \\begin{question}{calcul-numerique-ma-2A-N2-2-1}\n"
        "    % origine: mathalea-coopmaths\n"
        "    % licence: CC-BY-SA-4.0\n"
        "    % niveaux: 2nde\n"
        "    Calculer $\\dfrac{1}{2}+\\dfrac{1}{3}$.\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{$\\dfrac{5}{6}$}\n"
        "      \\wrongchoice{$\\dfrac{2}{5}$}\n"
        "    \\end{choices}\n"
        "  \\end{question}}"
    )
    r_save = client.post(
        "/api/banque/mathalea/enregistrer",
        json={
            "level": "2nde",
            "subject": "maths",
            "theme": "autre-nom",
            "relpath": sug["relpath"],
            "skill": sug["skill"],
            "latex": raw_block,
        },
    )
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["relpath"] == "2nde/maths/automatismes/calcul-numerique.tex"
    saved_txt = target_tex.read_text(encoding="utf-8")
    assert "% skill: Calculer avec des fractions" in saved_txt
    assert r"\element{calcul-numerique}{" in saved_txt
