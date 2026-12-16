# SPDX-License-Identifier: AGPL-3.0-or-later
"""Écran Correction : lecture des sessions OMR et notation des réponses courtes (mosaïque).

Compatibilité stricte avec l'interface Tkinter : on lit et on écrit exactement le même
format (``session.json`` + ``pages/`` + ``scores.json`` via :mod:`core.session_store`,
``short_answers_grades.json`` via :func:`core.correction_pipeline.save_short_grades`).
Les statuts restent ceux de Tkinter (``PENDING``, ``DOUBT``, ``AUTO_CORRECT``,
``AUTO_INCORRECT``, ``VALIDATED``, ``BLANK``) : aucune migration de données.

Identifiant d'évaluation : ``<classe>~<dossier>`` (le ``/`` de ``list_evaluations`` est
accepté en entrée mais ne peut pas transiter dans un segment d'URL). Chaque composant est
validé par regex puis le chemin résolu doit rester sous ``<base>/evaluations``.

Toute écriture se fait sous :class:`core.project_lock.ProjectLock` (``owner="web"``) ;
si Tkinter détient déjà le verrou, :class:`ProjectLockedError` est propagée.

RGPD : les noms d'élèves ne sont renvoyés que si ``include_names=True`` ; chaque copie
porte toujours un libellé anonyme ``Copie #N``.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import statistics
import subprocess
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, UnidentifiedImageError

from core import llm_openai_compat as llm
from core import session_store
from core.evaluation_manager import list_evaluations
from core.project_lock import ProjectLock, is_project_locked
from core.roster import read_roster
from core.short_mosaic_helpers import (
    apply_same_answer_decision,
    detect_version_badge,
    get_short_answer_points,
    group_identical_answers,
    normalize_ai_text,
)

__all__ = [
    "EVAL_ID_SEP",
    "MAX_BATCH",
    "MAX_COMMENT",
    "MAX_TARGET_LATEX",
    "AI_ENGINES",
    "MERGED_PDF_NAME",
    "NAME_ENGINES",
    "CorrectionDataError",
    "CorrectionError",
    "CorrectionForbiddenError",
    "CorrectionNotFoundError",
    "active_profile_engine",
    "assign_orphan_page",
    "build_merged_annotated_pdf",
    "build_pronote_tsv",
    "check_ai_engine_allowed",
    "check_name_engine_allowed",
    "delete_copy",
    "detach_copy_page",
    "dismiss_orphan_page",
    "generate_makeup_pdf",
    "get_copy_detail",
    "get_mosaic_question",
    "grade_copy_short_answer",
    "grade_short_answers_batch",
    "grade_short_group",
    "list_ambiguous_qcm",
    "list_copy_pages",
    "list_evaluations_summary",
    "list_missing_students",
    "list_name_associations",
    "list_orphan_pages",
    "list_short_questions",
    "load_evaluation_overview",
    "make_eval_id",
    "render_copy_page_webp",
    "render_crop_webp",
    "render_name_header_webp",
    "render_orphan_webp",
    "render_qcm_doubt_webp",
    "reprocess_copy_pages",
    "resolve_ambiguous_qcm",
    "resolve_eval_dir",
    "resolve_makeup_pdf",
    "resolve_merged_pdf",
    "run_mosaic_ai_job",
    "run_smart_name_recognition",
    "set_copy_qcm_answer",
    "set_copy_student",
]

logger = logging.getLogger(__name__)

EVAL_ID_SEP = "~"
MAX_BATCH = 500
MAX_COMMENT = 500
MAX_TARGET_LATEX = 500
MAX_CROP_BYTES = 20 * 1024 * 1024
WEBP_QUALITY = 82

STATUS_VALIDATED = "VALIDATED"
STATUS_BLANK = "BLANK"
# Statuts de réponse courte considérés comme « traités » dans scores.json
_SHORT_DONE_STATUSES = frozenset({STATUS_VALIDATED, STATUS_BLANK, "MISSING"})
_AI_VERDICTS = {"AUTO_CORRECT": "correct", "AUTO_INCORRECT": "wrong", "DOUBT": "doubt"}
# Réponses courtes déjà notées automatiquement (IA/SymPy) : comptées dans all_scores
_AUTO_STATUSES = frozenset({"AUTO_CORRECT", "AUTO_INCORRECT"})
# Clés possibles de l'extrait image d'une réponse courte (la première trouvée gagne)
CROP_KEYS = ("crop_png", "crop", "crop_img", "image")

_EVAL_PART_RE = re.compile(r"^\w[\w .+-]{0,149}$")
_QID_RE = re.compile(r"^[\w.:+-]{1,120}$")
_COPY_ID_RE = re.compile(r"^[\w-]{1,40}$")
_STUDENT_ID_RE = re.compile(r"^[\w.@-]{1,64}$")
_IMAGE_PATH_RE = re.compile(r"^[\w./ -]+\.(?:png|jpe?g|webp)$", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


class CorrectionError(ValueError):
    """Paramètre invalide pour l'écran Correction."""


class CorrectionNotFoundError(CorrectionError):
    """Évaluation, session, copie ou réponse introuvable."""


class CorrectionDataError(CorrectionError):
    """Données de session présentes mais illisibles ou corrompues."""


class CorrectionForbiddenError(CorrectionError):
    """Action refusée par la politique de confidentialité (RGPD : mode « local uniquement »)."""


# --------------------------------------------------------------------------- validation & chemins


def make_eval_id(classe: str, name: str) -> str:
    return f"{classe}{EVAL_ID_SEP}{name}"


def _split_eval_id(eval_id: Any) -> tuple[str, str]:
    if not isinstance(eval_id, str) or len(eval_id) > 310:
        raise CorrectionError("Identifiant d'évaluation invalide.")
    sep = EVAL_ID_SEP if EVAL_ID_SEP in eval_id else "/"
    parts = eval_id.split(sep)
    if len(parts) != 2:
        raise CorrectionError("Identifiant d'évaluation invalide.")
    classe, name = parts
    for part in parts:
        if ".." in part or not _EVAL_PART_RE.fullmatch(part) or part != part.strip():
            raise CorrectionError("Identifiant d'évaluation invalide.")
    if classe.startswith("_"):
        raise CorrectionError("Identifiant d'évaluation invalide.")
    return classe, name


def _evals_root(base_dir: Path) -> Path:
    return (Path(base_dir).resolve() / "evaluations").resolve()


def resolve_eval_dir(base_dir: Path, eval_id: str) -> Path:
    """Chemin absolu du dossier d'évaluation, garanti sous ``<base>/evaluations``."""
    classe, name = _split_eval_id(eval_id)
    root = _evals_root(base_dir)
    candidate = (root / classe / name).resolve()
    if not candidate.is_relative_to(root) or candidate.parent.parent != root:
        raise CorrectionError("Identifiant d'évaluation invalide.")
    if not candidate.is_dir():
        raise CorrectionNotFoundError("Évaluation introuvable.")
    return candidate


def _validate_qid(qid: Any) -> str:
    if not isinstance(qid, str) or not _QID_RE.fullmatch(qid) or ".." in qid:
        raise CorrectionError("Identifiant de question invalide.")
    return qid


def _validate_copy_id(copy_id: Any) -> str:
    value = str(copy_id) if isinstance(copy_id, int) and not isinstance(copy_id, bool) else copy_id
    if not isinstance(value, str) or not _COPY_ID_RE.fullmatch(value):
        raise CorrectionError("Identifiant de copie invalide.")
    return value


def _validate_copy_ids(copy_ids: Any) -> list[str]:
    if not isinstance(copy_ids, list | tuple) or not copy_ids:
        raise CorrectionError("Aucune copie sélectionnée.")
    if len(copy_ids) > MAX_BATCH:
        raise CorrectionError(f"Trop de copies dans un même lot (maximum {MAX_BATCH}).")
    return list(dict.fromkeys(_validate_copy_id(c) for c in copy_ids))


def _validate_points(points: Any) -> float:
    if isinstance(points, bool) or not isinstance(points, int | float):
        raise CorrectionError("Nombre de points invalide.")
    value = float(points)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise CorrectionError("Les points doivent être compris entre 0 et 1.")
    return value


def _validate_comment(comment: Any) -> str | None:
    if comment is None:
        return None
    if not isinstance(comment, str) or len(comment) > MAX_COMMENT:
        raise CorrectionError(f"Commentaire invalide (maximum {MAX_COMMENT} caractères).")
    return _CONTROL_RE.sub(" ", comment).strip()


# --------------------------------------------------------------------------- lecture de session


@dataclass(frozen=True, slots=True)
class _BlobRef:
    """Référence vers une image de ``pages/`` sans la charger (lecture paresseuse)."""

    rel_path: str
    kind: str


def _hashable(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_hashable(v) for v in value)
    return value


def _decode_with_refs(obj: Any, eval_dir: str) -> Any:
    """Variante de ``session_store._decode`` : les images deviennent des :class:`_BlobRef`."""
    if isinstance(obj, list):
        return [_decode_with_refs(v, eval_dir) for v in obj]
    if not isinstance(obj, dict):
        return obj
    if "__blob__" in obj:
        return _BlobRef(str(obj["__blob__"]), str(obj.get("kind", "ndarray_u8")))
    if "__tuple__" in obj:
        return tuple(_decode_with_refs(v, eval_dir) for v in obj["__tuple__"])
    if "__set__" in obj:
        return {_hashable(_decode_with_refs(v, eval_dir)) for v in obj["__set__"]}
    if "__dict__" in obj:
        return {
            _hashable(_decode_with_refs(k, eval_dir)): _decode_with_refs(v, eval_dir)
            for k, v in obj["__dict__"]
        }
    if "__ndarray__" in obj:
        return np.array(obj["__ndarray__"], dtype=obj.get("dtype")).reshape(obj.get("shape"))
    if "__path__" in obj:
        return session_store.decode_path(obj, eval_dir)
    return {k: _decode_with_refs(v, eval_dir) for k, v in obj.items()}


def _load_payload(eval_dir: Path, *, required: bool = True) -> dict[str, Any] | None:
    """Session sans images (``load_session(with_blobs=False)``)."""
    try:
        payload, _source = session_store.load_session(str(eval_dir), with_blobs=False)
    except session_store.SessionStoreError as exc:
        raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc
    if payload is None and required:
        raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")
    return payload


def _load_payload_with_refs(eval_dir: Path) -> dict[str, Any]:
    """Session complète où les images sont des références (rapide, sans décodage d'image).

    Repli sur l'ancien pickle (déjà entièrement en mémoire) si ``session.json`` est absent.
    """
    source = session_store.session_source(str(eval_dir))
    if source is None:
        raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")
    if source == "legacy_pickle":
        try:
            payload, _src = session_store.load_session(str(eval_dir), with_blobs=True)
        except session_store.SessionStoreError as exc:
            raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc
        return payload or {}
    try:
        with open(session_store.session_json_path(str(eval_dir)), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as exc:
        raise CorrectionDataError(f"session.json illisible : {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema_version") != session_store.SCHEMA_VERSION:
        raise CorrectionDataError("Schéma de session non pris en charge.")
    body = doc.get("session")
    if not isinstance(body, dict):
        raise CorrectionDataError("session.json : section 'session' absente.")
    return {k: _decode_with_refs(v, str(eval_dir)) for k, v in body.items()}


def _load_answer_key(eval_dir: Path, payload: dict[str, Any] | None) -> dict[str, Any]:
    path = eval_dir / "answer_key.json"
    if path.is_file():
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError) as exc:
            logger.warning("[Correction web] answer_key.json illisible : %s", exc)
    ak = (payload or {}).get("answer_key")
    return ak if isinstance(ak, dict) else {}


def _read_meta(eval_dir: Path) -> dict[str, Any]:
    path = eval_dir / "meta.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_roster(eval_dir: Path) -> list[dict[str, str]]:
    """Élèves de ``students.csv`` de l'évaluation, dans l'ordre du fichier (ordre Pronote)."""
    csv_path = eval_dir / "students.csv"
    rows = read_roster(csv_path, sort=False, format_names=False, keep_raw_ids=True)
    if not rows and csv_path.is_file():
        rows = read_roster(csv_path, sort=False, format_names=False, keep_raw_ids=False)
    return rows


def _student_names(eval_dir: Path) -> dict[str, str]:
    return {st["id"]: f"{st['nom']} {st['prenom']}".strip() or st["id"] for st in _read_roster(eval_dir)}


# --------------------------------------------------------------------------- helpers de données


def _copy_sort_key(copy_id: str) -> tuple[int, int | str]:
    return (0, int(copy_id)) if copy_id.isdigit() else (1, copy_id)


def _iter_copies(payload: dict[str, Any] | None) -> Iterator[tuple[Any, str, dict[str, Any]]]:
    """``(clé d'origine, copy_id texte, données)`` triés par numéro de copie."""
    scan_results = (payload or {}).get("scan_results")
    if not isinstance(scan_results, dict):
        return
    entries = [(key, str(key), data) for key, data in scan_results.items() if isinstance(data, dict)]
    entries.sort(key=lambda e: _copy_sort_key(e[1]))
    yield from entries


def _str_keys(mapping: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(mapping, dict):
        return {}
    return {str(k): v for k, v in mapping.items() if isinstance(v, dict)}


def _short_list(copy_data: dict[str, Any]) -> list[dict[str, Any]]:
    return [sa for sa in copy_data.get("short_answers") or [] if isinstance(sa, dict)]


def _find_short(copy_data: dict[str, Any], qid: str) -> dict[str, Any] | None:
    for sa in _short_list(copy_data):
        if str(sa.get("qid") or "") == qid:
            return sa
    return None


def _is_blank(sa: dict[str, Any]) -> bool:
    return bool(sa.get("is_blank", False)) or sa.get("status") == STATUS_BLANK


def _is_validated(sa: dict[str, Any]) -> bool:
    return sa.get("status") == STATUS_VALIDATED


def _is_pending(sa: dict[str, Any]) -> bool:
    """Même règle que ``correction_pipeline.has_pending_short_answers``."""
    return not _is_blank(sa) and not _is_validated(sa)


def _verdict(points: float) -> str:
    if points >= 0.999:
        return "correct"
    return "partial" if points > 0.0 else "wrong"


def _is_real_student_id(sid: Any) -> bool:
    text = str(sid or "").strip()
    return bool(text) and text.upper() != "UNMATCHED" and not text.upper().startswith("ANON")


def _score_grade(score: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """Même règle que ``Grader.get_score_grade`` (rétrocompatible /20)."""
    if not isinstance(score, dict):
        return None, None
    try:
        if "grade" in score and "grade_max" in score:
            return float(score["grade"]), float(score["grade_max"])
        return float(score.get("note_20", 0.0)), 20.0
    except (TypeError, ValueError):
        return None, None


def _format_grade(value: float) -> str:
    """Comme ``Grader.format_grade`` mais avec la virgule décimale française."""
    f = round(float(value), 2)
    text = str(int(round(f))) if abs(f - round(f)) < 1e-6 else f"{f:g}"
    return text.replace(".", ",")


def _anonymous_label(copy_id: str) -> str:
    return f"Copie #{copy_id}"


def _crop_value(sa: dict[str, Any]) -> Any:
    return _first_image(sa, CROP_KEYS)


def _first_image(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """Première valeur d'image non vide parmi ``keys`` (``None`` si aucune)."""
    for key in keys:
        value = data.get(key)
        if value is None:
            continue
        if isinstance(value, str | bytes | bytearray) and not value:
            continue
        if isinstance(value, np.ndarray) and value.size == 0:
            continue
        return value
    return None


def _question_meta(qid: str, answer_key: dict[str, Any]) -> dict[str, Any]:
    entry = answer_key.get(qid) if isinstance(answer_key.get(qid), dict) else {}
    statement = (entry.get("statement_text") or entry.get("statement_latex") or "").strip()
    expected = (entry.get("expected_display") or entry.get("expected_latex") or "").strip()
    return {
        "qid": qid,
        "label": str(entry.get("label") or qid),
        "statement": statement,
        "expected": expected,
        "expected_latex": (entry.get("expected_latex") or "").strip(),
        "max_points": 1.0,
        "version_badge": detect_version_badge(qid),
    }


def _short_items(payload: dict[str, Any], qid: str) -> list[tuple[Any, str, dict[str, Any], dict[str, Any]]]:
    items = []
    for key, copy_id, copy_data in _iter_copies(payload):
        sa = _find_short(copy_data, qid)
        if sa is not None:
            items.append((key, copy_id, copy_data, sa))
    return items


def _answer_counts(answers: list[dict[str, Any]]) -> dict[str, int]:
    """Compteurs d'une question. ``correct/partial/wrong`` ne portent que sur les réponses traitées."""
    counts = dict.fromkeys(("validated", "pending", "blank", "correct", "partial", "wrong"), 0)
    counts["total"] = len(answers)
    for sa in answers:
        if _is_validated(sa):
            counts["validated"] += 1
        if _is_blank(sa):
            counts["blank"] += 1
        if _is_pending(sa):
            counts["pending"] += 1
            continue
        counts[_verdict(get_short_answer_points(sa))] += 1
    return counts


# --------------------------------------------------------------------------- liste & synthèse


def list_evaluations_summary(base_dir: Path) -> list[dict[str, Any]]:
    """Évaluations existantes (plus récentes d'abord), sans charger les images."""
    if not _evals_root(base_dir).is_dir():
        return []
    try:
        evaluations = list_evaluations(str(Path(base_dir).resolve()))
    except OSError as exc:
        logger.warning("[Correction web] Liste des évaluations impossible : %s", exc)
        return []

    out = []
    for ev in evaluations:
        eval_id = make_eval_id(str(ev.get("classe", "")), str(ev.get("name", "")))
        try:
            _split_eval_id(eval_id)
        except CorrectionError:
            continue  # nom de dossier non adressable par l'API : ignoré
        eval_dir = Path(ev["dir"])
        scores = session_store.load_scores(str(eval_dir)) or {}
        all_scores = _str_keys(scores.get("all_scores"))
        short_pending = sum(
            1
            for score in all_scores.values()
            for q in (score.get("questions") or {}).values()
            if isinstance(q, dict)
            and q.get("type") == "short"
            and q.get("status") not in _SHORT_DONE_STATUSES
        )
        status = ev.get("status") or {}
        out.append(
            {
                "id": eval_id,
                "name": ev.get("name", ""),
                "classe": ev.get("classe", ""),
                "subject": ev.get("subject", ""),
                "date": ev.get("date", ""),
                "status": ev.get("status_code", ""),
                "status_label": ev.get("status_label", ""),
                "has_session": bool(status.get("has_session")),
                "copies_count": len(all_scores) or int(status.get("n_copies") or 0),
                "short_pending": short_pending,
                "locked": is_project_locked(eval_dir) is not None,
            }
        )
    return out


def _merge_saved_short_grades(eval_dir: Path, payload: dict[str, Any]) -> int:
    """Réapplique en mémoire (lecture seule) les décisions de ``short_answers_grades.json``."""
    scan_results = payload.get("scan_results")
    path = eval_dir / "short_answers_grades.json"
    if not isinstance(scan_results, dict) or not path.is_file():
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError) as exc:
        logger.warning("[Correction web] short_answers_grades.json illisible : %s", exc)
        return 0
    if not isinstance(saved, dict):
        return 0
    try:
        from core.correction_pipeline import apply_saved_short_grades

        return int(apply_saved_short_grades(scan_results, saved) or 0)
    except (ImportError, AttributeError, KeyError, TypeError, ValueError) as exc:
        logger.warning("[Correction web] Décisions de réponses courtes non fusionnées : %s", exc)
        return 0


def _is_auto_graded(sa: dict[str, Any]) -> bool:
    """Réponse pré-notée par l'IA/SymPy (``AUTO_CORRECT``/``AUTO_INCORRECT``), pas encore confirmée."""
    return sa.get("status") in _AUTO_STATUSES and not _is_blank(sa)


def _copy_summary(
    copy_id: str,
    data: dict[str, Any],
    score: dict[str, Any] | None,
    names: dict[str, str],
    include_names: bool,
) -> dict[str, Any]:
    """Ligne de synthèse d'une copie (statut, note, compteurs) — partagée tableau / visionneuse."""
    grade, grade_max = _score_grade(score)
    shorts = _short_list(data)
    # pending : tout ce qui n'est pas encore VALIDATED (ou blanc) — l'enseignant peut confirmer
    pending = sum(1 for sa in shorts if _is_pending(sa))
    # auto : déjà noté par l'IA/SymPy (compte dans all_scores) ; unresolved : réellement à noter
    auto = sum(1 for sa in shorts if _is_pending(sa) and _is_auto_graded(sa))
    unresolved = pending - auto
    boxes = data.get("boxes") or []
    ambiguous = sum(1 for b in boxes if isinstance(b, dict) and b.get("status") == "AMBIGUOUS")
    sid = str(data.get("student_id") or (score or {}).get("student_id") or "").strip()
    associated = _is_real_student_id(sid)

    if grade is None:
        status = "non_notee"
    elif not score.get("is_complete", True):
        status = "incomplete"
    elif unresolved or ambiguous:
        status = "a_verifier"
    elif auto:
        status = "pre_ia"
    else:
        status = "corrigee"

    return {
        "copy_id": copy_id,
        "anonymous_label": _anonymous_label(copy_id),
        "associated": associated,
        "student_id": sid if include_names and associated else None,
        "student_name": (names.get(sid) or sid) if include_names and associated else None,
        "score": grade,
        "max_score": grade_max,
        "note_20": (score or {}).get("note_20"),
        "status": status,
        "short_done": len(shorts) - unresolved,
        "short_auto": auto,
        "short_pending": pending,
        "short_total": len(shorts),
        "ambiguous_count": ambiguous,
    }


def load_evaluation_overview(base_dir: Path, eval_id: str, include_names: bool = False) -> dict[str, Any]:
    """KPIs et liste des copies d'une évaluation corrigée."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload(eval_dir, required=False)
    scores_doc = session_store.load_scores(str(eval_dir)) or {}
    if payload is None and not scores_doc:
        raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")
    payload = payload or {}
    _merge_saved_short_grades(eval_dir, payload)
    all_scores = _str_keys(payload.get("all_scores")) or _str_keys(scores_doc.get("all_scores"))
    names = _student_names(eval_dir) if include_names else {}

    copies_data = {copy_id: data for _key, copy_id, data in _iter_copies(payload)}
    copy_ids = sorted(set(copies_data) | set(all_scores), key=_copy_sort_key)

    copies = []
    grades: list[float] = []
    grade_maxes: list[float] = []
    short_qids: set[str] = set()
    short_pending_count = 0
    short_auto_count = 0
    for copy_id in copy_ids:
        data = copies_data.get(copy_id, {})
        copy = _copy_summary(copy_id, data, all_scores.get(copy_id), names, include_names)
        copies.append(copy)
        short_qids.update(str(sa.get("qid")) for sa in _short_list(data) if sa.get("qid"))
        short_pending_count += copy["short_pending"]
        short_auto_count += copy["short_auto"]
        if copy["score"] is not None:
            grades.append(copy["score"])
            grade_maxes.append(copy["max_score"])

    kpis = {
        "count": len(copies),
        "graded_count": len(grades),
        "mean": round(statistics.fmean(grades), 2) if grades else None,
        "median": round(statistics.median(grades), 2) if grades else None,
        "min": round(min(grades), 2) if grades else None,
        "max": round(max(grades), 2) if grades else None,
        "grade_max": max(grade_maxes) if grade_maxes else None,
        "short_questions_count": len(short_qids),
        "short_pending_count": short_pending_count,
        "short_auto_count": short_auto_count,
    }
    meta = _read_meta(eval_dir)
    classe, name = _split_eval_id(eval_id)
    answer_key = _load_answer_key(eval_dir, payload)
    from core.short_mosaic_helpers import detect_version_badge

    has_ab = bool(meta.get("two_versions")) or any(
        detect_version_badge(str(qid)) in ("A", "B") for qid in (answer_key or {})
    )
    if not has_ab and isinstance(payload, dict):
        for _k, _cid, cdata in _iter_copies(payload):
            if str(cdata.get("version") or "").upper() in ("A", "B"):
                has_ab = True
                break
            qids = [str(b.get("qid") or "") for b in (cdata.get("boxes") or []) if isinstance(b, dict)] + [
                str(s.get("qid") or "") for s in _short_list(cdata)
            ]
            if any(detect_version_badge(q) in ("A", "B") for q in qids):
                has_ab = True
                break

    return {
        "evaluation": {
            "id": make_eval_id(classe, name),
            "name": name,
            "classe": classe,
            "subject": meta.get("subject", ""),
            "date": meta.get("date", ""),
            "locked": is_project_locked(eval_dir) is not None,
            "has_ab": has_ab,
            "scoring_mode": payload.get("scoring_mode") or scores_doc.get("scoring_mode"),
            "grade_scale": payload["grade_scale"] if "grade_scale" in payload else scores_doc.get("grade_scale"),
        },
        "kpis": kpis,
        "copies": copies,
    }


# --------------------------------------------------------------------------- mosaïque


def list_short_questions(base_dir: Path, eval_id: str) -> list[dict[str, Any]]:
    """Questions à réponse courte présentes dans la session, avec leurs compteurs."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload(eval_dir)
    answer_key = _load_answer_key(eval_dir, payload)

    by_qid: dict[str, list[dict[str, Any]]] = {}
    for _key, _copy_id, copy_data in _iter_copies(payload):
        for sa in _short_list(copy_data):
            qid = str(sa.get("qid") or "")
            if qid:
                by_qid.setdefault(qid, []).append(sa)

    ordered = [qid for qid in answer_key if qid in by_qid]
    ordered += sorted(qid for qid in by_qid if qid not in answer_key)
    return [{**_question_meta(qid, answer_key), **_answer_counts(by_qid[qid])} for qid in ordered]


def _mosaic_from_payload(
    eval_dir: Path, eval_id: str, payload: dict[str, Any], qid: str, include_names: bool
) -> dict[str, Any]:
    entries = _short_items(payload, qid)
    if not entries:
        raise CorrectionNotFoundError("Question introuvable dans cette évaluation.")
    answer_key = _load_answer_key(eval_dir, payload)
    names = _student_names(eval_dir) if include_names else {}

    triples = [(copy_id, copy_data, sa) for _key, copy_id, copy_data, sa in entries]
    groups = []
    for group in group_identical_answers(triples):
        copy_ids = [
            cid for cid, _d, sa in triples if normalize_ai_text(sa.get("ai_latex") or "") == group["norm"]
        ]
        groups.append({**group, "copy_ids": copy_ids})

    items = []
    for copy_id, copy_data, sa in triples:
        sid = str(copy_data.get("student_id") or "").strip()
        show_name = include_names and _is_real_student_id(sid)
        points = get_short_answer_points(sa)
        confidence = sa.get("confidence")
        items.append(
            {
                "copy_id": copy_id,
                "anonymous_label": _anonymous_label(copy_id),
                "student_name": (names.get(sid) or sid) if show_name else None,
                "status": str(sa.get("status") or "PENDING"),
                "verdict": None if _is_pending(sa) else _verdict(points),
                "points": points,
                "max_points": 1.0,
                "validated": _is_validated(sa),
                "is_blank": _is_blank(sa),
                "ai_latex": str(sa.get("ai_latex") or ""),
                "ai_verdict": _AI_VERDICTS.get(str(sa.get("status") or "")),
                "ai_confidence": float(confidence) if isinstance(confidence, int | float) else None,
                "has_crop": _crop_value(sa) is not None,
                "comment": str(sa.get("comment") or ""),
            }
        )

    return {
        "eval_id": eval_id,
        **_question_meta(qid, answer_key),
        **_answer_counts([sa for _c, _d, sa in triples]),
        "groups": groups,
        "items": items,
    }


def get_mosaic_question(base_dir: Path, eval_id: str, qid: str, include_names: bool = False) -> dict[str, Any]:
    """Métadonnées, groupes de réponses IA identiques et vignettes d'une question courte."""
    qid = _validate_qid(qid)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    return _mosaic_from_payload(eval_dir, eval_id, payload, qid, include_names)


# --------------------------------------------------------------------------- vignettes


def _read_blob_ref(eval_dir: Path, ref: _BlobRef) -> bytes:
    pages_root = (eval_dir / session_store.PAGES_DIR).resolve()
    path = (eval_dir / ref.rel_path).resolve()
    if not path.is_relative_to(pages_root) or not path.is_file():
        raise CorrectionNotFoundError("Image de réponse introuvable.")
    if path.stat().st_size > MAX_CROP_BYTES:
        raise CorrectionDataError("Image de réponse trop volumineuse.")
    return path.read_bytes()


def _read_relative_image(eval_dir: Path, rel: str) -> bytes:
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise CorrectionDataError("Chemin d'image invalide.")
    path = (eval_dir / rel).resolve()
    if not path.is_relative_to(eval_dir) or not path.is_file():
        raise CorrectionNotFoundError("Image de réponse introuvable.")
    if path.stat().st_size > MAX_CROP_BYTES:
        raise CorrectionDataError("Image de réponse trop volumineuse.")
    return path.read_bytes()


def _crop_to_image(eval_dir: Path, value: Any) -> Image.Image:
    if isinstance(value, np.ndarray) and value.ndim in (2, 3):
        arr = value if value.dtype == np.uint8 else np.clip(value, 0, 255).astype(np.uint8)
        if arr.ndim == 3 and arr.shape[2] == 3:
            arr = arr[..., ::-1]  # BGR (OpenCV) → RGB
        elif arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[..., [2, 1, 0, 3]]  # BGRA → RGBA
        return Image.fromarray(np.ascontiguousarray(arr))

    if isinstance(value, _BlobRef):
        data = _read_blob_ref(eval_dir, value)
    elif isinstance(value, np.ndarray):
        data = value.astype(np.uint8, copy=False).tobytes()
    elif isinstance(value, bytes | bytearray | memoryview):
        data = bytes(value)
    elif isinstance(value, str):
        text = value.strip()
        if text.startswith("data:"):
            text = text.partition(",")[2]
        elif _IMAGE_PATH_RE.fullmatch(text):
            return _open_image(_read_relative_image(eval_dir, text))
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise CorrectionDataError("Image de réponse illisible.") from exc
    else:
        raise CorrectionDataError("Format d'image de réponse non pris en charge.")
    return _open_image(data)


def _open_image(data: bytes) -> Image.Image:
    if not data or len(data) > MAX_CROP_BYTES:
        raise CorrectionDataError("Image de réponse vide ou trop volumineuse.")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise CorrectionDataError("Image de réponse illisible.") from exc
    return img


def render_crop_webp(base_dir: Path, eval_id: str, copy_id: str, qid: str) -> bytes:
    """Extrait manuscrit d'une réponse courte, rehaussé et converti en WebP sans perte."""
    from PIL import ImageEnhance, ImageOps

    copy_id = _validate_copy_id(copy_id)
    qid = _validate_qid(qid)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    copy_data = next((data for _key, cid, data in _iter_copies(payload) if cid == copy_id), None)
    if copy_data is None:
        raise CorrectionNotFoundError("Copie introuvable.")
    sa = _find_short(copy_data, qid)
    value = _crop_value(sa) if sa is not None else None
    if value is None:
        raise CorrectionNotFoundError("Aucune image pour cette réponse.")

    img = _crop_to_image(eval_dir, value)
    if img.mode != "RGB":
        img = img.convert("RGB")
    img = ImageOps.autocontrast(img, cutoff=1)
    img = ImageEnhance.Sharpness(img).enhance(1.25)
    out = io.BytesIO()
    img.save(out, format="WEBP", lossless=True, method=4)
    return out.getvalue()


_PAGES_KEYS = ("pages_unwarped", "pages")


def _copy_pages_dict(copy_data: dict[str, Any]) -> dict[Any, Any]:
    """Pages numérisées d'une copie, ``pages_unwarped`` (sessions Tkinter) prioritaire sur ``pages``.

    Les deux dictionnaires sont fusionnés page par page ; les clés numériques sont normalisées
    en ``int`` et les pages vides (``None``) ignorées.
    """
    merged: dict[Any, Any] = {}
    for key in _PAGES_KEYS:
        pages = copy_data.get(key)
        if not isinstance(pages, dict):
            continue
        for num, value in pages.items():
            if value is None:
                continue
            text = str(num).strip()
            norm = int(text) if text.isdigit() else num
            merged.setdefault(norm, value)
    return merged


def list_copy_pages(base_dir: Path, eval_id: str, copy_id: str) -> list[int]:
    """Numéros de pages disponibles pour une copie donnée."""
    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    _key, copy_data = _find_copy(payload, copy_id)
    return _page_numbers(_copy_pages_dict(copy_data))


_ROTATIONS = {
    0: None,
    90: Image.Transpose.ROTATE_270,  # degrés dans le sens horaire
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


def render_copy_page_webp(
    base_dir: Path,
    eval_id: str,
    copy_id: str,
    page: int,
    annotated: bool = True,
    rotate: int = 0,
) -> bytes:
    """Rend une page complète de copie en WebP, avec les cadres de correction si ``annotated``.

    ``rotate`` (0, 90, 180, 270 — sens horaire) redresse l'affichage d'une copie scannée à
    l'envers, sans modifier la session.
    """
    if page < 1 or page > 50:
        raise CorrectionError("Numéro de page invalide.")
    if rotate not in _ROTATIONS:
        raise CorrectionError("Rotation invalide (0, 90, 180 ou 270).")
    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    key, copy_data = _find_copy(payload, copy_id)
    pages = _copy_pages_dict(copy_data)
    if not pages:
        raise CorrectionNotFoundError("Aucune page numérisée pour cette copie.")
    value = _lookup(pages, page)
    if value is None:
        raise CorrectionNotFoundError(f"Page {page} introuvable pour cette copie.")
    if annotated:
        _merge_saved_short_grades(eval_dir, payload)
        answer_key = _load_answer_key(eval_dir, payload)
        img = _annotated_page_image(
            eval_dir, payload, key, copy_data, value, page, answer_key, _paper_format(eval_dir)
        )
    else:
        img = _crop_to_image(eval_dir, value)
        if img.mode != "RGB":
            img = img.convert("RGB")
    transpose = _ROTATIONS[rotate]
    if transpose is not None:
        img = img.transpose(transpose)
    return _to_webp(img)


def _paper_format(eval_dir: Path) -> str:
    return str(_read_meta(eval_dir).get("paper_format") or "A4").upper()


def _annotated_page_image(
    eval_dir: Path,
    payload: dict[str, Any],
    key: Any,
    copy_data: dict[str, Any],
    value: Any,
    page: int,
    answer_key: dict[str, Any],
    paper_format: str,
) -> Image.Image:
    """Image RGB d'une page de copie avec ses cadres de correction (visionneuse et PDF fusionné)."""
    img = _crop_to_image(eval_dir, value)
    if img.mode != "RGB":
        img = img.convert("RGB")
    all_scores = payload.get("all_scores")
    score = _lookup(all_scores, key) if isinstance(all_scores, dict) else None
    _annotate_page(
        img,
        copy_data,
        page,
        score if isinstance(score, dict) else None,
        answer_key,
        str(payload.get("scoring_mode") or "mz1"),
        paper_format,
    )
    return img


# --------------------------------------------------------------------------- écritures


def _lookup(mapping: dict[Any, Any], key: Any) -> Any:
    if key in mapping:
        return mapping[key]
    text = str(key)
    if text in mapping:
        return mapping[text]
    if text.isdigit() and int(text) in mapping:
        return mapping[int(text)]
    return None


def _rescore_copies(
    payload: dict[str, Any],
    copy_keys: list[Any],
    *,
    apply_grade_scale: bool = False,
) -> None:
    """Recalcule ``all_scores`` des copies modifiées (mêmes règles que ``Grader.score_copy``)."""
    all_scores = payload.get("all_scores")
    scan_results = payload.get("scan_results")
    if not isinstance(all_scores, dict) or not isinstance(scan_results, dict):
        return
    for key in copy_keys:
        copy_data = _lookup(scan_results, key)
        if not isinstance(copy_data, dict):
            continue
        score = _lookup(all_scores, key)
        if not isinstance(score, dict):
            score = {
                "student_id": str(copy_data.get("student_id") or ""),
                "questions": {},
            }
            all_scores[key] = score
        questions = score.get("questions")
        if not isinstance(questions, dict):
            questions = score["questions"] = {}

        short_items = _short_list(copy_data)
        short_qids = {sa.get("qid") for sa in short_items if sa.get("qid")}
        # Purger d'éventuelles anciennes questions courtes retirées (ex. mauvais sujet A/B)
        if short_qids:
            for old_qid in [
                qid for qid, q in questions.items()
                if isinstance(q, dict) and q.get("type") == "short" and qid not in short_qids
            ]:
                questions.pop(old_qid, None)

        for sa in short_items:
            qid = sa.get("qid")
            if not qid:
                continue
            pts = get_short_answer_points(sa)
            mx = float(sa.get("max", 1.0) or 1.0)
            q = questions.get(qid)
            if not isinstance(q, dict):
                questions[qid] = {
                    "type": "short",
                    "points": pts,
                    "max": mx,
                    "is_correct": pts >= mx - 1e-3,
                    "missing": False,
                    "status": sa.get("status", "PENDING"),
                }
            elif q.get("type", "short") == "short":
                q.update(points=pts, max=mx, is_correct=pts >= mx - 1e-3, missing=False)
                q["status"] = sa.get("status", "PENDING")

        q_scores = [q for q in questions.values() if isinstance(q, dict)]
        total_points = max(0.0, sum(float(q.get("points") or 0.0) for q in q_scores))
        computed_possible = sum(float(q.get("max") or 0.0) for q in q_scores)
        total_possible = computed_possible if computed_possible > 0 else float(score.get("total_possible") or 0.0)
        # Aligner grade_max sur l'échelle des autres copies de l'évaluation (ex. /5 plutôt que /20)
        peer_maxes = [
            float(s["grade_max"])
            for k, s in all_scores.items()
            if str(k) != str(key)
            and isinstance(s, dict)
            and s.get("grade_max")
            and float(s["grade_max"]) > 0
        ]
        explicit_scale = _positive_number(payload.get("grade_scale"))
        if apply_grade_scale:
            grade_max = explicit_scale if explicit_scale is not None else (total_possible if total_possible > 0 else 20.0)
        elif explicit_scale is not None:
            grade_max = explicit_scale
        elif peer_maxes:
            grade_max = min(peer_maxes)
        elif total_possible > 0:
            grade_max = total_possible
        else:
            grade_max = 20.0
        score["total_points"] = round(total_points, 2)
        score["total_possible"] = round(total_possible, 2)
        score["grade_max"] = round(grade_max, 2)
        if total_possible > 0:
            score["note_20"] = max(0.0, round(total_points / total_possible * 20.0, 2))
            score["grade"] = max(0.0, round(total_points / total_possible * grade_max, 2))
        else:
            score["note_20"] = 0.0
            score["grade"] = 0.0

    try:
        from core.grader import Grader
    except ImportError as exc:  # pragma: no cover - dépendances optionnelles absentes
        logger.warning("[Correction web] Statistiques non recalculées : %s", exc)
        return
    grader = Grader(scoring_mode=payload.get("scoring_mode") or "mz1", grade_scale=payload.get("grade_scale"))
    payload["stats"] = grader.compute_class_statistics(_scores_for_stats(all_scores))


def _scores_for_stats(all_scores: dict[Any, Any]) -> dict[Any, Any]:
    """Vue de ``all_scores`` garantissant ``is_correct`` sur chaque question (sans muter la session).

    ``Grader.compute_class_statistics`` lit ``questions[qid]["is_correct"]`` sans repli ; les
    copies non retouchées peuvent provenir d'anciennes sessions où la clé est absente. On la
    déduit alors des points (même règle que ``Grader.score_copy`` : ``points >= max``).
    """
    view: dict[Any, Any] = {}
    for key, score in all_scores.items():
        if not isinstance(score, dict):
            continue
        questions = score.get("questions")
        if not isinstance(questions, dict):
            view[key] = {**score, "questions": {}}
            continue
        fixed = {}
        for qid, q in questions.items():
            if not isinstance(q, dict):
                continue
            if "is_correct" not in q:
                try:
                    pts = float(q.get("points") or 0.0)
                    max_pts = float(q.get("max") or 1.0)
                except (TypeError, ValueError):
                    pts, max_pts = 0.0, 1.0
                q = {**q, "is_correct": pts >= max_pts - 0.001}
            fixed[qid] = q
        view[key] = {**score, "questions": fixed}
    return view


def _write_session(
    eval_dir: Path,
    mutate: Callable[[dict[str, Any]], tuple[list[Any], Any]],
    after_save: Callable[[dict[str, Any], Any], None] | None = None,
    *,
    force_save: bool = False,
) -> Any:
    """Charge, modifie puis réenregistre la session sous verrou inter-processus.

    ``mutate(payload)`` retourne ``(clés de copies modifiées, résultat)`` ; une exception
    levée par ``mutate`` annule toute écriture. ``after_save(payload, résultat)`` est
    appelé (toujours sous verrou) après l'enregistrement de la session.
    """
    from core.correction_pipeline import save_short_grades

    with ProjectLock(eval_dir, owner="web"):
        try:
            payload, _source = session_store.load_session(str(eval_dir), with_blobs=True)
        except session_store.SessionStoreError as exc:
            raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc
        if payload is None:
            raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")
        modified, result = mutate(payload)
        if modified or force_save:
            if modified:
                _rescore_copies(payload, modified)
            session_store.save_session(str(eval_dir), payload)
            save_short_grades(str(eval_dir / "short_answers_grades.json"), payload.get("scan_results") or {})
            if after_save is not None:
                after_save(payload, result)
        return result


def grade_short_answers_batch(
    base_dir: Path,
    eval_id: str,
    qid: str,
    copy_ids: list[str],
    points: float,
    is_correct: bool | None = None,
    comment: str | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    """Valide la réponse ``qid`` de plusieurs copies avec le même nombre de points."""
    qid = _write_short_grades(base_dir, eval_id, qid, copy_ids, points, is_correct, comment)
    return get_mosaic_question(base_dir, eval_id, qid, include_names=include_names)


def _write_short_grades(
    base_dir: Path,
    eval_id: str,
    qid: str,
    copy_ids: list[str],
    points: float,
    is_correct: bool | None,
    comment: str | None,
) -> str:
    """Écriture commune (mosaïque / visionneuse) : retourne le ``qid`` validé."""
    qid = _validate_qid(qid)
    ids = _validate_copy_ids(copy_ids)
    pts = _validate_points(points)
    note = _validate_comment(comment)
    decision = bool(is_correct) if is_correct is not None else pts >= 0.999
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], None]:
        index = {cid: (key, data) for key, cid, data in _iter_copies(payload)}
        missing = [cid for cid in ids if cid not in index or _find_short(index[cid][1], qid) is None]
        if missing:
            raise CorrectionNotFoundError(f"Réponse introuvable pour : {', '.join(missing[:10])}.")
        keys = []
        for cid in ids:
            key, data = index[cid]
            sa = _find_short(data, qid)
            sa["points"] = pts
            sa["is_correct"] = decision
            sa["status"] = STATUS_VALIDATED
            if note is not None:
                if note:
                    sa["comment"] = note
                else:
                    sa.pop("comment", None)
            keys.append(key)
        return keys, None

    _write_session(eval_dir, mutate)
    return qid


def grade_short_group(
    base_dir: Path,
    eval_id: str,
    qid: str,
    target_ai_latex: str,
    points: float,
    is_correct: bool,
    include_names: bool = False,
) -> dict[str, Any]:
    """Applique la même décision à toutes les copies dont la transcription IA est identique."""
    qid = _validate_qid(qid)
    pts = _validate_points(points)
    if not isinstance(target_ai_latex, str) or len(target_ai_latex) > MAX_TARGET_LATEX:
        raise CorrectionError("Réponse cible invalide.")
    if not normalize_ai_text(target_ai_latex):
        raise CorrectionError("Réponse cible vide.")
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], int]:
        entries = _short_items(payload, qid)
        if not entries:
            raise CorrectionNotFoundError("Question introuvable dans cette évaluation.")
        triples = [(key, data, sa) for key, _cid, data, sa in entries]
        count, modified = apply_same_answer_decision(
            triples, target_ai_latex, is_correct=bool(is_correct), points=pts
        )
        if not count:
            raise CorrectionNotFoundError("Aucune copie ne correspond à cette réponse.")
        return list(modified), count

    updated = _write_session(eval_dir, mutate)
    return {
        "updated_count": updated,
        "mosaic": get_mosaic_question(base_dir, eval_id, qid, include_names=include_names),
    }


def confirm_all_ai_short_answers(base_dir: Path, eval_id: str, *, qid: str | None = None) -> dict[str, Any]:
    """Valide en un clic les pré-corrections IA en attente (pour ``qid`` si fourni, sinon toute l'évaluation)."""
    from core.short_mosaic_helpers import confirm_all_ai_prechoices

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    clean_qid = _validate_qid(qid) if qid else None

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], int]:
        scan_results = payload.get("scan_results") or {}
        count, modified = confirm_all_ai_prechoices(scan_results, qid=clean_qid)
        return list(modified), count

    updated = _write_session(eval_dir, mutate)
    return {"updated_count": updated, "questions": list_short_questions(base_dir, eval_id)}


def update_grade_scale(
    base_dir: Path,
    eval_id: str,
    *,
    grade_scale: float | None,
    include_names: bool = False,
) -> dict[str, Any]:
    """Modifie l'échelle de notation (``None`` = points bruts, sinon ``/ N``) et recalcule les notes."""
    import math

    clean_scale: float | None = None
    if grade_scale is not None:
        try:
            val = float(grade_scale)
        except (TypeError, ValueError) as exc:
            raise CorrectionError("Barème invalide.") from exc
        if not math.isfinite(val) or val <= 0 or val > 1000:
            raise CorrectionError("Le barème doit être compris entre 0 et 1000.")
        clean_scale = round(val, 2)

    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], float | None]:
        payload["grade_scale"] = clean_scale
        all_scores = payload.get("all_scores")
        scan_results = payload.get("scan_results")
        keys = list(all_scores.keys()) if isinstance(all_scores, dict) and all_scores else (
            list(scan_results.keys()) if isinstance(scan_results, dict) else []
        )
        if keys:
            _rescore_copies(payload, keys, apply_grade_scale=True)
        return [], clean_scale

    _write_session(eval_dir, mutate, force_save=True)
    return {
        "ok": True,
        "grade_scale": clean_scale,
        "overview": load_evaluation_overview(base_dir, eval_id, include_names=include_names),
    }


def create_manual_copy(
    base_dir: Path,
    eval_id: str,
    student_id: str = "",
    *,
    version: str | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    """Ajoute une copie vierge (feuille libre) pour saisir manuellement les réponses dans la visionneuse."""
    from core.correction_pipeline import save_short_grades

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    sid = _validate_student_id(student_id)
    req_ver = str(version or "").strip().upper()
    if req_ver not in ("", "A", "B"):
        raise CorrectionError("Version invalide (attendu A ou B).")

    with ProjectLock(eval_dir, owner="web"):
        try:
            payload, _source = session_store.load_session(str(eval_dir), with_blobs=True)
        except session_store.SessionStoreError as exc:
            raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc

        answer_key = _load_answer_key(eval_dir, payload)
        if payload is None:
            if not answer_key:
                raise CorrectionNotFoundError("Aucune session ni corrigé (answer_key.json) pour cette évaluation.")
            payload = {
                "scan_results": {},
                "all_scores": {},
                "scoring_mode": "mz1",
                "grade_scale": None,
                "answer_key": answer_key,
            }

        scan_results = payload.setdefault("scan_results", {})
        if not isinstance(payload.get("all_scores"), dict):
            payload["all_scores"] = {}

        # Clé de copie suivante (même type int/str que les clés existantes, défaut int)
        existing_ints = [int(k) for k in scan_results if str(k).isdigit()]
        next_num = max(existing_ints, default=0) + 1
        use_str_keys = bool(scan_results) and all(isinstance(k, str) for k in scan_results)
        new_key: int | str = str(next_num) if use_str_keys else next_num

        # Gabarit de questions depuis une copie existante non vide (en respectant A/B si demandé)
        template_copy: dict[str, Any] | None = None
        for cdata in scan_results.values():
            if not isinstance(cdata, dict):
                continue
            if not (cdata.get("boxes") or _short_list(cdata)):
                continue
            if template_copy is None:
                template_copy = cdata
            if req_ver:
                cver = str(cdata.get("version") or "").upper()
                if not cver:
                    qids = [str(b.get("qid") or "") for b in (cdata.get("boxes") or [])] + [
                        str(s.get("qid") or "") for s in _short_list(cdata)
                    ]
                    if any(q.endswith(f"-{req_ver}") for q in qids):
                        cver = req_ver
                if cver == req_ver:
                    template_copy = cdata
                    break

        new_boxes: list[dict[str, Any]] = []
        new_short: list[dict[str, Any]] = []
        if template_copy is not None:
            for b in template_copy.get("boxes") or []:
                if not isinstance(b, dict):
                    continue
                nb = dict(b)
                nb["is_checked"] = False
                nb["status"] = "UNCHECKED"
                nb["fill_ratio"] = 0.0
                new_boxes.append(nb)
            for sa in _short_list(template_copy):
                qid = str(sa.get("qid") or "")
                if not qid:
                    continue
                new_short.append(
                    {
                        "qid": qid,
                        "status": "PENDING",
                        "is_correct": False,
                        "points": 0.0,
                        "max": float(sa.get("max") or 1.0),
                        "ai_latex": "",
                        "comment": "Feuille libre",
                    }
                )
        elif isinstance(answer_key, dict):
            for qid, entry in answer_key.items():
                if not isinstance(entry, dict):
                    continue
                qtype = str(entry.get("type") or "qcm").lower()
                if qtype == "short":
                    new_short.append(
                        {
                            "qid": str(qid),
                            "status": "PENDING",
                            "is_correct": False,
                            "points": 0.0,
                            "max": 1.0,
                            "ai_latex": "",
                            "comment": "Feuille libre",
                        }
                    )
                else:
                    letters = [str(x).upper() for x in (entry.get("correct_letters") or []) if str(x).strip()]
                    nb_choices = max(int(entry.get("num_choices") or 4), len(letters) or 4)
                    for idx in range(nb_choices):
                        letter = chr(ord("A") + idx)
                        new_boxes.append(
                            {
                                "qid": str(qid),
                                "choice_idx": idx,
                                "is_checked": False,
                                "status": "UNCHECKED",
                                "fill_ratio": 0.0,
                                "correct": 1 if letter in letters else 0,
                            }
                        )

        new_entry: dict[str, Any] = {
            "student_id": sid,
            "copy_id": new_key,
            "manual_copy": True,
            "pages_unwarped": {},
            "boxes": new_boxes,
            "short_answers": new_short,
        }
        if req_ver:
            new_entry["version"] = req_ver
        scan_results[new_key] = new_entry
        _rescore_copies(payload, [new_key])
        session_store.save_session(str(eval_dir), payload)
        save_short_grades(str(eval_dir / "short_answers_grades.json"), scan_results)

    return {
        "ok": True,
        "copy_id": str(new_key),
        "overview": load_evaluation_overview(base_dir, eval_id, include_names=include_names),
    }


def _unique_scan_pdf_path(scans_dir: Path, filename: str) -> Path:
    """Retourne un chemin PDF unique dans ``scans_web/`` sans écraser un scan précédent."""
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename or "scans.pdf").stem)[:48] or "scans"
    candidate = scans_dir / f"{safe_stem}.pdf"
    if not candidate.exists():
        return candidate
    for idx in range(2, 1000):
        numbered = scans_dir / f"{safe_stem}_{idx}.pdf"
        if not numbered.exists():
            return numbered
    return scans_dir / f"{safe_stem}_{uuid.uuid4().hex[:6]}.pdf"


def run_scan_job(
    reporter: Any,
    base_dir: Path,
    eval_id: str,
    pdf_bytes: bytes,
    filename: str = "scans.pdf",
    scoring_mode: str = "mz1",
    grade_scale: float | None = None,
    use_name_ai: bool = False,
    mode: str = "auto",
) -> dict[str, Any]:
    """Lance le pipeline OMR sur un PDF de copies scannées (100 % local par défaut).

    Si une session existe déjà et ``mode != "replace"``, lance un **scan incrémental**
    (``run_incremental_scan``) afin de préserver les copies et validations existantes.
    """
    from core import correction_pipeline as cp
    from core.evaluation_manager import list_evaluations

    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise CorrectionError("Le fichier envoyé n'est pas un PDF valide.")
    if scoring_mode not in ("mz1", "proportional", "standard"):
        raise CorrectionError("Barème invalide.")
    if mode not in ("auto", "incremental", "replace"):
        raise CorrectionError("Mode de scan invalide (auto, incremental ou replace).")

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    matching = [ev for ev in list_evaluations(str(base_dir)) if Path(ev["dir"]).resolve() == eval_dir]
    if not matching:
        raise CorrectionNotFoundError("Évaluation introuvable.")
    active_eval = matching[0]
    paths = active_eval.get("paths") or {}
    layout_csv = paths.get("layout") or str(eval_dir / "layout.csv")
    if not Path(layout_csv).is_file():
        raise CorrectionError("Fichier layout.csv introuvable pour cette évaluation.")

    reporter.update(5, "Enregistrement du PDF de scans…")
    scans_dir = eval_dir / "scans_web"
    scans_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = _unique_scan_pdf_path(scans_dir, filename)
    pdf_path.write_bytes(pdf_bytes)

    def on_status(msg: str) -> None:
        reporter.log(msg)
        reporter.update(50, msg)

    with ProjectLock(eval_dir, owner="web"):
        existing_payload = None
        if mode != "replace" and session_store.has_session(str(eval_dir)):
            existing_payload, _ = session_store.load_session(str(eval_dir), with_blobs=True)
        has_existing = bool(
            isinstance(existing_payload, dict) and (existing_payload.get("scan_results") or {})
        )

        ctx = cp.CorrectionContext(
            base_dir=str(base_dir),
            layout_csv=layout_csv,
            active_eval=active_eval,
            paper_format=str(active_eval.get("paper_format") or "A4"),
            scoring_mode=scoring_mode,
            grade_scale=grade_scale,
            short_ai_choice=("manual", ""),
            use_name_ai=bool(use_name_ai),
            class_name=active_eval.get("classe"),
            on_status=on_status,
        )

        if has_existing and mode != "replace":
            reporter.update(15, "Ajout incrémental des nouvelles copies (100 % local)…")
            result = cp.run_incremental_scan(
                ctx,
                str(pdf_path),
                existing_payload.get("scan_results") or {},
                existing_payload.get("orphan_pages") or [],
                existing_payload.get("all_scores") or {},
                existing_answer_key=existing_payload.get("answer_key"),
                fallback_paths=paths,
            )
            effective_mode = "incremental"
            if isinstance(result, dict) and result.get("empty"):
                reporter.update(100, "Aucune nouvelle page détectée (doublons ignorés).")
                return {
                    "ok": True,
                    "eval_id": eval_id,
                    "mode": effective_mode,
                    "empty": True,
                    "duplicates": int(result.get("duplicates") or 0),
                    "copies_count": len(existing_payload.get("scan_results") or {}),
                    "orphans_count": len(existing_payload.get("orphan_pages") or []),
                    "use_name_ai": bool(use_name_ai),
                    "warnings": [],
                }
        else:
            reporter.update(15, "Analyse OMR des copies (100 % local)…")
            result = cp.run_full_correction(ctx, str(pdf_path))
            effective_mode = "full"

        def field(name: str) -> Any:
            # run_full_correction / run_incremental_scan renvoient un dict ; tolère un objet
            return result.get(name) if isinstance(result, dict) else getattr(result, name, None)

        scan_results = field("scan_results") or {}
        orphan_pages = field("orphan_pages") or []
        reporter.update(88, "Sauvegarde de la session…")
        payload = {
            "scan_results": scan_results,
            "all_scores": field("all_scores"),
            "stats": field("stats"),
            "orphan_pages": orphan_pages,
            "answer_key": field("answer_key"),
            "scoring_mode": scoring_mode,
            "grade_scale": grade_scale,
            "scan_pdf": str(pdf_path),
        }
        session_store.save_session(str(eval_dir), payload, prune=True)
        cp.save_short_grades(str(eval_dir / "short_answers_grades.json"), scan_results)

    reporter.update(100, "Correction OMR terminée.")
    return {
        "ok": True,
        "eval_id": eval_id,
        "mode": effective_mode,
        "copies_count": len(scan_results),
        "orphans_count": len(orphan_pages),
        "use_name_ai": bool(use_name_ai),
        "warnings": [str(w)[:300] for w in (field("warnings") or field("ai_warnings") or [])][:20],
    }


# --------------------------------------------------------------------------- export Pronote


def _tsv_cell(text: str) -> str:
    cleaned = _CONTROL_RE.sub(" ", text).strip()
    if cleaned[:1] in ("=", "+", "@"):
        cleaned = "'" + cleaned  # neutralise une éventuelle formule de tableur
    return cleaned


def build_pronote_tsv(base_dir: Path, eval_id: str) -> str:
    """Texte ``Nom<TAB>Note`` prêt à coller dans Pronote (ordre de ``students.csv``).

    Élève sans copie → ``Abs`` ; copie incomplète → note vide ; copies non associées
    à un élève → exclues (comme l'export Pronote de Tkinter).
    """
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload(eval_dir, required=False) or {}
    all_scores = _str_keys(payload.get("all_scores"))
    if not all_scores:
        all_scores = _str_keys((session_store.load_scores(str(eval_dir)) or {}).get("all_scores"))
    if not all_scores:
        raise CorrectionNotFoundError("Aucune note disponible pour cette évaluation.")

    # Une note par élève, en privilégiant une copie complète (règle Grader M6)
    by_sid: dict[str, dict[str, Any]] = {}
    for copy_id in sorted(all_scores, key=_copy_sort_key):
        score = all_scores[copy_id]
        sid = str(score.get("student_id") or "").strip()
        if not _is_real_student_id(sid):
            continue
        prev = by_sid.get(sid)
        if prev is None or (score.get("is_complete", True) and not prev.get("is_complete", True)):
            by_sid[sid] = score

    def note_of(score: dict[str, Any] | None) -> str:
        if score is None:
            return "Abs"
        if not score.get("is_complete", True):
            return ""
        grade, _grade_max = _score_grade(score)
        return _format_grade(max(0.0, grade)) if grade is not None else ""

    lines = ["Nom\tNote"]
    roster = _read_roster(eval_dir)
    seen = set()
    for st in roster:
        seen.add(st["id"])
        name = f"{st['nom']} {st['prenom']}".strip() or st["id"]
        lines.append(f"{_tsv_cell(name)}\t{note_of(by_sid.get(st['id']))}")
    for sid in sorted(set(by_sid) - seen):
        lines.append(f"{_tsv_cell(sid)}\t{note_of(by_sid[sid])}")
    return "\n".join(lines) + "\n"



# --------------------------------------------------------------------------- Export Éléa (CSV+ZIP & Synchro)


_ELEA_SCORING_MODES = frozenset({"mz1", "proportional", "standard"})
_ELEA_DEFAULT_MAX_GRADE = 20.0
_ELEA_MAX_GRADE_LIMIT = 100.0


def _elea_export_dir(eval_dir: Path) -> Path:
    out = eval_dir / "elea_export"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if math.isfinite(number) and number > 0 else None


def _export_scores_context(
    eval_dir: Path, *, required: bool = True
) -> tuple[dict[str, dict[str, Any]], str, float | None]:
    """``(all_scores, scoring_mode, grade_scale)`` de la session (repli sur ``scores.json``)."""
    payload = _load_payload(eval_dir, required=False) or {}
    scores_doc = session_store.load_scores(str(eval_dir)) or {}
    all_scores = _str_keys(payload.get("all_scores")) or _str_keys(scores_doc.get("all_scores"))
    if not all_scores and required:
        raise CorrectionNotFoundError("Aucune note disponible pour cette évaluation.")
    mode = str(payload.get("scoring_mode") or scores_doc.get("scoring_mode") or "mz1")
    if mode not in _ELEA_SCORING_MODES:
        mode = "mz1"
    scale = _positive_number(payload.get("grade_scale") or scores_doc.get("grade_scale"))
    return all_scores, mode, scale


def _elea_grader(scoring_mode: str, grade_scale: float | None) -> Any:
    from core.grader import Grader

    return Grader(scoring_mode=scoring_mode, grade_scale=grade_scale)


def validate_elea_url(target_url: Any) -> dict[str, Any]:
    """Analyse une URL Éléa/Moodle (cours, section ou devoir) ; :class:`CorrectionError` si invalide."""
    from core.elea_client import parse_elea_url

    if not isinstance(target_url, str):
        raise CorrectionError("URL Éléa invalide.")
    url = target_url.strip()
    if not url.lower().startswith(("https://", "http://")):
        raise CorrectionError("URL Éléa invalide (doit commencer par https://).")
    try:
        return parse_elea_url(url)
    except ValueError as exc:
        raise CorrectionError(str(exc)) from exc


def _eval_grade_max(eval_dir: Path, meta: dict[str, Any]) -> float:
    """Note maximale de l'évaluation : ``grade_max`` des copies, sinon échelle de la session, sinon 20."""
    all_scores, _mode, scale = _export_scores_context(eval_dir, required=False)
    maxes = [
        gm
        for score in all_scores.values()
        if "grade_max" in score and (gm := _positive_number(score.get("grade_max"))) is not None
    ]
    candidates = [
        max(maxes) if maxes else None,
        scale,
        _positive_number(meta.get("grade_max")),
        _positive_number(meta.get("grade_scale")),
    ]
    value = next((c for c in candidates if c is not None), _ELEA_DEFAULT_MAX_GRADE)
    return round(min(value, _ELEA_MAX_GRADE_LIMIT), 2)


def get_elea_defaults(base_dir: Path, eval_id: str) -> dict[str, Any]:
    """Valeurs de pré-remplissage de la synchro Éléa (URL mémorisée, titre daté, note maximale)."""
    import datetime

    from core import config

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    _classe, name = _split_eval_id(eval_id)
    meta = _read_meta(eval_dir)
    saved_url = str(meta.get("elea_url") or "").strip()
    default_url = saved_url or str(config.get("integrations", "elea_url", "") or "").strip()
    try:
        url_kind = validate_elea_url(default_url)["kind"] if default_url else None
    except CorrectionError:
        url_kind = None
    prefix = str(meta.get("subject") or meta.get("name") or name).strip()
    prefix = re.sub(r"\s+", "-", _CONTROL_RE.sub(" ", prefix)).strip("-")[:150] or "evaluation"
    return {
        "eval_id": eval_id,
        "default_url": default_url,
        "default_url_kind": url_kind,
        "url_saved": bool(saved_url),
        "default_title": f"{prefix}-{datetime.date.today().isoformat()}",
        "default_max_grade": _eval_grade_max(eval_dir, meta),
        "subject": str(meta.get("subject") or ""),
    }


def _save_meta_elea_url(eval_dir: Path, url: str) -> bool:
    """Mémorise ``elea_url`` dans ``meta.json`` (écriture atomique, autres clés préservées)."""
    path = eval_dir / "meta.json"
    meta: dict[str, Any] = {}
    if path.is_file():
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
        except (OSError, ValueError) as exc:
            logger.warning("[Correction web] meta.json illisible : URL Éléa non mémorisée (%s).", exc)
            return False
        if not isinstance(loaded, dict):
            return False
        meta = loaded
    if meta.get("elea_url") == url:
        return True
    meta["elea_url"] = url
    tmp = eval_dir / ".meta.json.tmp"
    try:
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        logger.warning("[Correction web] Écriture de meta.json impossible : %s", exc)
        return False
    return True


def export_elea_manual_bundle(
    base_dir: Path,
    eval_id: str,
    worksheet_bytes: bytes,
) -> dict[str, Any]:
    """Génère le CSV de notes Éléa + le ZIP de copies annotées à partir de la feuille CSV Éléa."""
    if not worksheet_bytes or len(worksheet_bytes) > 10 * 1024 * 1024:
        raise CorrectionError("Feuille d'évaluation CSV Éléa vide ou trop volumineuse.")

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    all_scores, scoring_mode, grade_scale = _export_scores_context(eval_dir)
    out_dir = _elea_export_dir(eval_dir)
    worksheet_path = out_dir / "elea_worksheet_in.csv"
    worksheet_path.write_bytes(worksheet_bytes)

    out_csv = out_dir / "elea_notes_import.csv"
    out_zip = out_dir / "elea_copies_feedback.zip"
    students_csv = eval_dir / "students.csv"
    copies_dir = _ensure_annotated_copies_dir(eval_dir)

    grader = _elea_grader(scoring_mode, grade_scale)
    summary = grader.export_elea_bundle(
        all_scores=all_scores,
        students_csv_path=str(students_csv) if students_csv.is_file() else "",
        elea_worksheet_csv_path=str(worksheet_path),
        copies_dir=str(copies_dir) if copies_dir.is_dir() else "",
        output_csv_path=str(out_csv),
        output_zip_path=str(out_zip),
    )
    return {
        "ok": True,
        "csv_ready": out_csv.is_file(),
        "zip_ready": out_zip.is_file(),
        "summary": summary if isinstance(summary, dict) else {},
    }


def resolve_elea_artifact(base_dir: Path, eval_id: str, kind: str) -> Path:
    """Retourne le chemin sécurisé du CSV ou du ZIP Éléa généré."""
    mapping = {
        "csv": "elea_notes_import.csv",
        "zip": "elea_copies_feedback.zip",
    }
    filename = mapping.get(kind)
    if not filename:
        raise CorrectionError("Type d'export Éléa invalide (csv ou zip attendu).")
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    target = (eval_dir / "elea_export" / filename).resolve()
    if not target.is_relative_to(eval_dir) or not target.is_file():
        raise CorrectionNotFoundError("Fichier d'export Éléa introuvable (générez-le d'abord).")
    return target


def run_elea_sync_job(
    reporter: Any,
    base_dir: Path,
    eval_id: str,
    target_url: str,
    create_title: str = "",
    section: str = "",
    max_grade: float = 20.0,
) -> dict[str, Any]:
    """Synchronise les notes et copies PDF directement vers Éléa via Playwright/Chrome."""
    from core.elea_client import sync_to_elea

    info = validate_elea_url(target_url)
    url = str(info["url"])
    kind = str(info["kind"])
    title: str | None = (create_title or "").strip() or None
    sec: str | None = (section or "").strip() or None
    if kind == "assign":
        title, sec = None, None  # devoir existant : ni création ni section
    elif kind == "section":
        sec = None  # la section est déjà désignée par l'URL
    elif not sec and info.get("section") not in (None, "", "0"):
        sec = str(info["section"])
    if kind in ("course", "section") and not title:
        raise CorrectionError("URL de cours ou de section Éléa : indiquez le titre du devoir à créer.")
    grade = _positive_number(max_grade)
    if grade is None or grade > _ELEA_MAX_GRADE_LIMIT:
        raise CorrectionError("Note maximale invalide (entre 0 et 100).")

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    all_scores, scoring_mode, grade_scale = _export_scores_context(eval_dir)
    out_dir = _elea_export_dir(eval_dir)
    students_csv = eval_dir / "students.csv"
    reporter.update(3, "Préparation des copies PDF annotées…")
    copies_dir = _ensure_annotated_copies_dir(eval_dir)
    profile_dir = Path(base_dir).resolve() / "data" / "elea_chrome_profile"

    def build_bundle(downloaded_csv: str, out_csv: str, out_zip: str) -> dict[str, Any]:
        grader = _elea_grader(scoring_mode, grade_scale)
        return grader.export_elea_bundle(
            all_scores=all_scores,
            students_csv_path=str(students_csv) if students_csv.is_file() else "",
            elea_worksheet_csv_path=downloaded_csv,
            copies_dir=str(copies_dir) if copies_dir.is_dir() else "",
            output_csv_path=out_csv,
            output_zip_path=out_zip,
        )

    def on_status(msg: str) -> None:
        reporter.log(msg)
        reporter.update(55, msg)

    reporter.update(10, "Ouverture de la session Éléa (Playwright/Chrome)…")
    res = sync_to_elea(
        target_url=url,
        profile_dir=str(profile_dir),
        out_dir=str(out_dir),
        build_bundle_fn=build_bundle,
        create_title=title,
        section=sec,
        max_grade=grade,
        status_cb=on_status,
    )
    res = res if isinstance(res, dict) else {}
    bundle = res.get("bundle") if isinstance(res.get("bundle"), dict) else {}

    assign_url = str(res.get("assign_url") or "").strip()
    url_saved = False
    if assign_url:
        try:
            validate_elea_url(assign_url)
        except CorrectionError:
            logger.warning("[Correction web] URL de devoir Éléa renvoyée invalide : non mémorisée.")
            assign_url = ""
        else:
            url_saved = _save_meta_elea_url(eval_dir, assign_url)

    matched = int(bundle.get("matched") or 0)
    pdfs_added = int(bundle.get("pdfs_added") or 0)
    reporter.update(100, f"Synchronisation Éléa terminée : {matched} note(s), {pdfs_added} copie(s) PDF.")
    # Pas de chemins locaux ni de noms d'élèves dans le résultat diffusé en SSE
    return {
        "ok": True,
        "kind": kind,
        "assign_url": assign_url or None,
        "url_saved": url_saved,
        "elea_total": int(bundle.get("elea_total") or 0),
        "matched": matched,
        "pdfs_added": pdfs_added,
        "unmatched_count": len(bundle.get("unmatched_copies") or []),
        "incomplete_count": len(bundle.get("incomplete_skipped") or []),
        "missing_from_elea_copies": list(bundle.get("missing_from_elea_copies") or []),
        "missing_from_elea_count": len(bundle.get("missing_from_elea_copies") or []),
        "elea_only_count": int(bundle.get("elea_only_count") or 0),
        "grades_summary": str(res.get("grades_summary") or "")[:500],
        "zip_summary": str(res.get("zip_summary") or "")[:500],
    }


# --------------------------------------------------------------------------- helpers images de pages

# Largeur (px à 300 DPI) des pages redressées par l'OMR : sert à remettre les bbox à l'échelle
_PAGE_REF_WIDTH_PX = {"A4": 2480, "A5": 1748}
NAME_CROP_KEYS = ("name_crop", "header_crop", "name_img")
_HEADER_FALLBACK_RATIO = 0.22


def _page_numbers(pages: dict[Any, Any]) -> list[int]:
    nums = []
    for key, value in pages.items():
        if value is None:
            continue
        try:
            nums.append(int(key))
        except (TypeError, ValueError):
            continue
    return sorted(set(nums))


def _find_copy(payload: dict[str, Any], copy_id: str) -> tuple[Any, dict[str, Any]]:
    for key, cid, data in _iter_copies(payload):
        if cid == copy_id:
            return key, data
    raise CorrectionNotFoundError("Copie introuvable.")


def _to_webp(img: Image.Image, *, quality: int = 88) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=quality, method=4)
    return out.getvalue()


# --------------------------------------------------------------------------- doutes QCM

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
STATUS_AMBIGUOUS = "AMBIGUOUS"
_DOUBT_LIST_KEYS = ("ambiguous", "doubts")
_MAX_SIMULATED_DOUBTS = 6


def _letter(index: int) -> str:
    return LETTERS[index] if index < len(LETTERS) else str(index + 1)


def _rid_key(box: dict[str, Any]) -> tuple[int, int | str]:
    try:
        return 0, int(box.get("rid"))
    except (TypeError, ValueError):
        return 1, str(box.get("rid"))


def _qcm_boxes(copy_data: dict[str, Any], qid: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """Cases QCM d'une copie regroupées par question, triées par numéro de réponse (A, B, C…)."""
    by_qid: dict[str, list[dict[str, Any]]] = {}
    for box in copy_data.get("boxes") or []:
        if not isinstance(box, dict) or box.get("qid") is None:
            continue
        box_qid = str(box["qid"])
        if qid is None or box_qid == qid:
            by_qid.setdefault(box_qid, []).append(box)
    for boxes in by_qid.values():
        boxes.sort(key=_rid_key)
    return by_qid


def _flagged_qids(copy_data: dict[str, Any]) -> set[str]:
    """Questions signalées explicitement comme douteuses (listes ``ambiguous`` / ``doubts``)."""
    flagged: set[str] = set()
    for key in _DOUBT_LIST_KEYS:
        value = copy_data.get(key)
        if isinstance(value, list | tuple | set):
            flagged.update(str(v) for v in value if isinstance(v, str | int) and not isinstance(v, bool))
        elif isinstance(value, dict):
            flagged.update(str(k) for k, v in value.items() if v)
    return flagged


def _clear_flag(copy_data: dict[str, Any], qid: str) -> None:
    for key in _DOUBT_LIST_KEYS:
        value = copy_data.get(key)
        if isinstance(value, list):
            copy_data[key] = [v for v in value if str(v) != qid]
        elif isinstance(value, set):
            copy_data[key] = {v for v in value if str(v) != qid}
        elif isinstance(value, tuple):
            copy_data[key] = tuple(v for v in value if str(v) != qid)
        elif isinstance(value, dict):
            for k in [k for k in value if str(k) == qid]:
                del value[k]


def _score_qcm(boxes: list[dict[str, Any]], scoring_mode: str) -> tuple[float, float]:
    """Même règle que ``Grader.score_qcm_question`` (repli « tout ou rien » si indisponible)."""
    clean = [
        {**b, "is_checked": bool(b.get("is_checked")), "correct": 1 if b.get("correct") == 1 else 0}
        for b in boxes
    ]
    try:
        from core.grader import Grader
    except ImportError:  # pragma: no cover - dépendances optionnelles absentes
        perfect = all(b["is_checked"] == (b["correct"] == 1) for b in clean)
        return (1.0 if perfect else 0.0), 1.0
    pts, max_pts = Grader.score_qcm_question(clean, scoring_mode=scoring_mode)
    return float(pts), float(max_pts)


def _doubt_affects_score(boxes: list[dict[str, Any]], amb_indices: list[int], scoring_mode: str) -> bool:
    """Vrai si l'interprétation des cases incertaines peut changer la note de la question."""
    if not amb_indices:
        return True  # signalée explicitement : à trancher
    if len(amb_indices) > _MAX_SIMULATED_DOUBTS:
        return True
    seen: set[float] = set()
    for mask in range(1 << len(amb_indices)):
        sim = [dict(b) for b in boxes]
        for bit, idx in enumerate(amb_indices):
            sim[idx]["is_checked"] = bool((mask >> bit) & 1)
        seen.add(round(_score_qcm(sim, scoring_mode)[0], 6))
        if len(seen) > 1:
            return True
    return False


def _validate_letters(letters: Any) -> set[str]:
    if not isinstance(letters, list | tuple) or len(letters) > len(LETTERS):
        raise CorrectionError("Liste de réponses invalide.")
    chosen = set()
    for letter in letters:
        if not isinstance(letter, str) or len(letter.strip()) != 1 or letter.strip().upper() not in LETTERS:
            raise CorrectionError("Lettre de réponse invalide.")
        chosen.add(letter.strip().upper())
    return chosen


def list_ambiguous_qcm(base_dir: Path, eval_id: str, include_names: bool = False) -> dict[str, Any]:
    """Questions QCM dont au moins une case est incertaine (ou signalée douteuse), par copie."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    scoring_mode = str(payload.get("scoring_mode") or "mz1")
    names = _student_names(eval_dir) if include_names else {}

    items = []
    for _key, copy_id, data in _iter_copies(payload):
        flagged = _flagged_qids(data)
        sid = str(data.get("student_id") or "").strip()
        show_name = include_names and _is_real_student_id(sid)
        pages = _copy_pages_dict(data)
        for qid, boxes in _qcm_boxes(data).items():
            amb = [i for i, b in enumerate(boxes) if b.get("status") == STATUS_AMBIGUOUS]
            if not amb and qid not in flagged:
                continue
            amb_letters = [_letter(i) for i in amb]
            page = boxes[0].get("page")
            reason = (
                f"Case(s) incertaine(s) : {', '.join(amb_letters)}"
                if amb_letters
                else "Question signalée comme douteuse par la lecture optique"
            )
            items.append(
                {
                    "copy_id": copy_id,
                    "anonymous_label": _anonymous_label(copy_id),
                    "student_name": (names.get(sid) or sid) if show_name else None,
                    "qid": qid,
                    "available_letters": [_letter(i) for i in range(len(boxes))],
                    "checked_letters": [_letter(i) for i, b in enumerate(boxes) if b.get("is_checked")],
                    "ambiguous_letters": amb_letters,
                    "reason": reason,
                    "affects_score": _doubt_affects_score(boxes, amb, scoring_mode),
                    "page": page if isinstance(page, int) else None,
                    "has_crop": _lookup(pages, page) is not None if page is not None else False,
                }
            )
    return {
        "eval_id": eval_id,
        "count": len(items),
        "relevant_count": sum(1 for it in items if it["affects_score"]),
        "items": items,
    }


def _update_qcm_score(
    payload: dict[str, Any], key: Any, qid: str, boxes: list[dict[str, Any]], scoring_mode: str
) -> None:
    all_scores = payload.get("all_scores")
    score = _lookup(all_scores, key) if isinstance(all_scores, dict) else None
    if not isinstance(score, dict):
        return
    questions = score.get("questions")
    if not isinstance(questions, dict):
        questions = score["questions"] = {}
    pts, max_pts = _score_qcm(boxes, scoring_mode)
    entry = questions.get(qid) if isinstance(questions.get(qid), dict) else {}
    entry.update(points=pts, max=max_pts, is_correct=pts == max_pts, missing=False, type="qcm")
    questions[qid] = entry


def resolve_ambiguous_qcm(
    base_dir: Path,
    eval_id: str,
    copy_id: str,
    qid: str,
    letters: list[str],
    include_names: bool = False,
) -> dict[str, Any]:
    """Tranche un doute QCM : cases cochées = ``letters``, puis recalcul de la note."""
    _write_qcm_letters(base_dir, eval_id, copy_id, qid, letters)
    return list_ambiguous_qcm(base_dir, eval_id, include_names=include_names)


def _write_qcm_letters(base_dir: Path, eval_id: str, copy_id: str, qid: str, letters: list[str]) -> str:
    """Fixe les cases cochées d'une question QCM d'une copie (sous verrou) ; retourne le ``copy_id``."""
    copy_id = _validate_copy_id(copy_id)
    qid = _validate_qid(qid)
    chosen = _validate_letters(letters)
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], None]:
        key, data = _find_copy(payload, copy_id)
        boxes = _qcm_boxes(data, qid).get(qid)
        if not boxes:
            raise CorrectionNotFoundError("Question QCM introuvable pour cette copie.")
        available = [_letter(i) for i in range(len(boxes))]
        unknown = sorted(chosen - set(available))
        if unknown:
            raise CorrectionError(f"Réponse(s) inexistante(s) pour cette question : {', '.join(unknown)}.")
        for letter, box in zip(available, boxes, strict=True):
            checked = letter in chosen
            box["is_checked"] = checked
            box["status"] = "CHECKED" if checked else "UNCHECKED"
            box["manual"] = True
        answers = data.get("answers")
        if isinstance(answers, dict):
            answers[qid] = sorted(chosen)
        _clear_flag(data, qid)
        scorable = _scorable_boxes(boxes, _load_answer_key(eval_dir, payload), qid)
        _update_qcm_score(payload, key, qid, scorable, str(payload.get("scoring_mode") or "mz1"))
        return [key], None

    _write_session(eval_dir, mutate)
    return copy_id


# --------------------------------------------------------------------------- visionneuse de copie


def _answer_letters(answer_key: dict[str, Any], qid: str) -> set[str] | None:
    """Lettres justes d'après ``answer_key.json`` (repli si les cases n'ont pas de clé ``correct``)."""
    entry = answer_key.get(qid)
    if not isinstance(entry, dict):
        return None
    value = entry.get("correct")
    if value is None:
        value = entry.get("correct_letters")
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple):
        return None
    letters = {v.strip().upper() for v in value if isinstance(v, str) and len(v.strip()) == 1}
    return letters or None


def _scorable_boxes(
    boxes: list[dict[str, Any]], answer_key: dict[str, Any], qid: str
) -> list[dict[str, Any]]:
    if any("correct" in b for b in boxes):
        return boxes
    letters = _answer_letters(answer_key, qid)
    if letters is None:
        return boxes
    return [{**b, "correct": 1 if _letter(i) in letters else 0} for i, b in enumerate(boxes)]


def _page_of(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _qcm_items(
    data: dict[str, Any],
    score: dict[str, Any] | None,
    answer_key: dict[str, Any],
    scoring_mode: str,
) -> list[dict[str, Any]]:
    questions = score.get("questions") if isinstance(score, dict) else None
    questions = questions if isinstance(questions, dict) else {}
    items = []
    for qid, boxes in _qcm_boxes(data).items():
        scorable = _scorable_boxes(boxes, answer_key, qid)
        has_key = any("correct" in b for b in scorable)
        entry = questions.get(qid)
        if isinstance(entry, dict) and isinstance(entry.get("points"), int | float):
            pts: float | None = float(entry["points"])
            max_pts = float(entry.get("max") or 1.0)
        elif has_key:
            pts, max_pts = _score_qcm(scorable, scoring_mode)
        else:
            pts, max_pts = None, 1.0
        ambiguous = [_letter(i) for i, b in enumerate(boxes) if b.get("status") == STATUS_AMBIGUOUS]
        if pts is None or ambiguous:
            verdict = "pending"
        else:
            verdict = _verdict(pts / max_pts) if max_pts > 0 else "wrong"
        items.append(
            {
                "qid": qid,
                "available_letters": [_letter(i) for i in range(len(boxes))],
                "checked_letters": [_letter(i) for i, b in enumerate(boxes) if b.get("is_checked")],
                "correct_letters": [_letter(i) for i, b in enumerate(scorable) if b.get("correct") == 1],
                "ambiguous_letters": ambiguous,
                "points": pts,
                "max_points": max_pts,
                "is_correct": pts is not None and max_pts > 0 and pts >= max_pts - 1e-6,
                "verdict": verdict,
                "page": _page_of(boxes[0].get("page")),
            }
        )
    return items


def _short_verdict(sa: dict[str, Any]) -> tuple[float, str]:
    """``(points, verdict)`` ; ``pending`` tant qu'aucune décision (IA ou enseignant) n'existe."""
    points = get_short_answer_points(sa)
    if _is_pending(sa) and not _is_auto_graded(sa):
        return points, "pending"
    return points, _verdict(points)


def _short_detail_items(data: dict[str, Any], answer_key: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for sa in _short_list(data):
        qid = str(sa.get("qid") or "")
        if not qid:
            continue
        points, verdict = _short_verdict(sa)
        meta = _question_meta(qid, answer_key)
        items.append(
            {
                "qid": qid,
                "label": meta["label"],
                "expected": meta["expected"],
                "status": str(sa.get("status") or "PENDING"),
                "verdict": verdict,
                "points": points,
                "max_points": 1.0,
                "validated": _is_validated(sa),
                "is_blank": _is_blank(sa),
                "ai_latex": str(sa.get("ai_latex") or ""),
                "comment": str(sa.get("comment") or ""),
                "has_crop": _crop_value(sa) is not None,
                "page": _page_of(sa.get("page")),
            }
        )
    return items


def _copy_detail_from_payload(
    eval_dir: Path, eval_id: str, payload: dict[str, Any], copy_id: str, include_names: bool
) -> dict[str, Any]:
    key, data = _find_copy(payload, copy_id)
    all_scores = payload.get("all_scores")
    score = _lookup(all_scores, key) if isinstance(all_scores, dict) else None
    if not isinstance(score, dict):
        score = _str_keys((session_store.load_scores(str(eval_dir)) or {}).get("all_scores")).get(copy_id)
    names = _student_names(eval_dir) if include_names else {}
    answer_key = _load_answer_key(eval_dir, payload)
    scoring_mode = str(payload.get("scoring_mode") or "mz1")
    return {
        "eval_id": eval_id,
        **_copy_summary(copy_id, data, score, names, include_names),
        "manual_copy": bool(data.get("manual_copy")),
        "locked": is_project_locked(eval_dir) is not None,
        "pages": _page_numbers(_copy_pages_dict(data)),
        "qcm_items": _qcm_items(data, score, answer_key, scoring_mode),
        "short_items": _short_detail_items(data, answer_key),
    }


def get_copy_detail(
    base_dir: Path, eval_id: str, copy_id: str, include_names: bool = False
) -> dict[str, Any]:
    """Fiche complète d'une copie : note, pages, questions QCM (lettres) et réponses courtes."""
    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    _merge_saved_short_grades(eval_dir, payload)
    return _copy_detail_from_payload(eval_dir, eval_id, payload, copy_id, include_names)


def set_copy_qcm_answer(
    base_dir: Path,
    eval_id: str,
    copy_id: str,
    qid: str,
    letters: list[str],
    include_names: bool = False,
) -> dict[str, Any]:
    """Modifie les cases cochées d'une question QCM depuis la visionneuse et renvoie la fiche à jour."""
    copy_id = _write_qcm_letters(base_dir, eval_id, copy_id, qid, letters)
    return get_copy_detail(base_dir, eval_id, copy_id, include_names=include_names)


def submit_manual_copy_answers(
    base_dir: Path,
    eval_id: str,
    copy_id: str,
    *,
    qcm: dict[str, list[str]] | None = None,
    short: dict[str, str] | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    """Enregistre les réponses saisies (QCM + texte court) et pré-corrige automatiquement."""
    from core.short_answer_grader import check_math_equivalence

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    copy_id = _validate_copy_id(copy_id)
    qcm_in = qcm or {}
    short_in = short or {}

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], None]:
        key, data = _find_copy(payload, copy_id)
        answer_key = _load_answer_key(eval_dir, payload)

        for raw_qid, letters in qcm_in.items():
            qid = _validate_qid(raw_qid)
            boxes = _qcm_boxes(data, qid).get(qid)
            if not boxes:
                continue
            chosen = {str(x).strip().upper() for x in (letters or []) if str(x).strip()}
            for idx, box in enumerate(boxes):
                letter = _letter(idx)
                checked = letter in chosen
                box["is_checked"] = checked
                box["status"] = "CHECKED" if checked else "UNCHECKED"

        for raw_qid, raw_text in short_in.items():
            qid = _validate_qid(raw_qid)
            sa = _find_short(data, qid)
            if sa is None:
                continue
            text = str(raw_text or "").strip()
            sa["ai_latex"] = text
            max_pts = float(sa.get("max") or 1.0)
            if not text:
                sa["status"] = STATUS_BLANK
                sa["is_blank"] = True
                sa["is_correct"] = False
                sa["points"] = 0.0
                continue
            sa["is_blank"] = False
            ak = answer_key.get(qid) if isinstance(answer_key.get(qid), dict) else {}
            expected_latex = str(ak.get("expected_latex") or ak.get("expected_display") or "").strip()
            if not expected_latex:
                sa["status"] = "DOUBT"
                sa["is_correct"] = False
                sa["points"] = 0.0
                continue
            status, detail = check_math_equivalence(
                text,
                expected_latex,
                constraints=ak.get("constraints"),
                accepted_variants=ak.get("accepted_variants"),
            )
            if status == "MATCH":
                sa["status"] = "AUTO_CORRECT"
                sa["is_correct"] = True
                sa["points"] = max_pts
            elif status == "MISMATCH":
                sa["status"] = "AUTO_INCORRECT"
                sa["is_correct"] = False
                sa["points"] = 0.0
            else:
                sa["status"] = "DOUBT"
                sa["is_correct"] = False
                sa["points"] = 0.0
                if detail:
                    sa["comment"] = detail
        return [key], None

    _write_session(eval_dir, mutate)
    return get_copy_detail(base_dir, eval_id, copy_id, include_names=include_names)


def grade_copy_short_answer(
    base_dir: Path,
    eval_id: str,
    copy_id: str,
    qid: str,
    points: float,
    comment: str | None = None,
    include_names: bool = False,
) -> dict[str, Any]:
    """Note une réponse courte depuis la visionneuse et renvoie la fiche de la copie à jour."""
    copy_id = _validate_copy_id(copy_id)
    _write_short_grades(base_dir, eval_id, qid, [copy_id], points, None, comment)
    return get_copy_detail(base_dir, eval_id, copy_id, include_names=include_names)


# Couleurs des cadres : juste / partiel / faux / non noté
_ANNOT_COLORS = {
    "correct": (30, 122, 76),
    "partial": (168, 100, 0),
    "wrong": (184, 50, 42),
    "pending": (120, 128, 136),
}
_ANNOT_WIDTH = 3
_SHORT_BBOX_KEYS = ("bbox", "rect", "box")


def _parse_bbox(value: Any) -> tuple[float, float, float, float] | None:
    """``(x, y, w, h)`` depuis une liste/tuple de 4 nombres ou un dict ``{x, y, w, h}``."""
    if isinstance(value, dict):
        value = [value.get(k) for k in ("x", "y", "w", "h")]
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if not isinstance(value, list | tuple) or len(value) != 4:
        return None
    if any(isinstance(v, bool) or not isinstance(v, int | float) for v in value):
        return None
    x, y, w, h = (float(v) for v in value)
    if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
        return None
    return x, y, w, h


def _badge_font(size: int, *, bold: bool = True) -> Any:
    from core.grader import _load_utf8_font

    return _load_utf8_font(size=size, bold=bold)


def _annotate_page(
    img: Image.Image,
    data: dict[str, Any],
    page: int,
    score: dict[str, Any] | None,
    answer_key: dict[str, Any],
    scoring_mode: str,
    paper_format: str,
) -> None:
    """Dessine (en place) les cadres colorés des questions QCM et courtes présentes sur ``page``."""
    from PIL import ImageDraw

    scale = img.width / _PAGE_REF_WIDTH_PX.get(paper_format, _PAGE_REF_WIDTH_PX["A4"])
    draw = ImageDraw.Draw(img)
    font = _badge_font(max(11, int(round(24 * scale))))

    def to_px(box: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        x, y, w, h = box
        return int(x * scale), int(y * scale), int((x + w) * scale), int((y + h) * scale)

    def badge(x: int, y: int, text: str, color: tuple[int, int, int], align_right: bool = False) -> None:
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        pad = max(2, int(4 * scale))
        bw, bh = right - left + 2 * pad, bottom - top + 2 * pad
        if align_right:
            x -= bw
        x = max(0, min(x, img.width - bw))
        y = max(0, min(y, img.height - bh))
        draw.rectangle((x, y, x + bw, y + bh), fill=color)
        draw.text((x + pad - left, y + pad - top), text, fill=(255, 255, 255), font=font)

    def points_text(points: float | None, verdict: str) -> str:
        return "?" if points is None or verdict == "pending" else _format_grade(points)

    qcm = {it["qid"]: it for it in _qcm_items(data, score, answer_key, scoring_mode)}
    for qid, boxes in _qcm_boxes(data).items():
        rects = [
            to_px(r)
            for b in boxes
            if _page_of(b.get("page")) == page and (r := _parse_bbox(b.get("bbox"))) is not None
        ]
        if not rects:
            continue
        item = qcm.get(qid, {})
        verdict = str(item.get("verdict") or "pending")
        color = _ANNOT_COLORS.get(verdict, _ANNOT_COLORS["pending"])
        for rect in rects:
            draw.rectangle(rect, outline=color, width=_ANNOT_WIDTH)
        right = max(r[2] for r in rects)
        top = min(r[1] for r in rects)
        badge(right + _ANNOT_WIDTH + 2, top, points_text(item.get("points"), verdict), color)

    from core.grader import latex_to_plain_display
    from core.math_render import render_expected_line_image

    exp_px = max(10, int(round(20 * scale)))
    exp_font = _badge_font(exp_px, bold=False)
    for sa in _short_list(data):
        if _page_of(sa.get("page")) != page:
            continue
        rect = next(
            (to_px(r) for k in _SHORT_BBOX_KEYS if (r := _parse_bbox(sa.get(k))) is not None),
            None,
        )
        if rect is None:
            continue
        points, verdict = _short_verdict(sa)
        color = _ANNOT_COLORS.get(verdict, _ANNOT_COLORS["pending"])
        draw.rectangle(rect, outline=color, width=_ANNOT_WIDTH)
        badge(rect[2] - _ANNOT_WIDTH, rect[1] + _ANNOT_WIDTH, points_text(points, verdict), color, True)

        if verdict in ("wrong", "partial"):
            qid = str(sa.get("qid") or "")
            ak_entry = answer_key.get(qid) if isinstance(answer_key, dict) else None
            expected_disp = ""
            raw_disp = ""
            raw_latex = ""
            if isinstance(ak_entry, dict):
                raw_disp = str(ak_entry.get("expected_display") or "").strip()
                raw_latex = str(ak_entry.get("expected_latex") or "").strip()
                if raw_latex and (not raw_disp or "\\" in raw_disp):
                    expected_disp = latex_to_plain_display(raw_latex)
                else:
                    expected_disp = raw_disp or latex_to_plain_display(raw_latex)
            exp_img = render_expected_line_image(
                "Attendu : ",
                raw_latex or raw_disp,
                font=exp_font,
                font_px=exp_px,
                color=color,
                max_width=max(120, img.width - 24),
            )
            if exp_img is not None:
                pad = max(2, int(4 * scale))
                bw, bh = exp_img.width + 2 * pad, exp_img.height + 2 * pad
                if rect[2] + 8 + bw <= img.width - 6:
                    ex = rect[2] + 8
                    ey = max(6, min(img.height - bh - 6, rect[1] + (rect[3] - rect[1] - bh) // 2))
                else:
                    ex = max(6, min(rect[0], img.width - bw - 6))
                    ey = min(img.height - bh - 6, rect[3] + 4)
                draw.rectangle((ex, ey, ex + bw, ey + bh), fill=(255, 250, 245), outline=color, width=2)
                img.paste(exp_img, (ex + pad, ey + pad), exp_img)
            elif expected_disp:
                exp_txt = f"Attendu : {expected_disp}"
                left, top, right, bottom = draw.textbbox((0, 0), exp_txt, font=exp_font)
                pad = max(2, int(4 * scale))
                bw, bh = right - left + 2 * pad, bottom - top + 2 * pad
                # À droite du cadre s'il y a la place, sinon juste dessous
                if rect[2] + 8 + bw <= img.width - 6:
                    ex = rect[2] + 8
                    ey = max(6, min(img.height - bh - 6, rect[1] + (rect[3] - rect[1] - bh) // 2))
                else:
                    ex = max(6, min(rect[0], img.width - bw - 6))
                    ey = min(img.height - bh - 6, rect[3] + 4)
                draw.rectangle((ex, ey, ex + bw, ey + bh), fill=(255, 250, 245), outline=color, width=2)
                draw.text((ex + pad - left, ey + pad - top), exp_txt, fill=color, font=exp_font)

    # Bandeau de note sur la page 1 (si la copie est notée)
    if page == 1 and isinstance(score, dict):
        grade_val, grade_max = _score_grade(score)
        if grade_val is not None and grade_max:
            note_20 = score.get("note_20")
            note_str = f"Note : {_format_grade(grade_val)} / {_format_grade(grade_max)}"
            if note_20 is not None and abs(float(grade_max) - 20.0) > 1e-3:
                note_str += f"  ({_format_grade(float(note_20))} / 20)"
            ratio = float(grade_val) / float(grade_max) if grade_max else 0.0
            banner_col = (22, 130, 60) if ratio >= 0.7 else ((195, 110, 0) if ratio >= 0.4 else (190, 35, 35))
            b_font = _badge_font(max(13, int(round(28 * scale))))
            left, top, right, bottom = draw.textbbox((0, 0), note_str, font=b_font)
            pad = max(4, int(8 * scale))
            bw, bh = right - left + 2 * pad, bottom - top + 2 * pad
            bx = max(8, (img.width - bw) // 2)
            by = max(6, int(14 * scale))
            draw.rectangle((bx, by, bx + bw, by + bh), fill=(248, 248, 248), outline=banner_col, width=3)
            draw.text((bx + pad - left, by + pad - top), note_str, fill=banner_col, font=b_font)


def render_qcm_doubt_webp(base_dir: Path, eval_id: str, copy_id: str, qid: str) -> bytes:
    """Extrait de la page scannée autour des cases d'une question QCM (WebP)."""
    copy_id = _validate_copy_id(copy_id)
    qid = _validate_qid(qid)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    _key, data = _find_copy(payload, copy_id)
    boxes = _qcm_boxes(data, qid).get(qid)
    if not boxes:
        raise CorrectionNotFoundError("Question QCM introuvable pour cette copie.")
    page = boxes[0].get("page")
    value = _lookup(_copy_pages_dict(data), page) if page is not None else None
    if value is None:
        raise CorrectionNotFoundError("Page numérisée introuvable pour cette question.")
    img = _crop_to_image(eval_dir, value)

    bboxes = [
        b["bbox"]
        for b in boxes
        if isinstance(b.get("bbox"), list | tuple)
        and len(b["bbox"]) == 4
        and all(isinstance(v, int | float) for v in b["bbox"])
    ]
    if bboxes:
        fmt = str(_read_meta(eval_dir).get("paper_format") or "A4").upper()
        scale = img.width / _PAGE_REF_WIDTH_PX.get(fmt, _PAGE_REF_WIDTH_PX["A4"])
        x0 = min(b[0] for b in bboxes) - 90
        y0 = min(b[1] for b in bboxes) - 60
        x1 = max(b[0] + b[2] for b in bboxes) + 520
        y1 = max(b[1] + b[3] for b in bboxes) + 60
        box = (
            max(0, int(x0 * scale)),
            max(0, int(y0 * scale)),
            min(img.width, int(x1 * scale)),
            min(img.height, int(y1 * scale)),
        )
        if box[2] > box[0] and box[3] > box[1]:
            img = img.crop(box)
    return _to_webp(img)


# --------------------------------------------------------------------------- association des noms


def _validate_student_id(student_id: Any) -> str:
    if not isinstance(student_id, str) or len(student_id) > 64:
        raise CorrectionError("Identifiant d'élève invalide.")
    sid = student_id.strip()
    if sid and not _STUDENT_ID_RE.fullmatch(sid):
        raise CorrectionError("Identifiant d'élève invalide.")
    return sid


def list_name_associations(base_dir: Path, eval_id: str) -> dict[str, Any]:
    """Copies et élèves de ``students.csv`` pour l'association manuelle copie ↔ élève."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    roster = _read_roster(eval_dir)
    names = {st["id"]: f"{st['nom']} {st['prenom']}".strip() or st["id"] for st in roster}
    all_scores = _str_keys(payload.get("all_scores"))

    copies = []
    used: dict[str, list[str]] = {}
    for _key, copy_id, data in _iter_copies(payload):
        sid = str(data.get("student_id") or (all_scores.get(copy_id) or {}).get("student_id") or "").strip()
        associated = _is_real_student_id(sid)
        assoc = data.get("association") if isinstance(data.get("association"), dict) else {}
        confidence = assoc.get("confidence")
        has_header = _first_image(data, NAME_CROP_KEYS) is not None or bool(_page_numbers(_copy_pages_dict(data)))
        copies.append(
            {
                "copy_id": copy_id,
                "anonymous_label": _anonymous_label(copy_id),
                "student_id": sid if associated else "",
                "student_name": (names.get(sid) or sid) if associated else None,
                "confidence": float(confidence) if isinstance(confidence, int | float) else None,
                "status": str(assoc.get("status") or ("MANUAL" if associated else "UNMATCHED")),
                "associated": associated,
                "has_header_crop": has_header,
                "duplicate": False,
            }
        )
        if associated:
            used.setdefault(sid, []).append(copy_id)

    for copy in copies:
        if copy["associated"] and len(used.get(copy["student_id"], [])) > 1:
            copy["duplicate"] = True

    students = [
        {
            "id": st["id"],
            "nom": st["nom"],
            "prenom": st["prenom"],
            "label": names[st["id"]],
            "copy_ids": used.get(st["id"], []),
        }
        for st in roster
    ]
    associated_count = sum(1 for c in copies if c["associated"])
    return {
        "eval_id": eval_id,
        "count": len(copies),
        "associated_count": associated_count,
        "unmatched_count": len(copies) - associated_count,
        "copies": copies,
        "students": students,
    }


def render_name_header_webp(base_dir: Path, eval_id: str, copy_id: str) -> bytes:
    """En-tête manuscrit (nom) d'une copie ; repli sur le haut de la première page."""
    from PIL import ImageOps

    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    _key, data = _find_copy(payload, copy_id)
    value = _first_image(data, NAME_CROP_KEYS)
    if value is not None:
        img = _crop_to_image(eval_dir, value)
    else:
        pages = _copy_pages_dict(data)
        nums = _page_numbers(pages)
        if not nums:
            raise CorrectionNotFoundError("Aucune image d'en-tête pour cette copie.")
        img = _crop_to_image(eval_dir, _lookup(pages, nums[0]))
        img = img.crop((0, 0, img.width, max(1, int(img.height * _HEADER_FALLBACK_RATIO))))
    if img.mode != "RGB":
        img = img.convert("RGB")
    return _to_webp(ImageOps.autocontrast(img, cutoff=1), quality=90)


_BANK_CROP_KEYS = ("name_crop", "header_crop")
_MAX_ALIAS_LEN = 200


def _name_crop_for_bank(data: dict[str, Any]) -> np.ndarray | None:
    """Bandeau du nom au format attendu par ``save_handwriting_sample`` (tableau NumPy)."""
    value = _first_image(data, _BANK_CROP_KEYS)
    if value is None or isinstance(value, _BlobRef):
        return None
    if isinstance(value, np.ndarray):
        return value
    return _crop_as_ndarray(value)


def _association_ocr_text(data: dict[str, Any]) -> str:
    assoc = data.get("association") if isinstance(data.get("association"), dict) else {}
    raw = assoc.get("ocr_text") or assoc.get("ocr_raw") or data.get("ocr_raw") or ""
    return _CONTROL_RE.sub(" ", str(raw)).strip()[:_MAX_ALIAS_LEN]


def _learn_from_association(base_dir: Path, classe: str, sid: str, data: dict[str, Any]) -> dict[str, bool]:
    """Apprentissage comme ``AssociateNamesDialog._on_save`` : échantillon d'écriture + alias OCR.

    Ne lève jamais : un échec d'apprentissage ne doit pas annuler l'association.
    """
    from core import correction_pipeline as cp
    from core.name_recognizer import save_name_alias

    learned = {"sample": False, "alias": False}
    if not sid:
        return learned
    crop = _name_crop_for_bank(data)
    if crop is not None:
        try:
            learned["sample"] = bool(cp.save_handwriting_sample(str(base_dir), classe, sid, crop))
        except Exception as exc:  # cv2.error, OSError… : l'association reste valide
            logger.warning("[Correction web] Échantillon d'écriture non enregistré : %s", exc)
    ocr_text = _association_ocr_text(data)
    if ocr_text:
        try:
            learned["alias"] = bool(save_name_alias(str(base_dir), ocr_text, sid, class_name=classe))
        except Exception as exc:  # OSError, JSON corrompu… : l'association reste valide
            logger.warning("[Correction web] Alias de nom non enregistré : %s", exc)
    return learned


def set_copy_student(base_dir: Path, eval_id: str, copy_id: str, student_id: str) -> dict[str, Any]:
    """Associe ``copy_id`` à ``student_id`` (``""`` pour dissocier) et réenregistre la session.

    Comme Tkinter, une association manuelle enrichit la banque d'écritures de la classe
    (``data/handwriting_bank/``) et la table d'alias OCR (``data/name_aliases.json``).
    """
    from core.correction_pipeline import save_name_associations

    copy_id = _validate_copy_id(copy_id)
    sid = _validate_student_id(student_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    classe, _name = _split_eval_id(eval_id)
    if sid and sid not in {st["id"] for st in _read_roster(eval_dir)}:
        raise CorrectionError("Élève inconnu dans students.csv.")
    learned = {"sample": False, "alias": False}

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], tuple[Any, dict[str, Any]]]:
        key, data = _find_copy(payload, copy_id)
        prev = data.get("association") if isinstance(data.get("association"), dict) else {}
        data["student_id"] = sid
        data["association"] = {
            **prev,
            "status": "MANUAL" if sid else "UNMATCHED",
            "confidence": 100.0 if sid else 0.0,
            "duplicate": False,
        }
        all_scores = payload.get("all_scores")
        score = _lookup(all_scores, key) if isinstance(all_scores, dict) else None
        if isinstance(score, dict):
            score["student_id"] = sid
        return [key], (key, data)

    def after_save(_payload: dict[str, Any], result: tuple[Any, dict[str, Any]]) -> None:
        key, data = result
        save_name_associations(str(eval_dir / "name_associations.json"), {key: data})
        learned.update(_learn_from_association(base_dir, classe, sid, data))

    _write_session(eval_dir, mutate, after_save=after_save)
    out = list_name_associations(base_dir, eval_id)
    out["learned"] = learned
    others = [
        c["copy_id"] for c in out["copies"] if sid and c["student_id"] == sid and c["copy_id"] != copy_id
    ]
    if others:
        out["warning"] = f"Attention : cet élève est aussi associé à la copie #{', #'.join(others)}."
    return out


# --------------------------------------------------------------------------- reconnaissance intelligente des noms

# « local_only » : banque d'écritures + alias + OCR local (Tesseract), sans modèle de vision
NAME_ENGINES = {
    "local_only": "Banque d'écriture + OCR local",
    "ollama": "Ollama vision (local)",
    "lmstudio": "LM Studio vision (local)",
    "albert": "Albert (DINUM)",
    # Proposés pour un message RGPD explicite (403) plutôt qu'un « moteur inconnu » :
    # données d'élèves interdites (UE sans pseudonymisation / hors UE).
    "mistral": "Mistral AI (UE)",
    "openai": "OpenAI (hors UE)",
    "custom": "Serveur personnalisé",
}
_LOCAL_NAME_ENGINES = frozenset({"local_only", "ollama", "lmstudio"})


def active_profile_engine() -> dict[str, Any] | None:
    """Profil OpenAI-compatible actif (Paramètres) tel qu'exposé aux sélecteurs de l'écran Correction.

    ``student_data_ok`` indique si ce profil peut recevoir des données d'élèves (🟢 local, 🟡 Albert
    avec consentement) ; ``needs_consent`` si une confirmation RGPD est demandée avant l'envoi.
    """
    provider = llm.active_profile_id()
    if not provider:
        return None
    prof = llm.get_profile(provider)
    cfg = llm.load_settings()
    return {
        "id": prof.id,
        "name": prof.name,
        "badge": prof.badge,
        "tier_label": prof.tier_label,
        "local": prof.local,
        "vision_model": (cfg.vision_model or cfg.model or prof.default_model or "").strip(),
        "student_data_ok": True,
        "needs_consent": False,
        "warning": prof.warning,
    }


def _check_profile_student_data(engine: str) -> None:
    """Vérifie qu'un moteur OpenAI-compatible non historique est bien actif dans Paramètres.

    Les extraits de réponses courtes sont pseudonymisés (aucun nom d'élève) : tous les profils
    configurés sont autorisés après confirmation RGPD pour les services distants.
    """
    if not llm.is_compat_engine(engine):
        return
    prof = llm.get_profile(engine)
    if prof.id not in llm.LEGACY_ENGINES and llm.active_profile_id() != prof.id:
        raise CorrectionError(f"{prof.name} n'est pas le moteur IA actif : configurez-le dans Paramètres.")
# Associations jamais remises en cause par une relecture forcée (QR-code ou choix de l'enseignant)
_REDO_NAME_STATUSES = frozenset({"AUTO", "DOUBT", "UNMATCHED", ""})


def check_name_engine_allowed(privacy_state: Any, engine: Any) -> str:
    """Valide le moteur de lecture des noms : strictement local ou manuel (RGPD)."""
    if not isinstance(engine, str) or engine not in NAME_ENGINES:
        raise CorrectionError("Moteur de reconnaissance des noms inconnu.")
    if engine not in _LOCAL_NAME_ENGINES:
        raise CorrectionForbiddenError(
            "Reconnaissance des noms strictement locale ou manuelle (RGPD) : aucun nom d'élève n'est envoyé en ligne."
        )
    _check_profile_student_data(engine)
    return engine


def _name_targets(scan_results: dict[Any, Any], force: bool) -> dict[Any, dict[str, Any]]:
    """Copies à (re)lire : non associées, ou associées automatiquement si ``force``."""
    targets = {}
    for key, data in scan_results.items():
        if not isinstance(data, dict):
            continue
        assoc = data.get("association") if isinstance(data.get("association"), dict) else {}
        status = str(assoc.get("status") or "")
        if _is_real_student_id(data.get("student_id")) and not (force and status in _REDO_NAME_STATUSES):
            continue
        targets[key] = data
    return targets


def _association_state(data: dict[str, Any]) -> tuple[str, str]:
    assoc = data.get("association") if isinstance(data.get("association"), dict) else {}
    return str(data.get("student_id") or "").strip(), str(assoc.get("status") or "")


def run_smart_name_recognition(
    base_dir: Path,
    eval_id: str,
    privacy_state: Any,
    *,
    engine: str = "ollama",
    force: bool = False,
    consent: bool = False,
) -> dict[str, Any]:
    """Reconnaissance des noms avec apprentissage (banque d'écritures + alias), compatible Tkinter.

    Les copies déjà associées (QR-code, choix manuel) ne sont jamais modifiées ; avec ``force``,
    les associations automatiques (``AUTO``/``DOUBT``) sont relues. ``consent`` : confirmation RGPD
    explicite de l'enseignant, exigée par ``check_student_data_allowed`` pour Albert 🟡.
    """
    from core import correction_pipeline as cp

    engine = check_name_engine_allowed(privacy_state, engine)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    classe, _name = _split_eval_id(eval_id)
    students_csv = eval_dir / "students.csv"
    if not students_csv.is_file():
        raise CorrectionNotFoundError("students.csv introuvable pour cette évaluation.")
    warnings: list[str] = []
    updated = 0

    with ProjectLock(eval_dir, owner="web"):
        try:
            payload, _source = session_store.load_session(str(eval_dir), with_blobs=True)
        except session_store.SessionStoreError as exc:
            raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc
        scan_results = (payload or {}).get("scan_results")
        if not isinstance(scan_results, dict) or not scan_results:
            raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")

        targets = _name_targets(scan_results, bool(force))
        if targets:
            if engine not in _LOCAL_NAME_ENGINES:
                from web.routers.privacy import RemoteCallBlockedError

                try:
                    privacy_state.record_call(engine, "Reconnaissance des noms manuscrits")
                except RemoteCallBlockedError as exc:
                    raise CorrectionForbiddenError(str(exc)) from exc

            pre_used = {
                str(data.get("student_id")).strip()
                for key, data in scan_results.items()
                if key not in targets
                and isinstance(data, dict)
                and _is_real_student_id(data.get("student_id"))
            }
            before = {key: _association_state(data) for key, data in targets.items()}
            # Le moteur n'accepte que des tableaux NumPy : conversion temporaire, restaurée ensuite
            restored: list[tuple[dict[str, Any], Any]] = []
            for key, data in targets.items():
                original = data.get("name_crop")
                if original is not None and not isinstance(original, np.ndarray):
                    restored.append((data, original))
                    data["name_crop"] = _crop_as_ndarray(original)
                if before[key][0]:
                    data["student_id"] = ""  # relecture forcée d'une association automatique

            bank = cp.load_handwriting_bank(str(base_dir), classe)
            aliases = cp.load_name_aliases(str(base_dir), class_name=classe)
            use_ai = engine != "local_only"
            options = {
                "aliases": aliases,
                "handwriting_bank": bank,
                "pre_used_students": pre_used,
            }
            try:
                try:
                    ai_options = {"rgpd_consent": bool(consent)} if llm.is_compat_engine(engine) else {}
                    cp.associate_copies(
                        targets,
                        str(students_csv),
                        use_ai_fallback=use_ai,
                        ai_engine=engine,
                        **options,
                        **ai_options,
                    )
                except Exception as exc:  # moteur IA indisponible : repli 100 % local (comme Tkinter)
                    if not use_ai:
                        raise
                    warnings.append(f"Lecture IA des noms indisponible, repli local : {str(exc)[:200]}")
                    cp.associate_copies(targets, str(students_csv), use_ai_fallback=False, **options)
            except Exception as exc:
                logger.warning("[Correction web] Reconnaissance des noms impossible : %s", exc)
                raise CorrectionDataError(
                    "Reconnaissance des noms impossible (OCR local indisponible)."
                ) from exc
            finally:
                for data, original in restored:
                    data["name_crop"] = original

            all_scores = payload.get("all_scores") if isinstance(payload.get("all_scores"), dict) else {}
            changed = []
            for key, data in targets.items():
                sid, status = _association_state(data)
                score = _lookup(all_scores, key)
                if isinstance(score, dict):
                    score["student_id"] = sid
                if (sid, status) != before[key]:
                    changed.append(key)
                conf = float((data.get("association") or {}).get("confidence") or 0.0)
                sure = status == "AUTO" and conf >= cp.HANDWRITING_SAMPLE_MIN_CONFIDENCE
                if sure and _is_real_student_id(sid):
                    # Lecture sûre : enrichit la banque d'écritures (comme associate_names_locally)
                    _learn_from_association(base_dir, classe, sid, {"name_crop": data.get("name_crop")})
            updated = sum(1 for key in changed if _is_real_student_id(targets[key].get("student_id")))
            if changed:
                _rescore_copies(payload, changed)
                session_store.save_session(str(eval_dir), payload)
                cp.save_name_associations(str(eval_dir / "name_associations.json"), targets)

    out = list_name_associations(base_dir, eval_id)
    out["recognition"] = {
        "engine": engine,
        "processed": len(targets),
        "updated": updated,
        "warnings": warnings[:5],
    }
    return out


# --------------------------------------------------------------------------- absents & rattrapage

MAKEUP_DIRNAME = "rattrapage"


def list_missing_students(base_dir: Path, eval_id: str) -> dict[str, Any]:
    """Élèves de ``students.csv`` sans aucune copie associée (absents)."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload(eval_dir, required=False) or {}
    all_scores = _str_keys(payload.get("all_scores"))
    if not all_scores:
        all_scores = _str_keys((session_store.load_scores(str(eval_dir)) or {}).get("all_scores"))
    if not payload and not all_scores:
        raise CorrectionNotFoundError("Aucune copie corrigée : impossible de déterminer les absents.")

    present = {str(s.get("student_id") or "").strip() for s in all_scores.values()}
    present |= {str(d.get("student_id") or "").strip() for _k, _c, d in _iter_copies(payload)}
    present = {sid for sid in present if _is_real_student_id(sid)}
    roster = _read_roster(eval_dir)
    missing = [st for st in roster if st["id"] not in present]
    return {
        "eval_id": eval_id,
        "missing": missing,
        "count": len(missing),
        "roster_count": len(roster),
        "present_count": len(roster) - len(missing),
    }


def generate_makeup_pdf(base_dir: Path, eval_id: str) -> Path:
    """Sujet de rattrapage des absents (nouveaux numéros de copie, ``layout.csv`` fusionné)."""
    from core.evaluation_manager import generate_absent_makeup_pdf

    info = list_missing_students(base_dir, eval_id)
    if not info["missing"]:
        raise CorrectionError("Aucun élève absent : sujet de rattrapage inutile.")
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    root = str(Path(base_dir).resolve())
    with ProjectLock(eval_dir, owner="web"):
        try:
            result = generate_absent_makeup_pdf(str(eval_dir), info["missing"], root)
        except FileNotFoundError as exc:
            raise CorrectionNotFoundError(
                "source.tex ou layout.csv introuvable : rattrapage impossible pour cette évaluation."
            ) from exc
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
            logger.warning("[Correction web] Rattrapage impossible : %s", exc)
            raise CorrectionDataError(
                "Échec de la génération du sujet de rattrapage (compilation LaTeX)."
            ) from exc
    pdf = Path(str((result or {}).get("pdf") or "")).resolve()
    if not pdf.is_relative_to(eval_dir) or not pdf.is_file():
        raise CorrectionDataError("PDF de rattrapage non généré.")
    return pdf


def resolve_makeup_pdf(base_dir: Path, eval_id: str) -> Path:
    """Dernier sujet de rattrapage généré pour l'évaluation."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    out_dir = eval_dir / "exports" / MAKEUP_DIRNAME
    candidates = [
        p
        for p in out_dir.glob("sujet_rattrapage_*abs.pdf")
        if p.is_file() and p.resolve().is_relative_to(eval_dir)
    ]
    if not candidates:
        raise CorrectionNotFoundError("Aucun sujet de rattrapage généré (lancez d'abord la génération).")
    return max(candidates, key=lambda p: p.stat().st_mtime).resolve()


# --------------------------------------------------------------------------- pages orphelines

# Clés possibles de l'image d'une page orpheline (``OMREngine.last_orphan_pages`` : ``image_jpg``)
ORPHAN_IMAGE_KEYS = ("image_jpg", "image", "page_img")
MAX_PAGE_NUM = 50
MAX_ORPHAN_INDEX = 10_000


def _orphan_list(payload: dict[str, Any] | None) -> list[Any]:
    orphans = (payload or {}).get("orphan_pages")
    return orphans if isinstance(orphans, list) else []


def _validate_orphan_index(index: Any) -> int:
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < MAX_ORPHAN_INDEX:
        raise CorrectionError("Index de page orpheline invalide.")
    return index


def _validate_page_num(page_num: Any) -> int:
    if isinstance(page_num, bool) or not isinstance(page_num, int) or not 1 <= page_num <= MAX_PAGE_NUM:
        raise CorrectionError(f"Numéro de page invalide (1 à {MAX_PAGE_NUM}).")
    return page_num


def _get_orphan(payload: dict[str, Any], index: int) -> dict[str, Any]:
    orphans = _orphan_list(payload)
    if index >= len(orphans) or not isinstance(orphans[index], dict):
        raise CorrectionNotFoundError("Page orpheline introuvable (liste modifiée entre-temps ?).")
    return orphans[index]


_ORPHAN_HINT_CACHE: dict[str, dict[str, Any] | None] = {}
_ORPHAN_HINT_CACHE_MAX = 256


def _detect_orphan_hint(eval_dir: Path, entry: dict[str, Any]) -> dict[str, Any] | None:
    """Détecte ``Copie N -- Page P`` dans l'en-tête d'une page orpheline (avec cache mémoire)."""
    value = _first_image(entry, ORPHAN_IMAGE_KEYS)
    if value is None:
        return None
    raw_bytes: bytes | None = None
    if isinstance(value, _BlobRef):
        try:
            raw_bytes = _read_blob_ref(eval_dir, value)
        except Exception:
            raw_bytes = None
    elif isinstance(value, (bytes, bytearray)):
        raw_bytes = bytes(value)
    elif isinstance(value, np.ndarray) and value.ndim == 1:
        raw_bytes = value.tobytes()
    elif isinstance(value, dict) and isinstance(value.get("__blob__"), str):
        blob_path = eval_dir / value["__blob__"]
        if blob_path.is_file():
            try:
                raw_bytes = blob_path.read_bytes()
            except OSError:
                raw_bytes = None
    if not raw_bytes:
        return None
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest in _ORPHAN_HINT_CACHE:
        return _ORPHAN_HINT_CACHE[digest]

    hint: dict[str, Any] | None = None
    try:
        import cv2

        from core.omr_engine import extract_copy_page_hint_ocr

        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        img_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img_bgr is not None:
            cid, pnum = extract_copy_page_hint_ocr(img_bgr)
            if cid or pnum:
                hint = {}
                if cid:
                    hint["copy_id"] = cid
                if pnum:
                    hint["page_num"] = pnum
    except Exception:
        hint = None

    if len(_ORPHAN_HINT_CACHE) >= _ORPHAN_HINT_CACHE_MAX:
        _ORPHAN_HINT_CACHE.clear()
    _ORPHAN_HINT_CACHE[digest] = hint
    return hint


def list_orphan_pages(base_dir: Path, eval_id: str) -> dict[str, Any]:
    """Pages scannées non identifiées (QR illisible…) et copies/élèves auxquels les rattacher."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    names = _student_names(eval_dir)
    orphans = []
    orphan_hints: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(_orphan_list(payload)):
        if not isinstance(entry, dict):
            continue
        orphans.append(
            {
                "index": index,
                "page_num": _page_of(entry.get("scan_page_idx", entry.get("page_num"))),
                "reason": str(entry.get("reason") or "Page non identifiée"),
                "has_image": _first_image(entry, ORPHAN_IMAGE_KEYS) is not None,
            }
        )
        if len(orphan_hints) < 25:
            hint = _detect_orphan_hint(eval_dir, entry)
            if hint is not None:
                orphan_hints[str(index)] = hint
    assigned_sids: set[str] = set()
    copies = []
    for _key, copy_id, data in _iter_copies(payload):
        sid = str(data.get("student_id") or "").strip()
        if sid and sid.upper() != "UNMATCHED":
            assigned_sids.add(sid)
        sname = names.get(sid, "") if sid else ""
        copies.append(
            {
                "copy_id": copy_id,
                "anonymous_label": _anonymous_label(copy_id),
                "student_id": sid,
                "student_name": sname,
                "pages": _page_numbers(_copy_pages_dict(data)),
            }
        )
    is_anonymous = bool(_read_meta(eval_dir).get("anonymous_mode"))
    existing_copy_ids = {c["copy_id"] for c in copies}
    roster = _read_roster(eval_dir)
    sid_to_copy = {st["id"]: str(idx) for idx, st in enumerate(roster, start=1) if st.get("id")}
    unassigned_students = []
    for sid, sname in sorted(names.items(), key=lambda kv: kv[1].lower()):
        if sid in assigned_sids:
            continue
        if is_anonymous:
            expected_cid = ""
        else:
            cand = sid_to_copy.get(sid, "")
            expected_cid = cand if cand and cand not in existing_copy_ids else ""
        unassigned_students.append(
            {
                "student_id": sid,
                "student_name": sname,
                "expected_copy_id": expected_cid,
            }
        )

    missing_layout_copies: list[str] = []
    layout_path = eval_dir / "layout.csv"
    if layout_path.is_file():
        try:
            with open(layout_path, encoding="utf-8", errors="ignore") as lf:
                layout_copies = {
                    str(row.get("copy") or "").strip()
                    for row in csv.DictReader(lf, delimiter=";")
                    if str(row.get("copy") or "").strip()
                }
            missing_layout_copies = sorted(
                (c for c in layout_copies if c not in existing_copy_ids),
                key=lambda c: (int(c) if c.isdigit() else 10**9, c),
            )
        except OSError:
            missing_layout_copies = []

    return {
        "eval_id": eval_id,
        "orphans": orphans,
        "orphan_hints": orphan_hints,
        "count": len(orphans),
        "copies": copies,
        "unassigned_students": unassigned_students,
        "anonymous_mode": is_anonymous,
        "missing_layout_copies": missing_layout_copies,
    }


def render_orphan_webp(base_dir: Path, eval_id: str, index: int, rotate: int = 0) -> bytes:
    """Image de la page orpheline ``index`` (WebP), pivotable de 0/90/180/270°."""
    index = _validate_orphan_index(index)
    rot = int(rotate or 0) % 360
    if rot not in (0, 90, 180, 270):
        raise CorrectionError("Angle de rotation invalide (0, 90, 180 ou 270).")
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    payload = _load_payload_with_refs(eval_dir)
    value = _first_image(_get_orphan(payload, index), ORPHAN_IMAGE_KEYS)
    if value is None:
        raise CorrectionNotFoundError("Aucune image pour cette page orpheline.")
    img = _crop_to_image(eval_dir, value)
    transpose = _ROTATIONS.get(rot)
    if transpose is not None:
        img = img.transpose(transpose)
    return _to_webp(img)


def _find_or_create_copy(payload: dict[str, Any], copy_id: str) -> tuple[Any, dict[str, Any]]:
    """Copie ``copy_id`` existante, sinon nouvelle entrée vide (même structure qu'``OMREngine``)."""
    for key, cid, data in _iter_copies(payload):
        if cid == copy_id:
            return key, data
    scan_results = payload.get("scan_results")
    if not isinstance(scan_results, dict):
        scan_results = payload["scan_results"] = {}
    int_keys = any(isinstance(k, int) for k in scan_results)
    new_key: Any = int(copy_id) if copy_id.isdigit() and int_keys else copy_id
    new_data: dict[str, Any] = {
        "student_id": "",
        "exam": "",
        "pages_unwarped": {},
        "boxes": [],
        "short_answers": [],
        "name_crop": None,
    }
    scan_results[new_key] = new_data
    return new_key, new_data


def _load_omr_engine(eval_dir: Path) -> Any | None:
    """Instancie ``OMREngine`` pour ``eval_dir`` si ``layout.csv`` est présent et lisible."""
    layout = eval_dir / "layout.csv"
    if not layout.is_file():
        return None
    try:
        from core.omr_engine import OMREngine

        return OMREngine(str(layout), paper_format=_paper_format(eval_dir))
    except Exception as exc:
        logger.warning("[Correction web] Chargement OMREngine impossible (%s) : %s", layout, exc)
        return None


def _apply_orphan_with_omr(
    eval_dir: Path,
    payload: dict[str, Any],
    entry: dict[str, Any],
    key: Any,
    page_num: int,
    *,
    engine: Any | None = None,
) -> tuple[bool, int, bool]:
    """Relit cases et réponses courtes via ``OMREngine.apply_orphan_page`` (si ``layout.csv`` présent).

    Retourne ``(omr_ok, effective_page, found_items)``.
    """
    raw = entry.get("image_jpg")
    if isinstance(raw, (bytes, bytearray)):
        raw_arr = np.frombuffer(raw, dtype=np.uint8)
        work_entry: dict[str, Any] = {**entry, "image_jpg": raw_arr}
    elif isinstance(raw, np.ndarray) and raw.ndim == 1:
        work_entry = entry
    else:
        return False, page_num, False

    if engine is None:
        engine = _load_omr_engine(eval_dir)
    if engine is None:
        return False, page_num, False

    effective_page = engine.resolve_layout_page(key, page_num)
    try:
        engine.apply_orphan_page(payload["scan_results"], work_entry, key, effective_page)
    except Exception as exc:  # cv2.error, layout illisible… : repli sur le simple rattachement de l'image
        logger.warning("[Correction web] Lecture OMR de la page orpheline impossible : %s", exc)
        return False, effective_page, False

    copy_data = _lookup(payload.get("scan_results"), key) or {}
    found_items = any(
        _page_of(item.get("page")) == effective_page
        for item in (copy_data.get("boxes") or []) + (copy_data.get("short_answers") or [])
        if isinstance(item, dict)
    )
    return True, effective_page, found_items


def _attach_orphan_image(copy_data: dict[str, Any], page_num: int, image: Any) -> None:
    pages = copy_data.get("pages_unwarped")
    if not isinstance(pages, dict):
        legacy = copy_data.get("pages")
        pages = legacy if isinstance(legacy, dict) else copy_data.setdefault("pages_unwarped", {})
        if not isinstance(pages, dict):
            pages = copy_data["pages_unwarped"] = {}
    pages[page_num] = image


def _rotate_orphan_entry(eval_dir: Path, entry: dict[str, Any], rotate: int) -> Any:
    """Pivote l'image d'une entrée orpheline de ``rotate`` degrés (sens horaire) et renvoie l'image."""
    rot = int(rotate or 0) % 360
    image = _first_image(entry, ORPHAN_IMAGE_KEYS)
    if image is None or rot == 0:
        return image
    transpose = _ROTATIONS.get(rot)
    if transpose is None:
        return image
    pil_img = _crop_to_image(eval_dir, image).transpose(transpose)
    buf = io.BytesIO()
    pil_img.convert("RGB").save(buf, format="JPEG", quality=92)
    encoded = np.frombuffer(buf.getvalue(), dtype=np.uint8)
    entry["image_jpg"] = encoded
    return encoded


def assign_orphan_page(
    base_dir: Path,
    eval_id: str,
    index: int,
    copy_id: str,
    page_num: int,
    *,
    rotate: int = 0,
    student_id: str | None = None,
) -> dict[str, Any]:
    """Rattache la page orpheline ``index`` à la page ``page_num`` de la copie ``copy_id`` (sous verrou)."""
    index = _validate_orphan_index(index)
    copy_id = _validate_copy_id(copy_id)
    page_num = _validate_page_num(page_num)
    rot = int(rotate or 0) % 360
    if rot not in (0, 90, 180, 270):
        raise CorrectionError("Angle de rotation invalide (0, 90, 180 ou 270).")
    sid_clean = str(student_id or "").strip() or None
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    assigned_student_key: list[Any] = []

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        entry = _get_orphan(payload, index)
        image = _rotate_orphan_entry(eval_dir, entry, rot)
        if image is None:
            raise CorrectionDataError("Image de la page orpheline absente de la session.")
        key, data = _find_or_create_copy(payload, copy_id)
        existing_sid = str(data.get("student_id") or "").strip()
        if sid_clean and existing_sid and existing_sid.upper() != "UNMATCHED" and existing_sid != sid_clean:
            owner = _student_names(eval_dir).get(existing_sid, f"élève #{existing_sid}")
            raise CorrectionError(
                f"La copie #{copy_id} appartient déjà à {owner}. "
                "Indiquez le numéro de copie imprimé sur la feuille scannée."
            )
        engine = _load_omr_engine(eval_dir)
        effective_page = engine.resolve_layout_page(key, page_num) if engine is not None else page_num
        if _lookup(_copy_pages_dict(data), effective_page) is not None:
            raise CorrectionError(f"La copie #{copy_id} possède déjà une page {effective_page}.")
        if sid_clean and (not existing_sid or existing_sid.upper() == "UNMATCHED"):
            data["student_id"] = sid_clean
            data["association"] = {
                "status": "MANUAL",
                "ocr_text": _student_names(eval_dir).get(sid_clean, ""),
                "confidence": 100.0,
            }
            assigned_student_key.append(key)
        if not isinstance(data.get("pages_unwarped"), dict) and not isinstance(data.get("pages"), dict):
            data["pages_unwarped"] = {}
        if isinstance(data.get("pages_unwarped"), dict):
            omr_read, effective_page, _found = _apply_orphan_with_omr(
                eval_dir, payload, entry, key, effective_page, engine=engine
            )
        else:
            omr_read = False
        if not omr_read:
            _attach_orphan_image(data, effective_page, image)
        del _orphan_list(payload)[index]

        answer_key = _load_answer_key(eval_dir, payload)
        scoring_mode = str(payload.get("scoring_mode") or "mz1")
        for qid, boxes in _qcm_boxes(data).items():
            if any(_page_of(b.get("page")) == effective_page for b in boxes):
                _update_qcm_score(payload, key, qid, _scorable_boxes(boxes, answer_key, qid), scoring_mode)
        assigned_info: dict[str, Any] = {"copy_id": copy_id, "page_num": effective_page, "omr_read": omr_read}
        if rot:
            assigned_info["rotate"] = rot
        return [key], assigned_info

    def after_save(payload: dict[str, Any], _res: dict[str, Any]) -> None:
        assoc_path = eval_dir / "name_associations.json"
        if assigned_student_key and assoc_path.is_file():
            from core.correction_pipeline import save_name_associations

            k = assigned_student_key[0]
            cdata = _lookup(payload.get("scan_results"), k)
            if isinstance(cdata, dict):
                save_name_associations(str(assoc_path), {k: cdata})

    result = _write_session(eval_dir, mutate, after_save=after_save, force_save=True)
    return {**list_orphan_pages(base_dir, eval_id), "ok": True, "assigned": result}


def dismiss_orphan_page(base_dir: Path, eval_id: str, index: int) -> dict[str, Any]:
    """Ignore / supprime définitivement une page orpheline (page blanche, verso inutile…)."""
    index = _validate_orphan_index(index)
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        _get_orphan(payload, index)
        del _orphan_list(payload)[index]
        return [], {"dismissed": index}

    result = _write_session(eval_dir, mutate, force_save=True)
    return {**list_orphan_pages(base_dir, eval_id), "ok": True, **result}


def reprocess_copy_pages(base_dir: Path, eval_id: str, copy_id: str) -> dict[str, Any]:
    """Relit par OMR les pages d'une copie déjà rattachée (ex. ancienne orpheline) ;
    si les mires restent illisibles, initialise les questions depuis answer_key pour noter à la main.
    """
    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        key, data = _find_copy(payload, copy_id)
        prev_short_by_qid: dict[str, dict[str, Any]] = {}
        for sa in data.get("short_answers") or []:
            if not isinstance(sa, dict):
                continue
            q = str(sa.get("qid") or "").strip()
            if q and q.upper() != "NAMEFIELD":
                prev_short_by_qid[q] = dict(sa)

        pages = _copy_pages_dict(data)
        engine = _load_omr_engine(eval_dir)
        existing_pnums = {_page_of(k) for k in pages if _page_of(k) is not None}
        omr_pages = 0
        for p_key, raw_img in list(pages.items()):
            p_num = _page_of(p_key)
            if p_num is None or raw_img is None:
                continue
            target_page = p_num
            if engine is not None:
                resolved = engine.resolve_layout_page(key, p_num)
                if resolved != p_num and resolved not in existing_pnums:
                    target_page = resolved
            try:
                pil_img = _crop_to_image(eval_dir, raw_img)
                buf = io.BytesIO()
                pil_img.convert("RGB").save(buf, format="JPEG", quality=92)
                encoded = np.frombuffer(buf.getvalue(), dtype=np.uint8)
                entry = {"image_jpg": encoded}
                omr_ok, effective_page, found_items = _apply_orphan_with_omr(
                    eval_dir, payload, entry, key, target_page, engine=engine
                )
                if omr_ok:
                    if effective_page != p_num:
                        for dict_key in _PAGES_KEYS:
                            raw_pages = data.get(dict_key)
                            if isinstance(raw_pages, dict):
                                raw_pages.pop(p_key, None)
                                raw_pages.pop(p_num, None)
                                raw_pages.pop(str(p_num), None)
                        data["boxes"] = [
                            b for b in data.get("boxes") or []
                            if not isinstance(b, dict) or _page_of(b.get("page")) != p_num
                        ]
                        data["short_answers"] = [
                            sa for sa in data.get("short_answers") or []
                            if not isinstance(sa, dict) or _page_of(sa.get("page")) != p_num
                        ]
                        existing_pnums.discard(p_num)
                        existing_pnums.add(effective_page)
                    if found_items:
                        omr_pages += 1
            except Exception as exc:
                logger.warning("[Correction web] Relecture OMR page %s copie #%s : %s", p_num, copy_id, exc)

        # Réappliquer les décisions déjà validées/notées par l'enseignant sur les cadres fraîchement relus
        for sa in data.get("short_answers") or []:
            if not isinstance(sa, dict):
                continue
            q = str(sa.get("qid") or "").strip()
            old = prev_short_by_qid.get(q)
            if not old:
                continue
            if old.get("status") == "VALIDATED" or old.get("points") is not None:
                sa["points"] = old.get("points")
                if old.get("is_correct") is not None:
                    sa["is_correct"] = old.get("is_correct")
                sa["status"] = old.get("status") or ("VALIDATED" if old.get("points") is not None else sa.get("status"))
                if old.get("comment"):
                    sa["comment"] = old["comment"]
                if old.get("ai_latex"):
                    sa["ai_latex"] = old["ai_latex"]
                if old.get("reason"):
                    sa["reason"] = old["reason"]
                if old.get("max") is not None:
                    sa["max"] = old["max"]

        # Filtrer par les qids exacts de cette copie dans layout.csv (évite de mélanger Sujet A et B !)
        # Si copy_id n'est pas dans layout.csv (ex. copie créée sous un n° libre), on retrouve
        # le n° de copie théorique via le rang de student_id dans students.csv.
        lookup_copy_ids = [str(copy_id)]
        sid = str(data.get("student_id") or "").strip()
        if sid:
            for idx, st in enumerate(_read_roster(eval_dir), start=1):
                if st.get("id") == sid and str(idx) not in lookup_copy_ids:
                    lookup_copy_ids.append(str(idx))
                    break

        layout_qids: list[str] = []
        layout_path = eval_dir / "layout.csv"
        if layout_path.is_file():
            try:
                by_copy: dict[str, list[str]] = {}
                with open(layout_path, encoding="utf-8", errors="ignore") as lf:
                    for row in csv.DictReader(lf, delimiter=";"):
                        c_str = str(row.get("copy") or "").strip()
                        q = str(row.get("qid") or "").strip()
                        if not c_str or not q or q.upper() == "NAMEFIELD":
                            continue
                        lst = by_copy.setdefault(c_str, [])
                        if q not in lst:
                            lst.append(q)
                for cid_cand in lookup_copy_ids:
                    if by_copy.get(cid_cand):
                        layout_qids = by_copy[cid_cand]
                        break
            except OSError:
                layout_qids = []

        if isinstance(data.get("short_answers"), list):
            allowed = set(layout_qids) if layout_qids else None
            data["short_answers"] = [
                sa for sa in data["short_answers"]
                if not isinstance(sa, dict)
                or (
                    str(sa.get("qid") or "").strip().upper() != "NAMEFIELD"
                    and (allowed is None or sa.get("qid") in allowed)
                )
            ]

        manual_added = 0
        if not data.get("boxes") and not data.get("short_answers"):
            answer_key = _load_answer_key(eval_dir, payload)
            target_qids = layout_qids if layout_qids else list(answer_key.keys())
            sa_list = data.setdefault("short_answers", [])
            if isinstance(sa_list, list):
                for qid in target_qids:
                    qmeta = answer_key.get(qid) if isinstance(answer_key.get(qid), dict) else {}
                    sa_list.append(
                        {
                            "qid": qid,
                            "page": min(_page_numbers(pages), default=1),
                            "points": None,
                            "is_correct": None,
                            "max": float(qmeta.get("max", 1.0) or 1.0),
                            "comment": "",
                        }
                    )
                    manual_added += 1

        return [key], {"copy_id": copy_id, "omr_pages": omr_pages, "manual_added": manual_added}

    info = _write_session(eval_dir, mutate, force_save=True)
    return {**get_copy_detail(base_dir, eval_id, copy_id), "ok": True, "reprocessed": info}


def delete_copy(base_dir: Path, eval_id: str, copy_id: str) -> dict[str, Any]:
    """Supprime définitivement une copie (mauvais scan, doublon…) de la session courante."""
    copy_id = _validate_copy_id(copy_id)
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        key, _data = _find_copy(payload, copy_id)
        scan_results = payload.get("scan_results")
        if isinstance(scan_results, dict):
            scan_results.pop(key, None)
        all_scores = payload.get("all_scores")
        if isinstance(all_scores, dict):
            all_scores.pop(key, None)
            all_scores.pop(str(copy_id), None)
            if str(copy_id).isdigit():
                all_scores.pop(int(copy_id), None)
        return [], {"deleted_copy_id": copy_id}

    info = _write_session(eval_dir, mutate, force_save=True)
    return {"ok": True, **info}


def detach_copy_page(
    base_dir: Path, eval_id: str, copy_id: str, page_num: int
) -> dict[str, Any]:
    """Détache ``page_num`` d'une copie et la renvoie dans ``orphan_pages`` pour la réassocier."""
    copy_id = _validate_copy_id(copy_id)
    if isinstance(page_num, bool) or not isinstance(page_num, int) or not 1 <= page_num <= 10_000:
        raise CorrectionError("Numéro de page invalide.")
    eval_dir = resolve_eval_dir(base_dir, eval_id)

    def mutate(payload: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
        key, data = _find_copy(payload, copy_id)
        raw_img = None
        for dict_key in _PAGES_KEYS:
            raw_pages = data.get(dict_key)
            if isinstance(raw_pages, dict):
                raw_img = raw_pages.get(page_num)
                if raw_img is None:
                    raw_img = raw_pages.get(str(page_num))
                if raw_img is not None:
                    break
        if raw_img is None:
            raise CorrectionNotFoundError(f"Page {page_num} introuvable dans la copie #{copy_id}.")

        if isinstance(raw_img, np.ndarray) and raw_img.ndim == 1:
            image_jpg = raw_img
        else:
            pil_img = _crop_to_image(eval_dir, raw_img)
            buf = io.BytesIO()
            pil_img.convert("RGB").save(buf, format="JPEG", quality=92)
            image_jpg = np.frombuffer(buf.getvalue(), dtype=np.uint8)

        for dict_key in _PAGES_KEYS:
            raw_pages = data.get(dict_key)
            if isinstance(raw_pages, dict):
                raw_pages.pop(page_num, None)
                raw_pages.pop(str(page_num), None)

        data["boxes"] = [
            b for b in data.get("boxes") or []
            if not isinstance(b, dict) or _page_of(b.get("page")) != page_num
        ]
        data["short_answers"] = [
            sa for sa in data.get("short_answers") or []
            if not isinstance(sa, dict) or _page_of(sa.get("page")) != page_num
        ]

        orphans = payload.get("orphan_pages")
        if not isinstance(orphans, list):
            orphans = payload["orphan_pages"] = []
        orphans.append(
            {
                "scan_page_idx": page_num,
                "reason": f"Page détachée de la copie #{copy_id}",
                "image_jpg": image_jpg,
                "has_markers": True,
            }
        )

        remaining = _page_numbers(_copy_pages_dict(data))
        if not remaining and not data.get("manual_copy"):
            scan_results = payload.get("scan_results")
            if isinstance(scan_results, dict):
                scan_results.pop(key, None)
            all_scores = payload.get("all_scores")
            if isinstance(all_scores, dict):
                all_scores.pop(key, None)
                all_scores.pop(str(copy_id), None)
                if str(copy_id).isdigit():
                    all_scores.pop(int(copy_id), None)
            return [], {
                "copy_id": copy_id,
                "page_num": page_num,
                "copy_deleted": True,
                "orphans_count": len(orphans),
            }

        return [key], {
            "copy_id": copy_id,
            "page_num": page_num,
            "copy_deleted": False,
            "orphans_count": len(orphans),
        }

    info = _write_session(eval_dir, mutate, force_save=True)
    if info["copy_deleted"]:
        return {
            "ok": True,
            "detached": info,
            "copy_deleted": True,
            "orphans_count": info["orphans_count"],
        }
    return {
        **get_copy_detail(base_dir, eval_id, copy_id),
        "ok": True,
        "detached": info,
        "copy_deleted": False,
        "orphans_count": info["orphans_count"],
    }


# --------------------------------------------------------------------------- pré-correction IA (mosaïque)

# Moteurs proposés par l'interface ; seul Ollama reste 100 % local (RGPD)
AI_ENGINES = {
    "ollama": "Ollama local",
    "lmstudio": "LM Studio (local)",
    "albert": "Albert (DINUM)",
    "mistral": "Mistral AI (UE)",
    "openai": "OpenAI (hors UE)",
    "custom": "Serveur personnalisé",
    "auto": "Auto (Claude puis agy)",
    "claude": "Claude",
    "agy": "Antigravity (agy)",
}
_LOCAL_AI_ENGINES = frozenset({"ollama", "lmstudio"})
MAX_TARGET_QIDS = 200


def check_ai_engine_allowed(privacy_state: Any, engine: Any) -> str:
    """Valide le moteur et refuse tout moteur distant si le verrou « local uniquement » est actif."""
    if not isinstance(engine, str) or engine not in AI_ENGINES:
        raise CorrectionError("Moteur d'IA inconnu.")
    if engine not in _LOCAL_AI_ENGINES and (privacy_state is None or privacy_state.local_only):
        raise CorrectionForbiddenError(
            "Mode « local uniquement » actif : moteur d'IA distant refusé (RGPD). Utilisez Ollama local."
        )
    _check_profile_student_data(engine)
    return engine


def _validate_target_qids(target_qids: Any) -> set[str] | None:
    if target_qids is None:
        return None
    if not isinstance(target_qids, list | tuple) or not target_qids or len(target_qids) > MAX_TARGET_QIDS:
        raise CorrectionError("Liste de questions invalide.")
    return {_validate_qid(q) for q in target_qids}


def _eligible_short_answers(scan_results: dict[Any, Any], qids: set[str] | None) -> list[dict[str, Any]]:
    """Réponses que ``grade_evaluation_short_answers`` traitera (non vides, non validées, avec image)."""
    out = []
    for data in scan_results.values():
        if not isinstance(data, dict):
            continue
        for sa in _short_list(data):
            if qids is not None and str(sa.get("qid") or "") not in qids:
                continue
            if _is_blank(sa) or _is_validated(sa) or sa.get("crop_png") is None:
                continue
            out.append(sa)
    return out


def _crop_as_ndarray(value: Any) -> np.ndarray | None:
    """Image encodée (bytes / base64) → tableau ``uint8`` 1D attendu par le correcteur IA."""
    if isinstance(value, bytes | bytearray):
        data = bytes(value)
    elif isinstance(value, str):
        text = value.strip()
        if text.startswith("data:"):
            text = text.partition(",")[2]
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            return None
    else:
        return None
    return np.frombuffer(data, dtype=np.uint8).copy() if data else None


def _short_state(scan_results: dict[Any, Any]) -> dict[tuple[str, str], tuple[Any, ...]]:
    return {
        (str(key), str(sa.get("qid") or "")): (sa.get("status"), sa.get("ai_latex"), sa.get("is_correct"))
        for key, data in scan_results.items()
        if isinstance(data, dict)
        for sa in _short_list(data)
    }


def run_mosaic_ai_job(
    reporter: Any,
    base_dir: Path,
    eval_id: str,
    privacy_state: Any,
    *,
    engine: str = "ollama",
    target_qids: list[str] | None = None,
    consent: bool = False,
) -> dict[str, Any]:
    """Pré-correction IA des réponses courtes non validées (tâche de fond, suivi SSE).

    ``consent`` : confirmation RGPD explicite (Albert 🟡) transmise à ``check_student_data_allowed``.
    """
    from core import correction_pipeline as cp

    engine = check_ai_engine_allowed(privacy_state, engine)
    qids = _validate_target_qids(target_qids)
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    reporter.update(3, "Chargement de la session…")

    with ProjectLock(eval_dir, owner="web"):
        try:
            payload, _source = session_store.load_session(str(eval_dir), with_blobs=True)
        except session_store.SessionStoreError as exc:
            raise CorrectionDataError(f"Session de correction illisible : {exc}") from exc
        scan_results = (payload or {}).get("scan_results")
        if not isinstance(scan_results, dict) or not scan_results:
            raise CorrectionNotFoundError("Aucune session de correction pour cette évaluation.")

        eligible = _eligible_short_answers(scan_results, qids)
        if not eligible:
            reporter.update(100, "Aucune réponse courte à pré-corriger.")
            return {"ok": True, "updated": 0, "eligible": 0, "engine": engine, "errors": []}

        if engine not in _LOCAL_AI_ENGINES:
            from web.routers.privacy import RemoteCallBlockedError

            try:
                privacy_state.record_call(engine, "Pré-correction IA des réponses courtes (mosaïque)")
            except RemoteCallBlockedError as exc:
                raise CorrectionForbiddenError(str(exc)) from exc

        # Le correcteur n'accepte que des tableaux NumPy : conversion temporaire, restaurée ensuite
        restored: list[tuple[dict[str, Any], Any]] = []
        for sa in eligible:
            converted = _crop_as_ndarray(sa.get("crop_png"))
            if converted is not None:
                restored.append((sa, sa["crop_png"]))
                sa["crop_png"] = converted

        def on_progress(index: int, total: int, qid: str) -> None:
            pct = 10 + 80 * index / max(1, total)
            reporter.update(pct, f"Pré-correction IA : question {qid} (lot {index}/{total})…")

        before = _short_state(scan_results)
        reporter.update(8, f"Pré-correction IA de {len(eligible)} réponse(s) ({AI_ENGINES[engine]})…")
        ai_options = {"rgpd_consent": bool(consent)} if llm.is_compat_engine(engine) else {}
        try:
            errors = cp.grade_evaluation_short_answers(
                scan_results,
                cp.heal_answer_key_display(_load_answer_key(eval_dir, payload)),
                engine=engine,
                on_progress=on_progress,
                skip_validated=True,
                target_qids=qids,
                **ai_options,
            )
        except llm.LLMBlockedError as exc:  # garde-fou RGPD (avant tout appel réseau)
            raise CorrectionForbiddenError(str(exc)) from exc
        finally:
            for sa, original in restored:
                sa["crop_png"] = original

        after = _short_state(scan_results)
        changed = {copy_key for (copy_key, qid), state in after.items() if before.get((copy_key, qid)) != state}
        updated = sum(1 for k, state in after.items() if before.get(k) != state)
        if changed:
            reporter.update(92, "Enregistrement des pré-corrections…")
            keys = [key for key in scan_results if str(key) in changed]
            _rescore_copies(payload, keys)
            session_store.save_session(str(eval_dir), payload)
            cp.save_short_grades(str(eval_dir / "short_answers_grades.json"), scan_results)

    reporter.update(100, f"Pré-correction IA terminée : {updated} réponse(s) mise(s) à jour.")
    return {
        "ok": True,
        "updated": updated,
        "eligible": len(eligible),
        "engine": engine,
        "errors": [str(e)[:300] for e in (errors or [])][:20],
    }


# --------------------------------------------------------------------------- PDF annotés fusionnés

MERGED_PDF_NAME = "copies_corrigees_fusionnees.pdf"
ANNOTATED_COPIES_DIRNAME = "copies_corrigees"
_ANNOTATED_PDF_RE = re.compile(r"copie_([\w-]+?)_corrige\.pdf$", re.IGNORECASE)
_PDF_PAGE_WIDTH_PT = 595.28  # A4 en points
_PDF_JPEG_QUALITY = 85


def _annotated_pdf_files(eval_dir: Path) -> list[Path]:
    """PDF annotés générés par la correction (``copies_corrigees/``), triés par numéro de copie."""
    copies_dir = eval_dir / ANNOTATED_COPIES_DIRNAME
    if not copies_dir.is_dir():
        return []

    def sort_key(path: Path) -> tuple[Any, ...]:
        match = _ANNOTATED_PDF_RE.search(path.name)
        return (0, *_copy_sort_key(match.group(1))) if match else (1, 1, path.name)

    files = [p for p in copies_dir.glob("*.pdf") if p.is_file() and p.resolve().is_relative_to(eval_dir)]
    return sorted(files, key=sort_key)


def _insert_annotated_copy_pages(
    doc: Any,
    eval_dir: Path,
    payload: dict[str, Any],
    key: Any,
    data: dict[str, Any],
    pages: dict[Any, Any],
    answer_key: dict[str, Any],
    paper_format: str,
) -> None:
    """Ajoute à ``doc`` (PyMuPDF) les pages annotées d'une copie (mêmes cadres que la visionneuse)."""
    for page in _page_numbers(pages):
        img = _annotated_page_image(
            eval_dir, payload, key, data, _lookup(pages, page), page, answer_key, paper_format
        )
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_PDF_JPEG_QUALITY, optimize=True)
        height = _PDF_PAGE_WIDTH_PT * img.height / max(1, img.width)
        pdf_page = doc.new_page(width=_PDF_PAGE_WIDTH_PT, height=height)
        pdf_page.insert_image(pdf_page.rect, stream=buf.getvalue())


def _append_session_pages(reporter: Any, doc: Any, eval_dir: Path) -> int:
    """Ajoute à ``doc`` toutes les pages annotées des copies de la session ; retourne le nombre de copies."""
    payload = _load_payload_with_refs(eval_dir)
    _merge_saved_short_grades(eval_dir, payload)
    answer_key = _load_answer_key(eval_dir, payload)
    paper_format = _paper_format(eval_dir)
    copies = [(key, data, _copy_pages_dict(data)) for key, _cid, data in _iter_copies(payload)]
    copies = [c for c in copies if c[2]]
    for done, (key, data, pages) in enumerate(copies, 1):
        if reporter.cancelled():
            break
        _insert_annotated_copy_pages(doc, eval_dir, payload, key, data, pages, answer_key, paper_format)
        reporter.update(5 + 85 * done / len(copies), f"Copie {done}/{len(copies)} annotée…")
    return len(copies)


def _annotated_copy_pdf_path(copies_dir: Path, copy_id: str) -> Path:
    """Nom attendu par ``Grader.export_elea_bundle`` et ``Grader.merge_annotated_pdfs``."""
    return copies_dir / f"copie_{copy_id}_corrige.pdf"


_ANNOT_RENDER_VERSION = "v3-attendu-banner"


def _ensure_annotated_copies_dir(eval_dir: Path, *, force: bool = False) -> Path:
    """Garantit des PDF annotés à jour dans ``copies_corrigees/`` (un fichier par copie).

    Rien n'est régénéré si ``force=False``, que la version de rendu correspond et que les PDF
    sont tous plus récents que ``session.json`` ; sinon chaque copie est rendue depuis la session.
    """
    import pymupdf

    copies_dir = eval_dir / ANNOTATED_COPIES_DIRNAME
    ver_file = copies_dir / ".annot_version"
    version_ok = ver_file.is_file() and ver_file.read_text(encoding="utf-8", errors="ignore").strip() == _ANNOT_RENDER_VERSION
    if not version_ok:
        force = True
    # Les décisions Tkinter de short_answers_grades.json sont fusionnées au rendu : elles comptent aussi
    sources = (Path(session_store.session_json_path(str(eval_dir))), eval_dir / "short_answers_grades.json")
    session_mtime = max((p.stat().st_mtime for p in sources if p.is_file()), default=0.0)
    existing = _annotated_pdf_files(eval_dir)
    if not force and existing and min(p.stat().st_mtime for p in existing) >= session_mtime:
        return copies_dir
    if session_store.session_source(str(eval_dir)) is None:
        return copies_dir  # pas de session (notes seules) : aucune page à rendre

    try:
        payload = _load_payload_with_refs(eval_dir)
    except CorrectionError as exc:
        logger.warning("[Correction web] Copies annotées non générées : %s", exc)
        return copies_dir
    _merge_saved_short_grades(eval_dir, payload)
    answer_key = _load_answer_key(eval_dir, payload)
    paper_format = _paper_format(eval_dir)
    copies_dir.mkdir(parents=True, exist_ok=True)

    for key, copy_id, data in _iter_copies(payload):
        pages = _copy_pages_dict(data)
        if not pages or not _COPY_ID_RE.fullmatch(copy_id):
            continue
        target = _annotated_copy_pdf_path(copies_dir, copy_id)
        if not force and target.is_file() and target.stat().st_mtime >= session_mtime:
            continue
        tmp = copies_dir / f".{target.name}.tmp"
        doc = pymupdf.open()
        try:
            _insert_annotated_copy_pages(doc, eval_dir, payload, key, data, pages, answer_key, paper_format)
            if doc.page_count == 0:
                continue
            doc.save(str(tmp), garbage=3, deflate=True)
        except (CorrectionError, RuntimeError, ValueError, OSError) as exc:
            tmp.unlink(missing_ok=True)
            logger.warning("[Correction web] PDF annoté de la copie #%s non généré : %s", copy_id, exc)
            continue
        finally:
            doc.close()
        os.replace(tmp, target)
    try:
        ver_file.write_text(_ANNOT_RENDER_VERSION, encoding="utf-8")
    except OSError:
        pass
    return copies_dir


def build_merged_annotated_pdf(
    reporter: Any, base_dir: Path, eval_id: str, *, regenerate: bool = False
) -> dict[str, Any]:
    """Fusionne toutes les copies annotées dans ``exports/copies_corrigees_fusionnees.pdf``.

    Les PDF de ``copies_corrigees/`` sont réutilisés s'ils sont plus récents que la session ;
    sinon (absents, périmés ou ``regenerate``) les pages sont rendues depuis la session avec
    les mêmes cadres que la visionneuse.
    """
    import pymupdf

    eval_dir = resolve_eval_dir(base_dir, eval_id)
    pdfs = _annotated_pdf_files(eval_dir)
    session_path = Path(session_store.session_json_path(str(eval_dir)))
    session_mtime = session_path.stat().st_mtime if session_path.is_file() else 0.0
    use_existing = bool(pdfs) and not regenerate and min(p.stat().st_mtime for p in pdfs) >= session_mtime

    out_dir = eval_dir / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / MERGED_PDF_NAME
    tmp_path = out_dir / f".{MERGED_PDF_NAME}.tmp"
    reporter.update(3, "Préparation de la fusion des copies annotées…")

    doc = pymupdf.open()
    try:
        if use_existing:
            source = ANNOTATED_COPIES_DIRNAME
            copies_count = 0
            for done, path in enumerate(pdfs, 1):
                try:
                    with pymupdf.open(path) as src:
                        doc.insert_pdf(src)
                    copies_count += 1
                except (RuntimeError, ValueError, OSError) as exc:
                    logger.warning("[Correction web] PDF annoté ignoré (%s) : %s", path.name, exc)
                reporter.update(5 + 85 * done / len(pdfs), f"Fusion {done}/{len(pdfs)}…")
        else:
            source = "session"
            copies_count = _append_session_pages(reporter, doc, eval_dir)
        if doc.page_count == 0:
            raise CorrectionNotFoundError("Aucune page de copie à fusionner.")
        pages_count = doc.page_count
        reporter.update(93, "Enregistrement du PDF fusionné…")
        doc.save(str(tmp_path), garbage=3, deflate=True)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        doc.close()
    os.replace(tmp_path, out_path)

    reporter.update(100, f"PDF fusionné prêt : {copies_count} copie(s), {pages_count} page(s).")
    return {
        "ok": True,
        "source": source,
        "copies": copies_count,
        "pages": pages_count,
        "filename": MERGED_PDF_NAME,
    }


def resolve_merged_pdf(base_dir: Path, eval_id: str) -> Path:
    """Chemin du PDF fusionné des copies annotées (déjà généré)."""
    eval_dir = resolve_eval_dir(base_dir, eval_id)
    target = (eval_dir / "exports" / MERGED_PDF_NAME).resolve()
    if not target.is_relative_to(eval_dir) or not target.is_file():
        raise CorrectionNotFoundError("PDF fusionné introuvable (lancez d'abord la génération).")
    return target
