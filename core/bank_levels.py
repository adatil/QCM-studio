# SPDX-License-Identifier: AGPL-3.0-or-later
"""Banque multi-niveaux : partage de questions entre niveaux via le tag ``% niveaux:``.

Une question (ou tout un fichier) peut déclarer les niveaux où elle doit apparaître::

    % niveaux: 2nde, 1ere, Terminale      ← en en-tête de fichier (avant le premier \\element)

    \\element{calcul-litteral}{
      \\begin{question}{auto-calc-01}
        % niveaux: 2nde, 1ere              ← sur une question (prioritaire sur l'en-tête)
        ...

Règles :

* le fichier reste rangé dans **un** niveau d'origine (``<banque>/<niveau>/<matière>/<thème>.tex``,
  ou ``<banque>/<niveau>/<matière>/<domaine>/<thème>.tex`` pour un domaine de la matière) ;
  ses questions sont toujours visibles dans ce niveau d'origine ;
* pour un autre niveau ``L`` ayant la **même matière** (dossier présent ou non), le thème ``<thème>``
  de ``L`` inclut les questions dont les niveaux effectifs (tag de la question, sinon tag d'en-tête)
  contiennent ``L`` — sans duplication du fichier ;
* comparaison des niveaux insensible à la casse et aux accents (``1ère`` ≡ ``1ere``,
  ``terminale`` ≡ ``Terminale``) ;
* l'identifiant (``qid``) reste celui de la question : le suivi « Déjà posée » est donc commun
  à tous les niveaux.

Organisation **par matière / domaine** (en plus de l'arborescence historique)::

    <banque>/<matière>/<thème>.tex                 ← questions taguées « % niveaux: »
    <banque>/<matière>/<domaine>/<thème>.tex       ← idem, rangées par domaine

Un dossier de premier niveau est une **racine de matière** (et non un niveau) si son nom ne
ressemble pas à un niveau (:func:`is_level_name`) et qu'il contient directement des ``.tex`` ou
porte un nom de matière connu (``maths``, ``nsi``, ``snt``…). Ses questions n'ont pas de
niveau d'origine : elles apparaissent dans chaque niveau listé par leur tag ``% niveaux:``
(question, sinon en-tête de fichier), dans le thème homonyme de la matière.

**Domaines** : un sous-dossier d'une matière est un *domaine* (sous-catégorie) de cette matière,
pas une matière distincte. Exemple : les **automatismes** sont un domaine des mathématiques ::

    <banque>/2nde/maths/automatismes/calcul-numerique.tex   ← matière ``maths``, domaine ``automatismes``

Les thèmes d'un domaine sont visibles dans les écrans par niveau de leur matière (un thème est
identifié par son nom, quel que soit son domaine). L'ancien rangement ``<niveau>/automatismes/``
reste lisible comme matière à part ; voir ``tools/migrate_automatismes_domain.py`` pour le migrer.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

__all__ = [
    "AUTOMATISMES_DOMAIN",
    "KNOWN_SUBJECTS",
    "MATHS_SUBJECT",
    "SUBJECT_ALIASES",
    "NIVEAUX_TAG_RE",
    "ThemeEntry",
    "block_levels",
    "canon_level",
    "canon_subject",
    "classify_bank_file",
    "file_header_levels",
    "header_levels",
    "is_level_name",
    "is_subject_root",
    "level_dirs",
    "level_matches",
    "native_theme_files",
    "parse_levels",
    "shared_subjects",
    "subject_available",
    "subject_dir_files",
    "subject_first_levels",
    "subject_roots",
    "theme_blocks",
    "theme_domain",
    "theme_domains",
    "theme_entries",
    "theme_names",
]

# Ligne de commentaire ``% niveaux: a, b, c`` (le ``%`` ne doit pas être échappé).
NIVEAUX_TAG_RE = re.compile(r"^[ \t]*(?<!\\)%[ \t]*niveaux[ \t]*:(?P<value>[^\n]*)$", re.IGNORECASE | re.MULTILINE)
_ELEMENT_START_RE = re.compile(r"\\element\s*\{")
_QUESTION_HEAD_RE = re.compile(r"\\begin\{question(?:mult)?\}\{([^}]+)\}")
_SNIPPETS = "snippets"

# Noms de niveaux reconnus (forme canonique : sans accents, minuscules, espaces/tirets retirés).
_LEVEL_NAME_RE = re.compile(
    r"^(?:\d{1,2}(?:e|eme|ieme|nde|nd|de|ere|re|er)|seconde|premiere|terminale|tle|tale|term"
    r"|cp|ce1|ce2|cm1|cm2|ps|ms|gs|l[1-3]|m[12]|bts\w*|cap\w*|bac\w*|cpge\w*|prepa\w*)$"
)
# Noms de matières reconnus comme racines « par matière » même sans .tex direct.
KNOWN_SUBJECTS = frozenset(
    {
        "maths", "mathematiques", "math", "nsi", "snt", "informatique",
        "physique", "chimie", "physique-chimie", "pc", "svt", "sciences", "technologie",
        "histoire", "geographie", "histoire-geo", "histoire-geographie", "hg", "emc", "ses",
        "francais", "philosophie", "philo", "anglais", "espagnol", "allemand", "italien",
        "latin", "grec", "eps", "musique", "arts-plastiques", "economie", "hggsp", "llce",
    }
)


# Les automatismes sont un **domaine** des mathématiques (et non une matière).
MATHS_SUBJECT = "maths"
AUTOMATISMES_DOMAIN = "automatismes"
# Anciennes « matières » qui sont en réalité des domaines : {ancien nom: (matière, domaine)}.
SUBJECT_ALIASES = {AUTOMATISMES_DOMAIN: (MATHS_SUBJECT, AUTOMATISMES_DOMAIN)}


def canon_subject(subject: str | None) -> str:
    """Matière canonique : ``"automatismes"`` (ancien nom de matière) → ``"maths"``.

    Les autres valeurs sont renvoyées nettoyées (espaces retirés), casse conservée."""
    text = str(subject or "").strip()
    alias = SUBJECT_ALIASES.get(text.casefold())
    return alias[0] if alias else text


class ThemeEntry(NamedTuple):
    """Bloc ``\\element`` visible pour un niveau.

    ``home`` : niveau d'origine (le niveau demandé pour une question rangée par matière) ;
    ``header`` : tag ``% niveaux:`` d'en-tête de son fichier ; ``path`` : fichier source.
    """

    block: str
    home: str
    header: list[str] | None
    path: Path


def _canon(level: str) -> str:
    text = unicodedata.normalize("NFKD", str(level)).encode("ascii", "ignore").decode("ascii")
    return text.strip().casefold()


def canon_level(level: str) -> str:
    """Forme canonique d'un niveau (``1ère`` → ``1ere``, ``Terminale`` → ``terminale``)."""
    return _canon(level)


def is_level_name(name: str) -> bool:
    """``True`` si ``name`` ressemble à un niveau (``2nde``, ``1ère``, ``Terminale``, ``3eme``…)."""
    return bool(_LEVEL_NAME_RE.fullmatch(re.sub(r"[\s_-]+", "", _canon(name))))


def is_subject_root(path: str | Path) -> bool:
    """Dossier de premier niveau rangé **par matière** (et non par niveau), voir la docstring."""
    path = Path(path)
    if path.name == _SNIPPETS or path.name.startswith((".", "_")) or not path.is_dir():
        return False
    if is_level_name(path.name):
        return False
    if _canon(path.name) in KNOWN_SUBJECTS or _canon(path.name) in SUBJECT_ALIASES:
        return True  # alias : ancienne banque ``<banque>/automatismes/…`` non encore migrée
    from core.bank_subjects import subject_slugs

    if _canon(path.name) in subject_slugs(path.parent):
        return True
    return any(p.is_file() for p in path.glob("*.tex"))


def subject_roots(bank: str | Path) -> list[Path]:
    """Racines « par matière » de la banque, triées par nom."""
    bank = Path(bank)
    if not bank.is_dir():
        return []
    root = bank.resolve()
    return sorted(
        (p for p in bank.iterdir() if p.resolve().is_relative_to(root) and is_subject_root(p)),
        key=lambda p: p.name,
    )


def _hidden_or_snippets(parts: Iterable[str]) -> bool:
    return any(part == _SNIPPETS or part.startswith(".") for part in parts)


def classify_bank_file(bank: str | Path, path: str | Path) -> dict[str, str] | None:
    """Classe un ``.tex`` de la banque : ``{layout, level_home, subject, domain, theme}`` ou ``None``.

    * ``layout="level"`` : ``<niveau>/<matière>/[<domaine>/…]<thème>.tex`` (``domain`` vide pour
      l'arborescence historique, seule visible dans les écrans par niveau) ;
    * ``layout="subject"`` : ``<matière>/[<domaine>/…]<thème>.tex`` (niveaux portés par les tags).
    """
    bank, path = Path(bank), Path(path)
    try:
        rel = path.relative_to(bank)
    except ValueError:
        return None
    parts = rel.parts
    if path.suffix != ".tex" or len(parts) < 2 or _hidden_or_snippets(parts[:-1]):
        return None
    top, theme = parts[0], path.stem
    if is_subject_root(bank / top):
        return {
            "layout": "subject",
            "level_home": "",
            "subject": top,
            "domain": "/".join(parts[1:-1]),
            "theme": theme,
        }
    if len(parts) < 3:
        return None
    return {
        "layout": "level",
        "level_home": top,
        "subject": parts[1],
        "domain": "/".join(parts[2:-1]),
        "theme": theme,
    }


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
        (
            p
            for p in bank.iterdir()
            if p.is_dir() and p.resolve().is_relative_to(root) and not is_subject_root(p)
        ),
        key=lambda p: p.name,
    )


def level_dirs(bank: str | Path) -> list[str]:
    """Noms des dossiers de niveau (racines « par matière » exclues), triés."""
    return [p.name for p in _level_dirs(Path(bank))]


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


def subject_dir_files(subject_dir: Path, theme: str | None = None) -> list[Path]:
    """``.tex`` de ``<niveau>/<matière>`` **et de ses domaines** (sous-dossiers, snippets et
    dossiers cachés exclus), triés par chemin relatif ; filtrés sur ``theme`` si donné."""
    if subject_dir.name == _SNIPPETS or not subject_dir.is_dir():
        return []
    resolved = subject_dir.resolve()
    pattern = f"{theme}.tex" if theme is not None else "*.tex"
    out = []
    for path in subject_dir.rglob(pattern):
        rel = path.relative_to(subject_dir).parts
        if path.is_file() and not _hidden_or_snippets(rel[:-1]) and path.resolve().is_relative_to(resolved):
            out.append(path)
    return sorted(out, key=lambda p: p.relative_to(subject_dir).as_posix())


def native_theme_files(bank: str | Path, level: str, subject: str, theme: str) -> list[Path]:
    """Fichiers ``<niveau>/<matière>/[<domaine>/]<thème>.tex`` du niveau d'origine ``level``."""
    bank = Path(bank)
    if is_subject_root(bank / level):
        return []
    return subject_dir_files(bank / level / subject, theme)


def _shared_files(bank: Path, level: str, subject: str) -> list[tuple[Path, str]]:
    """Fichiers ``<autre niveau>/<matière>/[<domaine>/]*.tex`` (à filtrer sur ``% niveaux:``)."""
    found = []
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        found.extend((path, level_dir.name) for path in subject_dir_files(level_dir / subject))
    return found


def _subject_first_files(bank: Path, subject: str) -> list[Path]:
    """``.tex`` d'une racine « par matière » ``<banque>/<subject>/**`` (snippets exclus), triés."""
    if subject == _SNIPPETS:
        return []
    root_dir = bank / subject
    if not is_subject_root(root_dir):
        return []
    resolved = root_dir.resolve()
    out = []
    for path in root_dir.rglob("*.tex"):
        rel = path.relative_to(root_dir).parts
        if path.is_file() and not _hidden_or_snippets(rel[:-1]) and path.resolve().is_relative_to(resolved):
            out.append(path)
    return sorted(out, key=lambda p: p.relative_to(root_dir).as_posix())


def subject_first_levels(bank: str | Path) -> list[str]:
    """Niveaux cités par les tags ``% niveaux:`` des questions rangées par matière.

    Les variantes d'écriture d'un même niveau sont fusionnées sur le nom de dossier existant
    (``1ère`` → ``1ere`` si ``<banque>/1ere`` existe), sinon sur la première forme rencontrée.
    """
    bank = Path(bank)
    known = {_canon(name): name for name in level_dirs(bank)}
    found: dict[str, str] = {}
    for root_dir in subject_roots(bank):
        for path in _subject_first_files(bank, root_dir.name):
            for match in NIVEAUX_TAG_RE.finditer(_read(path)):
                for level in parse_levels(match.group("value")):
                    key = _canon(level)
                    if key and key not in found:
                        found[key] = known.get(key, level)
    return sorted(found.values())


def _subject_first_entries(bank: Path, level: str, subject: str, theme: str) -> list[ThemeEntry]:
    out: list[ThemeEntry] = []
    for path in _subject_first_files(bank, subject):
        if path.stem != theme:
            continue
        content = _read(path)
        header = header_levels(content)
        # Pas de niveau d'origine : la visibilité dépend toujours des tags (home "" ≠ niveau).
        out.extend(ThemeEntry(b, level, header, path) for b in _visible_blocks(content, theme, "", level))
    return out


def theme_entries(bank: str | Path, level: str, subject: str, theme: str) -> list[ThemeEntry]:
    """Blocs ``\\element{theme}{…}`` visibles pour ``level`` (avec en-tête et fichier source).

    Ordre : fichier(s) natif(s) du niveau (racine de la matière et domaines), puis fichiers partagés des autres niveaux (ordre alphabétique),
    puis fichiers rangés par matière (``<banque>/<subject>/**/<theme>.tex``, ordre des chemins).
    Un même ``qid`` n'apparaît qu'une fois (première occurrence conservée).
    """
    bank = Path(bank)
    out: list[ThemeEntry] = []
    seen: set[str] = set()

    def _add(entries: Iterable[ThemeEntry]) -> None:
        for entry in entries:
            match = _QUESTION_HEAD_RE.search(entry.block)
            qid = match.group(1).strip() if match else None
            if qid is not None:
                if qid in seen:
                    continue
                seen.add(qid)
            out.append(entry)

    if not is_subject_root(bank / level):
        for native in subject_dir_files(bank / level / subject, theme):
            content = _read(native)
            header = header_levels(content)
            _add(ThemeEntry(b, level, header, native) for b in _visible_blocks(content, theme, level, level))
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        for path in subject_dir_files(level_dir / subject, theme):
            content = _read(path)
            if NIVEAUX_TAG_RE.search(content):
                header = header_levels(content)
                home = level_dir.name
                _add(ThemeEntry(b, home, header, path) for b in _visible_blocks(content, theme, home, level))
    _add(_subject_first_entries(bank, level, subject, theme))
    return out


def theme_blocks(bank: str | Path, level: str, subject: str, theme: str) -> list[tuple[str, str]]:
    """Blocs ``\\element{theme}{…}`` visibles pour ``level`` : ``[(bloc, niveau d'origine), …]``.

    Voir :func:`theme_entries` (ordre, déduplication par ``qid``). Pour une question rangée par
    matière, le « niveau d'origine » renvoyé est ``level`` lui-même.
    """
    return [(entry.block, entry.home) for entry in theme_entries(bank, level, subject, theme)]


def theme_names(bank: str | Path, level: str, subject: str) -> list[str]:
    """Thèmes de ``level/subject`` : fichiers natifs + thèmes partagés ou rangés par matière
    ayant ≥ 1 question visible."""
    bank = Path(bank)
    names = set()
    if not is_subject_root(bank / level):
        names.update(p.stem for p in subject_dir_files(bank / level / subject))
    for path, home in _shared_files(bank, level, subject):
        if path.stem in names:
            continue
        content = _read(path)
        if NIVEAUX_TAG_RE.search(content) and _visible_blocks(content, path.stem, home, level):
            names.add(path.stem)
    for path in _subject_first_files(bank, subject):
        if path.stem not in names and _visible_blocks(_read(path), path.stem, "", level):
            names.add(path.stem)
    return sorted(names)


def _file_domain(bank: Path, path: Path) -> str:
    cls = classify_bank_file(bank, path)
    return cls["domain"] if cls else ""


def theme_domain(bank: str | Path, level: str, subject: str, theme: str) -> str:
    """Domaine commun des fichiers alimentant ``level/subject/theme`` (``""`` si aucun ou mixte)."""
    bank = Path(bank)
    domains = {_file_domain(bank, entry.path) for entry in theme_entries(bank, level, subject, theme)}
    return domains.pop() if len(domains) == 1 else ""


def theme_domains(bank: str | Path, level: str, subject: str) -> dict[str, str]:
    """``{thème: domaine}`` d'après les seuls chemins (sans lecture des fichiers) — affichage.

    Fichiers du niveau ``level`` prioritaires, puis autres niveaux et rangement par matière ;
    un thème réparti sur plusieurs domaines vaut ``""``."""
    bank = Path(bank)
    native: dict[str, set[str]] = {}
    other: dict[str, set[str]] = {}
    if not is_subject_root(bank / level):
        for path in subject_dir_files(bank / level / subject):
            native.setdefault(path.stem, set()).add(_file_domain(bank, path))
    paths = [path for path, _home in _shared_files(bank, level, subject)] + _subject_first_files(bank, subject)
    for path in paths:
        other.setdefault(path.stem, set()).add(_file_domain(bank, path))
    out = {}
    for theme in {*native, *other}:
        found = native.get(theme) or other[theme]
        out[theme] = next(iter(found)) if len(found) == 1 else ""
    return out


def subject_available(bank: str | Path, level: str, subject: str) -> bool:
    """La matière existe dans le niveau (dossier) ou y est alimentée par des questions partagées."""
    bank = Path(bank)
    if subject == _SNIPPETS:
        return False
    if (bank / level / subject).is_dir() and not is_subject_root(bank / level):
        return True
    return bool(theme_names(bank, level, subject))


def shared_subjects(bank: str | Path, level: str) -> list[str]:
    """Matières absentes du dossier ``level`` mais alimentées par des questions partagées
    (autres niveaux) ou rangées par matière."""
    bank = Path(bank)
    candidates = set()
    for level_dir in _level_dirs(bank):
        if level_dir.name == level:
            continue
        candidates.update(
            p.name for p in level_dir.iterdir() if p.is_dir() and p.name != _SNIPPETS
        )
    candidates.update(p.name for p in subject_roots(bank))
    return sorted(
        s for s in candidates if not (bank / level / s).is_dir() and theme_names(bank, level, s)
    )
