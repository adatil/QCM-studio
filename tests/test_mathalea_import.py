# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du navigateur et importateur MathALÉA (CoopMaths → QCM Studio)."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from core import mathalea_client, mathalea_import
from utils import linter
from web.app import create_app

TOKEN = "jeton-de-test-mathalea-0123456789"

SAMPLE_ALL_EX = {
    "2e": {
        "2F1": {
            "2F10-1": {
                "ref": "2F10-1",
                "uuid": "90998",
                "url": "2e/2F10-1.js",
                "titre": "Reconnaître une fonction affine",
                "tags": {"interactif": True, "amc": True, "amcType": "qcmMono"},
            },
            "2F10-2": {
                "ref": "2F10-2",
                "uuid": "abc12",
                "url": "2e/2F10-2.js",
                "titre": "Exercice non AMC",
                "tags": {"interactif": True, "amc": False},
            },
        }
    },
    "CAN": {
        "c3": {
            "c3C": {
                "canc3C01": {
                    "ref": "canc3C01",
                    "uuid": "385b7",
                    "url": "can/c3/canc3C01.js",
                    "titre": "Dix fois plus grand",
                    "tags": {"interactif": True, "amc": True, "amcType": "AMCNum"},
                }
            }
        }
    },
}

SAMPLE_THEMES = {
    "2F1": {"titre": "Généralités sur les fonctions"},
    "c3C": {"titre": "Calcul mental"},
}

SAMPLE_QCM_TEX = r"""
\element{1GenE111}{
  \begin{question}{1GenE111A10}\AMClabel{1GenE111A10}
    Soit $f(x)=-6x-7$. Est-elle affine ?
    \explain{Oui, $f(x)=ax+b$ avec $a=-6$.}
    \begin{reponseshoriz}[o]
      \bonne{Oui}
      \mauvaise{Non}
      \mauvaise{Je ne sais pas}
    \end{reponseshoriz}
  \end{question}
}
\element{1GenE111}{
  \begin{questionmult}{1GenE111A11}\AMClabel{1GenE111A11}
    Quelles fonctions sont affines ?
    \begin{reponses}
      \lastchoices
      \bonne{$f(x)=2x+1$}
      \mauvaise{$g(x)=x^2$}
    \end{reponses}
  \end{questionmult}
}
"""

SAMPLE_NUM_TEX = r"""
\element{canc3C01}{
  \begin{questionmultx}{canc3C01A10}\AMClabel{canc3C01A10}
    Quel est le nombre dix fois plus grand que $\num{200}$ ?
  \AMCnumericChoices{2000}{
      digits=4,
      decimals=0,
      sign=false,
      Tpoint={,},
      borderwidth=0pt,backgroundcol=lightgray,scoreexact=1
    }
  \end{questionmultx}
}
"""

SAMPLE_OPEN_TEX = r"""
\element{geo1}{
  \begin{question}{geo1A1}\AMClabel{geo1A1}
    Calculer l'aire d'un carré de côté $4\,\text{cm}$.\par
    \explain{$16\,\text{cm}^2$}
    \notation{2}[0][3]
  \end{question}
}
"""


def test_parse_and_search_catalog(tmp_path: Path) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if "allExercice.json" in str(request.url):
            return httpx.Response(200, json=SAMPLE_ALL_EX)
        return httpx.Response(200, json=SAMPLE_THEMES)

    cache = tmp_path / "mathalea_catalog.json"
    cat = mathalea_client.refresh_catalog(
        cache_path=cache, transport=httpx.MockTransport(_handler)
    )
    assert cat["count"] == 3
    assert cat["amc_supported_count"] == 2
    assert cache.is_file()

    loaded = mathalea_client.load_catalog(cache)
    assert loaded is not None

    res_amc = mathalea_client.search_catalog(loaded, amc_only=True)
    assert res_amc["total"] == 2
    assert {e["ref"] for e in res_amc["exercises"]} == {"2F10-1", "canc3C01"}

    res_2e = mathalea_client.search_catalog(loaded, level="2e", text="affine", amc_only=True)
    assert res_2e["total"] == 1
    assert res_2e["exercises"][0]["theme_label"] == "Généralités sur les fonctions"
    assert res_2e["exercises"][0]["bank_level"] == "2nde"

    res_all = mathalea_client.search_catalog(loaded, amc_only=False)
    assert res_all["total"] == 3


def test_convert_amc_tex_qcm_num_open_and_lint(tmp_path: Path) -> None:
    combined = SAMPLE_QCM_TEX + "\n" + SAMPLE_NUM_TEX + "\n" + SAMPLE_OPEN_TEX
    cards = mathalea_import.convert_amc_tex(
        combined,
        theme="fonctions-affines",
        ref="2F10-1",
        levels=["2nde"],
        existing_ids={"fonctions-affines-ma-2F10-1-1"},
    )
    assert len(cards) == 4
    assert all(c["valid"] for c in cards)
    assert cards[0]["id"] == "fonctions-affines-ma-2F10-1-2"
    assert cards[0]["format"] == "qcm"
    assert "affine" in cards[0]["statement"].lower()
    assert cards[0]["choices"] == [
        {"text": "Oui", "correct": True},
        {"text": "Non", "correct": False},
        {"text": "Je ne sais pas", "correct": False},
    ]
    assert r"\begin{choiceshoriz}[o]" in cards[0]["latex"]
    assert r"\correctchoice{Oui}" in cards[0]["latex"]
    assert r"\wrongchoice{Non}" in cards[0]["latex"]
    assert r"\explain" not in cards[0]["latex"]
    assert r"\AMClabel" not in cards[0]["latex"]
    assert "% origine: mathalea-coopmaths" in cards[0]["latex"]
    assert "% licence: CC-BY-SA-4.0" in cards[0]["latex"]

    assert r"\begin{questionmult}" in cards[1]["latex"]
    assert r"\lastchoices" not in cards[1]["latex"]

    assert cards[2]["format"] == "short"
    assert cards[2]["short_answer"] == "2000"
    assert r"\reponsecourte{2000}" in cards[2]["latex"]
    assert "200" in cards[2]["latex"] and r"\num" not in cards[2]["latex"]

    assert cards[3]["format"] == "short"
    assert r"\reponsecourte{" in cards[3]["latex"]

    tex_file = tmp_path / "fonctions-affines.tex"
    tex_file.write_text("\n\n".join(c["latex"] for c in cards) + "\n", encoding="utf-8")
    errors, _warnings, _qids = linter.check_file(str(tex_file))
    assert errors == []


def test_decode_and_parse_referentiel2022fr() -> None:
    sample_tree = {
        "1e": {
            "1A": {
                "1A-A01-1": {
                    "id": "1A-A01-1",
                    "uuid": "5df06",
                    "titre": "Calculer\xa0une fraction",
                    "features": {
                        "amc": {"isActive": False, "type": ""},
                        "qcm": {"isActive": True, "type": ""},
                        "pasUniquementQcm": {"isActive": True, "type": ""},
                        "aleatoire": {"isActive": True, "type": ""},
                    },
                }
            }
        },
        "Terminale": {
            "Terminale Spé": {
                "TSA1": {
                    "id": "TSA1",
                    "uuid": "ab123",
                    "titre": "Suites",
                    "features": {
                        "amc": {"isActive": True, "type": "AMCNum"},
                        "qcm": {"isActive": False, "type": ""},
                        "aleatoire": {"isActive": False, "type": ""},
                    },
                }
            }
        },
    }
    import json

    raw_js = "var e=JSON.parse(`" + json.dumps(sample_tree).replace("\xa0", r"\xA0") + "`);export{e as default};"
    decoded = mathalea_client._decode_referentiel_js(raw_js)
    items = mathalea_client.parse_referentiel(decoded, {"1A": {"titre": "Automatismes"}})
    assert len(items) == 2
    by_ref = {it["ref"]: it for it in items}
    assert by_ref["1A-A01-1"]["supported"] is True
    assert by_ref["1A-A01-1"]["qcm_mode_s3"] is True
    assert by_ref["1A-A01-1"]["aleatoire"] is True
    assert by_ref["1A-A01-1"]["amc_type"] == "qcmMono"
    assert by_ref["1A-A01-1"]["theme_label"] == "Automatismes"
    assert by_ref["1A-A01-1"]["bank_level"] == "1ere"
    assert by_ref["TSA1"]["bank_level"] == "Terminale"
    assert by_ref["TSA1"]["amc_type"] == "AMCNum"
    assert by_ref["TSA1"]["qcm_mode_s3"] is False
    assert by_ref["TSA1"]["aleatoire"] is False


def test_amcopen_extracts_highlighted_conclusion_and_strips_par() -> None:
    tex = r"""
\element{2AE32}{
  \begin{question}{2AE32A10}\AMClabel{2AE32A10}
    Une grandeur passe de $700$ à $910$.
    Quel est le taux d'évolution ?\par
    \explain{Le taux $t$ est donné par : $t = \dfrac{910 - 700}{700} = 0,3$.
    Le taux d'évolution est donc {\bfseries \color[HTML]{F15929}une augmentation de $30\ \%$}.}
    \notation{3}[false][true]
  \end{question}
}
"""
    cards = mathalea_import.convert_amc_tex(tex, theme="taux-evolution", ref="2A-E3-2")
    assert len(cards) == 1
    assert cards[0]["valid"] is True
    assert not cards[0]["statement"].endswith(r"\par")
    assert cards[0]["short_answer"].replace(r"\ ", " ") == "une augmentation de 30 %"
    assert r"\reponsecourte{une augmentation de 30" in cards[0]["latex"]


def test_decode_amc_numeric_fractions_and_decimals() -> None:
    cases = [
        ("5.27", r"digits=3, decimals=2, Tpoint={\vspace{0.5cm} \vrule height 0.4pt width 5.5cm }", r"$\dfrac{5}{27}$", "5/27"),
        ("3.1", r"digits=3, decimals=2, Tpoint={\vrule height 0.4pt}", r"$\dfrac{3}{10}$", "3/10"),
        ("5.03", r"digits=3, decimals=2, Tpoint={\vrule height 0.4pt}", r"$\dfrac{5}{3}$", "5/3"),
        ("-5.03", r"digits=3, decimals=2, Tpoint={\vrule height 0.4pt}", r"$-\dfrac{5}{3}$", "-5/3"),
        ("12.5", r"digits=3, decimals=1, Tpoint={,}", "12,5", "12,5"),
        ("2000", r"digits=4, decimals=0, Tpoint={,}", "2000", "2000"),
    ]
    for raw_val, opts, expected_tex, expected_plain in cases:
        tex = (
            "\\element{g}{\n"
            "  \\begin{questionmultx}{q1}\n"
            "    Calculer.\n"
            f"    \\AMCnumericChoices{{{raw_val}}}{{{opts}}}\n"
            "  \\end{questionmultx}\n"
            "}"
        )
        cards = mathalea_import.convert_amc_tex(tex, theme="g", ref="2A-N2-2")
        assert len(cards) == 1
        assert cards[0]["valid"] is True
        assert f"\\reponsecourte{{{expected_tex}}}" in cards[0]["latex"]
        assert cards[0]["short_answer"] == expected_plain


def test_convert_amc_tex_rejects_forbidden_commands() -> None:
    bad = r"\element{x}{\begin{question}{q1}\write18{id}\begin{choices}\correctchoice{a}\end{choices}\end{question}}"
    cards = mathalea_import.convert_amc_tex(bad, theme="x", ref="bad")
    assert len(cards) == 1
    assert cards[0]["valid"] is False
    assert "interdite" in cards[0]["error"].lower()


def _make_app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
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
    app = create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=True, preview_dir=tmp_path / "_p")
    client = TestClient(app)
    client.headers.update({"X-AMC-Token": TOKEN})
    return client, bank


def test_api_mathalea_catalog_offline_generate_and_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, bank = _make_app_client(tmp_path, monkeypatch)

    # Catalogue initialement absent
    r0 = client.get("/api/banque/mathalea/catalogue")
    assert r0.status_code == 200
    assert r0.json()["loaded"] is False

    # Remplissage via refresh_catalog avec MockTransport
    def _handler(request: httpx.Request) -> httpx.Response:
        if "allExercice.json" in str(request.url):
            return httpx.Response(200, json=SAMPLE_ALL_EX)
        return httpx.Response(200, json=SAMPLE_THEMES)

    mathalea_client.refresh_catalog(transport=httpx.MockTransport(_handler))
    r1 = client.get("/api/banque/mathalea/catalogue?level=2e")
    assert r1.status_code == 200
    assert r1.json()["loaded"] is True
    assert r1.json()["total"] == 1

    # Verrou RGPD local-only : bloque l'actualisation et la génération distante, mais autorise raw_tex
    client.app.state.privacy_state.lock_local_only()
    assert client.post("/api/banque/mathalea/catalogue/actualiser").status_code == 403
    r_blocked = client.post(
        "/api/banque/mathalea/generer",
        json={
            "uuid": "90998",
            "ref": "2F10-1",
            "level": "2nde",
            "subject": "maths",
            "theme": "fonctions-affines",
            "count": 2,
            "validate_latex": False,
        },
    )
    assert r_blocked.status_code == 403

    # Mode hors-ligne via raw_tex (sans appel pdflatex dans le test unitaire)
    r_gen = client.post(
        "/api/banque/mathalea/generer",
        json={
            "ref": "2F10-1",
            "level": "2nde",
            "subject": "maths",
            "theme": "fonctions-affines",
            "count": 2,
            "validate_latex": False,
            "raw_tex": SAMPLE_QCM_TEX,
        },
    )
    assert r_gen.status_code == 202
    job_id = r_gen.json()["job_id"]

    job = None
    for _ in range(50):
        job = client.app.state.job_manager.get(job_id)
        if job and job.is_finished:
            break
        time.sleep(0.05)
    assert job is not None and job.status == "done"
    cards = job.result["cards"]
    assert len(cards) == 2
    assert all(c["valid"] for c in cards)

    # Enregistrement dans la banque active
    r_save = client.post(
        "/api/banque/mathalea/enregistrer",
        json={
            "level": "2nde",
            "subject": "maths",
            "theme": "fonctions-affines",
            "latex": cards[0]["latex"],
        },
    )
    assert r_save.status_code == 200, r_save.text
    assert (bank / "2nde" / "maths" / "fonctions-affines.tex").is_file()

    r_search = client.get("/api/banque/questions?theme=fonctions-affines")
    assert r_search.status_code == 200
    assert len(r_search.json()["questions"]) == 1


def test_save_mathalea_card_rewrites_element_theme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, bank = _make_app_client(tmp_path, monkeypatch)
    # Fichier existant dans un sous-dossier de domaine
    dom_dir = bank / "2nde" / "maths" / "automatismes"
    dom_dir.mkdir(parents=True)
    target_tex = dom_dir / "calcul-numerique.tex"
    target_tex.write_text(
        "\\element{calcul-numerique}{\n"
        "  \\begin{question}{cn-01}\n"
        "    $2+2=$\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{4}\n"
        "      \\wrongchoice{5}\n"
        "    \\end{choices}\n"
        "  \\end{question}}\n",
        encoding="utf-8",
    )

    mismatched_latex = (
        "\\element{second-degre}{\n"
        "  \\begin{question}{second-degre-ma-1A-A01-1-1}\n"
        "    % origine: mathalea-coopmaths\n"
        "    % licence: CC-BY-SA-4.0\n"
        "    % niveaux: 2nde\n"
        "    Calculer $3+4$.\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{7}\n"
        "      \\wrongchoice{8}\n"
        "    \\end{choices}\n"
        "  \\end{question}}"
    )
    res = client.post(
        "/api/banque/mathalea/enregistrer",
        json={
            "level": "2nde",
            "subject": "maths",
            "theme": "calcul-numerique",
            "latex": mismatched_latex,
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["relpath"] == "2nde/maths/automatismes/calcul-numerique.tex"
    content = target_tex.read_text(encoding="utf-8")
    assert r"\element{calcul-numerique}{" in content
    assert r"\element{second-degre}{" not in content


def test_mathalea_creates_missing_level_and_subject_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, bank = _make_app_client(tmp_path, monkeypatch)
    assert not (bank / "4eme").exists()

    r_gen = client.post(
        "/api/banque/mathalea/generer",
        json={
            "ref": "4C1",
            "level": "4eme",
            "subject": "maths",
            "theme": "calcul-4e-2026",
            "count": 2,
            "validate_latex": False,
            "raw_tex": SAMPLE_QCM_TEX,
        },
    )
    assert r_gen.status_code == 202, r_gen.text
    job_id = r_gen.json()["job_id"]
    job = None
    for _ in range(50):
        job = client.app.state.job_manager.get(job_id)
        if job and job.is_finished:
            break
        time.sleep(0.05)
    assert job is not None and job.status == "done"
    cards = job.result["cards"]
    assert len(cards) == 2

    r_save = client.post(
        "/api/banque/mathalea/enregistrer",
        json={
            "level": "4eme",
            "subject": "maths",
            "theme": "calcul-4e-2026",
            "latex": cards[0]["latex"],
        },
    )
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["relpath"] == "4eme/maths/calcul-4e-2026-ma.tex"
    assert (bank / "4eme" / "maths" / "calcul-4e-2026-ma.tex").is_file()


# --------------------------------------------------------------------------- correctifs d'audit


def _open_tex(explain: str) -> str:
    return (
        "\\element{g}{\n"
        "  \\begin{question}{q1}\n"
        "    Donner la réponse.\\par\n"
        f"    {explain}\n"
        "    \\notation{2}[0][3]\n"
        "  \\end{question}\n"
        "}"
    )


def test_amcopen_answer_special_chars_are_escaped(tmp_path: Path) -> None:
    tex = _open_tex(r"\explain{Donc {\bfseries \color[HTML]{F15929}x_1 vaut 50 \% & plus #2 ~ {a} ^ \textbackslash}.}")
    cards = mathalea_import.convert_amc_tex(tex, theme="reponses-libres", ref="2N1")
    assert len(cards) == 1 and cards[0]["valid"] is True
    latex = cards[0]["latex"]
    body = latex.split("\\reponsecourte{", 1)[1].rsplit("\n  \\end{question}", 1)[0]
    for ch in "_%&#":
        assert not re.search(rf"(?<!\\){re.escape(ch)}", body), ch
    assert r"\_" in body and r"\&" in body and r"\#" in body
    # Pas de commentaire LaTeX parasite qui avalerait l'accolade fermante.
    assert "%" not in body.replace(r"\%", "")
    tex_file = tmp_path / "reponses-libres.tex"
    tex_file.write_text(latex + "\n", encoding="utf-8")
    errors, _warnings, _qids = linter.check_file(str(tex_file))
    assert errors == []


def test_escape_answer_handles_every_special_char() -> None:
    out = mathalea_import._escape_answer("a%b&c#d_e^f{g}h~i\\j`k")
    for raw, esc in (("%", r"\%"), ("&", r"\&"), ("#", r"\#"), ("_", r"\_"), ("{", r"\{"), ("}", r"\}")):
        assert esc in out, raw
    assert r"\textasciicircum{}" in out and r"\textasciitilde{}" in out
    assert r"\textbackslash{}" in out and r"\textasciigrave{}" in out
    assert mathalea_import._escape_answer(r"30\ %") == r"30 \%"


def test_amcopen_without_answer_requires_teacher_review() -> None:
    cards = mathalea_import.convert_amc_tex(_open_tex(""), theme="g-ouvert", ref="2N1")
    assert len(cards) == 1
    card = cards[0]
    assert card["valid"] is False
    assert card["needs_answer"] is True
    assert "Éditer" in card["error"]
    assert card["short_answer"] == mathalea_import.AMCOPEN_PLACEHOLDER
    assert r"\reponsecourte{Réponse attendue}" in card["latex"]  # LaTeX conservé pour « ✎ Éditer »


@pytest.mark.parametrize(
    "payload",
    [
        r"\inp\num{ut}{secret}",  # \input reconstitué après dépliage de \num
        r"\newcommand{\x}{y}",
        r"\renewcommand{\x}{y}",
        r"\providecommand{\x}{y}",
        r"\includegraphics{/etc/passwd}",
        r"\lstinputlisting{/etc/passwd}",
        r"\codeSNT{x}",
        r"^^5cinput{x}",
    ],
)
def test_forbidden_commands_checked_after_transformations(payload: str) -> None:
    tex = (
        "\\element{x}{\\begin{question}{q1}" + payload
        + "\\begin{reponses}\\bonne{a}\\mauvaise{b}\\end{reponses}\\end{question}}"
    )
    cards = mathalea_import.convert_amc_tex(tex, theme="x", ref="bad")
    assert len(cards) == 1
    assert cards[0]["valid"] is False
    assert "interdite" in cards[0]["error"].lower()
    assert cards[0]["latex"] == ""


def test_forbidden_regex_covers_ai_service_list() -> None:
    from core import ai_service

    for cmd in ("newcommand", "renewcommand", "providecommand", "lstinputlisting", "includegraphics",
                "codeSNT", "snippetpath", "input", "write", "def", "usepackage"):
        sample = f"\\{cmd}{{x}}"
        assert ai_service.forbidden_tex_reason(sample), cmd
        assert mathalea_import.forbidden_reason(sample), cmd
    assert mathalea_import.forbidden_reason("^^41") is not None
    assert mathalea_import.forbidden_reason(r"$x^{2}$ et $y^2$") is None


@pytest.mark.parametrize("bad_ref", ["2F10\n\\input{x}", "a b", "x" * 61, "../etc"])
def test_convert_rejects_invalid_ref(bad_ref: str) -> None:
    if bad_ref == "../etc":
        # « . » et « - » sont autorisés par la grammaire CoopMaths ; « / » non.
        bad_ref = "../etc/passwd"
    with pytest.raises(ValueError):
        mathalea_import.convert_amc_tex(SAMPLE_QCM_TEX, theme="t", ref=bad_ref)


def test_malformed_element_does_not_stop_parsing() -> None:
    tex = "\\element{broken\n" + SAMPLE_QCM_TEX
    cards = mathalea_import.convert_amc_tex(tex, theme="fonctions", ref="2F10-1")
    assert len(cards) >= 1
    assert any(c["valid"] and c["format"] == "qcm" for c in cards)


def test_qcm_without_correct_choice_is_rejected() -> None:
    tex = r"\element{x}{\begin{question}{q1}Quel ?\begin{reponses}\mauvaise{a}\mauvaise{b}\end{reponses}\end{question}}"
    cards = mathalea_import.convert_amc_tex(tex, theme="x", ref="r1")
    assert cards[0]["valid"] is False
    assert "correctchoice" in cards[0]["error"]


def test_base_exposant_labels_only_removed_near_fields() -> None:
    tex = (
        "\\element{p}{\n"
        "  \\begin{questionmultx}{q1}\n"
        "    Écrire sous la forme d'une puissance (la Base doit être un entier positif) : $2^3\\times 2^4$.\n"
        "    \\begin{multicols}{2}\n"
        "    Base\n"
        "    \\AMCnumericChoices{2}{digits=1,decimals=0,sign=false}\n"
        "    Exposant\n"
        "    \\AMCnumericChoices{7}{digits=1,decimals=0,sign=false}\n"
        "    \\end{multicols}\n"
        "  \\end{questionmultx}\n"
        "}"
    )
    cards = mathalea_import.convert_amc_tex(tex, theme="puissances", ref="4C33-1")
    assert cards[0]["valid"] is True, cards[0]["error"]
    assert r"\reponsecourte{$2^{7}$}" in cards[0]["latex"]
    assert "la Base doit être" in cards[0]["latex"]
    stem = cards[0]["latex"].split("la Base doit être", 1)[1]
    assert "Base" not in stem and "Exposant" not in stem


def test_non_numeric_amc_value_is_rejected() -> None:
    tex = "\\element{g}{\\begin{questionmultx}{q1}Calculer.\\AMCnumericChoices{a_b%}{digits=1}\\end{questionmultx}}"
    cards = mathalea_import.convert_amc_tex(tex, theme="g", ref="r1")
    assert cards[0]["valid"] is False


def test_next_qid_is_bounded_and_never_dyn() -> None:
    used: set[str] = set()
    long_theme = "t" * 110
    qid, _ = mathalea_import._next_qid(long_theme, "x" * 40, 123456, used)
    assert len(qid) <= 120
    assert qid.endswith("-123456")
    qid2, _ = mathalea_import._next_qid("dyn-calcul", "r1", 1, used)
    assert not qid2.lower().startswith("dyn-")
    cards = mathalea_import.convert_amc_tex(SAMPLE_QCM_TEX, theme="a" * 100, ref="r" * 60)
    assert all(len(c["id"]) <= 120 for c in cards)
    assert all(c["valid"] for c in cards)


def test_generate_request_validates_latex_by_default() -> None:
    from web.routers.bank import MathaleaGenerateRequest

    req = MathaleaGenerateRequest(level="2nde", subject="maths", theme="t")
    assert req.validate_latex is True


@pytest.mark.parametrize(
    "extra",
    [
        {"ref": "2F10\n% injecte", "raw_tex": SAMPLE_QCM_TEX},
        {"ref": "2F10-1", "uuid": "bad uuid!", "raw_tex": SAMPLE_QCM_TEX},
        {"ref": "2F10-1", "uuid": "90998", "seed": "a b"},
        {"ref": "2F10-1", "uuid": "../x"},
    ],
)
def test_api_generate_rejects_invalid_ref_uuid_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: dict
) -> None:
    client, _bank = _make_app_client(tmp_path, monkeypatch)
    payload = {"level": "2nde", "subject": "maths", "theme": "t", "count": 1, "validate_latex": False}
    payload.update(extra)
    res = client.post("/api/banque/mathalea/generer", json=payload)
    assert res.status_code == 400, res.text


def test_is_allowed_request_url() -> None:
    allowed = mathalea_client.is_allowed_request_url
    assert allowed("https://coopmaths.fr/alea/?uuid=1")
    assert allowed("https://www.coopmaths.fr/x.js")
    assert allowed("data:image/png;base64,AAAA")
    assert not allowed("http://coopmaths.fr/")  # pas de HTTP en clair
    assert not allowed("https://coopmaths.fr.evil.com/")
    assert not allowed("https://evilcoopmaths.fr/")
    assert not allowed("https://www.google-analytics.com/collect")
    assert not allowed("https://plausible.io/api/event")


class _FakeRoute:
    def __init__(self, url: str) -> None:
        self.request = type("Req", (), {"url": url})()
        self.outcome = ""

    def continue_(self) -> None:
        self.outcome = "continue"

    def abort(self) -> None:
        self.outcome = "abort"


class _FakePage:
    def __init__(self, state: dict) -> None:
        self.state = state

    def route(self, pattern: str, handler) -> None:
        self.state["route"] = (pattern, handler)

    def goto(self, url: str, **_kw) -> None:
        self.state["url"] = url

    def evaluate(self, js: str):
        self.state["evals"] = self.state.get("evals", 0) + 1
        if "sort" in js:
            return SAMPLE_QCM_TEX
        return self.state.get("ready", True)

    def wait_for_timeout(self, _ms: int) -> None:
        self.state["waits"] = self.state.get("waits", 0) + 1


class _FakeBrowser:
    def __init__(self, state: dict) -> None:
        self.state = state

    def new_page(self, **_kw) -> _FakePage:
        return _FakePage(self.state)

    def close(self) -> None:
        self.state["closed"] = True


def _install_fake_playwright(monkeypatch: pytest.MonkeyPatch, state: dict, *, fail_exe: bool = False) -> None:
    import types
    from contextlib import contextmanager

    class _Chromium:
        def launch(self, **kw):
            state.setdefault("launches", []).append(kw)
            if fail_exe and "executable_path" in kw:
                raise OSError("binaire système incompatible")
            return _FakeBrowser(state)

    @contextmanager
    def sync_playwright():
        yield types.SimpleNamespace(chromium=_Chromium())

    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = sync_playwright
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", mod)


def test_fetch_amc_latex_blocks_third_party_and_falls_back_to_bundled_chromium(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state: dict = {}
    _install_fake_playwright(monkeypatch, state, fail_exe=True)
    monkeypatch.setattr(mathalea_client, "_find_browser_executable", lambda: "/usr/bin/chromium-casse")
    tex = mathalea_client.fetch_amc_latex("90998", "2F10-1", count=2, seed="ab12")
    assert r"\element{" in tex
    assert [("executable_path" in kw) for kw in state["launches"]] == [True, False]
    pattern, handler = state["route"]
    assert pattern == "**/*"
    ok_route, bad_route = _FakeRoute("https://coopmaths.fr/alea/assets/x.js"), _FakeRoute("https://analytics.example/t")
    handler(ok_route)
    handler(bad_route)
    assert ok_route.outcome == "continue" and bad_route.outcome == "abort"
    assert state["closed"] is True


def test_fetch_amc_latex_stops_quickly_when_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    state: dict = {"ready": False}
    _install_fake_playwright(monkeypatch, state)
    monkeypatch.setattr(mathalea_client, "_find_browser_executable", lambda: None)
    ticks = {"n": 0}

    def _cancelled() -> bool:
        ticks["n"] += 1
        return ticks["n"] > 3

    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="annulé"):
        mathalea_client.fetch_amc_latex("90998", "2F10-1", is_cancelled=_cancelled, timeout_ms=60000)
    assert time.monotonic() - t0 < 5
    assert state["closed"] is True


def test_refresh_catalog_tolerates_invalid_themes_json(tmp_path: Path) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if "allExercice.json" in str(request.url):
            return httpx.Response(200, json=SAMPLE_ALL_EX)
        if "levelsThemesList" in str(request.url):
            return httpx.Response(200, content=b"<html>pas du JSON</html>")
        return httpx.Response(404)

    cat = mathalea_client.refresh_catalog(tmp_path / "c.json", transport=httpx.MockTransport(_handler))
    assert cat["count"] >= 1

    def _handler_list(request: httpx.Request) -> httpx.Response:
        if "allExercice.json" in str(request.url):
            return httpx.Response(200, json=SAMPLE_ALL_EX)
        if "levelsThemesList" in str(request.url):
            return httpx.Response(200, json=["pas", "un", "objet"])
        return httpx.Response(404)

    cat2 = mathalea_client.refresh_catalog(tmp_path / "c2.json", transport=httpx.MockTransport(_handler_list))
    assert cat2["count"] >= 1


def test_generate_job_returns_cancelled_when_fetch_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from web.services import mathalea_service

    (tmp_path / "banque" / "2nde" / "maths").mkdir(parents=True)
    monkeypatch.setenv("QCM_STUDIO_HOME", str(tmp_path))

    class _Reporter:
        def __init__(self) -> None:
            self.cancel = False

        def update(self, *_a) -> None:
            pass

        def cancelled(self) -> bool:
            return self.cancel

    rep = _Reporter()
    seen: dict = {}

    def _fake_fetch(*_a, is_cancelled=None, **_kw):
        seen["cb"] = is_cancelled
        rep.cancel = True
        raise RuntimeError("Import annulé.")

    monkeypatch.setattr(mathalea_client, "fetch_amc_latex", _fake_fetch)
    monkeypatch.setattr(mathalea_client, "load_catalog", lambda *a, **k: None)
    res = mathalea_service.generate_mathalea_job(
        rep, tmp_path, None, uuid="90998", ref="2F10-1", level="2nde", subject="maths", theme="t",
        validate_latex=False,
    )
    assert res["ok"] is False and res["errors"] == ["Import annulé."]
    assert seen["cb"] == rep.cancelled


def test_dependent_subquestion_from_enumerate_is_flagged() -> None:
    dependent_tex = r"""
\element{ma}{
  \begin{question}{2I118A10}
    Une entreprise compte $120$ salariés répartis en techniciens et employés.
    \begin{enumerate}[label=\textbf{\alph*)}]
      \item Calculer la proportion des techniciens parmi les salariés.
      \item La proportion des techniciens parmi les salariés est égale à $\dfrac{3}{4}$. Calculer la proportion des employés parmi les salariés, sous forme d'un pourcentage.
    \end{enumerate}
    \begin{reponseshoriz}
      \bonne{$25\,\%$}
      \mauvaise{$75\,\%$}
      \mauvaise{$34\,\%$}
    \end{reponseshoriz}
  \end{question}
}
\element{ma}{
  \begin{question}{2I118A11}
    La proportion des techniciens parmi les salariés est égale à $\dfrac{3}{4}$. Calculer la proportion des employés parmi les salariés, sous forme d'un pourcentage.
    \begin{reponseshoriz}
      \bonne{$25\,\%$}
      \mauvaise{$75\,\%$}
      \mauvaise{$34\,\%$}
    \end{reponseshoriz}
  \end{question}
}
"""
    cards = mathalea_import.convert_amc_tex(dependent_tex, theme="proportions-pourcentages", ref="2I11-8")
    assert len(cards) == 2
    assert cards[0]["valid"] is False
    assert cards[0]["needs_answer"] is True
    assert cards[0]["latex"]
    assert "sous-questions" in cards[0]["error"]

    assert cards[1]["valid"] is False
    assert cards[1]["needs_answer"] is True
    assert cards[1]["latex"]
    assert "dépendante" in cards[1]["error"]

    independent_tex = r"""
\element{ma}{
  \begin{question}{Q1}
    Calculer $2 + 3$.
    \begin{reponses}
      \bonne{$5$}
      \mauvaise{$6$}
    \end{reponses}
  \end{question}
}
\element{ma}{
  \begin{question}{Q2}
    Calculer $4 \times 5$.
    \begin{reponses}
      \bonne{$20$}
      \mauvaise{$9$}
    \end{reponses}
  \end{question}
}
"""
    ind_cards = mathalea_import.convert_amc_tex(independent_tex, theme="calcul-mental", ref="2N10-1")
    assert len(ind_cards) == 2
    assert ind_cards[0]["valid"] is True
    assert ind_cards[1]["valid"] is True


def test_2f21_6_enonce_wrapper_preamble_and_tikz_amcopen(tmp_path: Path) -> None:
    tex = r"""
\element{2F216S123}{Dresser le tableau de variations de la fonction $u$ définie sur $[-1\,;\,1]$ par : $u(x)=-3-3x$.

\begin{question}{2F216S123/A-10}\AMClabel{2F216S123/A-10}
    \par
    \explain{Comme $a=-3<0$, la fonction $u$ est strictement décroissante.
\begin{tikzpicture}[baseline, scale=0.75]
    \tkzTabInit[lgt=3]{ $x$ / 2, $u(x)$ / 3}{ $-1$, $1$}
    \tkzTabVar{ +/${\color[HTML]{F15929}\boldsymbol{0}}$, -/${\color[HTML]{F15929}\boldsymbol{-6}}$}
\end{tikzpicture}}
    \notation{3}[false][true]
  \end{question}
}
\element{2F216S123}{
  \begin{question}{2F216S123/A-21Enonce} \QuestionIndicative{}Déterminer le sens de variation de la fonction $h$ définie sur $\mathbb R$ par : $h(x)=-3-8x$.
 \end{question}
\def\AMCbeginQuestion#1#2{}\AMCquestionNumberfalse
\begin{question}{2F216S123/A-11}\AMClabel{2F216S123/A-11}
    Déterminer le sens de variation de la fonction $h$ définie sur $\mathbb R$ par : $h(x)=-3-8x$.

    \begin{reponseshoriz}
      \bonne{$h$ est décroissante sur $\mathbb R$.}
      \mauvaise{$h$ est croissante sur $\mathbb R$.}
    \end{reponseshoriz}
  \end{question}
}
\element{2F216S123}{
  \begin{question}{2F216S123/A-22Enonce} \QuestionIndicative{}Déterminer le sens de variation de la fonction $f$ définie sur $\mathbb R$ par : $f(x)=\dfrac{-2+10x}{3}$.
 \end{question}
\def\AMCbeginQuestion#1#2{}\AMCquestionNumberfalse
\begin{question}{2F216S123/A-12}\AMClabel{2F216S123/A-12}
    Déterminer le sens de variation de la fonction $f$ définie sur $\mathbb R$ par : $f(x)=\dfrac{-2+10x}{3}$.

    \begin{reponseshoriz}
      \bonne{$f$ est croissante sur $\mathbb R$.}
      \mauvaise{$f$ est décroissante sur $\mathbb R$.}
    \end{reponseshoriz}
  \end{question}
}
"""
    cards = mathalea_import.convert_amc_tex(tex, theme="evolutions-variations", ref="2F21-6")
    assert len(cards) == 3

    c0 = cards[0]
    assert c0["format"] == "short"
    assert c0["statement"].startswith("Dresser le tableau de variations")
    assert c0["valid"] is False
    assert c0["needs_answer"] is True
    assert c0["short_answer"] == mathalea_import.AMCOPEN_PLACEHOLDER
    assert "Éditer" in c0["error"]
    assert c0["latex"] and "Dresser le tableau de variations" in c0["latex"]

    for qcard in cards[1:]:
        assert qcard["valid"] is True, qcard["error"]
        assert qcard["format"] == "qcm"
        assert qcard["statement"].count("Déterminer le sens de variation") == 1
        assert len(qcard["choices"]) == 2
        assert r"\QuestionIndicative" not in qcard["latex"]
        assert r"\AMCbeginQuestion" not in qcard["latex"]

    tex_file = tmp_path / "evolutions-variations.tex"
    tex_file.write_text("\n\n".join(c["latex"] for c in cards[1:]) + "\n", encoding="utf-8")
    errors, _warnings, _qids = linter.check_file(str(tex_file))
    assert errors == []


def test_enonce_wrapper_prepends_distinct_context() -> None:
    tex = r"""
\element{ma}{
  \begin{question}{qEnonce} \QuestionIndicative{}Soit $f$ la fonction définie sur $\mathbb R$ par $f(x)=2x+1$.
  \end{question}
\def\AMCbeginQuestion#1#2{}\AMCquestionNumberfalse
\begin{question}{q1}
    Calculer $f(3)$.
    \begin{reponses}
      \bonne{$7$}
      \mauvaise{$6$}
    \end{reponses}
  \end{question}
}
"""
    cards = mathalea_import.convert_amc_tex(tex, theme="fonctions", ref="2F10-1")
    assert len(cards) == 1
    assert cards[0]["valid"] is True
    assert "Soit f la fonction" in cards[0]["statement"]
    assert "Calculer f(3)" in cards[0]["statement"]
    assert "Soit $f$ la fonction" in cards[0]["latex"]
    assert "Calculer $f(3)$" in cards[0]["latex"]


def test_hybrid_multi_question_element_and_security_guards() -> None:
    hybrid_tex = r"""
\element{ma}{
  \begin{question}{qEnonce} \QuestionIndicative{}Voici un tableau.
  \end{question}
\def\AMCbeginQuestion#1#2{}\AMCquestionNumberfalse
\begin{questionmultx}{q1}
    Question A.
    \AMCnumericChoices{1}{digits=1,decimals=0,sign=false}
  \end{questionmultx}
\begin{questionmultx}{q2}
    Question B.
    \AMCnumericChoices{2}{digits=1,decimals=0,sign=false}
  \end{questionmultx}
}
"""
    cards = mathalea_import.convert_amc_tex(hybrid_tex, theme="fonctions", ref="2F11-1")
    assert len(cards) == 1
    assert cards[0]["valid"] is False
    assert "hybride" in cards[0]["error"].lower()

    isolated_indic = r"\element{ma}{\begin{question}{q1}\QuestionIndicative{}Seule.\end{question}}"
    c_ind = mathalea_import.convert_amc_tex(isolated_indic, theme="t", ref="r1")
    assert c_ind[0]["valid"] is False
    assert "interdite" in c_ind[0]["error"].lower()
    assert c_ind[0]["latex"] == ""

    evil_def = r"""
\element{ma}{
  \begin{question}{qEnonce}\QuestionIndicative{}Intro.\end{question}
  \def\evil{1}
  \begin{question}{q1}Q?\begin{reponses}\bonne{a}\mauvaise{b}\end{reponses}\end{question}
}
"""
    c_def = mathalea_import.convert_amc_tex(evil_def, theme="t", ref="r2")
    assert c_def[0]["valid"] is False
    assert "interdite" in c_def[0]["error"].lower()
    assert c_def[0]["latex"] == ""

    evil_input = r"""
\element{ma}{
  \begin{question}{qEnonce}\QuestionIndicative{}\input{secret}\end{question}
  \def\AMCbeginQuestion#1#2{}\AMCquestionNumberfalse
  \begin{question}{q1}Q?\begin{reponses}\bonne{a}\mauvaise{b}\end{reponses}\end{question}
}
"""
    c_inp = mathalea_import.convert_amc_tex(evil_input, theme="t", ref="r3")
    assert c_inp[0]["valid"] is False
    assert "interdite" in c_inp[0]["error"].lower()
    assert c_inp[0]["latex"] == ""
