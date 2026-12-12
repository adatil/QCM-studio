# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du modèle structuré ``core.question_model`` (Phase 7.1 : Question ↔ LaTeX)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.latex_engine import extract_all_elements, is_question_compatible
from core.question_model import (
    Choice,
    NotSimpleQuestionError,
    Question,
    QuestionModelError,
    escape_text,
    from_latex,
    markup_to_latex,
    render_latex,
    try_from_latex,
    validate_id,
    validate_theme,
)
from core.skills import extract_skill_tag
from core.studio_db import extract_diff_tag
from utils.linter import check_file


def _qcm(**kw) -> Question:
    base = dict(
        id="hg-rome-01",
        theme="hg-rome",
        qtype="qcm",
        stem="Qui a fondé Rome ?",
        choices=[Choice("Romulus", True), Choice("Jules César"), Choice("Auguste")],
    )
    base.update(kw)
    return Question(**base)


# --------------------------------------------------------------------------- échappement & balisage


def test_escape_text_covers_all_specials() -> None:
    out = escape_text("\\ { } ~ ^ & % $ # _ ` *")
    assert out == (
        r"\textbackslash{} \{ \} \textasciitilde{} \textasciicircum{} \& \% \$ \# \_ "
        r"\textasciigrave{} \textasteriskcentered{}"
    )


def test_markup_bold_italic_code_and_math_untouched() -> None:
    latex = markup_to_latex("**Gras** et *ital* puis `a_b` avec $x_1^2 + \\frac{1}{2}$ à 50 %")
    assert latex == (
        r"\textbf{Gras} et \textit{ital} puis \texttt{a\_b} avec $x_1^2 + \frac{1}{2}$ à 50 \%"
    )


def test_markup_lone_dollar_and_paragraphs() -> None:
    assert markup_to_latex("Prix : 5 $") == r"Prix : 5 \$"
    assert markup_to_latex("Un\n\nDeux", paragraphs=True) == "Un \\par\nDeux"
    assert markup_to_latex("Un\nDeux") == "Un Deux"


@pytest.mark.parametrize("formula", ["$\\input{/etc/passwd}$", "$\\write18{ls}$", "$\\def\\x{1}$", "${x$"])
def test_markup_rejects_dangerous_or_broken_math(formula: str) -> None:
    with pytest.raises(QuestionModelError):
        markup_to_latex(formula)


# --------------------------------------------------------------------------- validation


def test_validate_id_and_theme_rules() -> None:
    assert validate_id("maths-01") == "maths-01"
    for bad in ("maths_01", "", "a b", "dyn-truc", "x" * 121):
        with pytest.raises(QuestionModelError):
            validate_id(bad)
    assert validate_theme("nsi-web") == "nsi-web"
    for bad in ("nsi_web", "theme2", "../x", ""):
        with pytest.raises(QuestionModelError):
            validate_theme(bad)


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"stem": "  "}, "énoncé"),
        ({"choices": [Choice("A", True)]}, "deux choix"),
        ({"choices": [Choice("A", True), Choice("B", True)]}, "exactement une"),
        ({"qtype": "questionmult", "choices": [Choice("A"), Choice("B")]}, "au moins une"),
        ({"choices": [Choice("A", True), Choice(" ")]}, "vide"),
        ({"qtype": "short", "short_answers": []}, "réponse attendue"),
        ({"diff": 7}, "Difficulté"),
        ({"levels": ["2nde", "2NDE"]}, "double"),
        ({"skill": "a\nb"}, "Compétence"),
        ({"id": "a_b"}, "underscore"),
        ({"qtype": "vrai-faux"}, "Format"),
    ],
)
def test_question_errors(changes: dict, fragment: str) -> None:
    question = _qcm(**changes)
    if changes.get("qtype") == "short":
        question.choices = []
    errors = question.errors()
    assert errors and any(fragment.lower() in e.lower() for e in errors), errors
    with pytest.raises(QuestionModelError):
        question.to_latex()


# --------------------------------------------------------------------------- to_latex


def test_to_latex_follows_claude_md_layout() -> None:
    latex = _qcm(skill="Connaître Rome", levels=["2nde", "1ere"], diff=2).to_latex()
    lines = latex.split("\n")
    assert lines[0] == r"\element{hg-rome}{"
    assert lines[1].strip() == r"\begin{question}{hg-rome-01}"  # nouvelle ligne après \element
    assert "% origine: editeur" in latex
    assert "% skill: Connaître Rome" in latex
    assert "% niveaux: 2nde, 1ere" in latex
    assert "% diff: 2" in latex
    assert r"\correctchoice{Romulus}" in latex and r"\wrongchoice{Auguste}" in latex
    assert latex.endswith(r"\end{question}}")
    assert "clubsuit" not in latex
    # Les outils existants relisent correctement le bloc
    blocks = extract_all_elements(latex, "hg-rome")
    assert len(blocks) == 1
    assert extract_skill_tag(blocks[0]) == "Connaître Rome"
    assert extract_diff_tag(blocks[0]) == "2"
    assert is_question_compatible(blocks[0], "qcm")


def test_questionmult_has_no_clubsuit_and_short_answer_variants() -> None:
    mult = _qcm(qtype="questionmult", choices=[Choice("A", True), Choice("B", True), Choice("C")])
    latex = mult.to_latex()
    assert r"\begin{questionmult}{hg-rome-01}" in latex and r"\end{questionmult}}" in latex
    assert "clubsuit" not in latex

    short = Question(id="q-court", theme="hg-rome", qtype="short", stem="Capitale ?", short_answers=["Rome", "rome"])
    latex = short.to_latex()
    assert r"\reponsecourte{Rome}" in latex and "% variantes: rome" in latex
    assert is_question_compatible(latex, "short")


def test_to_latex_passes_project_linter(tmp_path: Path) -> None:
    question = _qcm(stem="Combien font 50 % de $x_1$ ? a_b & co #1 ~ `code_x`", levels=["2nde"])
    target = tmp_path / "2nde" / "hg" / "hg-rome.tex"
    target.parent.mkdir(parents=True)
    target.write_text(question.to_latex() + "\n", encoding="utf-8")
    errors, warnings, ids = check_file(str(target))
    assert errors == []
    assert not any("underscore" in w for w in warnings)
    assert ids == ["hg-rome-01"]


# --------------------------------------------------------------------------- from_latex


def test_round_trip_is_lossless() -> None:
    question = _qcm(
        stem="**Fondation** de Rome en *753* av. J.-C. : 50 % & a_b {x} $\\dfrac{1}{2}$ `print(x)`\n\nSuite ~ # \\ * fin",
        choices=[Choice("Romulus *et* Rémus", True), Choice("$x^2$")],
        skill="Situer un événement",
        levels=["2nde", "Terminale"],
        diff=5,
    )
    assert from_latex(question.to_latex()) == question
    for qtype, extra in (
        ("questionmult", {"choices": [Choice("A", True), Choice("B", True)]}),
        ("short", {"choices": [], "short_answers": ["$\\frac{3}{4}$", "0,75"]}),
    ):
        other = _qcm(qtype=qtype, **extra)
        assert from_latex(other.to_latex()) == other


def test_from_latex_reads_handwritten_simple_question_without_origin() -> None:
    block = r"""\element{maths-auto}{
  \begin{questionmult}{demo-auto-03}
    % skill: Fractions
    Parmi les nombres suivants, lesquels sont égaux à $0{,}25$ ?
    \begin{choices}
      \correctchoice{$\dfrac{1}{4}$}
      \correctchoice{$\dfrac{25}{100}$}
      \wrongchoice{$\dfrac{2}{5}$}
    \end{choices}
  \end{questionmult}}"""
    question = from_latex(block)
    assert question.theme == "maths-auto" and question.qtype == "questionmult"
    assert question.origin == "" and question.skill == "Fractions"
    assert [c.correct for c in question.choices] == [True, True, False]
    assert "% origine" not in render_latex(question)
    # « bonne / mauvaise » et l'environnement « reponses » sont aussi acceptés
    alt = block.replace("choices", "reponses").replace("correctchoice", "bonne").replace("wrongchoice", "mauvaise")
    assert from_latex(alt).choices == question.choices


@pytest.mark.parametrize(
    "body",
    [
        r"\qcmoucourt{A}{B} \begin{choices}\correctchoice{1}\wrongchoice{2}\end{choices}",
        "Figure\n\\begin{tikzpicture}\\draw (0,0)--(1,1);\\end{tikzpicture}\n"
        r"\begin{choices}\correctchoice{1}\wrongchoice{2}\end{choices}",
        r"Code \codeSNT{exemple} \begin{choices}\correctchoice{1}\wrongchoice{2}\end{choices}",
        r"Texte \begin{choices}[o]\correctchoice{1}\wrongchoice{2}\end{choices}",
        "% commentaire libre\nTexte \\begin{choices}\\correctchoice{1}\\wrongchoice{2}\\end{choices}",
        r"Texte \reponsecourte[2cm]{4}",
        r"Texte {\bf gras} \begin{choices}\correctchoice{1}\wrongchoice{2}\end{choices}",
        r"Texte sans réponses",
    ],
)
def test_from_latex_complex_questions_fall_back_to_raw(body: str) -> None:
    block = "\\element{maths-auto}{\n  \\begin{question}{q-1}\n" + body + "\n  \\end{question}}"
    with pytest.raises(NotSimpleQuestionError):
        from_latex(block)
    question, reason = try_from_latex(block)
    assert question is None and reason


def test_from_latex_rejects_multiple_questions_and_trailing_content() -> None:
    one = _qcm().to_latex()
    assert try_from_latex(one + "\n" + one)[0] is None
    assert try_from_latex(one.replace(r"\end{question}}", r"\end{question} extra}"))[0] is None
    assert try_from_latex("")[0] is None


def test_from_dict_and_to_dict() -> None:
    data = {
        "id": "q-1",
        "theme": "hg-rome",
        "qtype": "qcm",
        "stem": "Question ?",
        "choices": [{"text": "A", "correct": True}, {"text": "B"}],
        "levels": "2nde, 1ere",
        "diff": "3",
    }
    question = Question.from_dict(data)
    assert question.levels == ["2nde", "1ere"] and question.diff == 3 and question.origin == "editeur"
    assert Question.from_dict(question.to_dict()) == question
    with pytest.raises(QuestionModelError):
        Question.from_dict({"diff": "facile"})
