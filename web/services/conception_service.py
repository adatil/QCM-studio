# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Conception : lecture de la banque active (``core.paths.bank_root``) et aperçu PDF → WebP.

Toutes les entrées (niveau, matière, thème, identifiants, révision) sont validées
strictement (aucun séparateur de chemin, aucun ``..``) puis le chemin résolu est vérifié
comme descendant de la racine de la banque. La compilation se fait exclusivement dans
``preview_dir/<rev>/build-*`` : rien n'est jamais écrit dans le dépôt.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any

from core import bank_levels, studio_db
from core import llm_openai_compat as llm
from core.compiler import PDFLATEX_TIMEOUT_S, extract_latex_errors, run_latex_compilation
from core.generation import GenerationError, generate_evaluation, link_project_dirs
from core.generators import get_template_by_id, get_templates, is_dynamic_qid
from core.latex_engine import (
    build_monolithic_latex,
    escape_latex,
    extract_all_elements,
    is_question_compatible,
    latex_to_plain_display,
    resolve_qcmoucourt,
)
from core.paths import app_file, resolve_paths
from core.roster import find_class_csv, list_classes

__all__ = [
    "AI_ENGINES",
    "AI_LOCAL_ENGINES",
    "ANSWER_FORMATS",
    "active_llm_profile",
    "BANK_SOURCES",
    "AIRemoteBlockedError",
    "asked_qids",
    "ConceptionError",
    "check_ai_request",
    "check_detailed_solution_request",
    "generate_detailed_solution_job",
    "list_generated_evaluations",
    "read_detailed_solution",
    "recompile_detailed_solution_job",
    "compile_preview_pdf",
    "compile_question_loupe",
    "find_cached_loupe",
    "generate_ai_questions_job",
    "get_preview_page_path",
    "list_levels",
    "list_questions",
    "list_subjects",
    "list_themes",
    "pick_random_questions",
    "read_preview_meta",
    "resolve_selection",
    "save_generated_question",
    "search_questions",
]

ANSWER_FORMATS = frozenset({"qcm", "short"})
BANK_SOURCES = frozenset({"all", "static", "dynamic"})
MAX_DRAW_PER_THEME = 50
MAX_DRAW_THEMES = 100
# Profils OpenAI-compatibles (core.llm_openai_compat) : locaux 🟢 ou distants 🟡/🟠/🔴. Les contenus
# envoyés en conception sont pédagogiques (aucune donnée d'élève).
AI_REMOTE_ENGINES = frozenset({"auto", "claude", "agy", "albert", "mistral", "openai", "custom"})
AI_LOCAL_ENGINES = frozenset({"ollama", "lmstudio"})
AI_ENGINES = AI_REMOTE_ENGINES | AI_LOCAL_ENGINES
AI_MAX_COUNT = 50
AI_BATCH_SIZE = 10
AI_TOPIC_MAX = 300
AI_TIMEOUT_S = 180
AI_BLOCK_MAX = 20000
OLLAMA_DEFAULT_MODEL = "qwen2.5:7b"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SNIPPETS_DIRNAME = "snippets"
PREVIEW_DPI = 120
PREVIEW_SEED = 2026
PREVIEW_TEX = "preview.tex"
META_FILE = "meta.json"
MAX_QUESTIONS = 300
MAX_ERRORS = 20
LOG_TAIL_CHARS = 6000
PREVIEW_TEXT_MAX = studio_db.PREVIEW_TEXT_MAX
LOUPE_COLUMNS = 1
SEARCH_MAX = 1000

_NAME_RE = re.compile(r"^\w[\w.-]{0,99}$")
_QID_RE = re.compile(r"^[\w.:+-]{1,120}$")
_REV_RE = re.compile(r"^[a-f0-9]{8,64}$")
_QUESTION_HEAD_RE = re.compile(r"\\begin\{(question(?:mult)?)\}\{([^}]+)\}")
_STATEMENT_END_RE = re.compile(r"\\begin\{(?:choices|reponses)(?:horiz)?\}|\\reponsecourte\b")
_ELEMENT_RE = re.compile(r"\\element\s*\{([^{}]*)\}")
_FORBIDDEN_TEX_RE = re.compile(
    r"\\(?:input|include|includeonly|write|openout|openin|immediate|catcode|read|special|directlua"
    # (?![A-Za-z]) et non \b : « \write18{…} » (chiffre collé) doit aussi être refusé.
    r"|usepackage|documentclass|def|gdef|edef|xdef|let)(?![A-Za-z])|\\(?:begin|end)\{document\}"
)


class ConceptionError(ValueError):
    """Paramètre invalide ou ressource introuvable dans la banque de questions."""


class AIRemoteBlockedError(ConceptionError):
    """Moteur d'IA distant demandé alors que le verrou « local uniquement » est actif."""


# --------------------------------------------------------------------------- validation & chemins


def _validate_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or ".." in value or not _NAME_RE.fullmatch(value):
        raise ConceptionError(f"{label} invalide.")
    return value


def _questions_root(base_dir: Path) -> Path:
    base = Path(base_dir).resolve()
    banque = base / "banque"
    if banque.is_dir():
        return banque
    return base / "src" / "questions"


def _safe_child(parent: Path, name: str, label: str) -> Path:
    _validate_name(name, label)
    child = parent / name
    if not child.resolve().is_relative_to(parent.resolve()):
        raise ConceptionError(f"{label} invalide.")
    return child


def _level_dir(base_dir: Path, level: str) -> Path:
    """Dossier du niveau (peut ne pas exister si le niveau n'est alimenté que par des questions
    rangées par matière, via leur tag ``% niveaux:``)."""
    root = _questions_root(base_dir)
    path = _safe_child(root, level, "Niveau")
    if path.is_dir() and not bank_levels.is_subject_root(path):
        return path
    if not path.exists() and level in bank_levels.subject_first_levels(root):
        return path
    raise ConceptionError("Niveau inconnu.")


def _bank_index(base_dir: Path) -> studio_db.StudioDB | None:
    """Index ``studio.db`` de la banque, rafraîchi (incrémental), ou ``None`` (lecture directe)."""
    db = studio_db.open_db(base_dir)
    if db is None:
        return None
    try:
        db.refresh_bank(_questions_root(base_dir))
    except Exception as exc:  # index indisponible : repli sûr sur la lecture des fichiers
        studio_db.logger.warning("[studio.db] index de la banque indisponible : %s", exc)
        return None
    return db


def _subject_dir(base_dir: Path, level: str, subject: str) -> Path:
    if subject == SNIPPETS_DIRNAME:
        raise ConceptionError("Matière invalide.")
    path = _safe_child(_level_dir(base_dir, level), subject, "Matière")
    if not path.is_dir():
        raise ConceptionError("Matière inconnue.")
    return path


def _bank_subject(base_dir: Path, level: str, subject: str) -> Path:
    """Valide ``level/subject`` en lecture : dossier présent **ou** matière alimentée par des
    questions partagées d'autres niveaux (tag ``% niveaux:``). Renvoie la racine de la banque."""
    if subject == SNIPPETS_DIRNAME:
        raise ConceptionError("Matière invalide.")
    path = _safe_child(_level_dir(base_dir, level), subject, "Matière")
    root = _questions_root(base_dir)
    if not path.is_dir() and not bank_levels.subject_available(root, level, subject):
        raise ConceptionError("Matière inconnue.")
    return root


def _theme_items(base_dir: Path, level: str, subject: str, theme: str) -> list[tuple[str, str]]:
    """``[(bloc, niveau d'origine), …]`` visibles pour ``level`` (natifs puis partagés)."""
    root = _bank_subject(base_dir, level, subject)
    _validate_name(theme, "Thème")
    return bank_levels.theme_blocks(root, level, subject, theme)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _normalize_format(answer_format: str | None) -> str:
    fmt = (answer_format or "qcm").strip().lower()
    if fmt not in ANSWER_FORMATS:
        raise ConceptionError("Format de réponse invalide.")
    return fmt


def _display_name(theme: str) -> str:
    text = theme.replace("-", " ").replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else theme


def _sorted_dirs(parent: Path, exclude: frozenset[str] = frozenset()) -> list[str]:
    if not parent.is_dir():
        return []
    names = (p.name for p in parent.iterdir() if p.is_dir() and p.name not in exclude)
    return sorted(name for name in names if _NAME_RE.fullmatch(name))


# --------------------------------------------------------------------------- lecture de la banque


def list_levels(base_dir: Path) -> list[str]:
    """Niveaux disponibles, triés : dossiers de niveau de la banque active (racines « par matière »
    exclues) + niveaux cités par les tags ``% niveaux:`` des questions rangées par matière."""
    root = _questions_root(base_dir)
    roots = {p.name for p in bank_levels.subject_roots(root)}
    dirs = [name for name in _sorted_dirs(root) if name not in roots]
    known = {bank_levels.canon_level(name) for name in dirs}
    extra = [
        name
        for name in bank_levels.subject_first_levels(root)
        if _NAME_RE.fullmatch(name) and bank_levels.canon_level(name) not in known
    ]
    return sorted({*dirs, *extra})


def list_subjects(base_dir: Path, level: str) -> list[str]:
    """Matières d'un niveau, triées (``snippets`` exclu), y compris celles alimentées uniquement
    par des questions partagées d'autres niveaux ou rangées par matière (tag ``% niveaux:``)."""
    own = _sorted_dirs(_level_dir(base_dir, level), exclude=frozenset({SNIPPETS_DIRNAME}))
    root = _questions_root(base_dir)
    db = _bank_index(base_dir)
    shared: list[str] | None = None
    if db is not None:
        try:
            shared = db.shared_subjects(root, level)
        except Exception as exc:
            studio_db.logger.warning("[studio.db] repli sur la lecture des fichiers : %s", exc)
    if shared is None:
        shared = bank_levels.shared_subjects(root, level)
    return sorted({*own, *(name for name in shared if _NAME_RE.fullmatch(name))})


def _dynamic_templates(
    level: str, subject: str, theme: str | None = None, answer_format: str | None = None
) -> list[Any]:
    """Générateurs dynamiques (``core.generators``) correspondant aux filtres."""
    templates = get_templates(level=level, subject=subject, theme=theme, answer_format=answer_format)
    return [t for t in templates if isinstance(t.theme, str) and _NAME_RE.fullmatch(t.theme)]


def _dynamic_block(template: Any) -> str:
    """Instance déterministe d'un générateur (même graine → même aperçu, cache ``rev`` stable)."""
    return template.render_latex_block(random.Random(f"{PREVIEW_SEED}:{template.id}"))


def _truncate(text: str, limit: int = PREVIEW_TEXT_MAX) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _dynamic_question(template: Any, theme: str) -> dict[str, Any]:
    title = str(getattr(template, "title", "") or template.id)
    pattern = str(getattr(template, "preview_pattern", "") or "")
    try:
        latex = _dynamic_block(template)
    except Exception as exc:  # générateur défaillant : on l'affiche sans bloquer la liste
        latex = f"% Générateur indisponible : {exc}"
    return {
        "id": template.id,
        "theme": theme,
        "preview_text": _truncate(f"{title} — {pattern}" if pattern else title),
        "latex": latex,
        "compatible": True,
        "multiple": False,
        "dynamic": True,
    }


def list_themes(base_dir: Path, level: str, subject: str) -> list[dict[str, Any]]:
    """Fichiers ``.tex`` de la matière (et thèmes dynamiques 🎲) avec leur nombre de questions.

    Inclut les questions partagées par d'autres niveaux via le tag ``% niveaux:``.
    """
    root = _bank_subject(base_dir, level, subject)
    counts: dict[str, int] = {}
    db = _bank_index(base_dir)
    indexed: dict[str, int] | None = None
    if db is not None:
        try:
            indexed = db.theme_counts(level, subject)
        except Exception as exc:
            studio_db.logger.warning("[studio.db] repli sur la lecture des fichiers : %s", exc)
    if indexed is not None:
        counts.update((theme, n) for theme, n in indexed.items() if _NAME_RE.fullmatch(theme))
    else:
        for theme in bank_levels.theme_names(root, level, subject):
            if not _NAME_RE.fullmatch(theme):
                continue
            items = bank_levels.theme_blocks(root, level, subject, theme)
            counts[theme] = sum(1 for block, _home in items if _QUESTION_HEAD_RE.search(block))
    for template in _dynamic_templates(level, subject):
        counts[template.theme] = counts.get(template.theme, 0) + 1
    return [
        {"id": theme, "name": _display_name(theme), "question_count": count}
        for theme, count in sorted(counts.items())
    ]


def _preview_text(block: str, head_end: int, fmt: str) -> str:
    return studio_db.preview_text(block, head_end, fmt)


def _static_questions_from_files(base_dir: Path, level: str, subject: str, theme: str, fmt: str) -> list[dict[str, Any]]:
    root = _bank_subject(base_dir, level, subject)
    _validate_name(theme, "Thème")
    questions = []
    for entry in bank_levels.theme_entries(root, level, subject, theme):
        block, home = entry.block, entry.home
        match = _QUESTION_HEAD_RE.search(block)
        if not match:
            continue
        questions.append(
            {
                "id": match.group(2).strip(),
                "theme": theme,
                "preview_text": _preview_text(block, match.end(), fmt),
                "latex": block.strip("\n"),
                "compatible": bool(is_question_compatible(block, fmt)),
                "multiple": match.group(1) == "questionmult",
                "dynamic": False,
                # Niveau d'origine si la question est partagée depuis un autre niveau (sinon None)
                "shared_from": home if home != level else None,
                "levels": bank_levels.block_levels(block) or entry.header or [],
            }
        )
    return questions


def _static_questions_from_index(
    db: studio_db.StudioDB, level: str, subject: str, theme: str, fmt: str
) -> list[dict[str, Any]]:
    return [
        {
            "id": entry.qid,
            "theme": theme,
            "preview_text": entry.preview(fmt),
            "latex": entry.block.strip("\n"),
            "compatible": entry.compatible(fmt),
            "multiple": entry.multiple,
            "dynamic": False,
            "shared_from": entry.home if entry.home != level else None,
            "levels": entry.levels,
        }
        for entry in db.theme_entries(level, subject, theme)
        if entry.qid is not None
    ]


def _theme_has_source(base_dir: Path, level: str, subject: str, theme: str, db: studio_db.StudioDB | None) -> bool:
    subject_dir = _questions_root(base_dir) / level / subject
    path = subject_dir / f"{theme}.tex"
    if path.resolve().is_relative_to(subject_dir.resolve()) and path.is_file():
        return True
    if db is not None:
        try:
            return bool(db.theme_entries(level, subject, theme))
        except Exception:
            pass
    return bool(_theme_items(base_dir, level, subject, theme))


def list_questions(
    base_dir: Path,
    level: str,
    subject: str,
    theme: str,
    answer_format: str = "qcm",
    *,
    _db: studio_db.StudioDB | None | bool = True,
) -> list[dict[str, Any]]:
    """Questions d'un thème (statiques puis dynamiques 🎲) : id, aperçu, source LaTeX, compatibilité.

    Les questions statiques viennent de l'index ``studio.db`` (rafraîchi si la banque a changé),
    avec repli sur la lecture directe des fichiers. ``_db`` (interne) : index déjà rafraîchi.
    """
    fmt = _normalize_format(answer_format)
    _bank_subject(base_dir, level, subject)
    _validate_name(theme, "Thème")
    db = _bank_index(base_dir) if _db is True else (_db or None)
    questions: list[dict[str, Any]] | None = None
    if db is not None:
        try:
            questions = _static_questions_from_index(db, level, subject, theme, fmt)
        except Exception as exc:
            studio_db.logger.warning("[studio.db] repli sur la lecture des fichiers : %s", exc)
            db = None
    if questions is None:
        questions = _static_questions_from_files(base_dir, level, subject, theme, fmt)
    templates = _dynamic_templates(level, subject, theme, fmt)
    if (
        not questions
        and not templates
        and not _dynamic_templates(level, subject, theme)
        and not _theme_has_source(base_dir, level, subject, theme, db)
    ):
        raise ConceptionError("Thème inconnu.")
    questions.extend(_dynamic_question(template, theme) for template in templates)
    return questions


def _canonical_levels_list(raw_levels: list[str]) -> list[str]:
    """Normalise et déduplique une liste de niveaux (casse/accents tolérés)."""
    if not raw_levels:
        raise ConceptionError("Sélectionnez au moins un niveau.")
    parsed = bank_levels.parse_levels(", ".join(str(x).strip() for x in raw_levels if str(x).strip()))
    if not parsed:
        raise ConceptionError("Sélectionnez au moins un niveau.")
    # Normalisation lisible (2nde, 1ere, Terminale) tout en gardant d'autres niveaux valides
    canon_display = {"2nde": "2nde", "1ere": "1ere", "terminale": "Terminale"}
    out: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        key = bank_levels._canon(item)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(canon_display.get(key, item))
    if not out:
        raise ConceptionError("Sélectionnez au moins un niveau.")
    return out


def update_question_levels(
    base_dir: Path,
    level: str,
    subject: str,
    theme: str,
    qid: str,
    levels: list[str],
) -> dict[str, Any]:
    """Met à jour le tag ``% niveaux:`` d'une question statique dans son fichier ``.tex`` source."""
    clean_level = _validate_name(level, "Niveau")
    clean_subject = _validate_name(subject, "Matière")
    clean_theme = _validate_name(theme, "Thème")
    clean_qid = qid.strip() if isinstance(qid, str) else ""
    if not clean_qid or not _QID_RE.fullmatch(clean_qid):
        raise ConceptionError("Identifiant de question invalide.")
    clean_levels = _canonical_levels_list(levels)

    qroot = _questions_root(base_dir).resolve()
    entries = bank_levels.theme_entries(qroot, clean_level, clean_subject, clean_theme)
    target_entry = None
    for entry in entries:
        m = _QUESTION_HEAD_RE.search(entry.block)
        if m and m.group(2).strip() == clean_qid:
            target_entry = entry
            break
    if target_entry is None:
        raise ConceptionError(f"Question introuvable dans ce thème : {clean_qid}")

    src_path = target_entry.path.resolve()
    if not src_path.is_relative_to(qroot) or not src_path.is_file():
        raise ConceptionError("Fichier source introuvable.")

    content = src_path.read_text(encoding="utf-8")
    q_re = re.compile(
        r"(\\begin\{(question(?:mult)?)\}\{\s*"
        + re.escape(clean_qid)
        + r"\s*\}.*?\\end\{\2\})",
        re.DOTALL,
    )
    m_block = q_re.search(content)
    if not m_block:
        raise ConceptionError(f"Bloc LaTeX introuvable pour {clean_qid}.")

    block = m_block.group(1)
    tag_value = ", ".join(clean_levels)
    if bank_levels.NIVEAUX_TAG_RE.search(block):
        new_block = bank_levels.NIVEAUX_TAG_RE.sub(
            lambda m: f"{m.group(0).split('%')[0]}% niveaux: {tag_value}",
            block,
            count=1,
        )
    else:
        lines = block.splitlines(keepends=True)
        insert_at = 1
        indent = "    "
        for idx, ln in enumerate(lines[1:], start=1):
            stripped = ln.lstrip()
            if stripped.startswith("%"):
                indent = ln[: len(ln) - len(stripped)] or indent
            if re.match(r"^\s*%\s*skill\s*:", ln, re.IGNORECASE):
                insert_at = idx + 1
                break
        if insert_at == 1 and len(lines) > 1:
            nxt = lines[1]
            nxt_stripped = nxt.lstrip()
            if nxt_stripped:
                indent = nxt[: len(nxt) - len(nxt_stripped)] or indent
        lines.insert(insert_at, f"{indent}% niveaux: {tag_value}\n")
        new_block = "".join(lines)

    new_content = content[: m_block.start(1)] + new_block + content[m_block.end(1) :]
    from utils.linter import check_niveaux_tags

    errors, _warnings = check_niveaux_tags(new_content, str(src_path))
    if errors:
        raise ConceptionError("Tag niveaux invalide : " + errors[0])

    src_path.write_text(new_content, encoding="utf-8")
    # Rafraîchir l'index studio.db immédiatement s'il est actif
    _bank_index(base_dir)
    return {
        "ok": True,
        "qid": clean_qid,
        "levels": clean_levels,
        "latex": new_block.strip("\n"),
    }


def _resolve_dynamic(level: str, subject: str, theme: str, qid: str) -> str:
    template = get_template_by_id(qid)
    if (
        template is None
        or template.theme != theme
        or template.subject != subject
        or level not in template.levels
    ):
        raise ConceptionError(f"Question introuvable : {theme}/{qid}.")
    try:
        return _dynamic_block(template)
    except Exception as exc:
        raise ConceptionError(f"Générateur dynamique en échec : {qid}.") from exc


def resolve_selection(
    base_dir: Path, level: str, subject: str, selected_questions: list[dict[str, Any]]
) -> dict[str, list[tuple[str, str]]]:
    """``{thème: [(qid, bloc), ...]}`` dans l'ordre demandé, sans doublon ; blocs lus depuis la banque.

    Les identifiants dynamiques (``dyn-…``) sont instanciés via leur générateur (graine fixe).
    Les questions partagées par d'autres niveaux (tag ``% niveaux:``) sont résolues aussi.
    """
    selection, _homes = _resolve_selection_with_homes(base_dir, level, subject, selected_questions)
    return selection


def _resolve_selection_with_homes(
    base_dir: Path, level: str, subject: str, selected_questions: list[dict[str, Any]]
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, str]]:
    """Comme :func:`resolve_selection` + ``{qid: niveau d'origine}`` (snippets des questions partagées)."""
    _bank_subject(base_dir, level, subject)
    indexes: dict[str, dict[str, tuple[str, str]]] = {}
    homes: dict[str, str] = {}
    selection: dict[str, list[tuple[str, str]]] = {}
    seen: set[tuple[str, str]] = set()
    for item in selected_questions:
        if not isinstance(item, dict):
            raise ConceptionError("Sélection de questions invalide.")
        theme = _validate_name(item.get("theme"), "Thème")
        qid = item.get("id")
        if not isinstance(qid, str) or not _QID_RE.fullmatch(qid):
            raise ConceptionError("Identifiant de question invalide.")
        if (theme, qid) in seen:
            continue
        seen.add((theme, qid))
        if is_dynamic_qid(qid):
            selection.setdefault(theme, []).append((qid, _resolve_dynamic(level, subject, theme, qid)))
            continue
        if theme not in indexes:
            items = _theme_items(base_dir, level, subject, theme)
            if not items:
                raise ConceptionError("Thème inconnu.")
            index: dict[str, tuple[str, str]] = {}
            for block, home in items:
                match = _QUESTION_HEAD_RE.search(block)
                if match:
                    index.setdefault(match.group(2).strip(), (block, home))
            indexes[theme] = index
        found = indexes[theme].get(qid)
        if found is None:
            raise ConceptionError(f"Question introuvable : {theme}/{qid}.")
        homes[qid] = found[1]
        selection.setdefault(theme, []).append((qid, found[0]))
    return selection, homes


# --------------------------------------------------------------------------- document LaTeX


def _build_minimal_document(
    base: Path,
    level: str,
    subject: str,
    selection: dict[str, list[tuple[str, str]]],
    fmt: str,
    columns: int,
    show_themes: bool,
    is_solution: bool,
    preamble_path: Path | None,
    homes: dict[str, str] | None = None,
) -> str:
    """Document AMC autonome minimal (repli quand ``main.template.tex`` est absent)."""
    snippet_abs = (_questions_root(base) / level / subject / SNIPPETS_DIRNAME).as_posix()
    homes = homes or {}
    preamble_text = _read_text(preamble_path) if preamble_path else ""
    lines = [r"\documentclass[a4paper]{article}"]
    if preamble_path:
        lines.append(r"\input{src/preamble.tex}")
    else:
        lines += [
            r"\usepackage[utf8]{inputenc}",
            r"\usepackage[T1]{fontenc}",
            r"\usepackage{amsmath,amssymb}",
        ]
    if "qcm_engine" not in preamble_text and "automultiplechoice" not in preamble_text:
        lines.append(r"\usepackage{core/qcm_engine}")
        if is_solution:
            lines.append(r"\setProfessorSolution")
    if "multicol" not in preamble_text:
        lines.append(r"\usepackage{multicol}")
    if "geometry" not in preamble_text:
        lines.append(r"\usepackage{geometry}")
    lines += [
        r"\geometry{a4paper, hmargin=1.5cm, top=2cm, bottom=2cm}",
        rf"\providecommand{{\snippetpath}}{{{snippet_abs}}}",
        r"\providecommand{\codeSNT}[1]{\texttt{[code : #1]}}",
        r"\providecommand{\reponsecourte}[2][]{\par\noindent\fbox{\parbox{.9\linewidth}{\strut}}}",
        r"\parindent=0pt",
        "",
    ]
    for theme, items in selection.items():
        for qid, block in items:
            body = resolve_qcmoucourt(block, answer_format=fmt)
            home = homes.get(qid, level)
            snip = snippet_abs
            if home != level:  # question partagée : snippets de son niveau d'origine
                snip = (_questions_root(base) / home / subject / SNIPPETS_DIRNAME).as_posix()
            lines.append(f"\\element{{{theme}}}{{\\renewcommand{{\\snippetpath}}{{{snip}}}\n{body}}}")
    lines += [
        "",
        r"\begin{document}",
        r"\onecopy{1}{",
        rf"{{\bfseries Aperçu -- {escape_latex(subject)} ({escape_latex(level)})}}\par\medskip",
    ]
    for theme in selection:
        if show_themes:
            lines.append(rf"\section*{{Thème : {escape_latex(_display_name(theme))}}}")
        if columns == 2:
            lines.append(r"\begin{multicols}{2}")
        lines.append(rf"\insertgroup{{{theme}}}")
        if columns == 2:
            lines.append(r"\end{multicols}")
    lines += ["}", r"\end{document}", ""]
    return "\n".join(lines)


def _build_document(
    base: Path,
    level: str,
    subject: str,
    selection: dict[str, list[tuple[str, str]]],
    fmt: str,
    columns: int,
    show_themes: bool,
    is_solution: bool,
    homes: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Renvoie ``(source LaTeX, mode)`` ; mode ``amc`` (gabarit du projet) ou ``minimal``."""
    paths = resolve_paths()
    if base.resolve() in (paths.workspace, paths.app):
        template_path = app_file(base, "main.template.tex")
        preamble_path = app_file(base, "src", "preamble.tex")
    else:
        template_path = base / "main.template.tex"
        preamble_path = base / "src" / "preamble.tex"
    if template_path.is_file() and preamble_path.is_file():
        tex = build_monolithic_latex(
            str(base),
            str(template_path),
            str(preamble_path),
            level,
            subject,
            "Aperçu",
            [(theme, [qid for qid, _ in items]) for theme, items in selection.items()],
            shuffle=False,
            columns=columns,
            spacing=4,
            show_themes=show_themes,
            fixed_selection=True,
            seed=PREVIEW_SEED,
            is_solution=is_solution,
            anonymous_mode=True,
            anonymous_copies=1,
            short_answer_mode=fmt == "short",
            banque_dir=str(_questions_root(base)),
        )
        return tex, "amc"
    preamble = preamble_path if preamble_path.is_file() else None
    tex = _build_minimal_document(
        base, level, subject, selection, fmt, columns, show_themes, is_solution, preamble, homes
    )
    return tex, "minimal"


# --------------------------------------------------------------------------- aperçu PDF → WebP


def _link_project_dirs(base: Path, build_dir: Path) -> None:
    """Liens symboliques en lecture vers ``core/`` et ``src/`` (``\\usepackage{core/...}``)."""
    link_project_dirs(base, build_dir)


def _tail(text: str) -> str:
    return text[-LOG_TAIL_CHARS:] if len(text) > LOG_TAIL_CHARS else text


def _cancelled_result(rev: str, mode: str) -> dict[str, Any]:
    return {"rev": rev, "ok": False, "page_count": 0, "errors": ["Annulé"], "log": "", "mode": mode}


def _write_meta(rev_dir: Path, meta: dict[str, Any]) -> None:
    tmp = rev_dir / f".{META_FILE}.{uuid.uuid4().hex[:6]}"
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, rev_dir / META_FILE)


def _render_webp_pages(pdf_path: Path, rev_dir: Path, reporter: Any) -> int:
    import pymupdf
    from PIL import Image

    rendered = 0
    with pymupdf.open(pdf_path) as doc:
        count = doc.page_count
        for index in range(count):
            if reporter.cancelled():
                break
            pix = doc[index].get_pixmap(dpi=PREVIEW_DPI, alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            final = rev_dir / f"page_{index + 1}.webp"
            tmp = rev_dir / f".page_{index + 1}.{uuid.uuid4().hex[:6]}.webp"
            image.save(tmp, format="WEBP", quality=82, method=4)
            os.replace(tmp, final)
            rendered += 1
            reporter.update(70 + 28 * rendered / max(count, 1), f"Rendu page {rendered}/{count}")
    return rendered


def read_preview_meta(preview_dir: Path, rev: str) -> dict[str, Any] | None:
    """Métadonnées d'un aperçu déjà compilé (ou ``None``)."""
    if not isinstance(rev, str) or not _REV_RE.fullmatch(rev):
        raise ConceptionError("Révision invalide.")
    path = Path(preview_dir) / rev / META_FILE
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def get_preview_page_path(preview_dir: Path, rev: str, page: int) -> Path:
    """Chemin de ``page_<n>.webp`` d'une révision (validation stricte de ``rev`` et ``page``)."""
    if not isinstance(rev, str) or not _REV_RE.fullmatch(rev):
        raise ConceptionError("Révision invalide.")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ConceptionError("Numéro de page invalide.")
    return Path(preview_dir) / rev / f"page_{page}.webp"


def _prepare_preview(
    base: Path,
    level: str,
    subject: str,
    selected_questions: list[dict[str, Any]],
    fmt: str,
    columns: int,
    show_themes: bool,
    is_solution: bool,
) -> tuple[dict[str, list[tuple[str, str]]], str, str, str]:
    """``(sélection, source LaTeX, mode, rev)`` ; ``rev`` = SHA-256 tronqué du document."""
    selection, homes = _resolve_selection_with_homes(base, level, subject, selected_questions)
    tex, mode = _build_document(
        base, level, subject, selection, fmt, columns, show_themes, is_solution, homes
    )
    rev = hashlib.sha256(tex.encode("utf-8")).hexdigest()[:24]
    return selection, tex, mode, rev


def compile_preview_pdf(
    reporter: Any,
    base_dir: Path,
    preview_dir: Path,
    level: str,
    subject: str,
    selected_questions: list[dict[str, Any]],
    answer_format: str = "qcm",
    columns: int = 2,
    show_themes: bool = True,
    is_solution: bool = False,
) -> dict[str, Any]:
    """Compile un aperçu isolé de la sélection et le rend en pages WebP.

    Renvoie ``{rev, ok, page_count, errors, log, mode}`` ; une erreur LaTeX ne lève pas
    d'exception (``ok`` vaut ``False`` et ``errors`` contient les blocs lisibles).
    """
    fmt = _normalize_format(answer_format)
    cols = 2 if int(columns) == 2 else 1
    if not selected_questions:
        raise ConceptionError("Aucune question sélectionnée.")
    if len(selected_questions) > MAX_QUESTIONS:
        raise ConceptionError(f"Sélection trop volumineuse (maximum {MAX_QUESTIONS} questions).")

    base = Path(base_dir).resolve()
    reporter.update(5, "Lecture de la banque de questions…")
    selection, tex, mode, rev = _prepare_preview(
        base, level, subject, selected_questions, fmt, cols, bool(show_themes), bool(is_solution)
    )
    total = sum(len(items) for items in selection.values())
    reporter.log(f"{total} question(s) sur {len(selection)} thème(s)")
    rev_dir = Path(preview_dir) / rev

    cached = read_preview_meta(preview_dir, rev)
    if cached and cached.get("ok"):
        reporter.update(100, "Aperçu déjà disponible")
        return cached

    rev_dir.mkdir(parents=True, exist_ok=True)
    build_dir = rev_dir / f"build-{uuid.uuid4().hex[:8]}"
    build_dir.mkdir()
    try:
        _link_project_dirs(base, build_dir)
        (build_dir / PREVIEW_TEX).write_text(tex, encoding="utf-8")
        if reporter.cancelled():
            return _cancelled_result(rev, mode)

        reporter.update(20, "Compilation LaTeX…")
        reporter.log(f"Compilation pdflatex (mode {mode})")
        cmd = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", PREVIEW_TEX]
        try:
            rc, out, err = run_latex_compilation(cmd, cwd=str(build_dir), timeout=PDFLATEX_TIMEOUT_S)
        except FileNotFoundError:
            rc, out, err = -1, "", "pdflatex est introuvable : installez une distribution TeX (TeX Live)."

        pdf_path = build_dir / "preview.pdf"
        log_path = build_dir / "preview.log"
        log_text = _read_text(log_path) if log_path.is_file() else ""
        if rc != 0 or not pdf_path.is_file():
            errors = extract_latex_errors(log_text)
            if not errors:
                detail = (err or out or "").strip().splitlines()
                errors = [detail[-1] if detail else f"Échec de la compilation LaTeX (code {rc})."]
            meta = {
                "rev": rev,
                "ok": False,
                "page_count": 0,
                "errors": errors[:MAX_ERRORS],
                "log": _tail(log_text or f"{out}\n{err}".strip()),
                "mode": mode,
            }
            reporter.log(errors[0], level="error")
            _write_meta(rev_dir, meta)
            return meta

        reporter.update(70, "Rendu des pages en WebP…")
        page_count = _render_webp_pages(pdf_path, rev_dir, reporter)
        if reporter.cancelled():
            return _cancelled_result(rev, mode)
        meta = {"rev": rev, "ok": True, "page_count": page_count, "errors": [], "log": "", "mode": mode}
        _write_meta(rev_dir, meta)
        reporter.update(100, f"Aperçu prêt ({page_count} page(s))")
        return meta
    finally:
        shutil.rmtree(build_dir, ignore_errors=True)


# --------------------------------------------------------------------------- loupe (question seule)


def _loupe_selection(theme: Any, question_id: Any) -> list[dict[str, Any]]:
    _validate_name(theme, "Thème")
    if not isinstance(question_id, str) or not _QID_RE.fullmatch(question_id):
        raise ConceptionError("Identifiant de question invalide.")
    return [{"theme": theme, "id": question_id}]


def find_cached_loupe(
    base_dir: Path,
    preview_dir: Path,
    level: str,
    subject: str,
    theme: str,
    question_id: str,
    answer_format: str = "qcm",
    is_solution: bool = False,
) -> dict[str, Any] | None:
    """Aperçu loupe déjà compilé avec succès (``page_1.webp`` présent) ou ``None``.

    Le ``rev`` est recalculé à partir de la question relue dans la banque : toute
    modification du fichier ``.tex`` invalide donc naturellement le cache.
    """
    fmt = _normalize_format(answer_format)
    selected = _loupe_selection(theme, question_id)
    base = Path(base_dir).resolve()
    _selection, _tex, _mode, rev = _prepare_preview(
        base, level, subject, selected, fmt, LOUPE_COLUMNS, False, bool(is_solution)
    )
    meta = read_preview_meta(preview_dir, rev)
    if not meta or not meta.get("ok") or not get_preview_page_path(preview_dir, rev, 1).is_file():
        return None
    return {**meta, "rev": rev, "question_id": question_id, "theme": theme}


def compile_question_loupe(
    reporter: Any,
    base_dir: Path,
    preview_dir: Path,
    level: str,
    subject: str,
    theme: str,
    question_id: str,
    answer_format: str = "qcm",
    is_solution: bool = False,
) -> dict[str, Any]:
    """Aperçu instantané d'une question seule (1 colonne, sans titre de thème)."""
    result = compile_preview_pdf(
        reporter,
        base_dir,
        preview_dir,
        level,
        subject,
        _loupe_selection(theme, question_id),
        answer_format=answer_format,
        columns=LOUPE_COLUMNS,
        show_themes=False,
        is_solution=is_solution,
    )
    return {**result, "question_id": question_id, "theme": theme}


# --------------------------------------------------------------------------- classes & génération complète


def list_available_classes(base_dir: Path) -> list[str]:
    """Liste les noms des classes (``data/*.csv`` et ``data/classes/*.csv``), sans lire les élèves."""
    return list_classes(base_dir)


def generate_evaluation_job(
    reporter: Any,
    base_dir: Path,
    *,
    classe: str,
    level: str,
    subject: str,
    selected_questions: list[dict[str, Any]],
    eval_name: str = "",
    answer_format: str = "qcm",
    columns: int = 2,
    paper_format: str = "A4",
    two_versions: bool = False,
    split_manual_ab: bool = False,
    anonymous_mode: bool = False,
    shuffle: bool = False,
    show_themes: bool = True,
) -> dict[str, Any]:
    """Génère une évaluation complète (sujet PDF, corrigé PDF, answer_key, layout) dans ``evaluations/``.

    Enveloppe Web : valide les entrées puis délègue à :func:`core.generation.generate_evaluation`.
    """
    base = Path(base_dir).resolve()
    clean_class = _validate_name(classe, "Classe")
    clean_level = _validate_name(level, "Niveau")
    clean_subject = _validate_name(subject, "Matière")
    fmt = _normalize_format(answer_format)

    selection = resolve_selection(base, clean_level, clean_subject, selected_questions)
    if not selection:
        raise ConceptionError("Sélectionnez au moins une question avant de générer.")
    selected_data = [(theme, [qid for qid, _ in items]) for theme, items in selection.items()]
    manual_ab_targets: dict[str, dict[str, str]] = {}
    for item in selected_questions:
        if isinstance(item, dict):
            ab = str(item.get("ab") or "AB").upper()
            if ab in ("A", "B"):
                t_name = str(item.get("theme") or "")
                q_id = str(item.get("id") or "")
                if t_name and q_id:
                    manual_ab_targets.setdefault(t_name, {})[q_id] = ab

    try:
        return generate_evaluation(
            base,
            classe=clean_class,
            level=clean_level,
            subject=clean_subject,
            selected_data=selected_data,
            students_csv=find_class_csv(base, clean_class),
            eval_name=eval_name,
            answer_format=fmt,
            columns=columns,
            paper_format=paper_format,
            two_versions=two_versions,
            split_manual_ab=split_manual_ab,
            manual_ab_targets=manual_ab_targets or None,
            anonymous_mode=anonymous_mode,
            shuffle=shuffle,
            show_themes=show_themes,
            reporter=reporter,
        )
    except GenerationError as exc:
        raise ConceptionError(str(exc)) from exc


def resolve_generated_pdf(base_dir: Path, eval_id: str, kind: str) -> Path:
    """Retourne le chemin sécurisé du sujet PDF ou du corrigé PDF d'une évaluation."""
    from core.evaluation_manager import get_evaluation_paths
    from web.services.correction_service import resolve_eval_dir

    if kind not in ("sujet", "corrige", "detaille"):
        raise ConceptionError("Type de PDF invalide.")
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    if kind == "corrige":
        path = eval_dir / "corrige.pdf"
    elif kind == "detaille":
        path = eval_dir / _detailed_names(eval_dir)[3]
    else:
        paths = get_evaluation_paths(str(eval_dir))
        pdf_str = paths.get("subject_pdf") or paths.get("pdf") or ""
        if not pdf_str:
            raise ConceptionError(f"PDF ({kind}) introuvable pour cette évaluation.")
        path = Path(pdf_str)
    if not path.is_file():
        raise ConceptionError(f"PDF ({kind}) introuvable pour cette évaluation.")
    return path


# --------------------------------------------------------------------------- tirage aléatoire par thèmes


def _draw_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_DRAW_PER_THEME:
        raise ConceptionError(f"Nombre de questions par thème invalide (0 à {MAX_DRAW_PER_THEME}).")
    return value


def pick_random_questions(
    base_dir: Path,
    level: str,
    subject: str,
    theme_counts: dict[str, int],
    answer_format: str = "qcm",
    bank_source: str = "all",
    seed: int | None = None,
    exclude_qids: set[str] | list[str] | None = None,
    exclude_class: str | None = None,
) -> list[dict[str, Any]]:
    """Tire ``N`` questions compatibles (sans doublon) par thème demandé.

    ``bank_source`` : ``all`` (statiques + dynamiques), ``static`` ou ``dynamic``. Les questions
    tirées conservent l'ordre de la banque au sein de chaque thème, thèmes dans l'ordre demandé.
    ``exclude_class`` : écarte aussi les questions déjà posées à cette classe (index ``studio.db``,
    repli sur le suivi par fichiers).
    """
    fmt = _normalize_format(answer_format)
    if bank_source not in BANK_SOURCES:
        raise ConceptionError("Source de questions invalide.")
    if not isinstance(theme_counts, dict) or not theme_counts:
        raise ConceptionError("Choisissez au moins un thème pour le tirage.")
    if len(theme_counts) > MAX_DRAW_THEMES:
        raise ConceptionError("Trop de thèmes demandés.")
    excluded = {str(q).strip() for q in (exclude_qids or []) if str(q).strip()}
    requests = [(_validate_name(theme, "Thème"), _draw_count(n)) for theme, n in theme_counts.items()]
    if exclude_class:
        excluded |= asked_qids(base_dir, _validate_name(exclude_class, "Classe"))
    db = _bank_index(base_dir)  # un seul rafraîchissement de l'index pour tout le tirage
    rng = random.Random(seed)
    picked: list[dict[str, Any]] = []
    for theme, count in requests:
        if count == 0:
            continue
        pool = [
            q
            for q in list_questions(base_dir, level, subject, theme, fmt, _db=db or False)
            if q["compatible"]
            and (bank_source == "all" or q["dynamic"] == (bank_source == "dynamic"))
            and q["id"] not in excluded
        ]
        for index in sorted(rng.sample(range(len(pool)), min(count, len(pool)))):
            q = pool[index]
            picked.append(
                {
                    "theme": theme,
                    "id": q["id"],
                    "preview_text": q["preview_text"],
                    "latex": q["latex"],
                    "dynamic": q["dynamic"],
                }
            )
    if len(picked) > MAX_QUESTIONS:
        raise ConceptionError(f"Tirage trop volumineux (maximum {MAX_QUESTIONS} questions).")
    return picked


def asked_qids(base_dir: Path, classe: str) -> set[str]:
    """Identifiants (bruts et normalisés A/B) déjà posés à ``classe`` (« Déjà posée »)."""
    db = studio_db.open_db(base_dir)
    if db is not None:
        try:
            db.sync_evaluations(base_dir)
            return db.asked_qids(classe)
        except Exception as exc:
            studio_db.logger.warning("[studio.db] repli sur le suivi par fichiers : %s", exc)
    from core.student_tracker import collect_class_questions_tracking

    data = collect_class_questions_tracking(str(base_dir), classe)
    return {v for q in data.get("questions", []) for v in (q["qid"], *q.get("variants", []))}


def search_questions(
    base_dir: Path,
    *,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    answer_format: str | None = None,
    text: str | None = None,
    exclude_class: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Recherche multi-critères dans toute la banque (index ``studio.db``).

    Critères facultatifs : niveau (origine ou tag ``% niveaux:``), matière, thème, compétence
    (``% skill:``), difficulté (``% diff:``), format compatible, texte libre, et exclusion des
    questions déjà posées à une classe. Lève ``ConceptionError`` si l'index est indisponible.
    """
    for value, label in ((level, "Niveau"), (subject, "Matière"), (theme, "Thème"), (exclude_class, "Classe")):
        if value is not None:
            _validate_name(value, label)
    fmt = _normalize_format(answer_format) if answer_format else None
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_MAX:
        raise ConceptionError(f"Limite invalide (1 à {SEARCH_MAX}).")
    for value, label in ((skill, "Compétence"), (diff, "Difficulté"), (text, "Texte")):
        if value is not None and (not isinstance(value, str) or len(value) > 200):
            raise ConceptionError(f"{label} invalide.")
    db = _bank_index(base_dir)
    if db is None:
        raise ConceptionError("Index de la banque (studio.db) indisponible.")
    try:
        if exclude_class:
            db.sync_evaluations(base_dir)
        return db.query_questions(
            level=level,
            subject=subject,
            theme=theme,
            skill=skill or None,
            diff=diff or None,
            answer_format=fmt,
            text=text or None,
            exclude_class=exclude_class,
            limit=limit,
        )
    except ConceptionError:
        raise
    except Exception as exc:
        raise ConceptionError(f"Recherche impossible : {exc}") from exc


# --------------------------------------------------------------------------- générateur IA de questions


def _normalize_ai_theme(value: Any) -> str:
    """Convertit un libellé de thème saisi à la main (« calcul littéral ») en nom de fichier sûr."""
    if not isinstance(value, str):
        raise ConceptionError("Thème invalide.")
    raw = value.strip()
    if ".." in raw or "/" in raw or "\\" in raw:
        raise ConceptionError("Thème invalide.")
    if raw.lower().endswith(".tex"):
        raw = raw[:-4]
    ascii_text = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9-]+", "-", ascii_text.lower()).strip("-")
    return _validate_name(slug, "Thème")


def check_ai_request(
    base_dir: Path,
    privacy_state: Any,
    *,
    topic: str,
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    answer_format: str = "qcm",
    engine: str = "auto",
) -> dict[str, Any]:
    """Valide une demande de génération IA (sans appel réseau) ; lève ``AIRemoteBlockedError`` si
    un moteur distant est demandé alors que le verrou « local uniquement » est actif."""
    fmt = _normalize_format(answer_format)
    _subject_dir(base_dir, level, subject)
    clean_theme = _normalize_ai_theme(theme)
    clean_topic = " ".join(str(topic or "").split())
    if not clean_topic or len(clean_topic) > AI_TOPIC_MAX:
        raise ConceptionError(f"Sujet / notion requis ({AI_TOPIC_MAX} caractères maximum).")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= AI_MAX_COUNT:
        raise ConceptionError(f"Nombre de questions invalide (1 à {AI_MAX_COUNT}).")
    eng = str(engine or "").strip().lower()
    if eng not in AI_ENGINES:
        raise ConceptionError("Moteur d'IA inconnu.")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None and privacy_state.local_only:
        raise AIRemoteBlockedError(
            "Mode local verrouillé : seuls les moteurs locaux (Ollama) sont autorisés pour la génération."
        )
    if llm.is_compat_engine(eng) and eng not in llm.LEGACY_ENGINES and llm.active_profile_id() != eng:
        raise ConceptionError(
            f"{llm.get_profile(eng).name} n'est pas le moteur IA actif : configurez-le dans Paramètres."
        )
    return {"topic": clean_topic, "theme": clean_theme, "format": fmt, "engine": eng, "count": count}


def active_llm_profile() -> dict[str, Any] | None:
    """Profil OpenAI-compatible actif (Paramètres) pour le sélecteur de moteur, ou ``None``."""
    provider = llm.active_profile_id()
    if not provider:
        return None
    prof = llm.get_profile(provider)
    return {
        "id": prof.id,
        "name": prof.name,
        "badge": prof.badge,
        "tier_label": prof.tier_label,
        "local": prof.local,
        "warning": prof.warning,
    }


def _ollama_base_url() -> str:
    from urllib.parse import urlsplit

    from core import config

    raw = str(config.ollama_host() or "http://localhost:11434").strip().rstrip("/")
    if "://" not in raw:
        raw = f"http://{raw}"
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or (parts.hostname or "") not in _LOCAL_HOSTS:
        raise AIRemoteBlockedError("Ollama doit tourner en local (localhost) pour rester 100 % local.")
    return raw


def _run_ollama_generation(prompt: str, timeout: int = AI_TIMEOUT_S) -> str:
    """Génération via Ollama local, par le connecteur unifié OpenAI-compatible (``/v1``).

    Profil Ollama actif dans Paramètres : son modèle est utilisé ; sinon ``ai.ollama_generation_model``.
    Hôte vérifié par ``_ollama_base_url`` : uniquement localhost / 127.0.0.1 / ::1.
    """
    from core import ai_service, config

    base_url = _ollama_base_url()
    try:
        client = llm.engine_client("ollama", timeout=timeout) if llm.active_profile_id() == "ollama" else None
        if client is None:
            model = str(config.get("ai", "ollama_generation_model", "") or OLLAMA_DEFAULT_MODEL)
            client = llm.OpenAICompatClient(f"{base_url}/v1", model=model, timeout=timeout, profile="ollama")
        text, _label = ai_service.run_compat_generation(client, prompt)
    except llm.LLMError as exc:
        raise ConceptionError(f"Ollama indisponible : {exc}") from exc
    return text


def _structural_check(card: dict[str, Any], fmt: str) -> tuple[bool, str | None]:
    if fmt == "short":
        if not card.get("is_short"):
            return False, "Aucune réponse courte (\\reponsecourte) détectée."
        return True, None
    if not card.get("correct_choices"):
        return False, "Aucune bonne réponse (\\correctchoice) détectée."
    if not card.get("wrong_choices"):
        return False, "Aucun distracteur (\\wrongchoice) détecté."
    return True, None


def generate_ai_questions_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    *,
    topic: str,
    level: str,
    subject: str,
    theme: str,
    count: int = 3,
    answer_format: str = "qcm",
    engine: str = "auto",
    validate: bool = True,
) -> dict[str, Any]:
    """Génère des questions par IA et renvoie des cartes à relire (rien n'est écrit dans la banque).

    Retourne ``{ok, cards: [{id, theme, latex, preview, valid, error}], engine, errors}``.
    """
    from core import ai_service

    base = Path(base_dir).resolve()
    req = check_ai_request(
        base,
        privacy_state,
        topic=topic,
        level=level,
        subject=subject,
        theme=theme,
        count=count,
        answer_format=answer_format,
        engine=engine,
    )
    fmt, eng, theme = req["format"], req["engine"], req["theme"]
    theme_path = _subject_dir(base, level, subject) / f"{theme}.tex"
    target = str(theme_path) if theme_path.is_file() else ""

    reporter.update(5, "Préparation du prompt…")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None:
        try:
            privacy_state.record_call(eng, "Conception · génération de questions")
        except RuntimeError as exc:
            raise AIRemoteBlockedError(str(exc)) from exc

    existing = ai_service.get_all_existing_ids(str(base))
    base_start_num = ai_service.get_next_available_id_number(target, theme) if target else 1
    parsed: list[dict[str, Any]] = []
    generated_summaries: list[str] = []
    seen_statements: set[str] = set()
    engine_info = eng
    target_count = req["count"]
    max_batches = max(1, (target_count + AI_BATCH_SIZE - 1) // AI_BATCH_SIZE + 1)

    for batch_idx in range(max_batches):
        remaining = target_count - len(parsed)
        if remaining <= 0 or reporter.cancelled():
            break
        batch_count = min(AI_BATCH_SIZE, remaining)
        batch_label = (
            f"lot {batch_idx + 1} ({len(parsed)}/{target_count})"
            if target_count > AI_BATCH_SIZE
            else eng
        )
        prompt = ai_service.build_generation_prompt(
            req["topic"],
            level,
            subject,
            theme,
            batch_count,
            target_path=target,
            question_format=fmt,
            start_num_override=base_start_num + len(parsed),
            already_generated=generated_summaries,
        )

        reporter.update(
            min(55, 15 + int(40 * len(parsed) / max(target_count, 1))),
            f"Génération IA en cours ({batch_label})…",
        )
        stop_hb = threading.Event()
        started_at = time.monotonic()

        def _heartbeat(
            lbl: str = batch_label,
            base_pct: int = min(50, 15 + int(35 * len(parsed) / max(target_count, 1))),
            ev: threading.Event = stop_hb,
            t0: float = started_at,
        ) -> None:
            while not ev.wait(2.0):
                if reporter.cancelled():
                    break
                elapsed = int(time.monotonic() - t0)
                pct = min(58, base_pct + elapsed // 3)
                reporter.update(pct, f"Génération IA en cours ({lbl})… {elapsed}s")

        hb_thread = threading.Thread(target=_heartbeat, daemon=True)
        hb_thread.start()
        try:
            if eng == "ollama":
                raw, engine_info = _run_ollama_generation(prompt), "Ollama (local)"
            else:
                # Albert historique (hors profil actif) : modèle rapide imposé ; profil actif → son modèle
                legacy_albert = eng == "albert" and llm.active_profile_id() != "albert"
                result = ai_service.run_unified_ai_generation(
                    prompt,
                    engine=eng,
                    agy_model="openweight-medium" if legacy_albert else None,
                    timeout_seconds=AI_TIMEOUT_S,
                    on_status_callback=lambda message: reporter.log(str(message)),
                )
                raw, engine_info = (result[0], str(result[1])) if isinstance(result, tuple) else (result, eng)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)
        if reporter.cancelled():
            return {"ok": False, "cards": [], "engine": engine_info, "errors": ["Annulé"]}

        latex = ai_service.sanitize_latex_code(str(raw or ""))
        batch_cards = ai_service.parse_questions_into_cards(latex, theme, existing)[:remaining]
        if not batch_cards:
            break
        added_in_batch = 0
        for card in batch_cards:
            stmt_plain = re.sub(r"\s+", " ", latex_to_plain_display(card.get("statement", ""))).strip()
            stmt_key = stmt_plain.lower()
            if stmt_key and stmt_key in seen_statements:
                continue
            if stmt_key:
                seen_statements.add(stmt_key)
            existing.add(card["qid"])
            parsed.append(card)
            added_in_batch += 1
            snippet = stmt_plain[:87] + "…" if len(stmt_plain) > 90 else stmt_plain
            generated_summaries.append(f"{card['qid']}: {snippet}")
            if len(parsed) >= target_count:
                break
        if added_in_batch == 0:
            break

    if reporter.cancelled():
        return {"ok": False, "cards": [], "engine": engine_info, "errors": ["Annulé"]}

    reporter.update(60, "Analyse des questions générées…")
    parsed = parsed[:target_count]
    from core.compiler import find_pdflatex

    can_sandbox = (
        validate
        and find_pdflatex() is not None
        and app_file(base, "src", "preamble.tex").is_file()
        and app_file(base, "core").is_dir()
    )
    cards = []
    for index, card in enumerate(parsed):
        valid, error = _structural_check(card, fmt)
        if valid and can_sandbox:
            pct = 60 + 35 * index / max(len(parsed), 1)
            reporter.update(pct, f"Validation LaTeX {index + 1}/{len(parsed)}…")
            ok, err = ai_service.validate_questions_sandbox(
                str(base), card["raw_latex"], theme, short_answer_mode=fmt == "short"
            )
            valid, error = bool(ok), (None if ok else _tail(str(err or "Erreur LaTeX.")))
        statement = latex_to_plain_display(resolve_qcmoucourt(card.get("statement", ""), answer_format=fmt))
        cards.append(
            {
                "id": card["qid"],
                "theme": theme,
                "latex": card["raw_latex"],
                "preview": _truncate(statement),
                "valid": valid,
                "error": error,
            }
        )
    if not cards:
        reporter.update(100, "Aucune question exploitable.")
        return {
            "ok": False,
            "cards": [],
            "engine": engine_info,
            "errors": ["L'IA n'a renvoyé aucune question exploitable."],
        }
    reporter.update(100, f"{len(cards)} question(s) générée(s) — à relire avant ajout.")
    return {"ok": True, "cards": cards, "engine": engine_info, "errors": []}


def _braces_balanced(text: str) -> bool:
    depth, index = 0, 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
        index += 1
    return depth == 0


def _bank_question_ids(base: Path) -> set[str]:
    ids: set[str] = set()
    root = _questions_root(base)
    if root.is_dir():
        for path in root.rglob("*.tex"):
            if path.is_file():
                ids.update(m.group(2).strip() for m in _QUESTION_HEAD_RE.finditer(_read_text(path)))
    return ids


def _validate_element_block(latex_block: Any, theme: str) -> tuple[str, str]:
    """``(bloc nettoyé, identifiant)`` d'un unique ``\\element{theme}{…}`` contenant une seule question."""
    if not isinstance(latex_block, str) or not latex_block.strip():
        raise ConceptionError("Bloc LaTeX vide.")
    block = latex_block.strip().replace("\r\n", "\n")
    if len(block) > AI_BLOCK_MAX:
        raise ConceptionError("Bloc LaTeX trop volumineux.")
    if _FORBIDDEN_TEX_RE.search(block):
        raise ConceptionError("Commande LaTeX interdite dans le bloc (\\input, \\write, \\def…).")
    groups = _ELEMENT_RE.findall(block)
    if groups != [theme] or not re.match(rf"\\element\s*\{{{re.escape(theme)}\}}\s*\{{", block):
        raise ConceptionError(f"Le bloc doit être un unique \\element{{{theme}}}{{…}}.")
    if not block.endswith("}") or not _braces_balanced(block):
        raise ConceptionError("Accolades déséquilibrées dans le bloc LaTeX.")
    heads = _QUESTION_HEAD_RE.findall(block)
    if len(heads) != 1:
        raise ConceptionError("Le bloc doit contenir exactement une question.")
    env, qid = heads[0][0], heads[0][1].strip()
    if not _QID_RE.fullmatch(qid) or "_" in qid or is_dynamic_qid(qid):
        raise ConceptionError("Identifiant de question invalide (tirets uniquement, pas de « dyn- »).")
    if f"\\end{{{env}}}" not in block:
        raise ConceptionError("Question non refermée.")
    if len(extract_all_elements(block, theme)) != 1:
        raise ConceptionError("Bloc \\element illisible.")
    return block, qid


def save_generated_question(
    base_dir: Path, level: str, subject: str, theme: str, latex_block: str
) -> dict[str, Any]:
    """Ajoute un bloc ``\\element{theme}{…}`` validé à ``<banque>/<niveau>/<matière>/<thème>.tex``.

    Écriture atomique ; le fichier est créé s'il n'existe pas. Refuse tout identifiant déjà présent
    dans la banque.
    """
    base = Path(base_dir).resolve()
    subject_dir = _subject_dir(base, level, subject)
    _validate_name(theme, "Thème")
    if theme.endswith(".tex") or theme == SNIPPETS_DIRNAME:
        raise ConceptionError("Thème invalide.")
    path = subject_dir / f"{theme}.tex"
    if not path.resolve().is_relative_to(subject_dir.resolve()) or (path.exists() and not path.is_file()):
        raise ConceptionError("Thème invalide.")
    block, qid = _validate_element_block(latex_block, theme)
    if qid in _bank_question_ids(base):
        raise ConceptionError(f"Identifiant déjà utilisé dans la banque : {qid}.")

    created = not path.is_file()
    existing = "" if created else _read_text(path)
    content = f"{existing.rstrip()}\n\n{block}\n" if existing.strip() else f"{block}\n"
    tmp = subject_dir / f".{theme}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "theme": theme, "id": qid, "created": created}


# --------------------------------------------------------------------------- corrigé détaillé (IA) pour Pronote

DETAIL_LEVELS = frozenset({"standard", "approfondi", "concis"})
DETAILED_CUSTOM_MAX = 500
DETAILED_TEX_MAX = 400_000
DETAILED_TIMEOUT_S = 180
# Corrigé complet (préambule inclus) : on n'interdit que les primitives d'E/S et l'accès hors du dossier.
_DETAILED_FORBIDDEN_RE = re.compile(
    # Fin de mot de contrôle TeX = premier caractère non-lettre (\openin5, \read16… doivent être bloqués)
    r"\\(?:write|immediate|openout|openin|read|directlua|catcode|special)(?![A-Za-z])"
    r"|\\(?:input|include)\s*\{\s*(?:/|~|[A-Za-z]:|[^}]*\.\.)"
    r"|\\input\s+[^\s{]"
)


def _detailed_names(eval_dir: Path) -> tuple[str, str, str, str]:
    """(classe, matière, nom .tex, nom .pdf) du corrigé détaillé, alignés sur ``core.detailed_solution``."""
    meta: dict[str, Any] = {}
    try:
        meta = json.loads((eval_dir / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    classe = str(meta.get("classe") or eval_dir.parent.name)
    subject = str(meta.get("subject") or "matiere")
    safe_cls = re.sub(r"[^a-zA-Z0-9_-]+", "_", classe or "classe")
    safe_subj = re.sub(r"[^a-zA-Z0-9_-]+", "_", subject or "matiere")
    return classe, subject, f"corrige_detaille_{safe_cls}_{safe_subj}.tex", f"corrige_detaille_{safe_cls}_{safe_subj}.pdf"


def list_generated_evaluations(base_dir: Path, limit: int = 60) -> list[dict[str, str]]:
    """Évaluations générées (dossier avec ``source.tex``), plus récentes d'abord, sans données élèves."""
    from web.services.correction_service import CorrectionError, _split_eval_id, make_eval_id

    root = (Path(base_dir).resolve() / "evaluations").resolve()
    if not root.is_dir():
        return []
    found: list[tuple[str, dict[str, str]]] = []
    for class_dir in root.iterdir():
        if not class_dir.is_dir() or class_dir.name.startswith((".", "_")):
            continue
        for eval_dir in class_dir.iterdir():
            if not (eval_dir / "source.tex").is_file():
                continue
            eval_id = make_eval_id(class_dir.name, eval_dir.name)
            try:
                _split_eval_id(eval_id)
            except CorrectionError:
                continue
            _cls, _subj, _tex, pdf_name = _detailed_names(eval_dir)
            found.append(
                (
                    eval_dir.name,
                    {
                        "id": eval_id,
                        "label": f"{class_dir.name} · {eval_dir.name}",
                        "has_detailed": "1" if (eval_dir / pdf_name).is_file() else "",
                    },
                )
            )
    found.sort(key=lambda item: item[0], reverse=True)  # noms préfixés par la date AAAA-MM-JJ
    return [item for _key, item in found[:limit]]


def _resolve_generated_eval(base_dir: Path, eval_id: str) -> Path:
    from web.services.correction_service import CorrectionError, CorrectionNotFoundError, resolve_eval_dir

    try:
        eval_dir = resolve_eval_dir(base_dir, eval_id)
    except CorrectionNotFoundError:
        raise  # 404 côté routeur
    except CorrectionError as exc:
        raise ConceptionError(str(exc)) from exc
    if not (eval_dir / "source.tex").is_file():
        raise ConceptionError("Cette évaluation n'a pas de sujet généré (source.tex manquant).")
    return eval_dir


def check_detailed_solution_request(
    base_dir: Path,
    privacy_state: Any,
    *,
    eval_id: str,
    engine: str = "auto",
    detail_level: str = "standard",
    custom_instructions: str = "",
) -> dict[str, Any]:
    """Valide une demande de corrigé détaillé (sans appel réseau) ; lève ``AIRemoteBlockedError``
    si un moteur distant est demandé alors que le verrou « local uniquement » est actif."""
    eval_dir = _resolve_generated_eval(base_dir, eval_id)
    eng = str(engine or "").strip().lower()
    if eng not in AI_ENGINES:
        raise ConceptionError("Moteur d'IA inconnu.")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None and privacy_state.local_only:
        raise AIRemoteBlockedError(
            "Mode local verrouillé : seuls les moteurs locaux (Ollama) sont autorisés pour le corrigé détaillé."
        )
    if llm.is_compat_engine(eng) and eng not in llm.LEGACY_ENGINES and llm.active_profile_id() != eng:
        raise ConceptionError(
            f"{llm.get_profile(eng).name} n'est pas le moteur IA actif : configurez-le dans Paramètres."
        )
    level = str(detail_level or "standard").strip().lower()
    if level not in DETAIL_LEVELS:
        raise ConceptionError("Niveau de détail invalide.")
    custom = " ".join(str(custom_instructions or "").split())
    if len(custom) > DETAILED_CUSTOM_MAX:
        raise ConceptionError(f"Consignes trop longues ({DETAILED_CUSTOM_MAX} caractères maximum).")
    return {"eval_dir": eval_dir, "engine": eng, "detail_level": level, "custom": custom}


def _compile_detailed(base: Path, eval_dir: Path, tex_code: str) -> dict[str, Any]:
    from core.detailed_solution import compile_detailed_solution_tex

    classe, subject, _tex, _pdf = _detailed_names(eval_dir)
    try:
        return compile_detailed_solution_tex(str(base), tex_code, str(eval_dir), classe, subject)
    except RuntimeError as exc:
        errors = extract_latex_errors(str(exc))
        raise ConceptionError(
            "Compilation LaTeX du corrigé détaillé impossible : "
            + ("\n".join(errors[:3]) if errors else _tail(str(exc))[-800:])
        ) from exc


def generate_detailed_solution_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    *,
    eval_id: str,
    engine: str = "auto",
    detail_level: str = "standard",
    include_tips: bool = True,
    explain_distractors: bool = False,
    custom_instructions: str = "",
) -> dict[str, Any]:
    """Rédige (IA) puis compile le corrigé détaillé A4 d'une évaluation générée, prêt pour Pronote.

    Seuls les énoncés et réponses attendues partent vers l'IA (aucune donnée d'élève).
    Retourne ``{ok, eval_id, pdf_name, engine, missing_qids, tex}``.
    """
    from core.detailed_solution import generate_detailed_solution_tex

    base = Path(base_dir).resolve()
    req = check_detailed_solution_request(
        base,
        privacy_state,
        eval_id=eval_id,
        engine=engine,
        detail_level=detail_level,
        custom_instructions=custom_instructions,
    )
    eval_dir, eng = req["eval_dir"], req["engine"]
    if eng in AI_REMOTE_ENGINES and privacy_state is not None:
        try:
            privacy_state.record_call(eng, "Conception · corrigé détaillé Pronote")
        except RuntimeError as exc:
            raise AIRemoteBlockedError(str(exc)) from exc

    reporter.update(5, "Extraction des questions de l'évaluation…")
    progress = {"pct": 10}

    def _status(message: Any) -> None:
        progress["pct"] = min(85, progress["pct"] + 5)
        reporter.update(progress["pct"], str(message))

    try:
        gen = generate_detailed_solution_tex(
            str(eval_dir),
            engine=eng,
            detail_level=req["detail_level"],
            include_tips=bool(include_tips),
            explain_distractors=bool(explain_distractors),
            custom_instructions=req["custom"],
            timeout_seconds=DETAILED_TIMEOUT_S,
            on_status_callback=_status,
        )
    except FileNotFoundError as exc:
        raise ConceptionError(str(exc)) from exc
    if reporter.cancelled():
        return {"ok": False, "eval_id": eval_id, "errors": ["Annulé"]}

    reporter.update(88, f"Compilation LaTeX du corrigé détaillé ({gen['engine_info']})…")
    comp = _compile_detailed(base, eval_dir, gen["tex_code"])
    missing = list(gen.get("missing_qids") or [])
    msg = f"Corrigé détaillé prêt : {comp['pdf_name']}"
    if missing:
        msg += f" ({len(missing)} question(s) non détaillée(s) par l'IA)"
    reporter.update(100, msg)
    return {
        "ok": True,
        "eval_id": eval_id,
        "pdf_name": comp["pdf_name"],
        "engine": str(gen.get("engine_info") or eng),
        "missing_qids": missing,
        "tex": gen["tex_code"],
    }


def read_detailed_solution(base_dir: Path, eval_id: str) -> dict[str, Any]:
    """Code LaTeX existant du corrigé détaillé (éditable) et présence du PDF."""
    eval_dir = _resolve_generated_eval(Path(base_dir).resolve(), eval_id)
    _cls, _subj, tex_name, pdf_name = _detailed_names(eval_dir)
    tex_path = eval_dir / tex_name
    tex = _read_text(tex_path) if tex_path.is_file() else ""
    return {"eval_id": eval_id, "tex": tex, "has_pdf": (eval_dir / pdf_name).is_file(), "pdf_name": pdf_name}


def recompile_detailed_solution_job(reporter: Any, base_dir: Path, *, eval_id: str, tex: str) -> dict[str, Any]:
    """Recompile le LaTeX du corrigé détaillé édité par l'enseignant (sans relancer l'IA)."""
    base = Path(base_dir).resolve()
    eval_dir = _resolve_generated_eval(base, eval_id)
    code = str(tex or "")
    if not code.strip() or len(code) > DETAILED_TEX_MAX:
        raise ConceptionError("Code LaTeX du corrigé détaillé vide ou trop volumineux.")
    if _DETAILED_FORBIDDEN_RE.search(code):
        raise ConceptionError("Commande LaTeX interdite dans le corrigé détaillé (E/S fichier ou chemin hors du projet).")
    reporter.update(20, "Compilation du LaTeX édité…")
    comp = _compile_detailed(base, eval_dir, code)
    reporter.update(100, f"PDF recompilé : {comp['pdf_name']}")
    return {"ok": True, "eval_id": eval_id, "pdf_name": comp["pdf_name"]}
