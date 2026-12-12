# SPDX-License-Identifier: AGPL-3.0-or-later
"""Modèle structuré d'une question de la banque et conversion ``Question ↔ LaTeX``.

Phase 7.1 (« banque sans LaTeX ») : les collègues non familiers avec LaTeX saisissent une
question dans un formulaire ; :meth:`Question.to_latex` produit un bloc ``\\element{…}{…}``
conforme aux conventions du projet (``CLAUDE.md``), et :func:`from_latex` recharge une
question **simple** dans l'éditeur visuel.

Mini-balisage accepté dans l'énoncé, les choix et les réponses courtes :

* ``**gras**`` → ``\\textbf{gras}`` ;
* ``*italique*`` → ``\\textit{italique}`` ;
* ```code``` → ``\\texttt{code}`` ;
* ``$…$`` : formule mathématique recopiée telle quelle (seul endroit où LaTeX est permis) ;
* ligne vide dans l'énoncé → ``\\par`` (nouveau paragraphe) ;
* bloc de code Python dans l'énoncé (indentation et retours à la ligne **conservés à l'identique**) ::

      ```python
      for i in range(3):
          print(i)
      ```

  → fichier ``snippets/<id>.py`` + ``\\codeSNT{<id>}`` (convention du projet : AMC passe tout le
  contenu en argument de ``\\element``, où un environnement verbatim ne compile pas). Blocs
  suivants : ``<id>-bloc2``, ``<id>-bloc3``… ; un nom explicite s'écrit ```` ```python nom ````
  (snippet existant partagé). :meth:`Question.snippets` donne les fichiers à écrire.

Tout le reste est **échappé** (``\\ { } ~ ^ & % $ # _`` et l'accent grave) : un collègue ne
peut pas casser la compilation en tapant « 50 % » ou « a_b ».

:func:`from_latex` est **strict** : la conversion n'est acceptée que si elle est sans perte
(``from_latex(q.to_latex()) == q``). Les questions complexes (TikZ, ``\\qcmoucourt``,
``\\codeSNT`` en ligne ou sans contenu fourni par ``snippet_loader``, environnements,
commentaires inconnus, options d'environnement…) lèvent
:class:`NotSimpleQuestionError` : l'interface bascule alors en mode « LaTeX brut ».
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

__all__ = [
    "CODE_EXTRA_CHARS",
    "ORIGIN_EDITOR",
    "QTYPES",
    "Choice",
    "NotSimpleQuestionError",
    "Question",
    "QuestionModelError",
    "SnippetLoader",
    "escape_text",
    "from_latex",
    "markup_to_latex",
    "referenced_snippets",
    "render_latex",
    "split_code_blocks",
    "try_from_latex",
    "validate_code",
    "validate_id",
    "validate_snippet_name",
    "validate_theme",
]

QTYPES = ("qcm", "questionmult", "short")
ORIGIN_EDITOR = "editeur"
DIFF_MIN, DIFF_MAX = 1, 5
MAX_STEM = 4000
MAX_CHOICE = 600
MAX_CHOICES = 12
MAX_SHORT_ANSWERS = 8
MAX_SKILL = 120
MAX_LEVELS = 12
MAX_CODE_BLOCKS = 6
MAX_SNIPPET = 20000
# Caractères non ASCII admis dans un bloc de code : ceux que ``literate`` de ``src/preamble.tex``
# sait composer (listings ne gère pas l'UTF-8 multi-octets → sinon la compilation casse).
CODE_EXTRA_CHARS = frozenset("àâäçéèêëîïôöùûüÿœæÀÂÇÉÈÊËÎÏÔÙÛŒ«»°’€")
CODE_LANGS = ("python", "py")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,119}$")
_THEME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,98}$")
_LEVEL_RE = re.compile(r"^[A-Za-z0-9À-ÿ][A-Za-z0-9À-ÿ-]{0,39}$")
_ORIGIN_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_SNIPPET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,119}$")
_FENCE_OPEN_RE = re.compile(r"^[ \t]*```[ \t]*(.*?)[ \t]*$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]*```[ \t]*$")
# ``\codeSNT{nom}`` seul sur sa ligne (forme produite par :meth:`Question.to_latex`).
_CODESNT_LINE_RE = re.compile(r"^[ \t]*\\codeSNT\{([^{}\n]*)\}[ \t]*$", re.MULTILINE)
_CODESNT_ANY_RE = re.compile(r"\\codeSNT\s*\{([^{}\n]*)\}")

SnippetLoader = Callable[[str], "str | None"]
# Commandes interdites jusque dans les formules (lecture/écriture de fichiers, redéfinitions…).
_FORBIDDEN_MATH_RE = re.compile(
    r"\\(?:input|include|includeonly|write|openout|openin|immediate|catcode|read|special|directlua"
    r"|usepackage|documentclass|def|gdef|edef|xdef|let|newcommand|renewcommand|providecommand"
    r"|csname|endcsname|begin|end|par)(?![A-Za-z])"  # pas \b : « \write18 » doit être refusé
)

_TEXT_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "`": r"\textasciigrave{}",
    # Astérisque isolé (hors **gras** / *italique*) : jamais relu comme du balisage.
    "*": r"\textasteriskcentered{}",
}
_TEXT_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _TEXT_ESCAPES))
# Inverse : séquences d'échappement reconnues par from_latex (les plus longues d'abord).
_UNESCAPES = sorted(((v, k) for k, v in _TEXT_ESCAPES.items()), key=lambda kv: -len(kv[0]))
_INLINE_RE = re.compile(r"`(?P<code>[^`\n]+)`|\*\*(?P<bold>.+?)\*\*|\*(?P<ital>[^*\n]+?)\*", re.DOTALL)
_INLINE_MACROS = {"textbf": "**", "textit": "*", "emph": "*", "texttt": "`"}


class QuestionModelError(ValueError):
    """Question invalide (message lisible par un enseignant, sans jargon LaTeX)."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or [message]


class NotSimpleQuestionError(QuestionModelError):
    """Bloc LaTeX trop riche pour l'éditeur visuel : à éditer en mode « LaTeX brut »."""


# --------------------------------------------------------------------------- échappement & balisage


def escape_text(text: str) -> str:
    """Échappe tous les caractères spéciaux LaTeX d'un texte brut (en une passe)."""
    return _TEXT_ESCAPE_RE.sub(lambda m: _TEXT_ESCAPES[m.group(0)], str(text))


def _braces_balanced(text: str) -> bool:
    depth, i = 0, 0
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def _split_math(text: str) -> list[tuple[bool, str]]:
    """Découpe ``text`` en segments ``(est_formule, contenu)`` ; un ``$`` orphelin reste du texte."""
    out: list[tuple[bool, str]] = []
    pos = 0
    while pos < len(text):
        start = text.find("$", pos)
        if start == -1:
            break
        end = text.find("$", start + 1)
        if end == -1:
            break
        if end == start + 1:  # « $$ » : deux dollars littéraux
            out.append((False, text[pos : end + 1]))
            pos = end + 1
            continue
        if start > pos:
            out.append((False, text[pos:start]))
        out.append((True, text[start + 1 : end]))
        pos = end + 1
    if pos < len(text):
        out.append((False, text[pos:]))
    return out


def _check_math(formula: str) -> None:
    if "\n\n" in formula or not formula.strip():
        raise QuestionModelError("Formule mathématique vide ou coupée par une ligne vide.")
    if _FORBIDDEN_MATH_RE.search(formula):
        raise QuestionModelError("Commande interdite dans une formule mathématique.")
    if not _braces_balanced(formula):
        raise QuestionModelError(f"Accolades déséquilibrées dans la formule ${formula}$.")


def _inline(text: str) -> str:
    """Texte (sans formule) → LaTeX : mini-balisage puis échappement du reste."""
    out: list[str] = []
    pos = 0
    for m in _INLINE_RE.finditer(text):
        out.append(escape_text(text[pos : m.start()]))
        if m.group("code") is not None:
            out.append(r"\texttt{" + escape_text(m.group("code")) + "}")
        elif m.group("bold") is not None:
            out.append(r"\textbf{" + _inline(m.group("bold")) + "}")
        else:
            out.append(r"\textit{" + escape_text(m.group("ital")) + "}")
        pos = m.end()
    out.append(escape_text(text[pos:]))
    return "".join(out)


def markup_to_latex(text: str, *, paragraphs: bool = False) -> str:
    """Mini-balisage → LaTeX (formules ``$…$`` conservées, reste échappé).

    ``paragraphs`` : une ligne vide devient ``\\par`` ; sinon tous les sauts de ligne
    deviennent des espaces (choix, réponses courtes).
    """
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if paragraphs:
        parts = [p.strip() for p in re.split(r"\n[ \t]*\n+", text.strip()) if p.strip()]
    else:
        parts = [text.strip()]
    rendered: list[str] = []
    for part in parts:
        part = re.sub(r"[ \t]*\n[ \t]*", " ", part)
        pieces: list[str] = []
        for is_math, chunk in _split_math(part):
            if is_math:
                _check_math(chunk)
                pieces.append(f"${chunk}$")
            else:
                pieces.append(_inline(chunk))
        rendered.append("".join(pieces))
    return " \\par\n".join(rendered) if paragraphs else "".join(rendered)


# --------------------------------------------------------------------------- blocs de code (```python)


def validate_snippet_name(name: str) -> str:
    """Nom de snippet (fichier ``snippets/<nom>.py``) : lettres, chiffres, tirets et points."""
    if not isinstance(name, str) or "_" in name or ".." in name or not _SNIPPET_NAME_RE.fullmatch(name):
        raise QuestionModelError(f"Nom de bloc de code invalide : « {name} » (lettres, chiffres et tirets).")
    return name


def _normalize_code(code: str) -> str:
    """Forme canonique : fins de ligne ``\\n``, espaces de fin retirés, lignes vides aux bords ôtées.

    L'indentation (espaces **et** tabulations en début de ligne) est conservée à l'identique.
    """
    lines = [ln.rstrip() for ln in str(code).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def validate_code(code: str) -> str:
    """Code d'un bloc (forme canonique) ; refuse le vide et les caractères non composables."""
    clean = _normalize_code(code)
    if not clean.strip():
        raise QuestionModelError("Bloc de code vide.")
    if len(clean) > MAX_SNIPPET:
        raise QuestionModelError(f"Bloc de code trop long (maximum {MAX_SNIPPET} caractères).")
    for ch in clean:
        if ch in "\n\t" or " " <= ch <= "~" or ch in CODE_EXTRA_CHARS:
            continue
        raise QuestionModelError(
            f"Caractère « {ch} » non pris en charge dans un bloc de code "
            "(lettres accentuées françaises acceptées ; utilisez sinon une formule $…$ hors du code)."
        )
    return clean


def split_code_blocks(stem: str) -> list[tuple[str, str | None, str]]:
    """Découpe un énoncé en segments ``("text", None, texte)`` et ``("code", nom|None, code)``.

    Ouverture : ligne ```` ```python ```` (ou ```` ``` ````, ```` ```py ````), éventuellement suivie
    d'un nom de snippet explicite ; fermeture : ligne ```` ``` ```` seule. Le code est conservé
    ligne à ligne (indentation incluse).
    """
    text = str(stem or "").replace("\r\n", "\n").replace("\r", "\n")
    segments: list[tuple[str, str | None, str]] = []
    buf: list[str] = []
    code: list[str] | None = None
    name: str | None = None
    for line in text.split("\n"):
        if code is None:
            m = _FENCE_OPEN_RE.match(line)
            if m is None:
                buf.append(line)
                continue
            info = m.group(1).split()
            if info and info[0].casefold() not in CODE_LANGS:
                raise QuestionModelError(
                    f"Langage « {info[0]} » non géré : seuls les blocs ```python sont pris en charge."
                )
            if len(info) > 2:
                raise QuestionModelError("Ligne d'ouverture de bloc de code invalide (```python [nom]).")
            name = validate_snippet_name(info[1]) if len(info) == 2 else None
            if "\n".join(buf).strip():
                segments.append(("text", None, "\n".join(buf).strip()))
            buf, code = [], []
        elif _FENCE_CLOSE_RE.match(line):
            segments.append(("code", name, validate_code("\n".join(code))))
            code, name = None, None
        else:
            code.append(line)
    if code is not None:
        raise QuestionModelError("Bloc de code non refermé : terminez-le par une ligne ``` seule.")
    if "\n".join(buf).strip():
        segments.append(("text", None, "\n".join(buf).strip()))
    return segments


def _join_segments(segments: list[tuple[str, str | None, str]]) -> str:
    """Inverse canonique de :func:`split_code_blocks` (nom ``None`` → nom automatique)."""
    parts = []
    for kind, name, value in segments:
        if kind == "code":
            parts.append(f"```python{' ' + name if name else ''}\n{value}\n```")
        else:
            parts.append(value)
    return "\n".join(parts)


def referenced_snippets(latex: str) -> list[str]:
    """Noms des ``\\codeSNT{…}`` d'un bloc LaTeX (ordre d'apparition, sans doublon)."""
    names: list[str] = []
    for m in _CODESNT_ANY_RE.finditer(latex or ""):
        name = m.group(1).strip()
        if name not in names:
            names.append(name)
    return names


# --------------------------------------------------------------------------- LaTeX → mini-balisage (strict)


def _read_group(text: str, pos: int) -> tuple[str, int]:
    """Contenu de ``{…}`` commençant à ``text[pos] == '{'`` et position après ``}``."""
    if pos >= len(text) or text[pos] != "{":
        raise NotSimpleQuestionError("Argument de commande attendu.")
    depth, i = 0, pos
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[pos + 1 : i], i + 1
        i += 1
    raise NotSimpleQuestionError("Accolades déséquilibrées.")


def _find_math_end(text: str, start: int) -> int:
    i = start + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "$":
            return i
        i += 1
    raise NotSimpleQuestionError("Formule mathématique non refermée.")


def latex_to_markup(latex: str, *, paragraphs: bool = False, _in_macro: str = "") -> str:
    """Inverse strict de :func:`markup_to_latex` ; lève :class:`NotSimpleQuestionError`."""
    out: list[str] = []
    text = latex
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "$":
            if _in_macro:
                raise NotSimpleQuestionError("Formule dans une mise en forme.")
            end = _find_math_end(text, i)
            formula = text[i + 1 : end]
            try:
                _check_math(formula)
            except QuestionModelError as exc:
                raise NotSimpleQuestionError(str(exc)) from exc
            out.append(f"${formula}$")
            i = end + 1
            continue
        if ch in "{}~^&#_%":
            raise NotSimpleQuestionError(f"Caractère LaTeX actif « {ch} » hors formule.")
        if ch == "`":
            raise NotSimpleQuestionError("Accent grave LaTeX hors formule.")
        if ch == "\\":
            for seq, plain in _UNESCAPES:
                if text.startswith(seq, i):
                    out.append(plain)
                    i += len(seq)
                    break
            else:
                m = re.match(r"\\([A-Za-z]+)", text[i:])
                if not m:
                    raise NotSimpleQuestionError("Commande LaTeX non reconnue.")
                name = m.group(1)
                after = i + len(m.group(0))
                if name == "par" and paragraphs and not _in_macro:
                    out.append("\n\n")
                    i = after
                    while i < len(text) and text[i] in " \t\n":
                        i += 1
                    continue
                if name not in _INLINE_MACROS or (_in_macro and _in_macro != "textbf"):
                    raise NotSimpleQuestionError(f"Commande \\{name} non gérée par l'éditeur visuel.")
                inner, i = _read_group(text, after)
                mark = _INLINE_MACROS[name]
                if name == "texttt":
                    body = latex_to_markup(inner, _in_macro=name)
                    if "`" in body or "\n" in body or not body:
                        raise NotSimpleQuestionError("Code en ligne non représentable.")
                elif name == "textbf":
                    body = latex_to_markup(inner, _in_macro=name)
                    if not body or "**" in body:
                        raise NotSimpleQuestionError("Gras non représentable.")
                else:
                    body = latex_to_markup(inner, _in_macro=name)
                    if not body or "*" in body or "\n" in body:
                        raise NotSimpleQuestionError("Italique non représentable.")
                out.append(f"{mark}{body}{mark}")
            continue
        if ch == "*" and not _in_macro:
            # Un « * » littéral pourrait être relu comme balisage : non représentable sans perte.
            raise NotSimpleQuestionError("Astérisque littéral dans le texte.")
        if ch == "\n":
            if not paragraphs and text[i + 1 :].strip():
                out.append(" ")
            elif paragraphs:
                out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    result = "".join(out)
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r" ?\n\n ?", "\n\n", result)
    return result.strip() if not _in_macro else result


# --------------------------------------------------------------------------- modèle


@dataclass
class Choice:
    """Proposition d'une question à choix (mini-balisage)."""

    text: str
    correct: bool = False


@dataclass
class Question:
    """Question de la banque sous forme structurée (sans LaTeX pour l'enseignant)."""

    id: str
    theme: str
    qtype: str = "qcm"
    stem: str = ""
    choices: list[Choice] = field(default_factory=list)
    short_answers: list[str] = field(default_factory=list)
    skill: str = ""
    levels: list[str] = field(default_factory=list)
    diff: int | None = None
    origin: str = ORIGIN_EDITOR

    # ------------------------------------------------------------------ (dé)sérialisation dict

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Question:
        """Construit une question depuis un dictionnaire (JSON de l'interface) sans la valider."""
        if not isinstance(data, dict):
            raise QuestionModelError("Question invalide.")
        raw_choices = data.get("choices") or []
        if not isinstance(raw_choices, list):
            raise QuestionModelError("Liste de choix invalide.")
        choices = []
        for item in raw_choices:
            if isinstance(item, dict):
                choices.append(Choice(text=str(item.get("text") or ""), correct=bool(item.get("correct"))))
            else:
                raise QuestionModelError("Choix invalide.")
        diff = data.get("diff")
        if diff in ("", None):
            diff_value: int | None = None
        else:
            try:
                diff_value = int(diff)
            except (TypeError, ValueError) as exc:
                raise QuestionModelError("Difficulté invalide (1 à 5).") from exc
        levels = data.get("levels") or []
        if isinstance(levels, str):
            levels = [p.strip() for p in levels.split(",")]
        answers = data.get("short_answers") or []
        if isinstance(answers, str):
            answers = [answers]
        return cls(
            id=str(data.get("id") or "").strip(),
            theme=str(data.get("theme") or "").strip(),
            qtype=str(data.get("qtype") or "qcm").strip(),
            stem=str(data.get("stem") or ""),
            choices=choices,
            short_answers=[str(a) for a in answers],
            skill=str(data.get("skill") or ""),
            levels=[str(lv).strip() for lv in levels if str(lv).strip()],
            diff=diff_value,
            # Origine absente → « editeur » ; chaîne vide conservée (question écrite à la main).
            origin=ORIGIN_EDITOR if data.get("origin") is None else str(data.get("origin")).strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    # ------------------------------------------------------------------ validation

    def errors(self) -> list[str]:
        """Liste des problèmes (vide si la question est valide)."""
        errs: list[str] = []
        try:
            validate_id(self.id)
        except QuestionModelError as exc:
            errs.append(str(exc))
        try:
            validate_theme(self.theme)
        except QuestionModelError as exc:
            errs.append(str(exc))
        if self.qtype not in QTYPES:
            errs.append("Format de question inconnu (qcm, questionmult ou short).")
        if not self.stem.strip():
            errs.append("L'énoncé est vide.")
        elif len(self.stem) > MAX_STEM:
            errs.append(f"Énoncé trop long (maximum {MAX_STEM} caractères).")
        if self.qtype in ("qcm", "questionmult"):
            filled = [c for c in self.choices if c.text.strip()]
            if len(filled) != len(self.choices):
                errs.append("Un choix est vide.")
            if len(self.choices) < 2:
                errs.append("Il faut au moins deux choix.")
            if len(self.choices) > MAX_CHOICES:
                errs.append(f"Trop de choix (maximum {MAX_CHOICES}).")
            if any(len(c.text) > MAX_CHOICE for c in self.choices):
                errs.append(f"Choix trop long (maximum {MAX_CHOICE} caractères).")
            good = sum(1 for c in self.choices if c.correct)
            if self.qtype == "qcm" and good != 1:
                errs.append("Une question à réponse unique doit avoir exactement une bonne réponse.")
            if self.qtype == "questionmult" and good < 1:
                errs.append("Cochez au moins une bonne réponse.")
            if self.short_answers:
                errs.append("Une question à choix ne peut pas avoir de réponse courte.")
        elif self.qtype == "short":
            if self.choices:
                errs.append("Une question à réponse courte ne peut pas avoir de choix.")
            answers = [a for a in self.short_answers if a.strip()]
            if not answers:
                errs.append("Indiquez la réponse attendue.")
            if len(answers) != len(self.short_answers):
                errs.append("Une réponse courte est vide.")
            if len(self.short_answers) > MAX_SHORT_ANSWERS:
                errs.append(f"Trop de réponses acceptées (maximum {MAX_SHORT_ANSWERS}).")
            if any("|" in a or len(a) > MAX_CHOICE for a in self.short_answers):
                errs.append("Réponse courte invalide (trop longue ou contenant « | »).")
        skill = self.skill.strip()
        if "\n" in skill or "\r" in skill or len(skill) > MAX_SKILL:
            errs.append(f"Compétence invalide (une ligne, {MAX_SKILL} caractères maximum).")
        if self.diff is not None and (isinstance(self.diff, bool) or not DIFF_MIN <= int(self.diff) <= DIFF_MAX):
            errs.append("Difficulté invalide (1 à 5).")
        if len(self.levels) > MAX_LEVELS:
            errs.append("Trop de niveaux.")
        seen: set[str] = set()
        for level in self.levels:
            if not _LEVEL_RE.fullmatch(level):
                errs.append(f"Niveau invalide : « {level} ».")
                continue
            key = _canon(level)
            if key in seen:
                errs.append(f"Niveau en double : « {level} ».")
            seen.add(key)
        if not _ORIGIN_RE.fullmatch(self.origin or ""):
            errs.append("Origine invalide.")
        if not errs:
            try:
                self._render_parts()
            except QuestionModelError as exc:
                errs.append(str(exc))
        return errs

    def validate(self) -> None:
        errs = self.errors()
        if errs:
            raise QuestionModelError(errs[0], errs)

    # ------------------------------------------------------------------ sérialisation LaTeX

    def _stem_segments(self) -> list[tuple[str, str | None, str]]:
        """Segments de l'énoncé, noms de snippets résolus (automatiques ou explicites)."""
        segments = split_code_blocks(self.stem)
        resolved: list[tuple[str, str | None, str]] = []
        names: set[str] = set()
        index = 0
        for kind, name, value in segments:
            if kind == "code":
                index += 1
                name = name or self.auto_snippet_name(index)
                if name in names:
                    raise QuestionModelError(f"Deux blocs de code portent le même nom : « {name} ».")
                names.add(name)
            resolved.append((kind, name, value))
        if index > MAX_CODE_BLOCKS:
            raise QuestionModelError(f"Trop de blocs de code (maximum {MAX_CODE_BLOCKS}).")
        if index and not any(kind == "text" for kind, _n, _v in resolved):
            raise QuestionModelError("Ajoutez une phrase d'énoncé en plus du bloc de code.")
        return resolved

    def auto_snippet_name(self, index: int) -> str:
        """Nom automatique du ``index``-ième bloc de code (1 → ``<id>``, 2 → ``<id>-bloc2``…)."""
        return _auto_snippet_name(self.id, index)

    def snippets(self) -> dict[str, str]:
        """``{nom: contenu du fichier snippets/<nom>.py}`` (fin de ligne finale incluse)."""
        return {name: value + "\n" for kind, name, value in self._stem_segments() if kind == "code" and name}

    def _render_stem(self) -> str:
        pieces: list[str] = []
        for kind, name, value in self._stem_segments():
            if kind == "code":
                validate_snippet_name(name or "")
                pieces.append(f"\\codeSNT{{{name}}}")
            else:
                pieces.append(markup_to_latex(value, paragraphs=True))
        return "\n".join(pieces)

    def _render_parts(self) -> tuple[str, list[str], list[str]]:
        stem = self._render_stem()
        choices = [
            ("\\correctchoice{" if c.correct else "\\wrongchoice{") + markup_to_latex(c.text) + "}"
            for c in self.choices
        ]
        answers = [markup_to_latex(a) for a in self.short_answers]
        for value in (*[c.text for c in self.choices], *self.short_answers):
            if "```" in value:
                raise QuestionModelError("Bloc de code interdit dans un choix ou une réponse (énoncé seulement).")
        for value in (*choices, *answers):
            if "\\par" in value:
                raise QuestionModelError("Saut de paragraphe interdit dans un choix ou une réponse.")
        return stem, choices, answers

    def to_latex(self) -> str:
        """Bloc ``\\element{theme}{…}`` complet, conforme à ``CLAUDE.md`` (validé au préalable)."""
        self.validate()
        stem, choices, answers = self._render_parts()
        env = "questionmult" if self.qtype == "questionmult" else "question"
        ind = "    "
        lines = [f"\\element{{{self.theme}}}{{", f"  \\begin{{{env}}}{{{self.id}}}"]
        if self.origin:
            lines.append(f"{ind}% origine: {self.origin}")
        if self.skill.strip():
            lines.append(f"{ind}% skill: {' '.join(self.skill.split())}")
        if self.levels:
            lines.append(f"{ind}% niveaux: {', '.join(self.levels)}")
        if self.diff is not None:
            lines.append(f"{ind}% diff: {int(self.diff)}")
        if self.qtype == "short" and len(answers) > 1:
            lines.append(f"{ind}% variantes: {' | '.join(' '.join(a.split()) for a in self.short_answers[1:])}")
        lines.extend(f"{ind}{line}" for line in stem.split("\n"))
        if self.qtype == "short":
            lines.append(f"{ind}\\reponsecourte{{{answers[0]}}}")
        else:
            lines.append(f"{ind}\\begin{{choices}}")
            lines.extend(f"{ind}  {c}" for c in choices)
            lines.append(f"{ind}\\end{{choices}}")
        lines.append(f"  \\end{{{env}}}}}")
        return "\n".join(lines)


def _auto_snippet_name(qid: str, index: int) -> str:
    return qid if index == 1 else f"{qid}-bloc{index}"


def _canon(level: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFKD", level).encode("ascii", "ignore").decode("ascii").strip().casefold()


def validate_id(qid: str) -> str:
    """Identifiant de question : lettres, chiffres et tirets (jamais de ``_``, jamais ``dyn-``)."""
    if not isinstance(qid, str) or "_" in qid:
        raise QuestionModelError("Identifiant invalide : pas d'underscore « _ », utilisez des tirets.")
    if not _ID_RE.fullmatch(qid):
        raise QuestionModelError("Identifiant invalide (lettres, chiffres et tirets, 120 caractères maximum).")
    if qid.lower().startswith("dyn-"):
        raise QuestionModelError("Le préfixe « dyn- » est réservé aux générateurs dynamiques.")
    return qid


def validate_theme(theme: str) -> str:
    """Nom de thème (= nom du fichier ``.tex`` = groupe ``\\element``) : sans ``_`` ni chiffre final."""
    if not isinstance(theme, str) or "_" in theme or not _THEME_RE.fullmatch(theme):
        raise QuestionModelError("Thème invalide (lettres, chiffres et tirets, sans underscore).")
    if theme[-1].isdigit():
        raise QuestionModelError("Le nom du thème ne doit pas finir par un chiffre (erreur AMC « Missing number »).")
    return theme


# --------------------------------------------------------------------------- LaTeX → Question (strict)

_ELEMENT_HEAD_RE = re.compile(r"^\s*\\element\s*\{([^{}]*)\}\s*\{")
_QHEAD_RE = re.compile(r"\\begin\{(question|questionmult)\}\{([^{}]*)\}")
_TAG_LINE_RE = re.compile(r"^%\s*([A-Za-zéèÉ-]+)\s*:\s*(.*?)\s*$")
_TAG_KEYS = {
    "origine": "origin",
    "skill": "skill",
    "competence": "skill",
    "compétence": "skill",
    "niveaux": "levels",
    "diff": "diff",
    "difficulte": "diff",
    "difficulté": "diff",
    "variantes": "variants",
}
_CHOICES_BEGIN_RE = re.compile(r"\\begin\{(choices|reponses)\}")


def _strip_element(block: str) -> tuple[str | None, str]:
    """``(thème ou None, contenu)`` : retire l'enveloppe ``\\element{…}{…}`` si présente."""
    text = block.replace("\r\n", "\n").strip()
    m = _ELEMENT_HEAD_RE.match(text)
    if not m:
        return None, text
    inner, end = _read_group(text, m.end() - 1)
    if text[end:].strip():
        raise NotSimpleQuestionError("Plusieurs blocs \\element.")
    return m.group(1).strip(), inner


def _stem_from_latex(stem_tex: str, qid: str, snippet_loader: SnippetLoader | None) -> str:
    """Énoncé LaTeX → mini-balisage ; chaque ``\\codeSNT{nom}`` seul sur sa ligne → bloc ```python."""
    segments: list[tuple[str, str | None, str]] = []
    pos = index = 0
    for m in _CODESNT_LINE_RE.finditer(stem_tex):
        before = stem_tex[pos : m.start()].strip()
        if before:
            segments.append(("text", None, latex_to_markup(before, paragraphs=True)))
        index += 1
        name = m.group(1).strip()
        try:
            validate_snippet_name(name)
            content = snippet_loader(name) if snippet_loader is not None else None
            if content is None:
                raise QuestionModelError(f"Bloc de code « {name} » : fichier snippets/{name}.py introuvable.")
            code = validate_code(content)
        except QuestionModelError as exc:
            raise NotSimpleQuestionError(str(exc)) from exc
        segments.append(("code", None if name == _auto_snippet_name(qid, index) else name, code))
        pos = m.end()
    rest = stem_tex[pos:].strip()
    if rest:
        segments.append(("text", None, latex_to_markup(rest, paragraphs=True)))
    return _join_segments(segments)


def _parse(block: str, theme: str | None, snippet_loader: SnippetLoader | None = None) -> Question:
    """Analyse stricte d'un bloc (sans le contrôle de fidélité aller-retour)."""
    if not isinstance(block, str) or not block.strip():
        raise NotSimpleQuestionError("Bloc LaTeX vide.")
    elem_theme, body = _strip_element(block)
    theme_name = elem_theme or theme or ""
    heads = list(_QHEAD_RE.finditer(body))
    if len(heads) != 1:
        raise NotSimpleQuestionError("Le bloc doit contenir exactement une question.")
    head = heads[0]
    env, qid = head.group(1), head.group(2).strip()
    if body[: head.start()].strip():
        raise NotSimpleQuestionError("Contenu hors de la question.")
    end_tag = f"\\end{{{env}}}"
    end_pos = body.rfind(end_tag)
    if end_pos == -1 or body[end_pos + len(end_tag) :].strip():
        raise NotSimpleQuestionError("Question non refermée ou contenu après la question.")
    inner = body[head.end() : end_pos]

    tags: dict[str, str] = {}
    content_lines: list[str] = []
    for raw in inner.split("\n"):
        line = raw.strip()
        if line.startswith("%"):
            m = _TAG_LINE_RE.match(line)
            key = _TAG_KEYS.get(m.group(1).casefold()) if m else None
            if key is None or key in tags or content_lines and any(s.strip() for s in content_lines):
                raise NotSimpleQuestionError("Commentaire LaTeX non géré par l'éditeur visuel.")
            tags[key] = m.group(2)
            continue
        if "%" in line.replace("\\%", ""):
            raise NotSimpleQuestionError("Commentaire en fin de ligne.")
        content_lines.append(raw)
    content = "\n".join(content_lines).strip()

    choices: list[Choice] = []
    answers: list[str] = []
    m_choices = _CHOICES_BEGIN_RE.search(content)
    m_short = re.search(r"\\reponsecourte\b", content)
    if m_choices and m_short:
        raise NotSimpleQuestionError("Choix et réponse courte mélangés (\\qcmoucourt / format mixte).")
    if m_choices:
        cenv = m_choices.group(1)
        stem_tex = content[: m_choices.start()]
        rest = content[m_choices.end() :]
        cend = rest.find(f"\\end{{{cenv}}}")
        if cend == -1 or rest[cend + len(f"\\end{{{cenv}}}") :].strip():
            raise NotSimpleQuestionError("Bloc de choix illisible.")
        items = rest[:cend]
        pos = 0
        while True:
            m_item = re.compile(r"\s*\\(correctchoice|wrongchoice|bonne|mauvaise)(?=\{)").match(items, pos)
            if not m_item:
                break
            text_tex, pos = _read_group(items, m_item.end())
            choices.append(
                Choice(text=latex_to_markup(text_tex), correct=m_item.group(1) in ("correctchoice", "bonne"))
            )
        if items[pos:].strip():
            raise NotSimpleQuestionError("Contenu non géré dans les choix.")
        qtype = "questionmult" if env == "questionmult" else "qcm"
    elif m_short:
        if env == "questionmult":
            raise NotSimpleQuestionError("Réponse courte dans une questionmult.")
        stem_tex = content[: m_short.start()]
        after = m_short.end()
        if after < len(content) and content[after] == "[":
            raise NotSimpleQuestionError("Option de hauteur de réponse courte non gérée.")
        ans_tex, after = _read_group(content, after)
        if content[after:].strip():
            raise NotSimpleQuestionError("Contenu après la réponse courte.")
        answers.append(latex_to_markup(ans_tex))
        if "variants" in tags:
            answers.extend(a.strip() for a in tags["variants"].split("|") if a.strip())
        qtype = "short"
    else:
        raise NotSimpleQuestionError("Ni choix ni réponse courte.")
    if "variants" in tags and qtype != "short":
        raise NotSimpleQuestionError("Tag « variantes » sur une question à choix.")

    stem = _stem_from_latex(stem_tex.strip(), qid, snippet_loader)
    diff: int | None = None
    if "diff" in tags:
        if not re.fullmatch(r"[1-5]", tags["diff"]):
            raise NotSimpleQuestionError("Difficulté non numérique (1 à 5).")
        diff = int(tags["diff"])
    levels = [p.strip() for p in tags.get("levels", "").split(",") if p.strip()] if "levels" in tags else []
    question = Question(
        id=qid,
        theme=theme_name,
        qtype=qtype,
        stem=stem,
        choices=choices,
        short_answers=answers,
        skill=tags.get("skill", ""),
        levels=levels,
        diff=diff,
        origin=tags.get("origin", ""),
    )
    errs = _errors_without_origin(question)
    if errs:
        raise NotSimpleQuestionError(errs[0])
    return question


def from_latex(block: str, theme: str | None = None, snippet_loader: SnippetLoader | None = None) -> Question:
    """Charge une question **simple** dans le modèle ; :class:`NotSimpleQuestionError` sinon.

    ``block`` : ``\\element{thème}{…}`` ou la question seule (``\\begin{question}…``) ;
    ``theme`` : thème imposé (nom du fichier) si le bloc n'a pas d'enveloppe ``\\element``.
    Une question écrite à la main (sans tag ``% origine:``) garde ``origin == ""``.
    ``snippet_loader(nom)`` : contenu de ``snippets/<nom>.py`` (ou ``None``) pour les ``\\codeSNT``.
    """
    question = _parse(block, theme, snippet_loader)
    # Contrôle « sans perte » : la question re-sérialisée doit se relire à l'identique.
    try:
        again = _parse(render_latex(question), question.theme, _snippet_map_loader(question.snippets()))
    except QuestionModelError as exc:
        raise NotSimpleQuestionError(str(exc)) from exc
    if again != question:
        raise NotSimpleQuestionError("Conversion visuelle non fidèle : mode LaTeX brut.")
    return question


def _errors_without_origin(question: Question) -> list[str]:
    if question.origin:
        return question.errors()
    question.origin = ORIGIN_EDITOR
    try:
        return question.errors()
    finally:
        question.origin = ""


def render_latex(question: Question) -> str:
    """Comme :meth:`Question.to_latex`, sans tag ``% origine:`` si ``origin`` est vide."""
    if question.origin:
        return question.to_latex()
    question.origin = ORIGIN_EDITOR
    try:
        latex = question.to_latex()
    finally:
        question.origin = ""
    return latex.replace(f"    % origine: {ORIGIN_EDITOR}\n", "", 1)


def _snippet_map_loader(snippets: dict[str, str]) -> SnippetLoader:
    return snippets.get


def try_from_latex(
    block: str, theme: str | None = None, snippet_loader: SnippetLoader | None = None
) -> tuple[Question | None, str | None]:
    """``(question, None)`` si l'éditeur visuel peut l'ouvrir, sinon ``(None, raison)``."""
    try:
        return from_latex(block, theme, snippet_loader), None
    except QuestionModelError as exc:
        return None, str(exc)
