# SPDX-License-Identifier: AGPL-3.0-or-later
"""Banque multi-niveaux : partage de questions entre niveaux via le tag ``% niveaux:``.

Une question (ou tout un fichier) peut déclarer les niveaux où elle doit apparaître::

    % niveaux: 2nde, 1ere, Terminale      ← en en-tête de fichier (avant le premier \\element)

    \\element{calcul-litteral}{
      \\begin{question}{auto-calc-01}
        % niveaux: 2nde, 1ere              ← sur une question (prioritaire sur l'en-tête)
        ...

Règles :

* le fichier reste rangé dans **un** niveau d'origine (``<banque>/<niveau>/<matière>/<thème>.tex``) ;
  ses questions sont toujours visibles dans ce niveau d'origine ;
* pour un autre niveau ``L`` ayant la **même matière** (dossier présent ou non), le thème ``<thème>``
  de ``L`` inclut les questions dont les niveaux effectifs (tag de la question, sinon tag d'en-tête)
  contiennent ``L`` — sans duplication du fichier ;
* comparaison des niveaux insensible à la casse et aux accents (``1ère`` ≡ ``1ere``,
  ``terminale`` ≡ ``Terminale``) ;
* l'identifiant (``qid``) reste celui de la question : le suivi « Déjà posée » est donc commun
  à tous les niveaux.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

__all__ = [
    "NIVEAUX_TAG_RE",
    "block_levels",
    "header_levels",
    "level_matches",
    "parse_levels",
    "shared_subjects",
    "subject_available",
    "theme_blocks",
    "theme_names",
]

# Ligne de commentaire ``% niveaux: a, b, c`` (le ``%`` ne doit pas être échappé).
NIVEAUX_TAG_RE = re.compile(r"^[ \t]*(?<!\\)%[ \t]*niveaux[ \t]*:(?P<value>[^\n]*)$", re.IGNORECASE | re.MULTILINE)
_ELEMENT_START_RE = re.compile(r"\\element\s*\{")
_QUESTION_HEAD_RE = re.compile(r"\\begin\{question(?:mult)?\}\{([^}]+)\}")
_SNIPPETS = "snippets"


def _canon(level: str) -> str:
    text = unicodedata.normalize("NFKD", str(level)).encode("ascii", "ignore").decode("ascii")
    return text.strip().casefold()


def parse_levels(raw: str) -> list[str]:
    """``" 2nde, 1ere ,Terminale"`` → ``["2nde", "1ere", "Terminale"]`` (éléments vides ignorés)."""
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def header_levels(content: str) -> list[str] | None:
    """Niveaux déclarés en en-tête de fichier (avant le premier ``\\element``), sinon ``None``."""
    first = _ELEMENT_START_RE.search(content or "")
    head = content[: first.start()] if first else (content or "")
    match = NIVEAUX_TAG_RE.search(head)
    return parse_levels(match.group("value")) if match else None


def block_levels(block: str) -> list[str] | None:
    """Niveaux déclarés dans un bloc ``\\element`` (sur la question), sinon ``None``."""
    match = NIVEAUX_TAG_RE.search(block or "")
    return parse_levels(match.group("value")) if match else None


def file_header_levels(bank: str | Path, level: str, subject: str, theme: str) -> list[str] | None:
    """Tag ``% niveaux:`` d'en-tête pour ``bank/level/subject/theme.tex`` (ou ``None``)."""
    path = Path(bank) / level / subject / f"{theme}.tex"
    return header_levels(_read(path)) if path.is_file() else None


def level_matches(level: str, levels: Iterable[str] | None) -> bool:
    """``True`` si ``level`` figure dans ``levels`` (casse et accents ignorés)."""
    if not levels:
        return False
    target = _canon(level)
    return any(_canon(item) == target for item in levels)


def _level_dirs(bank: Path) -> list[Path]:
    if not bank.is_dir():
        return []
    root = bank.resolve()
    return sorted(
        (p for p in bank.iterdir() if p.is_dir() and p.resolve().is_relative_to(root)),
        key=lambda p: p.name,
    )


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _visible_blocks(content: str, theme: str, home: str, level: str) -> list[str]:
    from core.latex_engine import extract_all_elements  # import tardif (évite un cycle)

    blocks = extract_all_elements(content, theme)
    if home == level:
        return blocks
    file_levels = header_levels(content)
    out = []
    for block in blocks:
        own = block_levels(block)
        if level_matches(level, own if own is not None else file_levels):
            out.append(block)
    return out


def _shared_files(bank: Path, level: str, subject: str) -> list[tuple[Path, str]]:
    """Fichiers ``<autre niveau>/<matière>/*.tex`` contenant un tag ``% niveaux:``."""
    found = []
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        subject_dir = level_dir / subject
        if not subject_dir.is_dir() or subject == _SNIPPETS:
            continue
        for path in sorted(subject_dir.glob("*.tex")):
            if path.is_file() and path.resolve().is_relative_to(subject_dir.resolve()):
                found.append((path, level_dir.name))
    return found


def theme_blocks(bank: str | Path, level: str, subject: str, theme: str) -> list[tuple[str, str]]:
    """Blocs ``\\element{theme}{…}`` visibles pour ``level`` : ``[(bloc, niveau d'origine), …]``.

    Les blocs natifs (fichier du niveau) viennent en premier, puis les blocs partagés par les
    autres niveaux (ordre alphabétique des niveaux). Un même ``qid`` n'apparaît qu'une fois.
    """
    bank = Path(bank)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(blocks: list[str], home: str) -> None:
        for block in blocks:
            match = _QUESTION_HEAD_RE.search(block)
            qid = match.group(1).strip() if match else None
            if qid is not None:
                if qid in seen:
                    continue
                seen.add(qid)
            out.append((block, home))

    native = bank / level / subject / f"{theme}.tex"
    if native.is_file():
        _add(_visible_blocks(_read(native), theme, level, level), level)
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        path = level_dir / subject / f"{theme}.tex"
        if not path.is_file():
            continue
        content = _read(path)
        if NIVEAUX_TAG_RE.search(content):
            _add(_visible_blocks(content, theme, level_dir.name, level), level_dir.name)
    return out


def theme_names(bank: str | Path, level: str, subject: str) -> list[str]:
    """Thèmes de ``level/subject`` : fichiers natifs + thèmes partagés ayant ≥ 1 question visible."""
    bank = Path(bank)
    names = set()
    subject_dir = bank / level / subject
    if subject_dir.is_dir():
        names.update(p.stem for p in subject_dir.glob("*.tex") if p.is_file())
    for path, home in _shared_files(bank, level, subject):
        if path.stem in names:
            continue
        content = _read(path)
        if NIVEAUX_TAG_RE.search(content) and _visible_blocks(content, path.stem, home, level):
            names.add(path.stem)
    return sorted(names)


def subject_available(bank: str | Path, level: str, subject: str) -> bool:
    """La matière existe dans le niveau (dossier) ou y est alimentée par des questions partagées."""
    bank = Path(bank)
    if subject == _SNIPPETS:
        return False
    if (bank / level / subject).is_dir():
        return True
    return bool(theme_names(bank, level, subject))


def shared_subjects(bank: str | Path, level: str) -> list[str]:
    """Matières absentes du dossier ``level`` mais alimentées par des questions partagées."""
    bank = Path(bank)
    candidates = set()
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        candidates.update(
            p.name for p in level_dir.iterdir() if p.is_dir() and p.name != _SNIPPETS
        )
    return sorted(
        s for s in candidates if not (bank / level / s).is_dir() and theme_names(bank, level, s)
    )
