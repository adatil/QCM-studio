# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code Python dans les questions de la banque : blocs ```python ↔ snippets ``\\codeSNT``.

Bug d'origine : l'éditeur visuel de ``/banque`` remplaçait tous les retours à la ligne de l'énoncé
par des espaces (indentation perdue) et ne savait pas ouvrir les questions ``\\codeSNT``.

Tout se passe dans ``tmp_path`` : jamais la banque réelle, ``data/``, ``evaluations/`` ni ``projets/``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.question_model import (  # noqa: E402
    CODE_EXTRA_CHARS,
    Choice,
    NotSimpleQuestionError,
    Question,
    QuestionModelError,
    from_latex,
    referenced_snippets,
    render_latex,
    split_code_blocks,
    try_from_latex,
)

CODE = "def f(x):\n    if x > 0:\n        return 'été'\n\treturn x % 2  # tab + 50 % & a_b {}\n"
STEM = f"Que renvoie **f(3)** ?\n\n```python\n{CODE}```\nOn suppose $x>0$."


def _question(**kw) -> Question:
    data = {
        "id": "nsi-code-01",
        "theme": "nsi-code",
        "stem": STEM,
        "choices": [Choice("`1`", True), Choice("`'été'`")],
    }
    data.update(kw)
    return Question(**data)


# --------------------------------------------------------------------------- modèle


def test_fenced_block_becomes_codesnt_with_exact_indentation() -> None:
    q = _question()
    latex = q.to_latex()
    assert "    \\codeSNT{nsi-code-01}\n" in latex
    # Le code ne passe jamais dans le LaTeX (aucun échappement, aucune ligne fusionnée)
    assert "def f" not in latex and "return" not in latex
    assert q.snippets() == {"nsi-code-01": CODE}
    snippet = q.snippets()["nsi-code-01"]
    assert snippet.splitlines()[1] == "    if x > 0:"
    assert snippet.splitlines()[2] == "        return 'été'"
    assert snippet.splitlines()[3].startswith("\treturn")
    # Texte autour : balisage habituel conservé
    assert "\\textbf{f(3)}" in latex and "$x>0$" in latex


def test_round_trip_with_snippet_loader_is_lossless() -> None:
    q = _question()
    files = q.snippets()
    back = from_latex(q.to_latex(), snippet_loader=files.get)
    assert back.stem == f"Que renvoie **f(3)** ?\n```python\n{CODE.rstrip()}\n```\nOn suppose $x>0$."
    assert back.snippets() == files
    assert from_latex(back.to_latex(), snippet_loader=files.get) == back


def test_without_snippet_content_question_stays_in_raw_mode() -> None:
    latex = _question().to_latex()
    model, reason = try_from_latex(latex)
    assert model is None and "nsi-code-01.py" in reason
    with pytest.raises(NotSimpleQuestionError):
        from_latex(latex, snippet_loader=lambda name: None)


def test_several_blocks_auto_and_explicit_names() -> None:
    stem = "A :\n```python\nprint(1)\n```\nB :\n```py\nfor i in range(2):\n    print(i)\n```\nC :\n```python nsi-partage\nx = 1\n```"
    q = _question(stem=stem)
    latex = q.to_latex()
    assert referenced_snippets(latex) == ["nsi-code-01", "nsi-code-01-bloc2", "nsi-partage"]
    assert q.snippets()["nsi-code-01-bloc2"] == "for i in range(2):\n    print(i)\n"
    back = from_latex(latex, snippet_loader=q.snippets().get)
    assert "```python nsi-partage\n" in back.stem and "```python\nfor i" in back.stem


def test_existing_bank_style_question_opens_in_visual_mode() -> None:
    latex = r"""\element{nsi-listes}{
  \begin{question}{nsi-list-08}
    Que contient \texttt{L} après exécution ?
    \codeSNT{nsi-list-modif}
    \begin{choices}
      \correctchoice{\texttt{[1, 5]}}
      \wrongchoice{\texttt{[1, 2]}}
    \end{choices}
  \end{question}}"""
    code = "L = [1, 2]\nL[1] = 5\n"
    q = from_latex(latex, snippet_loader={"nsi-list-modif": code}.get)
    assert q.stem.endswith("```python nsi-list-modif\nL = [1, 2]\nL[1] = 5\n```")
    assert q.snippets() == {"nsi-list-modif": code}
    assert q.origin == ""  # question écrite à la main : pas de tag « % origine: » ajouté
    assert "\\codeSNT{nsi-list-modif}" in render_latex(q)


def test_stem_without_code_is_unchanged() -> None:
    q = _question(stem="Ligne 1\nsuite\n\nParagraphe 2")
    assert q.snippets() == {}
    assert "Ligne 1 suite \\par\n    Paragraphe 2" in q.to_latex()


@pytest.mark.parametrize(
    ("stem", "fragment"),
    [
        ("Énoncé\n```python\nprint(1)\n", "non refermé"),
        ("Énoncé\n```html\n<p>\n```", "Langage"),
        ("Énoncé\n```python\nprint('→')\n```", "non pris en charge"),
        ("Énoncé\n```python\n\n```", "vide"),
        ("```python\nprint(1)\n```", "phrase"),
        ("Énoncé\n```python a_b\nprint(1)\n```", "invalide"),
        ("Énoncé\n```python ../x\nprint(1)\n```", "invalide"),
        ("E\n```python x\n1\n```\n```python x\n2\n```", "même nom"),
    ],
)
def test_invalid_code_blocks_are_rejected(stem: str, fragment: str) -> None:
    errors = _question(stem=stem).errors()
    assert errors and any(fragment.lower() in e.lower() for e in errors), errors
    with pytest.raises(QuestionModelError):
        _question(stem=stem).to_latex()


def test_code_block_refused_in_choices() -> None:
    q = _question(choices=[Choice("```python", True), Choice("b")])
    assert any("choix" in e for e in q.errors())


def test_split_code_blocks_keeps_lines_verbatim() -> None:
    segs = split_code_blocks("Intro\n  ```python\n  x = 1\n      y = 2   \n  ```\nFin")
    assert segs == [("text", None, "Intro"), ("code", None, "  x = 1\n      y = 2"), ("text", None, "Fin")]


def test_preamble_literate_matches_allowed_code_chars() -> None:
    preamble = (ROOT / "src" / "preamble.tex").read_text(encoding="utf-8")
    block = preamble[preamble.index("literate=") : preamble.index("}\n\n", preamble.index("literate="))]
    keys = set(re.findall(r"\{(.)\}\{\{", block))
    assert keys == set(CODE_EXTRA_CHARS)
    assert "tabsize=4" in preamble


# --------------------------------------------------------------------------- compilation LaTeX réelle


def _compile(tmp_path: Path, body: str, snippets: dict[str, str], amc: bool) -> subprocess.CompletedProcess:
    (tmp_path / "src").mkdir(exist_ok=True)
    shutil.copy(ROOT / "src" / "preamble.tex", tmp_path / "src" / "preamble.tex")
    snip = tmp_path / "snippets"
    snip.mkdir(exist_ok=True)
    for name, code in snippets.items():
        (snip / f"{name}.py").write_text(code, encoding="utf-8")
    if amc:
        head = r"\documentclass{article}" "\n" r"\usepackage[box,completemulti]{automultiplechoice}" "\n"
        head += r"\input{src/preamble.tex}" "\n" r"\setupAMCShared" "\n"
        doc_body = r"\onecopy{1}{\insertgroup{nsi-code}}"
    else:
        # Repli sans AMC : même contrainte qu'AMC (contenu passé en ARGUMENT de \element).
        head = r"\documentclass{article}" "\n" r"\input{src/preamble.tex}" "\n"
        head += r"\newcommand{\element}[2]{\gdef\elementbody{#2}}" "\n"
        head += r"\newenvironment{question}[1]{\par\textbf{Question #1.} }{\par}" "\n"
        head += r"\newenvironment{choices}{\begin{itemize}}{\end{itemize}}" "\n"
        head += r"\newcommand{\correctchoice}[1]{\item #1}\newcommand{\wrongchoice}[1]{\item #1}" "\n"
        doc_body = r"\elementbody"
    tex = head + rf"\renewcommand{{\snippetpath}}{{{snip.as_posix()}}}" + "\n" + body + "\n"
    tex += r"\begin{document}" + "\n" + doc_body + "\n" + r"\end{document}" + "\n"
    (tmp_path / "t.tex").write_text(tex, encoding="utf-8")
    return subprocess.run(
        ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "t.tex"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
    )


def _has_amc() -> bool:
    if not shutil.which("kpsewhich"):
        return False
    res = subprocess.run(["kpsewhich", "automultiplechoice.sty"], capture_output=True, text=True, timeout=30)
    return bool(res.stdout.strip())


@pytest.mark.skipif(not shutil.which("pdflatex"), reason="pdflatex absent")
@pytest.mark.parametrize("amc", [False, True])
def test_generated_question_compiles_with_indentation(tmp_path: Path, amc: bool) -> None:
    if amc and not _has_amc():
        pytest.skip("automultiplechoice.sty absent")
    q = _question()
    res = _compile(tmp_path, q.to_latex(), q.snippets(), amc)
    assert res.returncode == 0, "\n".join(ln for ln in res.stdout.splitlines() if ln.startswith("!"))
    if not shutil.which("pdftotext"):
        return
    bbox = subprocess.run(
        ["pdftotext", "-bbox", "t.pdf", "-"], cwd=tmp_path, capture_output=True, text=True, timeout=60
    ).stdout
    xs: dict[str, list[float]] = {}
    for m in re.finditer(r'<word xMin="([\d.]+)"[^>]*>(def|if|return)</word>', bbox):
        xs.setdefault(m.group(2), []).append(float(m.group(1)))
    x_def, x_if = xs["def"][0], xs["if"][0]
    x_ret8, x_tab = xs["return"][0], xs["return"][1]
    step = x_if - x_def  # largeur de 4 espaces en police à chasse fixe
    assert step > 5
    # def (0) < if (4 espaces) < return (8 espaces) ; tabulation = 4 espaces (tabsize=4).
    assert abs((x_ret8 - x_def) - 2 * step) < 1.0
    assert abs(x_tab - x_if) < 1.0
    text = subprocess.run(["pdftotext", "t.pdf", "-"], cwd=tmp_path, capture_output=True, text=True, timeout=60).stdout
    assert re.search(r"é\s*t\s*é", text)  # accents composés via « literate »
