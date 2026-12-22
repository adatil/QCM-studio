# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gestionnaire de banque (``/banque``) : exploration multi-critères et édition des questions.

Phase 7.1 : les fichiers ``.tex`` de la banque active (:func:`core.paths.bank_root`) restent la
**seule source de vérité** ; ``studio.db`` sert d'index de recherche et est rafraîchi juste après
chaque écriture. Toute écriture :

1. passe par le modèle :class:`core.question_model.Question` (éditeur visuel) ou par le contrôle
   d'un bloc ``\\element`` brut (``conception_service._validate_element_block`` : une seule
   question, pas de ``\\input`` / ``\\write`` / ``\\def``…) ;
2. est validée par ``utils.linter.check_file`` sur une **copie temporaire** du fichier (seules les
   erreurs *nouvelles* bloquent : un défaut ancien ailleurs dans le fichier n'empêche pas d'éditer) ;
3. est atomique (fichier temporaire + ``os.replace``) et confinée à la banque (chemins relatifs
   validés, résolution vérifiée, dossiers ``snippets`` et cachés refusés).

Code Python : les blocs ```` ```python ```` de l'éditeur visuel deviennent des fichiers
``<dossier du thème>/snippets/<nom>.py`` (indentation conservée) appelés par ``\\codeSNT{nom}``.
Ils sont écrits après validation du linter, jamais en écrasant un snippet partagé avec une autre
question. À la lecture, ces snippets sont rechargés pour ouvrir la question en mode visuel.

Les messages d'erreur sont destinés aux enseignants : jamais de journal LaTeX brut.
"""

from __future__ import annotations

import io
import json
import os
import posixpath
import re
import tempfile
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Any

import numpy as np

from core import bank_levels, bank_subjects, studio_db
from core.latex_engine import extract_balanced_block
from core.paths import bank_root
from core.question_import_export import (
    csv_template,
    export_questions_csv,
    parse_import_payload,
)
from core.question_model import (
    DIFF_MAX,
    DIFF_MIN,
    MAX_CODE_BLOCKS,
    MAX_LEVELS,
    MAX_SKILL,
    MAX_SNIPPET,
    ORIGIN_EDITOR,
    Question,
    QuestionModelError,
    SnippetLoader,
    referenced_snippets,
    render_latex,
    try_from_latex,
    validate_code,
    validate_id,
    validate_snippet_name,
    validate_theme,
)
from web.services import conception_service as conception_svc

__all__ = [
    "BankError",
    "analyse_latex",
    "bulk_questions_action",
    "commit_import",
    "convert_question",
    "csv_template_bytes",
    "delete_question",
    "delete_theme",
    "duplicate_question",
    "export_csv",
    "export_theme_zip",
    "facets",
    "get_question",
    "import_theme_zip",
    "list_subjects",
    "merge_themes",
    "move_question",
    "preview_import",
    "remove_subject",
    "rename_theme",
    "save_question",
    "save_shared_document",
    "save_subject",
    "search",
    "upload_image",
]

QFORMATS = frozenset({"qcm", "questionmult", "short"})
SEARCH_MAX = 500
RELPATH_MAX = 300
LATEX_MAX = conception_svc.AI_BLOCK_MAX
SNIPPETS_DIRNAME = "snippets"

_PART_RE = re.compile(r"^[A-Za-z0-9À-ÿ][\w.-]{0,99}$")
# Noms de snippets historiques lus (tolérant) ; l'écriture exige validate_snippet_name (strict).
_SNIPPET_READ_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,119}$")
MAX_PENDING_SNIPPETS = 2 * MAX_CODE_BLOCKS
_LEVEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9À-ÿ][A-Za-z0-9À-ÿ-]{0,39}$")
_QHEAD_RE = re.compile(r"\\begin\{(question(?:mult)?)\}\{([^{}]*)\}")
_META_TAG_LINE_RE = re.compile(
    r"^[ \t]*(?<!\\)%[ \t]*(?:skill|comp[eé]tence|tag|niveaux|diff|difficult[eé]|difficulty)[ \t]*:[^\n]*\n?",
    re.IGNORECASE | re.MULTILINE,
)
_SNIPPET_IMAGE_RE = re.compile(r"\\snippetpath/([A-Za-z0-9][A-Za-z0-9._-]{0,119})")


class BankError(ValueError):
    """Requête invalide ou écriture refusée ; ``errors`` détaille les problèmes (linter, modèle)."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or [message]


# --------------------------------------------------------------------------- chemins & index


def _bank(base_dir: Path) -> Path:
    return bank_root(base_dir).resolve()


def _index(base_dir: Path) -> studio_db.StudioDB | None:
    """Index ``studio.db`` rafraîchi (incrémental) sur la banque active, ou ``None``."""
    db = studio_db.open_db(base_dir)
    if db is None:
        return None
    try:
        db.refresh_bank(_bank(base_dir))
    except Exception as exc:  # index indisponible : l'appelant décide du repli
        studio_db.logger.warning("[studio.db] index de la banque indisponible : %s", exc)
        return None
    return db


def _require_index(base_dir: Path) -> studio_db.StudioDB:
    db = _index(base_dir)
    if db is None:
        raise BankError("Index de la banque (studio.db) indisponible : vérifiez QCM_STUDIO_DB.")
    return db


def _validate_part(value: Any, label: str) -> str:
    if not isinstance(value, str) or ".." in value or not _PART_RE.fullmatch(value) or value == SNIPPETS_DIRNAME:
        raise BankError(f"{label} invalide.")
    return value


def _resolve_relpath(bank: Path, relpath: Any, *, must_exist: bool = True) -> tuple[Path, dict[str, str]]:
    """Chemin absolu d'un ``.tex`` de la banque + sa classification ; refuse tout chemin hors banque."""
    if not isinstance(relpath, str) or not relpath or len(relpath) > RELPATH_MAX or "\\" in relpath:
        raise BankError("Fichier invalide.")
    parts = relpath.split("/")
    if not relpath.endswith(".tex") or any(not p or p.startswith(".") or p == ".." for p in parts):
        raise BankError("Fichier invalide.")
    for part in parts[:-1]:
        _validate_part(part, "Dossier")
    _validate_part(parts[-1][:-4], "Thème")
    path = bank / relpath
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise BankError("Fichier invalide.") from exc
    if not resolved.is_relative_to(bank):
        raise BankError("Fichier invalide.")
    if must_exist and not resolved.is_file():
        raise BankError("Fichier introuvable dans la banque.")
    cls = bank_levels.classify_bank_file(bank, path)
    if cls is None:
        raise BankError("Ce fichier n'appartient pas à la banque (niveau/matière/thème).")
    return path, cls


def _locate_block(content: str, theme: str, qid: str) -> tuple[int, int]:
    """``(début, fin)`` du bloc ``\\element{theme}{…}`` contenant la question ``qid``."""
    for match in re.finditer(rf"\\element\s*\{{{re.escape(theme)}\}}", content):
        block, end = extract_balanced_block(content, match.end())
        if block is None:
            continue
        head = _QHEAD_RE.search(block)
        if head and head.group(2).strip() == qid:
            return match.start(), end
    raise BankError(f"Question introuvable dans le fichier : {qid}.")


def _bank_question_ids(bank: Path) -> dict[str, str]:
    """``{qid: chemin relatif}`` pour toute la banque (contrôle d'unicité avant création)."""
    ids: dict[str, str] = {}
    if not bank.is_dir():
        return ids
    for path in sorted(bank.rglob("*.tex")):
        rel = path.relative_to(bank)
        if any(p == SNIPPETS_DIRNAME or p.startswith(".") for p in rel.parts[:-1]) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in _QHEAD_RE.finditer(text):
            ids.setdefault(m.group(2).strip(), rel.as_posix())
    return ids


def _preview_target(cls: dict[str, str], levels: list[str], theme: str, qid: str) -> dict[str, str] | None:
    """Paramètres de la loupe ``/api/conception/loupe`` pour afficher la question, si visible."""
    if cls["layout"] == "level":
        return {"level": cls["level_home"], "subject": cls["subject"], "theme": theme, "id": qid}
    if cls["layout"] == "subject" and levels:
        return {"level": levels[0], "subject": cls["subject"], "theme": theme, "id": qid}
    return None


# --------------------------------------------------------------------------- snippets (blocs de code Python)


def _snippets_dir(path: Path) -> Path:
    """Dossier ``snippets`` du thème (même convention que ``utils.linter`` : à côté du ``.tex``)."""
    return path.parent / SNIPPETS_DIRNAME


def _read_snippet(snip_dir: Path, name: str) -> str | None:
    """Contenu de ``snip_dir/<name>.py`` ou ``None`` (nom douteux, absent, hors dossier, trop gros)."""
    if not isinstance(name, str) or ".." in name or not _SNIPPET_READ_RE.fullmatch(name):
        return None
    target = snip_dir / f"{name}.py"
    try:
        if not target.is_file() or not target.resolve().is_relative_to(snip_dir.resolve()):
            return None
        if target.stat().st_size > 4 * MAX_SNIPPET:
            return None
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _snippet_loader(snip_dir: Path | None, pending: dict[str, str] | None = None) -> SnippetLoader:
    """Snippets « en attente » (formulaire) prioritaires, puis fichiers du dossier ``snippets``."""
    waiting = pending or {}

    def load(name: str) -> str | None:
        if name in waiting:
            return waiting[name]
        return _read_snippet(snip_dir, name) if snip_dir is not None else None

    return load


def _clean_snippets(snippets: Any) -> dict[str, str]:
    """Snippets transmis par l'interface (mode brut) : noms stricts, code canonique."""
    if not snippets:
        return {}
    if not isinstance(snippets, dict) or len(snippets) > MAX_PENDING_SNIPPETS:
        raise BankError("Blocs de code invalides.")
    clean: dict[str, str] = {}
    for name, code in snippets.items():
        try:
            validate_snippet_name(name)
            if not isinstance(code, str):
                raise QuestionModelError("Bloc de code invalide.")
            clean[name] = validate_code(code) + "\n"
        except QuestionModelError as exc:
            raise BankError(str(exc)) from exc
    return clean


def _snippet_users(folder: Path, name: str, *, skip: Path, skip_content: str) -> list[str]:
    """Fichiers ``.tex`` du dossier appelant ``\\codeSNT{name}`` (``skip`` lu depuis ``skip_content``)."""
    pattern = re.compile(r"\\codeSNT\s*\{\s*" + re.escape(name) + r"\s*\}")
    users: list[str] = []
    for tex in sorted(folder.glob("*.tex")):
        text = skip_content if tex == skip else tex.read_text(encoding="utf-8", errors="replace")
        if pattern.search(text):
            users.append(tex.name)
    return users


# --------------------------------------------------------------------------- métadonnées (% skill / % niveaux / % diff)


def _clean_meta(skill: Any, levels: Any, diff: Any) -> tuple[str, list[str], int | None]:
    skill_text = " ".join(str(skill or "").split())
    if len(skill_text) > MAX_SKILL or "\n" in str(skill or "").strip():
        raise BankError(f"Compétence invalide (une ligne, {MAX_SKILL} caractères maximum).")
    if isinstance(levels, str):
        levels = levels.split(",")
    if not isinstance(levels, list):
        raise BankError("Niveaux invalides.")
    clean_levels: list[str] = []
    seen: set[str] = set()
    for raw in levels:
        level = str(raw).strip()
        if not level:
            continue
        if not _LEVEL_TOKEN_RE.fullmatch(level):
            raise BankError(f"Niveau invalide : « {level} ».")
        key = bank_levels.canon_level(level)
        if key not in seen:
            seen.add(key)
            clean_levels.append(level)
    if len(clean_levels) > MAX_LEVELS:
        raise BankError("Trop de niveaux.")
    if diff in (None, ""):
        clean_diff = None
    else:
        try:
            clean_diff = int(diff)
        except (TypeError, ValueError) as exc:
            raise BankError("Difficulté invalide (1 à 5).") from exc
        if isinstance(diff, bool) or not DIFF_MIN <= clean_diff <= DIFF_MAX:
            raise BankError("Difficulté invalide (1 à 5).")
    return skill_text, clean_levels, clean_diff


def _apply_meta_tags(block: str, skill: str, levels: list[str], diff: int | None) -> str:
    """Remplace les tags ``% skill:`` / ``% niveaux:`` / ``% diff:`` de la question du bloc."""
    head = _QHEAD_RE.search(block)
    if head is None:
        raise BankError("Le bloc doit contenir une question.")
    line_end = block.find("\n", head.end())
    if line_end == -1:
        raise BankError("La question doit commencer sur sa propre ligne.")
    before, after = block[: line_end + 1], block[line_end + 1 :]
    after = _META_TAG_LINE_RE.sub("", after)
    first = next((ln for ln in after.split("\n") if ln.strip()), "")
    indent = first[: len(first) - len(first.lstrip())] or "    "
    tags = []
    if skill:
        tags.append(f"{indent}% skill: {skill}\n")
    if levels:
        tags.append(f"{indent}% niveaux: {', '.join(levels)}\n")
    if diff is not None:
        tags.append(f"{indent}% diff: {diff}\n")
    # Après un éventuel « % origine: » placé en tête de question.
    origin = re.match(r"[ \t]*%[ \t]*origine[ \t]*:[^\n]*\n", after)
    if origin:
        return before + after[: origin.end()] + "".join(tags) + after[origin.end() :]
    return before + "".join(tags) + after


def _block_meta(block: str) -> dict[str, Any]:
    from core.skills import extract_skill_tag

    diff = studio_db.extract_diff_tag(block)
    return {
        "skill": extract_skill_tag(block),
        "levels": bank_levels.block_levels(block) or [],
        "diff": int(diff) if re.fullmatch(r"[1-5]", diff) else None,
        "diff_raw": diff,
    }


# --------------------------------------------------------------------------- lecture


def facets(
    base_dir: Path,
    *,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
) -> dict[str, Any]:
    """Valeurs des filtres (niveaux, matières, thèmes, fichiers, compétences, difficultés)."""
    for value, label in ((level, "Niveau"), (subject, "Matière"), (theme, "Thème")):
        if value:
            _validate_part(value, label)
    data = _require_index(base_dir).bank_facets(
        level=level or None,
        subject=subject or None,
        theme=theme or None,
    )
    bank_dir = _bank(base_dir)
    if not level and not theme and not subject:
        existing = list(data.get("subjects") or [])
        custom_slugs = [it["slug"] for it in bank_subjects.load_custom_subjects(bank_dir)]
        data["subjects"] = sorted(set(existing) | set(custom_slugs), key=str.casefold)
    data["subject_items"] = bank_subjects.list_subjects(bank_dir, list(data.get("subjects") or []))
    data["diff_range"] = list(range(DIFF_MIN, DIFF_MAX + 1))
    return data


def list_subjects(base_dir: Path) -> list[dict[str, Any]]:
    """Liste les matières (catalogue par défaut + matières découvertes + ``subjects.json``)."""
    bank_dir = _bank(base_dir)
    discovered: list[str] = []
    idx = _index(base_dir)
    if idx is not None:
        discovered = list((idx.bank_facets() or {}).get("subjects") or [])
    return bank_subjects.list_subjects(bank_dir, discovered)


def save_subject(base_dir: Path, slug_or_name: str, label: str = "") -> dict[str, str]:
    """Ajoute ou met à jour une matière personnalisée dans ``<banque>/subjects.json``."""
    try:
        return bank_subjects.upsert_subject(_bank(base_dir), slug_or_name, label)
    except ValueError as exc:
        raise BankError(str(exc)) from exc


def remove_subject(base_dir: Path, slug: str) -> bool:
    """Supprime une matière personnalisée de ``<banque>/subjects.json``."""
    try:
        return bank_subjects.delete_subject(_bank(base_dir), slug)
    except ValueError as exc:
        raise BankError(str(exc)) from exc


def search(
    base_dir: Path,
    *,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    qformat: str | None = None,
    text: str | None = None,
    no_skill: bool = False,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Recherche multi-critères des questions **statiques** (éditables) de la banque."""
    for value, label in ((level, "Niveau"), (subject, "Matière"), (theme, "Thème")):
        if value:
            _validate_part(value, label)
    for value, label in ((skill, "Compétence"), (diff, "Difficulté"), (text, "Texte")):
        if value is not None and (not isinstance(value, str) or len(value) > 200):
            raise BankError(f"{label} invalide.")
    if qformat and qformat not in QFORMATS:
        raise BankError("Format invalide (qcm, questionmult ou short).")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SEARCH_MAX:
        raise BankError(f"Limite invalide (1 à {SEARCH_MAX}).")
    criteria: dict[str, Any] = {}
    if qformat == "qcm":
        criteria.update(answer_format="qcm", multiple=False)
    elif qformat == "questionmult":
        criteria.update(multiple=True)
    elif qformat == "short":
        criteria.update(answer_format="short")
    db = _require_index(base_dir)
    try:
        rows = db.query_questions(
            level=level or None,
            subject=subject or None,
            theme=theme or None,
            skill=None if no_skill else (skill or None),
            diff=diff or None,
            text=text or None,
            dynamic=False,
            skill_explicit=False if no_skill else None,
            limit=limit,
            **criteria,
        )
    except ValueError as exc:
        raise BankError(str(exc)) from exc
    return [
        {
            "qid": r["qid"],
            "relpath": r["relpath"],
            "layout": r["layout"],
            "level_home": r["level_home"],
            "subject": r["subject"],
            "domain": r["domain"],
            "theme": r["theme"],
            "levels": r["levels"],
            "skill": r["skill_label"] if r["skill_explicit"] else "",
            "diff": r["diff"],
            "multiple": r["multiple"],
            "compatible_qcm": r["compatible_qcm"],
            "compatible_short": r["compatible_short"],
            "preview_text": r["preview_text"],
        }
        for r in rows
    ]


def search_page(
    base_dir: Path,
    *,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    qformat: str | None = None,
    text: str | None = None,
    no_skill: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    """Recherche paginée : retourne ``questions``, ``count`` et ``total``."""
    rows = search(
        base_dir,
        level=level,
        subject=subject,
        theme=theme,
        skill=skill,
        diff=diff,
        qformat=qformat,
        text=text,
        no_skill=no_skill,
        limit=limit,
    )
    criteria: dict[str, Any] = {}
    if qformat == "qcm":
        criteria.update(answer_format="qcm", multiple=False)
    elif qformat == "questionmult":
        criteria.update(multiple=True)
    elif qformat == "short":
        criteria.update(answer_format="short")
    db = _require_index(base_dir)
    total = db.count_questions(
        level=level or None,
        subject=subject or None,
        theme=theme or None,
        skill=None if no_skill else (skill or None),
        diff=diff or None,
        text=text or None,
        dynamic=False,
        skill_explicit=False if no_skill else None,
        **criteria,
    )
    return {"count": len(rows), "total": total, "questions": rows}


def get_question(base_dir: Path, relpath: str, qid: str) -> dict[str, Any]:
    """Question d'un fichier : LaTeX, modèle visuel (ou raison du mode brut), métadonnées, loupe."""
    bank = _bank(base_dir)
    path, cls = _resolve_relpath(bank, relpath)
    if not isinstance(qid, str) or not conception_svc._QID_RE.fullmatch(qid):
        raise BankError("Identifiant de question invalide.")
    content = path.read_text(encoding="utf-8", errors="replace")
    start, end = _locate_block(content, cls["theme"], qid)
    latex = content[start:end]
    snip_dir = _snippets_dir(path)
    model, reason = try_from_latex(latex, cls["theme"], _snippet_loader(snip_dir))
    snippets = {
        name: code for name in referenced_snippets(latex) if (code := _read_snippet(snip_dir, name)) is not None
    }
    meta = _block_meta(latex)
    levels = meta["levels"] or bank_levels.header_levels(content) or []
    return {
        "relpath": relpath,
        "qid": qid,
        "theme": cls["theme"],
        "subject": cls["subject"],
        "layout": cls["layout"],
        "level_home": cls["level_home"],
        "domain": cls["domain"],
        "latex": latex,
        "visual": model.to_dict() if model else None,
        "raw_reason": reason,
        "snippets": snippets,
        "meta": meta,
        "preview": _preview_target(cls, levels, cls["theme"], qid),
    }


def convert_question(question: dict[str, Any]) -> dict[str, Any]:
    """Formulaire visuel → LaTeX (aperçu en direct) ; ``errors`` liste les problèmes de saisie."""
    try:
        model = Question.from_dict(question)
    except QuestionModelError as exc:
        return {"ok": False, "latex": "", "snippets": {}, "errors": exc.errors}
    errors = model.errors() if model.origin else _errors_no_origin(model)
    if errors:
        return {"ok": False, "latex": "", "snippets": {}, "errors": errors}
    return {"ok": True, "latex": render_latex(model), "snippets": model.snippets(), "errors": []}


def _errors_no_origin(model: Question) -> list[str]:
    model.origin = ORIGIN_EDITOR
    try:
        return model.errors()
    finally:
        model.origin = ""


def analyse_latex(
    latex: str,
    theme: str | None = None,
    *,
    base_dir: Path | None = None,
    relpath: str | None = None,
    snippets: dict[str, str] | None = None,
) -> dict[str, Any]:
    """LaTeX → formulaire visuel si la question est simple, sinon raison du mode brut.

    Les ``\\codeSNT{nom}`` sont résolus par ``snippets`` (blocs en attente du formulaire) puis par
    le dossier ``snippets`` du fichier ``relpath`` de la banque.
    """
    if not isinstance(latex, str) or len(latex) > LATEX_MAX:
        raise BankError("Bloc LaTeX invalide.")
    pending = _clean_snippets(snippets)
    snip_dir = None
    if base_dir is not None and relpath:
        path, _cls = _resolve_relpath(_bank(base_dir), relpath, must_exist=False)
        snip_dir = _snippets_dir(path)
    model, reason = try_from_latex(latex, theme, _snippet_loader(snip_dir, pending))
    return {"visual": model.to_dict() if model else None, "raw_reason": reason}


# --------------------------------------------------------------------------- écriture


def _lint(
    content: str, bank: Path, relpath: str, snippets: dict[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """``utils.linter.check_file`` sur une copie temporaire reproduisant l'arborescence.

    ``snippets`` : blocs de code à écrire, superposés (dans la copie) aux snippets existants.
    """
    from utils.linter import check_file

    with tempfile.TemporaryDirectory(prefix="qcm_bank_lint_") as tmp:
        root = Path(tmp)
        for child in bank.iterdir() if bank.is_dir() else []:
            if child.is_dir() and not child.name.startswith("."):
                (root / child.name).mkdir(exist_ok=True)  # niveaux connus (tag % niveaux:)
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        real_snippets = (bank / relpath).parent / SNIPPETS_DIRNAME
        tmp_snippets = target.parent / SNIPPETS_DIRNAME
        if snippets:
            tmp_snippets.mkdir(exist_ok=True)
            for existing in real_snippets.glob("*.py") if real_snippets.is_dir() else []:
                if existing.is_file():
                    os.symlink(existing.resolve(), tmp_snippets / existing.name)
            for name, code in snippets.items():
                (tmp_snippets / f"{name}.py").unlink(missing_ok=True)
                (tmp_snippets / f"{name}.py").write_text(code, encoding="utf-8")
        elif real_snippets.is_dir() and not tmp_snippets.exists():
            os.symlink(real_snippets.resolve(), tmp_snippets, target_is_directory=True)
        target.write_text(content, encoding="utf-8")
        errors, warnings, _ids = check_file(str(target))
    prefix = str(target)
    clean = [e.replace(prefix, relpath) for e in errors]
    return clean, [w.replace(prefix, relpath) for w in warnings]


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.stem}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _new_file_target(bank: Path, target: dict[str, Any]) -> tuple[str, Path, dict[str, str]]:
    level = _validate_part(target.get("level"), "Niveau")
    subject = _validate_part(target.get("subject"), "Matière")
    try:
        theme = validate_theme(str(target.get("theme") or ""))
    except QuestionModelError as exc:
        raise BankError(str(exc)) from exc
    if (bank / level).is_dir() and bank_levels.is_subject_root(bank / level):
        raise BankError("Ce dossier est rangé par matière : choisissez un fichier existant.")
    raw_domain = str(target.get("domain") or "").strip()
    domain = _validate_part(raw_domain, "Domaine") if raw_domain else ""
    if not domain:
        # Thème déjà rangé dans un domaine de la matière (ex. maths/automatismes) : on le complète.
        existing = bank_levels.native_theme_files(bank, level, subject, theme)
        if len(existing) == 1:
            domain = bank_levels.classify_bank_file(bank, existing[0])["domain"]
    relpath = f"{level}/{subject}/{domain}/{theme}.tex" if domain else f"{level}/{subject}/{theme}.tex"
    path, cls = _resolve_relpath(bank, relpath, must_exist=False)
    return relpath, path, cls


def save_question(
    base_dir: Path,
    *,
    mode: str,
    relpath: str | None = None,
    original_qid: str | None = None,
    new_file: dict[str, Any] | None = None,
    question: dict[str, Any] | None = None,
    latex: str | None = None,
    meta: dict[str, Any] | None = None,
    snippets: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Crée (``original_qid`` absent) ou modifie une question de la banque active.

    ``mode`` : ``visual`` (``question`` = dictionnaire du modèle) ou ``raw`` (``latex`` = bloc
    ``\\element`` complet, ``meta`` = ``{skill, levels, diff}`` appliqués aux tags de la question,
    ``snippets`` = blocs de code ``{nom: code}`` à écrire pour les ``\\codeSNT`` du bloc).
    Cible : ``relpath`` (fichier existant) ou ``new_file`` = ``{level, subject, theme}`` (clé
    ``domain`` facultative : ``{level: "2nde", subject: "maths", domain: "automatismes", …}``).
    """
    if mode not in ("visual", "raw"):
        raise BankError("Mode d'édition invalide.")
    bank = _bank(base_dir)
    editing = bool(original_qid)
    if relpath:
        path, cls = _resolve_relpath(bank, relpath, must_exist=True)
        rel = relpath
    elif new_file and not editing:
        rel, path, cls = _new_file_target(bank, new_file)
    else:
        raise BankError("Choisissez le fichier (thème) de destination.")
    theme = cls["theme"]
    try:
        validate_theme(theme)
    except QuestionModelError as exc:
        raise BankError(f"Nom de fichier incompatible : {exc}") from exc
    if path.exists() and not path.is_file():
        raise BankError("Fichier invalide.")
    content = path.read_text(encoding="utf-8") if path.is_file() else ""
    span: tuple[int, int] | None = None
    if editing:
        if not isinstance(original_qid, str) or not conception_svc._QID_RE.fullmatch(original_qid):
            raise BankError("Identifiant de question invalide.")
        span = _locate_block(content, theme, original_qid)

    # -- construction du bloc
    if mode == "visual":
        try:
            model = Question.from_dict(question or {})
        except QuestionModelError as exc:
            raise BankError(str(exc), exc.errors) from exc
        model.theme = theme
        if not editing:
            model.origin = ORIGIN_EDITOR
        try:
            block = render_latex(model)
            pending = model.snippets()
        except QuestionModelError as exc:
            raise BankError(str(exc), exc.errors) from exc
    else:
        if not isinstance(latex, str) or not latex.strip() or len(latex) > LATEX_MAX:
            raise BankError("Bloc LaTeX vide ou trop volumineux.")
        block = latex.strip().replace("\r\n", "\n")
        if meta is not None:
            skill, levels, diff = _clean_meta(meta.get("skill"), meta.get("levels"), meta.get("diff"))
            block = _apply_meta_tags(block, skill, levels, diff)
        pending = {n: c for n, c in _clean_snippets(snippets).items() if n in referenced_snippets(block)}
    try:
        block, qid = conception_svc._validate_element_block(block, theme)
    except conception_svc.ConceptionError as exc:
        raise BankError(str(exc)) from exc
    if not editing:  # les identifiants historiques restent éditables tels quels
        try:
            validate_id(qid)
        except QuestionModelError as exc:
            raise BankError(str(exc)) from exc
    if editing and qid != original_qid:
        raise BankError(
            "L'identifiant d'une question existante ne peut pas changer "
            "(historique « déjà posée » et statistiques)."
        )
    if not editing:
        owner = _bank_question_ids(bank).get(qid)
        if owner:
            raise BankError(f"Identifiant déjà utilisé dans la banque : {qid} ({owner}).")

    # -- blocs de code (snippets) : présents, et jamais un snippet partagé écrasé
    snip_dir = _snippets_dir(path)
    others = content[: span[0]] + content[span[1] :] if span else content
    old_refs = set(referenced_snippets(content[span[0] : span[1]])) if span else set()
    for name in referenced_snippets(block):
        if name not in pending and name not in old_refs and _read_snippet(snip_dir, name) is None:
            raise BankError(
                f"Bloc de code introuvable : snippets/{name}.py. "
                "Écrivez le code dans l'éditeur visuel (bloc ```python)."
            )
    changed: dict[str, str] = {}
    for name, code in pending.items():
        current = _read_snippet(snip_dir, name)
        if current == code:
            continue
        if current is not None:
            users = _snippet_users(path.parent, name, skip=path, skip_content=others)
            if users:
                raise BankError(
                    f"Le bloc de code « {name} » est aussi utilisé par une autre question "
                    f"({', '.join(users)}) : donnez-lui un autre nom (```python {qid}-code) "
                    "ou modifiez-le en LaTeX brut."
                )
        changed[name] = code

    # -- nouveau contenu du fichier
    if span is not None:
        new_content = content[: span[0]] + block + content[span[1] :]
    elif content.strip():
        new_content = f"{content.rstrip()}\n\n{block}\n"
    else:
        title = theme.replace("-", " ").strip().capitalize()
        new_content = f"% Banque de questions — {title}\n\n{block}\n"

    errors, warnings = _lint(new_content, bank, rel, changed)
    if errors:
        old_errors = set(_lint(content, bank, rel)[0]) if content.strip() else set()
        fresh = [e for e in errors if e not in old_errors]
        if fresh:
            raise BankError("Validation refusée par le linter.", fresh)
    for name, code in changed.items():
        _atomic_write(snip_dir / f"{name}.py", code)
    _atomic_write(path, new_content)
    _index(base_dir)  # rafraîchit studio.db immédiatement (repli silencieux si désactivé)

    meta_now = _block_meta(block)
    levels = meta_now["levels"] or bank_levels.header_levels(new_content) or []
    return {
        "ok": True,
        "created": not editing,
        "created_file": not content,
        "relpath": rel,
        "qid": qid,
        "theme": theme,
        "latex": block,
        "snippets": pending,
        "warnings": warnings,
        "preview": _preview_target(cls, levels, theme, qid),
    }


def save_shared_document(
    base_dir: Path,
    *,
    doc_text: str,
    questions: list[dict[str, Any]],
    doc_title: str = "",
    doc_id: str = "",
    relpath: str | None = None,
    new_file: dict[str, Any] | None = None,
    levels: list[str] | None = None,
    diff: int | None = None,
    skill: str = "",
) -> dict[str, Any]:
    """Enregistre un lot de questions liées à un même document (texte/support partagé)."""
    clean_doc = str(doc_text or "").strip()
    if not clean_doc:
        raise BankError("Le texte du document partagé est obligatoire.")
    if len(clean_doc) > 3000:
        raise BankError("Le texte du document partagé ne doit pas dépasser 3000 caractères.")
    if not isinstance(questions, list) or not 2 <= len(questions) <= 10:
        raise BankError("Un QCM sur document partagé doit contenir entre 2 et 10 questions.")

    bank = _bank(base_dir)
    if relpath:
        path, cls = _resolve_relpath(bank, relpath, must_exist=True)
        rel = relpath
        content = path.read_text(encoding="utf-8", errors="replace")
    elif new_file:
        rel, path, cls = _new_file_target(bank, new_file)
        content = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    else:
        raise BankError("Indiquez un fichier cible ou créez un nouveau thème.")
    theme = cls["theme"]
    try:
        validate_theme(theme)
    except QuestionModelError as exc:
        raise BankError(f"Nom de fichier incompatible : {exc}") from exc

    try:
        base_id = (
            validate_id(doc_id.strip())
            if doc_id and doc_id.strip()
            else validate_id(f"{theme[:100]}-doc-{uuid.uuid4().hex[:6]}")
        )
        # Les suffixes « -qN » (N ≤ 10) ne doivent pas faire dépasser la limite de 120 caractères.
        validate_id(f"{base_id}-q{len(questions)}")
    except QuestionModelError as exc:
        raise BankError(f"Identifiant du document invalide : {exc}") from exc
    existing_ids = _bank_question_ids(bank)
    clean_title = " ".join(str(doc_title or "").split())[:100]
    title_suffix = f" ({clean_title})" if clean_title else ""

    blocks: list[str] = []
    qids: list[str] = []
    all_snippets: dict[str, str] = {}
    snip_dir = _snippets_dir(path)

    for idx, raw_q in enumerate(questions, start=1):
        qid = f"{base_id}-q{idx}"
        if not isinstance(raw_q, dict):
            raise BankError(f"La question {idx} est mal formée.")
        if qid in existing_ids or qid in qids:
            raise BankError(f"Identifiant déjà utilisé : {qid}.")
        q_stem_raw = str(raw_q.get("stem") or "").strip()
        if not q_stem_raw:
            raise BankError(f"La question {idx} doit avoir un énoncé.")
        # Chaque question embarque le document : un tirage aléatoire (``/conception``) peut
        # sélectionner n'importe quelle question du lot, elle doit donc rester autonome.
        full_stem = f"**Document{title_suffix}**\n\n{clean_doc}\n\n{q_stem_raw}"

        q_dict = {
            "id": qid,
            "theme": theme,
            "qtype": raw_q.get("qtype") or "qcm",
            "stem": full_stem,
            "choices": raw_q.get("choices") or [],
            "short_answers": raw_q.get("short_answers") or [],
            "skill": str(raw_q.get("skill") or skill or "").strip(),
            "levels": raw_q.get("levels") if raw_q.get("levels") is not None else (levels or []),
            "diff": raw_q.get("diff") if raw_q.get("diff") is not None else diff,
            "origin": ORIGIN_EDITOR,
        }
        try:
            q_obj = Question.from_dict(q_dict)
            block = q_obj.to_latex()
            snips = q_obj.snippets()
        except QuestionModelError as exc:
            raise BankError(f"Question {idx} : {exc}") from exc
        for s_name, s_code in snips.items():
            if _read_snippet(snip_dir, s_name) is not None:
                raise BankError(f"Le bloc de code « {s_name} » existe déjà dans snippets/.")
            all_snippets[s_name] = s_code
        blocks.append(block)
        qids.append(qid)

    joined = "\n\n".join(blocks)
    if content.strip():
        new_content = f"{content.rstrip()}\n\n{joined}\n"
    else:
        title = theme.replace("-", " ").strip().capitalize()
        new_content = f"% Banque de questions — {title}\n\n{joined}\n"

    errors, warnings = _lint(new_content, bank, rel, all_snippets)
    if errors:
        old_errors = set(_lint(content, bank, rel)[0]) if content.strip() else set()
        fresh = [e for e in errors if e not in old_errors]
        if fresh:
            raise BankError("Validation refusée par le linter.", fresh)

    for s_name, s_code in all_snippets.items():
        _atomic_write(snip_dir / f"{s_name}.py", s_code)
    _atomic_write(path, new_content)
    _index(base_dir)
    return {
        "ok": True,
        "relpath": rel,
        "theme": theme,
        "doc_id": base_id,
        "qids": qids,
        "count": len(qids),
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- Import / Export (7.2)


def csv_template_bytes() -> bytes:
    """Retourne le gabarit CSV UTF-8 prêt à télécharger."""
    return csv_template().encode("utf-8")


def export_csv(
    base_dir: Path,
    *,
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    skill: str | None = None,
    diff: str | None = None,
    fmt: str | None = None,
    text: str | None = None,
    no_skill: bool = False,
) -> tuple[bytes, str]:
    """Exporte en CSV (protégé anti-formules) les questions correspondant aux filtres."""
    rows = search(
        base_dir,
        level=level,
        subject=subject,
        theme=theme,
        skill=skill,
        diff=diff,
        qformat=fmt,
        text=text,
        no_skill=no_skill,
        limit=SEARCH_MAX,
    )
    bank = _bank(base_dir)
    models: list[Question] = []
    for row in rows:
        rel = row.get("relpath") or ""
        qid = row.get("qid") or ""
        if not rel or not qid:
            continue
        try:
            path, cls = _resolve_relpath(bank, rel, must_exist=True)
            content = path.read_text(encoding="utf-8")
            s_idx, e_idx = _locate_block(content, cls["theme"], qid)
            block = content[s_idx:e_idx]
        except Exception:
            continue
        model, _reason = try_from_latex(
            block, theme=cls["theme"], snippet_loader=_snippet_loader(_snippets_dir(path))
        )
        if model is None:
            meta = _block_meta(block)
            raw_diff = int(meta["diff"]) if str(meta.get("diff") or "").isdigit() else None
            qtype = str(row.get("format") or "qcm")
            if qtype not in QFORMATS:
                qtype = "qcm"
            model = Question(
                id=qid,
                theme=cls["theme"],
                qtype=qtype,
                stem=str(row.get("preview") or qid),
                choices=[],
                short_answers=[],
                skill=meta["skill"],
                levels=list(meta["levels"]),
                diff=raw_diff,
            )
        models.append(model)
    fname_parts = [p for p in (level, subject, theme) if p]
    fname = f"banque_{'_'.join(fname_parts)}.csv" if fname_parts else "banque_questions.csv"
    return export_questions_csv(models).encode("utf-8"), fname


def _resolve_import_target(
    bank: Path,
    *,
    relpath: str | None = None,
    level: str = "",
    subject: str = "",
    theme: str = "",
    create: bool = False,
) -> tuple[str, Path, dict[str, str]]:
    if relpath:
        path, cls = _resolve_relpath(bank, relpath, must_exist=True)
        return relpath, path, cls
    if not (level and subject and theme):
        raise BankError("Choisissez un fichier cible ou précisez niveau, matière et thème.")
    if create:
        return _new_file_target(bank, {"level": level, "subject": subject, "theme": theme})
    lv = _validate_part(level, "Niveau")
    sb = _validate_part(subject, "Matière")
    th = _validate_part(theme, "Thème")
    validate_theme(th)
    rel = f"{lv}/{sb}/{th}.tex"
    path = bank / lv / sb / f"{th}.tex"
    return rel, path, {"level": lv, "subject": sb, "theme": th}


def preview_import(
    base_dir: Path,
    *,
    fmt: str,
    raw_bytes: bytes,
    relpath: str | None = None,
    level: str = "",
    subject: str = "",
    theme: str = "",
) -> dict[str, Any]:
    """Prévisualise un import CSV / Aiken / GIFT sans modifier la banque."""
    if not raw_bytes or len(raw_bytes) > 5 * 1024 * 1024:
        raise BankError("Contenu d'import vide ou trop volumineux (max 5 Mo).")
    bank = _bank(base_dir)
    rel, _path, cls = _resolve_import_target(
        bank, relpath=relpath, level=level, subject=subject, theme=theme, create=False
    )
    questions, errors = parse_import_payload(raw_bytes, fmt, theme=cls["theme"])
    existing = _bank_question_ids(bank)
    duplicates = [q.id for q in questions if q.id in existing]
    items = [
        {
            "id": q.id,
            "theme": q.theme,
            "qtype": q.qtype,
            "stem": q.stem[:140],
            "diff": q.diff,
            "duplicate": q.id in existing,
        }
        for q in questions
    ]
    return {
        "ok": True,
        "relpath": rel,
        "theme": cls["theme"],
        "count": len(items),
        "items": items,
        "duplicates": duplicates,
        "errors": errors,
    }


def commit_import(
    base_dir: Path,
    *,
    fmt: str,
    raw_bytes: bytes,
    relpath: str | None = None,
    level: str = "",
    subject: str = "",
    theme: str = "",
    skip_duplicates: bool = True,
) -> dict[str, Any]:
    """Valide et écrit les questions importées (CSV/Aiken/GIFT) dans la banque active."""
    if not raw_bytes or len(raw_bytes) > 5 * 1024 * 1024:
        raise BankError("Contenu d'import vide ou trop volumineux (max 5 Mo).")
    bank = _bank(base_dir)
    rel, path, cls = _resolve_import_target(
        bank, relpath=relpath, level=level, subject=subject, theme=theme, create=True
    )
    target_theme = cls["theme"]
    questions, errors = parse_import_payload(raw_bytes, fmt, theme=target_theme)
    if not questions:
        raise BankError("Aucune question valide à importer.", errors or ["Vérifiez le format."])

    existing = _bank_question_ids(bank)
    kept: list[Question] = []
    skipped: list[str] = []
    used_in_batch: set[str] = set()

    for q in questions:
        q.theme = target_theme
        if q.id in existing or q.id in used_in_batch:
            if skip_duplicates:
                skipped.append(q.id)
                continue
            n = 2
            base_id = q.id[:100]
            cand = f"{base_id}-{n}"
            while cand in existing or cand in used_in_batch:
                n += 1
                cand = f"{base_id}-{n}"
            q.id = cand
        used_in_batch.add(q.id)
        kept.append(q)

    if not kept:
        raise BankError(
            "Toutes les questions importées existent déjà dans la banque.",
            [f"Doublon : {qid}" for qid in skipped],
        )

    blocks = [render_latex(q) for q in kept]
    content = path.read_text(encoding="utf-8") if path.is_file() else ""
    joined = "\n\n".join(blocks)
    if content.strip():
        new_content = f"{content.rstrip()}\n\n{joined}\n"
    else:
        title = target_theme.replace("-", " ").strip().capitalize()
        new_content = f"% Banque de questions — {title}\n\n{joined}\n"

    lint_errors, warnings = _lint(new_content, bank, rel)
    if lint_errors:
        old_errors = set(_lint(content, bank, rel)[0]) if content.strip() else set()
        fresh = [e for e in lint_errors if e not in old_errors]
        if fresh:
            raise BankError("Validation refusée par le linter.", fresh)

    _atomic_write(path, new_content)
    _index(base_dir)
    return {
        "ok": True,
        "relpath": rel,
        "theme": target_theme,
        "imported_count": len(kept),
        "imported_qids": [q.id for q in kept],
        "skipped_duplicates": skipped,
        "errors": errors,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- Upload d'images (7.4)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_JPEG_SIG = b"\xff\xd8\xff"
_PDF_SIG = b"%PDF-"


def _analyze_bw_readability(rgb_img: Any) -> list[str]:
    warnings: list[str] = []
    if rgb_img.width < 120 or rgb_img.height < 60:
        warnings.append("Image très petite : risque de pixelisation à l'impression.")
    gray = np.asarray(rgb_img.convert("L"))
    non_white = gray[gray < 245]
    if non_white.size == 0:
        warnings.append("Image quasi blanche détectée.")
        return warnings
    pale_ratio = float(np.mean(non_white > 175))
    if pale_ratio > 0.40 or float(np.std(gray)) < 18.0:
        warnings.append(
            "Contraste faible ou tons gris pâles : risque d'effacement sur photocopie noir et blanc."
        )
    return warnings


def upload_image(
    base_dir: Path,
    *,
    raw_bytes: bytes,
    filename: str,
    relpath: str | None = None,
    level: str = "",
    subject: str = "",
) -> dict[str, Any]:
    """Valide, nettoie (sans EXIF) et enregistre une figure PNG/JPG/PDF 1 page dans ``snippets/``."""
    from PIL import Image, ImageOps

    if not raw_bytes or len(raw_bytes) > MAX_IMAGE_BYTES:
        raise BankError("Image vide ou trop volumineuse (maximum 5 Mo).")

    bank = _bank(base_dir)
    if relpath:
        path, _cls = _resolve_relpath(bank, relpath, must_exist=True)
        snip_dir = _snippets_dir(path)
    elif level and subject:
        lv = _validate_part(level, "Niveau")
        sb = _validate_part(subject, "Matière")
        snip_dir = bank / lv / sb / SNIPPETS_DIRNAME
    else:
        raise BankError("Choisissez un fichier cible ou précisez niveau et matière.")

    if not snip_dir.resolve().is_relative_to(bank.resolve()):
        raise BankError("Chemin de destination invalide.")

    if raw_bytes.startswith(_PDF_SIG):
        import pymupdf

        try:
            doc = pymupdf.open(stream=raw_bytes, filetype="pdf")
        except Exception as exc:
            raise BankError("Fichier PDF illisible.") from exc
        try:
            if len(doc) != 1:
                raise BankError(f"Seuls les PDF d'une seule page sont acceptés ({len(doc)} pages détectées).")
            pix = doc[0].get_pixmap(dpi=300, alpha=False)
            rgb_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        finally:
            doc.close()
    elif raw_bytes.startswith(_PNG_SIG) or raw_bytes.startswith(_JPEG_SIG):
        try:
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                im = ImageOps.exif_transpose(opened)
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    rgb_img = bg
                else:
                    rgb_img = im.convert("RGB")
        except Exception as exc:
            raise BankError("Image PNG ou JPEG invalide.") from exc
    else:
        raise BankError("Format non supporté (uniquement PNG, JPEG ou PDF 1 page).")

    warnings = _analyze_bw_readability(rgb_img)

    stem_raw = Path(filename or "figure").stem
    norm = unicodedata.normalize("NFKD", stem_raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9-]+", "-", norm).strip("-").lower() or "figure"
    slug = slug[:60]

    snip_dir.mkdir(parents=True, exist_ok=True)
    cand = f"{slug}.png"
    idx = 2
    while (snip_dir / cand).exists():
        cand = f"{slug}-{idx}.png"
        idx += 1

    out_buf = io.BytesIO()
    rgb_img.save(out_buf, format="PNG", optimize=True)
    target_file = snip_dir / cand
    tmp_path = snip_dir / f".{cand}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_path.write_bytes(out_buf.getvalue())
    os.replace(tmp_path, target_file)

    latex_snippet = (
        "\\begin{center}\n"
        f"\\includegraphics[width=0.7\\linewidth]{{\\snippetpath/{cand}}}\n"
        "\\end{center}"
    )
    return {
        "ok": True,
        "filename": cand,
        "latex_snippet": latex_snippet,
        "warnings": warnings,
        "width": rgb_img.width,
        "height": rgb_img.height,
    }


# --------------------------------------------------------------------------- Export / Import de thème (.zip)

MAX_THEME_ZIP_BYTES = 15 * 1024 * 1024
MAX_THEME_ZIP_ENTRIES = 100
MAX_THEME_ZIP_UNCOMPRESSED = 30 * 1024 * 1024
_IMAGE_REF_RE = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{\\snippetpath/([A-Za-z0-9][A-Za-z0-9._-]{0,119})\}")
_ELEMENT_START_RE = re.compile(r"\\element\{([^{}]+)\}\{")


def _referenced_media_files(tex_content: str) -> set[str]:
    files = {f"{name}.py" for name in referenced_snippets(tex_content)}
    files.update(m.group(1) for m in _IMAGE_REF_RE.finditer(tex_content))
    return files


def _extract_element_blocks(tex_content: str) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    pos = 0
    while True:
        m = _ELEMENT_START_RE.search(tex_content, pos)
        if not m:
            break
        theme_name = m.group(1).strip()
        try:
            body, end_idx = extract_balanced_block(tex_content, m.end() - 1)
        except ValueError:
            pos = m.end()
            continue
        blocks.append((theme_name, body))
        pos = end_idx
    return blocks


def export_theme_zip(base_dir: Path, relpath: str) -> tuple[bytes, str]:
    """Exporte un fichier ``.tex`` de thème et ses snippets/images référencés dans un ``.zip``."""
    bank = _bank(base_dir)
    path, cls = _resolve_relpath(bank, relpath, must_exist=True)
    content = path.read_text(encoding="utf-8")
    snip_dir = _snippets_dir(path)
    refs = _referenced_media_files(content)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "theme.json",
            json.dumps(
                {"level": cls.get("level_home", ""), "subject": cls.get("subject", ""), "theme": cls["theme"]},
                ensure_ascii=False,
                indent=2,
            ),
        )
        zf.writestr(path.name, content)
        if snip_dir.is_dir():
            for name in sorted(refs):
                cand = (snip_dir / name).resolve()
                if cand.is_file() and cand.is_relative_to(snip_dir.resolve()):
                    zf.write(cand, arcname=f"{SNIPPETS_DIRNAME}/{name}")
    return buf.getvalue(), f"{path.stem}.zip"


def import_theme_zip(
    base_dir: Path,
    *,
    raw_bytes: bytes,
    level: str,
    subject: str,
    theme: str = "",
) -> dict[str, Any]:
    """Importe un thème ``.zip`` (fichier ``.tex`` + snippets) avec détection des doublons d'ID."""
    if not raw_bytes or len(raw_bytes) > MAX_THEME_ZIP_BYTES:
        raise BankError("Archive ZIP vide ou trop volumineuse (maximum 15 Mo).")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise BankError("Archive ZIP invalide.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_THEME_ZIP_ENTRIES:
            raise BankError("Archive ZIP trop volumineuse (trop de fichiers).")
        total_uncompressed = sum(info.file_size for info in infos)
        if total_uncompressed > MAX_THEME_ZIP_UNCOMPRESSED:
            raise BankError("Archive ZIP trop volumineuse après décompression.")

        tex_entries: list[zipfile.ZipInfo] = []
        snippet_entries: list[tuple[str, bytes]] = []
        for info in infos:
            if info.is_dir():
                continue
            arc = info.filename
            if "\\" in arc or arc.startswith("/") or ".." in posixpath.normpath(arc).split("/"):
                raise BankError(f"Chemin interdit dans l'archive : {arc}")
            norm_arc = posixpath.normpath(arc)
            parts = norm_arc.split("/")
            if len(parts) == 1 and parts[0].endswith(".tex"):
                tex_entries.append(info)
            elif len(parts) == 2 and parts[0] == SNIPPETS_DIRNAME:
                ext = Path(parts[1]).suffix.lower()
                if ext not in (".py", ".png", ".jpg", ".jpeg", ".pdf"):
                    raise BankError(f"Extension de snippet non autorisée : {parts[1]}")
                if not _SNIPPET_READ_RE.fullmatch(parts[1]):
                    raise BankError(f"Nom de snippet invalide : {parts[1]}")
                snippet_entries.append((parts[1], zf.read(info)))

        if len(tex_entries) != 1:
            raise BankError("L'archive doit contenir exactement un fichier .tex à la racine.")

        tex_info = tex_entries[0]
        tex_raw = zf.read(tex_info).decode("utf-8", errors="replace").replace("\r\n", "\n")

    target_theme_raw = (theme or Path(tex_info.filename).stem).strip()
    bank = _bank(base_dir)
    rel, path, cls = _resolve_import_target(
        bank, level=level, subject=subject, theme=target_theme_raw, create=True
    )
    target_theme = cls["theme"]

    blocks = _extract_element_blocks(tex_raw)
    if not blocks:
        raise BankError("Aucune question \\element{...} détectée dans le fichier .tex.")

    existing = _bank_question_ids(bank)
    added_blocks: list[str] = []
    added_qids: list[str] = []
    skipped_dups: list[str] = []
    seen_batch: set[str] = set()

    for _orig_theme, body in blocks:
        full_block = f"\\element{{{target_theme}}}{{{body}}}"
        try:
            validated_block, qid = conception_svc._validate_element_block(full_block, target_theme)
        except conception_svc.ConceptionError as exc:
            raise BankError(f"Question invalide dans l'archive : {exc}") from exc
        if qid in existing or qid in seen_batch:
            skipped_dups.append(qid)
            continue
        seen_batch.add(qid)
        added_qids.append(qid)
        added_blocks.append(validated_block)

    if not added_blocks:
        raise BankError(
            "Toutes les questions du thème existent déjà dans la banque.",
            [f"Doublon : {qid}" for qid in skipped_dups],
        )

    existing_content = path.read_text(encoding="utf-8") if path.is_file() else ""
    joined = "\n\n".join(added_blocks)
    if existing_content.strip():
        new_content = f"{existing_content.rstrip()}\n\n{joined}\n"
    else:
        header = bank_levels.header_levels(tex_raw)
        lvl_line = f"% niveaux: {', '.join(header)}\n" if header else ""
        title = target_theme.replace("-", " ").strip().capitalize()
        new_content = f"% Banque de questions — {title}\n{lvl_line}\n{joined}\n"

    pending_py: dict[str, str] = {}
    for sname, sbytes in snippet_entries:
        if sname.endswith(".py"):
            pending_py[sname[:-3]] = sbytes.decode("utf-8", errors="replace")

    errors, warnings = _lint(new_content, bank, rel, pending_py)
    if errors:
        old_errors = set(_lint(existing_content, bank, rel)[0]) if existing_content.strip() else set()
        fresh = [e for e in errors if e not in old_errors]
        if fresh:
            raise BankError("Validation refusée par le linter.", fresh)

    snip_dir = _snippets_dir(path)
    copied_snippets: list[str] = []
    if snippet_entries:
        snip_dir.mkdir(parents=True, exist_ok=True)
        for sname, sbytes in snippet_entries:
            dest = snip_dir / sname
            if not dest.exists():
                tmp_s = snip_dir / f".{sname}.{uuid.uuid4().hex[:8]}.tmp"
                tmp_s.write_bytes(sbytes)
                os.replace(tmp_s, dest)
                copied_snippets.append(sname)

    _atomic_write(path, new_content)
    _index(base_dir)
    return {
        "ok": True,
        "relpath": rel,
        "theme": target_theme,
        "imported_count": len(added_qids),
        "imported_qids": added_qids,
        "skipped_duplicates": skipped_dups,
        "snippets_imported": copied_snippets,
        "warnings": warnings,
    }


def sync_bank_webdav(
    base_dir: Path | None,
    *,
    config_dir: Path | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Synchronise la banque active avec WebDAV (Nuage / Nextcloud) puis rafraîchit ``studio.db``."""
    from core import config as config_mod
    from core import secrets as secrets_mod
    from core.paths import resolve_paths
    from core.webdav_sync import WebDAVError, sync_bank

    url = str(config_mod.get("integrations", "webdav_url", "") or "").strip()
    if not url:
        raise BankError("Synchronisation WebDAV non configurée (réglez l'URL dans Paramètres).")
    username = str(config_mod.get("integrations", "webdav_username", "") or "").strip()
    levels = str(config_mod.get("integrations", "webdav_levels", "") or "").strip()
    subjects = str(config_mod.get("integrations", "webdav_subjects", "") or "").strip()
    password = secrets_mod.get_secret("webdav", config_dir=config_dir) or ""
    manifest_path = resolve_paths().cache_dir / "webdav_sync.json"

    try:
        report = sync_bank(
            _bank(base_dir),
            url,
            username,
            password,
            manifest_path=manifest_path,
            include_levels=levels,
            include_subjects=subjects,
            transport=transport,
        )
    except WebDAVError as exc:
        raise BankError(str(exc)) from exc

    db = _index(base_dir)
    stats = db.bank_stats() if db is not None else {}
    return {**report, "stats": stats}


# --------------------------------------------------------------------------- cycle de vie & thèmes (éditeur)


def _rewrite_element_theme(block: str, old_theme: str, new_theme: str) -> str:
    try:
        clean_new = validate_theme(new_theme)
    except QuestionModelError as exc:
        raise BankError(f"Thème invalide : {exc}") from exc
    if clean_new == old_theme:
        return block
    pattern = re.compile(rf"^(\s*\\element\s*\{{){re.escape(old_theme)}(\}})")
    updated, count = pattern.subn(rf"\g<1>{clean_new}\g<2>", block, count=1)
    if count != 1:
        raise BankError(f"En-tête \\element{{{old_theme}}} introuvable dans le bloc.")
    return updated


def _rewrite_block_qid(block: str, old_qid: str, new_qid: str) -> str:
    pattern = re.compile(rf"(\\begin\{{question(?:mult)?\}}\{{){re.escape(old_qid)}(\}})")
    updated, count = pattern.subn(rf"\g<1>{new_qid}\g<2>", block, count=1)
    if count != 1:
        raise BankError(f"Identifiant {old_qid} introuvable dans le bloc.")
    return updated


def _extract_theme_spans(content: str, theme: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in re.finditer(rf"\\element\s*\{{{re.escape(theme)}\}}", content):
        block, end = extract_balanced_block(content, match.end())
        if block is not None and end > match.start():
            spans.append((match.start(), end))
    return spans


def _remove_spans(content: str, spans: list[tuple[int, int]]) -> str:
    updated = content
    for start, end in sorted(spans, reverse=True):
        before = updated[:start].rstrip(" \t")
        after = updated[end:].lstrip(" \t")
        if before.endswith("\n\n") and after.startswith("\n"):
            after = after.lstrip("\n")
        elif before.endswith("\n") and after.startswith("\n\n"):
            before = before.rstrip("\n")
        updated = before + after
    updated = re.sub(r"\n{3,}", "\n\n", updated).strip()
    return f"{updated}\n" if updated else ""


def _append_blocks(content: str, theme: str, blocks: list[str]) -> str:
    joined = "\n\n".join(b.strip() for b in blocks if b.strip())
    if not joined:
        return content
    if content.strip():
        return f"{content.rstrip()}\n\n{joined}\n"
    title = theme.replace("-", " ").strip().capitalize()
    return f"% Banque de questions — {title}\n\n{joined}\n"


def _collect_cross_folder_assets(
    blocks: list[str], src_path: Path, dst_path: Path
) -> tuple[dict[str, str], dict[str, bytes]]:
    src_snip = _snippets_dir(src_path)
    dst_snip = _snippets_dir(dst_path)
    if src_snip.resolve() == dst_snip.resolve():
        return {}, {}
    py_snippets: dict[str, str] = {}
    bin_assets: dict[str, bytes] = {}
    for block in blocks:
        for name in referenced_snippets(block):
            code = _read_snippet(src_snip, name)
            if code is None:
                raise BankError(f"Bloc de code introuvable pour copie : snippets/{name}.py.")
            existing = _read_snippet(dst_snip, name)
            if existing is not None and existing != code:
                raise BankError(
                    f"Conflit de fichier : snippets/{name}.py existe déjà dans le dossier cible avec un autre contenu."
                )
            py_snippets[name] = code
        for m in _SNIPPET_IMAGE_RE.finditer(block):
            fname = m.group(1)
            if ".." in fname or "/" in fname or "\\" in fname:
                raise BankError(f"Nom de ressource invalide : {fname}")
            src_file = src_snip / fname
            try:
                if not src_file.is_file() or not src_file.resolve().is_relative_to(src_snip.resolve()):
                    raise BankError(f"Image introuvable pour copie : snippets/{fname}.")
            except OSError as exc:
                raise BankError(f"Image introuvable pour copie : snippets/{fname}.") from exc
            raw = src_file.read_bytes()
            dst_file = dst_snip / fname
            if dst_file.exists():
                try:
                    if dst_file.read_bytes() != raw:
                        raise BankError(
                            f"Conflit de fichier : snippets/{fname} existe déjà dans le dossier cible."
                        )
                except OSError as exc:
                    raise BankError(f"Impossible de vérifier snippets/{fname} dans la destination.") from exc
            bin_assets[fname] = raw
    return py_snippets, bin_assets


def _write_assets(dst_path: Path, py_snippets: dict[str, str], bin_assets: dict[str, bytes]) -> None:
    if not py_snippets and not bin_assets:
        return
    snip_dir = _snippets_dir(dst_path)
    snip_dir.mkdir(parents=True, exist_ok=True)
    for name, code in py_snippets.items():
        _atomic_write(snip_dir / f"{name}.py", code)
    for fname, raw in bin_assets.items():
        target = snip_dir / fname
        tmp = snip_dir / f".{fname}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_bytes(raw)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)


def _lint_delta(
    new_content: str,
    old_content: str,
    bank: Path,
    relpath: str,
    snippets: dict[str, str] | None = None,
) -> list[str]:
    if not _QHEAD_RE.search(new_content):
        return []
    errors, warnings = _lint(new_content, bank, relpath, snippets or None)
    if errors:
        old_errors = set(_lint(old_content, bank, relpath)[0]) if _QHEAD_RE.search(old_content) else set()
        fresh = [e for e in errors if e not in old_errors]
        if fresh:
            raise BankError("Validation refusée par le linter.", fresh)
    return warnings


def _generate_copy_qid(base_qid: str, used_ids: set[str]) -> str:
    clean = re.sub(r"[^A-Za-z0-9-]+", "-", str(base_qid or "").replace("_", "-")).strip("-") or "question"
    clean = re.sub(r"-copie(?:-\d+)?$", "", clean) or "question"
    if clean.lower() == "dyn" or clean.lower().startswith("dyn-"):
        clean = f"q-{clean}"
    n = 1
    while True:
        suffix = "-copie" if n == 1 else f"-copie-{n}"
        head = clean[: max(1, 120 - len(suffix))].rstrip("-") or "q"
        cand = validate_id(f"{head}{suffix}")
        if cand not in used_ids:
            return cand
        n += 1


def _resolve_dest_target(
    bank: Path, target_relpath: str | None, new_file: dict[str, Any] | None
) -> tuple[str, Path, dict[str, str]]:
    if target_relpath:
        path, cls = _resolve_relpath(bank, target_relpath, must_exist=True)
        return target_relpath, path, cls
    if new_file:
        return _new_file_target(bank, new_file)
    raise BankError("Choisissez un thème de destination.")


def delete_question(base_dir: Path, relpath: str, qid: str) -> dict[str, Any]:
    """Supprime une question d'un fichier de la banque et rafraîchit ``studio.db``."""
    bank = _bank(base_dir)
    path, cls = _resolve_relpath(bank, relpath, must_exist=True)
    if not isinstance(qid, str) or not conception_svc._QID_RE.fullmatch(qid):
        raise BankError("Identifiant de question invalide.")
    content = path.read_text(encoding="utf-8")
    span = _locate_block(content, cls["theme"], qid)
    new_content = _remove_spans(content, [span])
    _lint_delta(new_content, content, bank, relpath)
    _atomic_write(path, new_content)
    _index(base_dir)
    return {
        "ok": True,
        "relpath": relpath,
        "qid": qid,
        "remaining": len(_QHEAD_RE.findall(new_content)),
    }


def duplicate_question(
    base_dir: Path,
    relpath: str,
    qid: str,
    *,
    target_relpath: str | None = None,
    new_qid: str | None = None,
) -> dict[str, Any]:
    """Duplique une question (dans le même fichier ou vers un autre thème) avec un nouvel identifiant."""
    bank = _bank(base_dir)
    src_path, src_cls = _resolve_relpath(bank, relpath, must_exist=True)
    if not isinstance(qid, str) or not conception_svc._QID_RE.fullmatch(qid):
        raise BankError("Identifiant de question invalide.")
    src_content = src_path.read_text(encoding="utf-8")
    start, end = _locate_block(src_content, src_cls["theme"], qid)
    block = src_content[start:end]

    dst_rel = target_relpath or relpath
    dst_path, dst_cls = _resolve_relpath(bank, dst_rel, must_exist=True)
    used_ids = set(_bank_question_ids(bank))
    if new_qid and new_qid.strip():
        try:
            final_qid = validate_id(new_qid.strip())
        except QuestionModelError as exc:
            raise BankError(str(exc)) from exc
        if final_qid in used_ids:
            raise BankError(f"Identifiant déjà utilisé dans la banque : {final_qid}.")
    else:
        final_qid = _generate_copy_qid(qid, used_ids)

    dup_block = _rewrite_block_qid(block, qid, final_qid)
    dup_block = _rewrite_element_theme(dup_block, src_cls["theme"], dst_cls["theme"])
    py_snips, bin_assets = _collect_cross_folder_assets([dup_block], src_path, dst_path)

    if dst_rel == relpath:
        new_content = f"{src_content[:end]}\n\n{dup_block}{src_content[end:]}"
        old_content = src_content
    else:
        old_content = dst_path.read_text(encoding="utf-8") if dst_path.is_file() else ""
        new_content = _append_blocks(old_content, dst_cls["theme"], [dup_block])

    _lint_delta(new_content, old_content, bank, dst_rel, py_snips)
    _write_assets(dst_path, py_snips, bin_assets)
    _atomic_write(dst_path, new_content)
    _index(base_dir)
    return {
        "ok": True,
        "relpath": dst_rel,
        "qid": final_qid,
        "theme": dst_cls["theme"],
    }


def move_question(
    base_dir: Path,
    relpath: str,
    qid: str,
    *,
    target_relpath: str | None = None,
    new_file: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Déplace une question vers un autre fichier/thème en conservant son identifiant."""
    bank = _bank(base_dir)
    src_path, src_cls = _resolve_relpath(bank, relpath, must_exist=True)
    if not isinstance(qid, str) or not conception_svc._QID_RE.fullmatch(qid):
        raise BankError("Identifiant de question invalide.")
    dst_rel, dst_path, dst_cls = _resolve_dest_target(bank, target_relpath, new_file)
    if dst_rel == relpath:
        raise BankError("La question est déjà dans ce thème.")

    src_content = src_path.read_text(encoding="utf-8")
    span = _locate_block(src_content, src_cls["theme"], qid)
    block = _rewrite_element_theme(src_content[span[0] : span[1]], src_cls["theme"], dst_cls["theme"])
    py_snips, bin_assets = _collect_cross_folder_assets([block], src_path, dst_path)

    dst_old = dst_path.read_text(encoding="utf-8") if dst_path.is_file() else ""
    dst_new = _append_blocks(dst_old, dst_cls["theme"], [block])
    src_new = _remove_spans(src_content, [span])

    _lint_delta(dst_new, dst_old, bank, dst_rel, py_snips)
    _lint_delta(src_new, src_content, bank, relpath)

    _write_assets(dst_path, py_snips, bin_assets)
    _atomic_write(dst_path, dst_new)
    _atomic_write(src_path, src_new)
    _index(base_dir)
    return {
        "ok": True,
        "from_relpath": relpath,
        "to_relpath": dst_rel,
        "qid": qid,
        "theme": dst_cls["theme"],
    }


def bulk_questions_action(
    base_dir: Path,
    *,
    action: str,
    items: list[dict[str, str]],
    target_relpath: str | None = None,
    new_file: dict[str, Any] | None = None,
    set_skill: bool = False,
    skill: str = "",
    set_levels: bool = False,
    levels: list[str] | None = None,
    set_diff: bool = False,
    diff: int | None = None,
) -> dict[str, Any]:
    """Applique une action par lot (``delete``, ``tag`` ou ``move``) sur une sélection de questions."""
    if action not in ("delete", "tag", "move"):
        raise BankError("Action par lot invalide (delete, tag ou move).")
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise BankError("Sélectionnez entre 1 et 200 questions.")

    seen_keys: set[tuple[str, str]] = set()
    clean_items: list[tuple[str, str]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise BankError("Élément de sélection invalide.")
        rel = str(raw.get("relpath") or "")
        qid = str(raw.get("qid") or "")
        if not conception_svc._QID_RE.fullmatch(qid):
            raise BankError(f"Identifiant invalide : {qid}")
        key = (rel, qid)
        if key not in seen_keys:
            seen_keys.add(key)
            clean_items.append(key)

    bank = _bank(base_dir)
    by_file: dict[str, list[str]] = {}
    for rel, qid in clean_items:
        by_file.setdefault(rel, []).append(qid)

    if action == "delete":
        pending_writes: list[tuple[Path, str]] = []
        for rel, qids in by_file.items():
            path, cls = _resolve_relpath(bank, rel, must_exist=True)
            content = path.read_text(encoding="utf-8")
            spans = [_locate_block(content, cls["theme"], qid) for qid in qids]
            new_content = _remove_spans(content, spans)
            _lint_delta(new_content, content, bank, rel)
            pending_writes.append((path, new_content))
        for path, new_content in pending_writes:
            _atomic_write(path, new_content)
        _index(base_dir)
        return {"ok": True, "action": "delete", "count": len(clean_items), "skipped": [], "target_relpath": ""}

    if action == "tag":
        if not (set_skill or set_levels or set_diff):
            raise BankError("Cochez au moins une métadonnée à modifier (compétence, niveaux ou difficulté).")
        new_skill, new_levels, new_diff = _clean_meta(
            skill if set_skill else "",
            levels if set_levels else [],
            diff if set_diff else None,
        )
        pending_writes = []
        for rel, qids in by_file.items():
            path, cls = _resolve_relpath(bank, rel, must_exist=True)
            content = path.read_text(encoding="utf-8")
            updated = content
            # Remplacement de la fin vers le début pour préserver les indices.
            spans_qids = sorted(
                ((_locate_block(content, cls["theme"], qid), qid) for qid in qids),
                key=lambda pair: pair[0][0],
                reverse=True,
            )
            for (start, end), _qid in spans_qids:
                blk = content[start:end]
                cur = _block_meta(blk)
                merged_skill = new_skill if set_skill else cur["skill"]
                merged_levels = new_levels if set_levels else cur["levels"]
                merged_diff = new_diff if set_diff else cur["diff"]
                updated_blk = _apply_meta_tags(blk, merged_skill, merged_levels, merged_diff)
                updated = updated[:start] + updated_blk + updated[end:]
            _lint_delta(updated, content, bank, rel)
            pending_writes.append((path, updated))
        for path, new_content in pending_writes:
            _atomic_write(path, new_content)
        _index(base_dir)
        return {"ok": True, "action": "tag", "count": len(clean_items), "skipped": [], "target_relpath": ""}

    # action == "move"
    dst_rel, dst_path, dst_cls = _resolve_dest_target(bank, target_relpath, new_file)
    moved_blocks: list[str] = []
    skipped: list[str] = []
    src_updates: list[tuple[Path, str]] = []
    all_py_snips: dict[str, str] = {}
    all_bin_assets: dict[str, bytes] = {}

    for rel, qids in by_file.items():
        if rel == dst_rel:
            skipped.extend(qids)
            continue
        src_path, src_cls = _resolve_relpath(bank, rel, must_exist=True)
        src_content = src_path.read_text(encoding="utf-8")
        spans: list[tuple[int, int]] = []
        file_blocks: list[str] = []
        for qid in qids:
            span = _locate_block(src_content, src_cls["theme"], qid)
            spans.append(span)
            blk = _rewrite_element_theme(src_content[span[0] : span[1]], src_cls["theme"], dst_cls["theme"])
            file_blocks.append(blk)
        py_snips, bin_assets = _collect_cross_folder_assets(file_blocks, src_path, dst_path)
        for k, v in py_snips.items():
            if k in all_py_snips and all_py_snips[k] != v:
                raise BankError(f"Conflit de fichier : snippets/{k}.py diffère entre les sources.")
            all_py_snips[k] = v
        for k, v in bin_assets.items():
            if k in all_bin_assets and all_bin_assets[k] != v:
                raise BankError(f"Conflit de fichier : snippets/{k} diffère entre les sources.")
            all_bin_assets[k] = v
        src_new = _remove_spans(src_content, spans)
        _lint_delta(src_new, src_content, bank, rel)
        src_updates.append((src_path, src_new))
        moved_blocks.extend(file_blocks)

    if not moved_blocks:
        raise BankError("Toutes les questions sélectionnées sont déjà dans le thème cible.")

    dst_old = dst_path.read_text(encoding="utf-8") if dst_path.is_file() else ""
    dst_new = _append_blocks(dst_old, dst_cls["theme"], moved_blocks)
    _lint_delta(dst_new, dst_old, bank, dst_rel, all_py_snips)

    _write_assets(dst_path, all_py_snips, all_bin_assets)
    _atomic_write(dst_path, dst_new)
    for src_path, src_new in src_updates:
        _atomic_write(src_path, src_new)
    _index(base_dir)
    return {
        "ok": True,
        "action": "move",
        "count": len(moved_blocks),
        "skipped": skipped,
        "target_relpath": dst_rel,
    }


def rename_theme(base_dir: Path, relpath: str, new_theme: str) -> dict[str, Any]:
    """Renomme un fichier thème et met à jour ses en-têtes ``\\element{...}``."""
    bank = _bank(base_dir)
    path, cls = _resolve_relpath(bank, relpath, must_exist=True)
    try:
        clean_theme = validate_theme(str(new_theme or ""))
    except QuestionModelError as exc:
        raise BankError(f"Nom de thème invalide : {exc}") from exc
    if clean_theme == cls["theme"]:
        raise BankError("Le nouveau nom de thème est identique à l'actuel.")

    new_rel = (path.parent / f"{clean_theme}.tex").relative_to(bank).as_posix()
    new_path, _new_cls = _resolve_relpath(bank, new_rel, must_exist=False)
    if new_path.exists():
        raise BankError(f"Le fichier {new_rel} existe déjà (utilisez « Fusionner »).")

    content = path.read_text(encoding="utf-8")
    spans = _extract_theme_spans(content, cls["theme"])
    updated = content
    for start, end in sorted(spans, reverse=True):
        blk = _rewrite_element_theme(content[start:end], cls["theme"], clean_theme)
        updated = updated[:start] + blk + updated[end:]

    _lint_delta(updated, content, bank, new_rel)
    _atomic_write(new_path, updated)
    path.unlink()
    _index(base_dir)
    return {"ok": True, "old_relpath": relpath, "new_relpath": new_rel, "theme": clean_theme}


def merge_themes(
    base_dir: Path,
    source_relpath: str,
    target_relpath: str,
    *,
    delete_source: bool = True,
) -> dict[str, Any]:
    """Fusionne toutes les questions d'un thème source vers un thème cible."""
    bank = _bank(base_dir)
    src_path, src_cls = _resolve_relpath(bank, source_relpath, must_exist=True)
    dst_path, dst_cls = _resolve_relpath(bank, target_relpath, must_exist=True)
    if source_relpath == target_relpath:
        raise BankError("Choisissez deux thèmes différents pour la fusion.")

    src_content = src_path.read_text(encoding="utf-8")
    spans = _extract_theme_spans(src_content, src_cls["theme"])
    if not spans:
        raise BankError("Le thème source ne contient aucune question à fusionner.")

    blocks = [
        _rewrite_element_theme(src_content[start:end], src_cls["theme"], dst_cls["theme"])
        for start, end in spans
    ]
    py_snips, bin_assets = _collect_cross_folder_assets(blocks, src_path, dst_path)

    dst_old = dst_path.read_text(encoding="utf-8")
    dst_new = _append_blocks(dst_old, dst_cls["theme"], blocks)
    _lint_delta(dst_new, dst_old, bank, target_relpath, py_snips)

    src_new = "" if delete_source else _remove_spans(src_content, spans)
    if not delete_source:
        _lint_delta(src_new, src_content, bank, source_relpath)

    _write_assets(dst_path, py_snips, bin_assets)
    _atomic_write(dst_path, dst_new)
    if delete_source:
        src_path.unlink()
    else:
        _atomic_write(src_path, src_new)
    _index(base_dir)
    return {
        "ok": True,
        "source_relpath": source_relpath,
        "target_relpath": target_relpath,
        "moved": len(blocks),
        "deleted_source": delete_source,
    }


def delete_theme(base_dir: Path, relpath: str) -> dict[str, Any]:
    """Supprime un fichier thème uniquement s'il ne contient plus aucune question."""
    bank = _bank(base_dir)
    path, _cls = _resolve_relpath(bank, relpath, must_exist=True)
    content = path.read_text(encoding="utf-8")
    if _QHEAD_RE.search(content):
        raise BankError("Impossible de supprimer un thème qui contient encore des questions.")
    path.unlink()
    _index(base_dir)
    return {"ok": True, "deleted_relpath": relpath}
