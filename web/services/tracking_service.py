# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service de suivi longitudinal des élèves et heatmap de compétences (Lot 3)."""

from __future__ import annotations

import logging
import math
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from core import student_tracker as tracker

logger = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,80}$")
_SKILL_RE = re.compile(r"^[\w.:+-]{1,120}$")
MAX_REMEDIATION_SKILLS = 12
ANSWER_FORMATS = frozenset({"short", "qcm"})


class TrackingError(ValueError):
    """Erreur de paramètre ou d'accès sur le suivi élèves."""


class TrackingNotFoundError(TrackingError):
    """Classe ou ressource de suivi introuvable."""


class TrackingGenerationError(TrackingError):
    """Échec de génération d'un document (compilation LaTeX, banque insuffisante…)."""


def _validate_token(raw: str | None, label: str) -> str:
    value = (raw or "").strip()
    if not value or ".." in value or "/" in value or "\\" in value or not _NAME_RE.fullmatch(value):
        raise TrackingError(f"{label} invalide.")
    return value


def _heat_level_note20(note_20: float | None) -> str:
    """Classe CSS séquentielle (0..4) pour une note sur 20, sans dégradé rouge→vert."""
    if note_20 is None:
        return "heat-abs"
    if note_20 < 8.0:
        return "heat-0"
    if note_20 < 11.0:
        return "heat-1"
    if note_20 < 14.0:
        return "heat-2"
    if note_20 < 17.0:
        return "heat-3"
    return "heat-4"


def _heat_level_rate(rate: float | None) -> str:
    """Classe CSS séquentielle (0..4) pour un pourcentage de réussite (0..100)."""
    if rate is None:
        return "heat-na"
    if rate < 40.0:
        return "heat-0"
    if rate < 55.0:
        return "heat-1"
    if rate < 70.0:
        return "heat-2"
    if rate < 85.0:
        return "heat-3"
    return "heat-4"


def _mask_label(index: int, nom: str = "", prenom: str = "") -> str:
    """Libellé anonymisé pour le mode projection / conseil de classe."""
    initials = "".join(part[0].upper() for part in (nom, prenom) if part).strip()
    if initials:
        return f"Élève #{index} ({initials})"
    return f"Élève #{index}"


def list_classes(base_dir: Path) -> list[str]:
    """Classes ayant au moins une évaluation ou un fichier dans ``data/classes/``."""
    return list(tracker.list_tracked_classes(str(base_dir)))


def _ensure_known_class(base_dir: Path, classe: str) -> str:
    clean = _validate_token(classe, "Classe")
    known = list_classes(base_dir)
    if clean not in known:
        raise TrackingNotFoundError(f"Classe introuvable : {clean}.")
    return clean


def _normalize_subject(subject: str | None) -> str | None:
    if not subject or subject.strip() in ("", "Toutes"):
        return None
    return _validate_token(subject, "Matière")


def _compute_soft_alerts(students: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Alertes douces (sans classement) : baisse récente marquée ou absences répétées."""
    alerts: list[dict[str, Any]] = []
    for st in students:
        notes = [h["note_20"] for h in st["history"] if not h["absent"] and h["note_20"] is not None]
        if len(notes) >= 2:
            delta_recent = round(notes[-1] - notes[-2], 2)
            if delta_recent <= -3.0:
                alerts.append(
                    {
                        "kind": "drop",
                        "student_id": st["id"],
                        "student_label": st["display_name"],
                        "message": f"Baisse récente de {delta_recent:+.1f} pts sur la dernière évaluation.",
                    }
                )
        if st["nb_abs"] >= 2:
            alerts.append(
                {
                    "kind": "absences",
                    "student_id": st["id"],
                    "student_label": st["display_name"],
                    "message": f"{st['nb_abs']} absences enregistrées sur la période.",
                }
            )
    return alerts


def get_class_tracking(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
    *,
    projection: bool = False,
) -> dict[str, Any]:
    """Suivi longitudinal complet d'une classe, prêt pour l'interface Web."""
    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    raw = tracker.collect_class_tracking(str(base_dir), clean_class, subject_filter=subj)

    evaluations = []
    for ev in raw.get("evaluations", []):
        evaluations.append(
            {
                "id": ev["id"],
                "name": ev["name"],
                "date": ev["date"],
                "subject": ev["subject"],
                "grade_max": ev["grade_max"],
                "class_mean_20": ev["class_mean_20"],
                "present_count": ev["present_count"],
            }
        )

    students = []
    for idx, st in enumerate(raw.get("students", []), start=1):
        full_name = f"{st.get('nom', '')} {st.get('prenom', '')}".strip() or st["id"]
        display_name = _mask_label(idx, st.get("nom", ""), st.get("prenom", "")) if projection else full_name

        history = []
        for h in st.get("history", []):
            note_20 = h.get("note_20")
            history.append(
                {
                    "eval_id": h["eval_id"],
                    "eval_name": h["eval_name"],
                    "date": h["date"],
                    "subject": h["subject"],
                    "grade": h["grade"],
                    "grade_max": h["grade_max"],
                    "note_20": note_20,
                    "class_mean_20": h.get("class_mean_20"),
                    "absent": bool(h.get("absent")),
                    "remarque": "" if projection else (h.get("remarque") or ""),
                    "heat_class": _heat_level_note20(None if h.get("absent") else note_20),
                }
            )

        mean_20 = st.get("mean_20")
        students.append(
            {
                "id": f"anon-{idx}" if projection else st["id"],
                "display_name": display_name,
                "nb_evals": st["nb_evals"],
                "nb_total_evals": st["nb_total_evals"],
                "nb_abs": st["nb_abs"],
                "mean_20": mean_20,
                "mean_heat_class": _heat_level_note20(mean_20),
                "trend_20": st.get("trend_20"),
                "history": history,
            }
        )

    alerts = _compute_soft_alerts(students)

    return {
        "classe": clean_class,
        "subject": subj or "Toutes",
        "subjects": ["Toutes"] + list(raw.get("subjects", [])),
        "projection": projection,
        "class_mean_20": raw.get("class_mean_20"),
        "student_count": len(students),
        "eval_count": len(evaluations),
        "evaluations": evaluations,
        "students": students,
        "alerts": alerts,
    }


def get_class_skills(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
    *,
    projection: bool = False,
) -> dict[str, Any]:
    """Heatmap élèves × compétences (sans valeurs NaN non sérialisables en JSON)."""
    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    raw = tracker.collect_class_skills_tracking(str(base_dir), clean_class, subject_filter=subj)

    skills = [
        {
            "skill_id": sk["skill_id"],
            "label": sk.get("label") or sk["skill_id"],
            "rate": sk["rate"],
            "attempts": sk["attempts"],
            "theme": sk["theme"],
            "subject": sk["subject"],
            "heat_class": _heat_level_rate(sk["rate"]),
        }
        for sk in raw.get("skills", [])
    ]

    matrix = raw.get("matrix")
    student_ids = raw.get("student_ids", [])
    student_labels = raw.get("student_labels", [])

    rows = []
    for r_idx, sid in enumerate(student_ids):
        raw_label = student_labels[r_idx] if r_idx < len(student_labels) else sid
        if projection:
            parts = raw_label.split()
            nom = parts[0] if parts else ""
            prenom = parts[1] if len(parts) > 1 else ""
            label = _mask_label(r_idx + 1, nom, prenom)
        else:
            label = raw_label

        cells = []
        for c_idx, sk in enumerate(skills):
            val = float(matrix[r_idx, c_idx])
            rate = None if math.isnan(val) else round(val, 1)
            cells.append(
                {
                    "skill_id": sk["skill_id"],
                    "skill_label": sk["label"],
                    "rate": rate,
                    "heat_class": _heat_level_rate(rate),
                }
            )
        rows.append(
            {
                "id": f"anon-{r_idx + 1}" if projection else sid,
                "display_name": label,
                "cells": cells,
            }
        )

    return {
        "classe": clean_class,
        "subject": subj or "Toutes",
        "projection": projection,
        "skills": skills,
        "weakest_skills": skills[:4],
        "rows": rows,
    }


def get_class_questions(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
) -> dict[str, Any]:
    """Historique agrégé des questions posées dans une classe (sans données élèves nominatives)."""
    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    raw = tracker.collect_class_questions_tracking(str(base_dir), clean_class, subject_filter=subj)

    questions = []
    for q in raw.get("questions", []):
        questions.append(
            {
                "qid": q["qid"],
                "variants": q["variants"],
                "theme": q["theme"],
                "skill_id": q["skill_id"],
                "skill_label": q["skill_label"],
                "subject": q["subject"],
                "prompt": q["prompt"],
                "rate": q["rate"],
                "heat_class": _heat_level_rate(q["rate"]),
                "attempts": q["attempts"],
                "eval_count": q["eval_count"],
                "last_date": q["last_date"],
                "evaluations": q["evaluations"],
            }
        )

    return {
        "classe": clean_class,
        "subject": subj or "Toutes",
        "eval_count": raw.get("eval_count", 0),
        "question_count": len(questions),
        "questions": questions,
    }


def export_tracking_csv_bytes(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
) -> tuple[str, bytes]:
    """Génère le CSV de suivi longitudinal en mémoire (via fichier temporaire isolé)."""
    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    raw = tracker.collect_class_tracking(str(base_dir), clean_class, subject_filter=subj)

    safe_class = re.sub(r"[^A-Za-z0-9_-]+", "_", clean_class)
    safe_subj = f"_{re.sub(r'[^A-Za-z0-9_-]+', '_', subj)}" if subj else ""
    filename = f"suivi_{safe_class}{safe_subj}.csv"

    with tempfile.TemporaryDirectory(prefix="amc_web_csv_") as tmp_dir:
        out_path = Path(tmp_dir) / filename
        tracker.export_class_tracking_csv(raw, str(out_path))
        return filename, out_path.read_bytes()


# --------------------------------------------------------------------------- fiches de remédiation


def _evals_root(base_dir: Path) -> Path:
    return (Path(base_dir).resolve() / "evaluations").resolve()


def _validate_remediation_params(skills: Any, nb_questions: Any, answer_format: Any) -> list[str]:
    if not isinstance(skills, list | tuple) or not skills:
        raise TrackingError("Sélectionnez au moins une compétence.")
    if len(skills) > MAX_REMEDIATION_SKILLS:
        raise TrackingError(f"Trop de compétences (maximum {MAX_REMEDIATION_SKILLS}).")
    wanted = []
    for raw in skills:
        value = raw.strip() if isinstance(raw, str) else ""
        if not _SKILL_RE.fullmatch(value):
            raise TrackingError("Compétence invalide.")
        wanted.append(value)
    if isinstance(nb_questions, bool) or not isinstance(nb_questions, int) or not 1 <= nb_questions <= 30:
        raise TrackingError("Nombre de questions invalide (1 à 30).")
    if answer_format not in ANSWER_FORMATS:
        raise TrackingError("Format de réponse invalide.")
    return list(dict.fromkeys(wanted))


def generate_remediation_pdf(
    base_dir: Path,
    classe: str,
    subject: str | None,
    skills: list[str],
    nb_questions: int = 6,
    answer_format: str = "short",
) -> Path:
    """Fiche de remédiation PDF (+ corrigé) ciblée sur ``skills`` pour une classe."""
    from core.remediation_generator import generate_remediation_sheet

    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    wanted = _validate_remediation_params(skills, nb_questions, answer_format)

    raw = tracker.collect_class_skills_tracking(str(base_dir), clean_class, subject_filter=subj)
    by_id = {sk["skill_id"]: sk for sk in raw.get("skills", []) if isinstance(sk, dict)}
    unknown = [s for s in wanted if s not in by_id]
    if unknown:
        listed = ", ".join(unknown[:5])
        raise TrackingNotFoundError(f"Compétence(s) inconnue(s) pour cette classe : {listed}.")
    targets = [
        {
            "skill_id": s,
            "theme": by_id[s].get("theme") or "",
            "qids": list(by_id[s].get("qids") or []),
        }
        for s in wanted
    ]

    root = _evals_root(base_dir)
    latest = raw.get("latest_eval_dir")
    eval_dir = None
    if latest:
        candidate = Path(latest).resolve()
        if candidate.is_relative_to(root) and candidate.is_dir():
            eval_dir = str(candidate)

    try:
        result = generate_remediation_sheet(
            str(Path(base_dir).resolve()),
            eval_dir,
            clean_class,
            subj or "",
            targets,
            nb_questions=nb_questions,
            answer_format=answer_format,
        )
    except ValueError as exc:
        raise TrackingError(str(exc)) from exc
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        logger.warning("[Suivi web] Fiche de remédiation impossible : %s", exc)
        first_line = (str(exc).strip().splitlines() or [""])[0][:200]
        raise TrackingGenerationError(
            f"Échec de la génération de la fiche de remédiation. {first_line}".strip()
        ) from exc

    pdf = Path(str((result or {}).get("pdf") or "")).resolve()
    if not pdf.is_relative_to(root) or not pdf.is_file():
        raise TrackingGenerationError("PDF de remédiation non généré.")
    return pdf


def resolve_remediation_pdf(base_dir: Path, classe: str, corrige: bool = False) -> Path:
    """Dernière fiche de remédiation (ou son corrigé) générée pour une classe."""
    clean_class = _validate_token(classe, "Classe")
    root = _evals_root(base_dir)
    class_dir = (root / clean_class).resolve()
    if not class_dir.is_relative_to(root) or not class_dir.is_dir():
        raise TrackingNotFoundError(f"Classe introuvable : {clean_class}.")
    found = list(class_dir.glob("*/exports/remediation/fiche_remediation_*.pdf"))
    found += list(class_dir.glob("remediation/fiche_remediation_*.pdf"))
    candidates = [
        p
        for p in found
        if p.is_file() and p.stem.endswith("_corrige") == corrige and p.resolve().is_relative_to(class_dir)
    ]
    if not candidates:
        raise TrackingNotFoundError("Aucune fiche de remédiation générée pour cette classe.")
    return max(candidates, key=lambda p: p.stat().st_mtime).resolve()


# --------------------------------------------------------------------------- groupes de besoins (lot)

SCOPE_LATEST = "latest"
SCOPE_ALL = "all"
MAX_GROUP_PREVIEW = 12
AI_VARIANT_MAX = 5
_LOT_ID_RE = re.compile(r"^lot-\d{8}-\d{6}-[0-9a-f]{6}$")
_LOT_FILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}\.(?:pdf|zip)$")
_QID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:+-]{0,119}$")


class TrackingForbiddenError(TrackingError):
    """Action refusée par la politique de confidentialité (mode « local uniquement »)."""


def _normalize_scope(eval_name: str | None) -> str:
    value = (eval_name or "").strip()
    if value in ("", SCOPE_LATEST):
        return SCOPE_LATEST
    if value == SCOPE_ALL:
        return SCOPE_ALL
    return _validate_token(value, "Évaluation")


def _scope_data(base_dir: Path, classe: str, subject: str | None, eval_name: str | None) -> dict[str, Any]:
    """Données de compétences pour la portée demandée + dossier d'évaluation de référence."""
    clean_class = _ensure_known_class(base_dir, classe)
    subj = _normalize_subject(subject)
    scope = _normalize_scope(eval_name)
    raw = tracker.collect_class_skills_tracking(str(base_dir), clean_class, subject_filter=subj, eval_name=scope)
    available = list(raw.get("available_evaluations") or [])
    if not available:
        raise TrackingNotFoundError("Aucune évaluation corrigée pour cette classe.")
    if scope not in (SCOPE_LATEST, SCOPE_ALL) and not raw.get("evaluations"):
        raise TrackingNotFoundError(f"Évaluation introuvable : {scope}.")
    root = _evals_root(base_dir)
    latest = raw.get("latest_eval_dir")
    eval_dir = Path(latest).resolve() if latest else None
    if eval_dir is None or not eval_dir.is_relative_to(root) or not eval_dir.is_dir():
        raise TrackingNotFoundError("Dossier d'évaluation introuvable.")
    if scope == SCOPE_LATEST:
        resolved_name = raw["evaluations"][-1]["name"] if raw.get("evaluations") else ""
        storage_scope = resolved_name
    elif scope == SCOPE_ALL:
        resolved_name = ""
        storage_scope = SCOPE_ALL
    else:
        resolved_name = scope
        storage_scope = scope
    return {
        "classe": clean_class,
        "subject": subj,
        "scope": scope,
        "eval_name": resolved_name,
        "storage_scope": storage_scope,
        "eval_dir": eval_dir,
        "raw": raw,
    }


def _scope_label(ctx: dict[str, Any]) -> str:
    if ctx["scope"] == SCOPE_ALL:
        return "Cumul de toutes les évaluations"
    return f"Évaluation {ctx['eval_name']}"


def _current_groups(ctx: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Groupes enregistrés (filtrés sur les IDs encore connus) ou groupes automatiques."""
    from core import remediation_groups as rg

    raw = ctx["raw"]
    known_skills = {sk["skill_id"] for sk in raw.get("skills", [])}
    roster = raw.get("roster") or {}
    saved = None
    try:
        saved = rg.load_saved_groups(ctx["eval_dir"], ctx["storage_scope"])
    except rg.GroupsValidationError:
        saved = None
    if saved is not None:
        groups = []
        for g in saved:
            groups.append(
                {
                    "id": str(g.get("id") or ""),
                    "name": str(g.get("name") or ""),
                    "kind": str(g.get("kind") or "custom"),
                    "skill_ids": [s for s in g.get("skill_ids") or [] if s in known_skills],
                    "student_ids": [s for s in g.get("student_ids") or [] if s in roster],
                    "ai_variant_ids": [str(v) for v in g.get("ai_variant_ids") or []],
                    "auto": False,
                }
            )
        return groups, True
    auto = rg.build_need_groups(
        raw.get("skills", []),
        raw.get("student_rates") or {},
        roster_ids=list(raw.get("absent_ids") or []) + list(raw.get("student_ids") or []),
    )
    for g in auto:
        g.setdefault("ai_variant_ids", [])
    return auto, False


def get_remediation_groups(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
    eval_name: str | None = None,
) -> dict[str, Any]:
    """Groupes de besoins (automatiques ou personnalisés) pour la portée demandée."""
    from core import remediation_groups as rg

    ctx = _scope_data(base_dir, classe, subject, eval_name)
    raw = ctx["raw"]
    roster = raw.get("roster") or {}
    rates = raw.get("student_rates") or {}
    skills = [
        {
            "skill_id": sk["skill_id"],
            "label": sk.get("label") or sk["skill_id"],
            "rate": sk["rate"],
            "theme": sk.get("theme") or "",
            "status": rg.mastery_status(sk["rate"]),
            "heat_class": _heat_level_rate(sk["rate"]),
            "missed_qids": list(sk.get("missed_qids") or [])[:8],
        }
        for sk in raw.get("skills", [])
    ]
    skill_labels = {sk["skill_id"]: sk["label"] for sk in skills}
    absent = set(raw.get("absent_ids") or [])
    students = [
        {
            "id": sid,
            "display_name": roster.get(sid, sid),
            "evaluated": sid not in absent,
        }
        for sid in sorted(roster, key=lambda s: (roster.get(s, s).lower(), s))
    ]
    groups, customized = _current_groups(ctx)
    variants = {}
    try:
        for v in rg.load_ai_variants(ctx["eval_dir"]):
            variants[str(v.get("id"))] = v
    except OSError:
        variants = {}
    try:
        sheets = rg.latest_ai_sheets(ctx["eval_dir"], ctx["storage_scope"])
    except (OSError, rg.GroupsValidationError):
        sheets = {}
    out_groups = []
    for g in groups:
        sheet = sheets.get(g["id"])
        out_groups.append(
            {
                **g,
                "ai_sheet": _ai_sheet_summary(ctx["classe"], sheet) if sheet else None,
                "members": [
                    {
                        "id": sid,
                        "display_name": roster.get(sid, sid),
                        "rates": {k: rates.get(sid, {}).get(k) for k in g["skill_ids"]},
                    }
                    for sid in g["student_ids"]
                ],
                "skills": [{"skill_id": s, "label": skill_labels.get(s, s)} for s in g["skill_ids"]],
            }
        )
    available = list(reversed(raw.get("available_evaluations") or []))
    return {
        "classe": ctx["classe"],
        "subject": ctx["subject"] or "Toutes",
        "scope": ctx["scope"],
        "eval_name": ctx["eval_name"],
        "scope_label": _scope_label(ctx),
        "level": raw.get("level") or "",
        "evaluations": available,
        "thresholds": {"not_acquired": rg.THRESHOLD_NOT_ACQUIRED, "acquired": rg.THRESHOLD_ACQUIRED},
        "skills": skills,
        "students": students,
        "groups": out_groups,
        "customized": customized,
        "ai_variants": [
            {
                "id": v.get("id"),
                "source_qid": v.get("source_qid"),
                "skill_id": v.get("skill_id", ""),
                "preview": v.get("preview", ""),
                "valid": bool(v.get("valid")),
                "origin": v.get("origin") or "variant",
                "group_id": v.get("group_id", ""),
                "saved_qid": v.get("saved_qid", ""),
            }
            for v in variants.values()
        ][-40:],
        "ai_sheet_max": AI_SHEET_MAX,
    }


def save_remediation_groups(
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    groups: Any,
) -> dict[str, Any]:
    """Valide puis enregistre la personnalisation des groupes (IDs uniquement)."""
    from core import remediation_groups as rg

    ctx = _scope_data(base_dir, classe, subject, eval_name)
    raw = ctx["raw"]
    try:
        clean = rg.validate_groups(
            groups,
            {sk["skill_id"] for sk in raw.get("skills", [])},
            set((raw.get("roster") or {}).keys()),
        )
        rg.save_groups(ctx["eval_dir"], ctx["storage_scope"], clean)
    except rg.GroupsValidationError as exc:
        raise TrackingError(str(exc)) from exc
    return get_remediation_groups(base_dir, classe, subject, eval_name)


def reset_remediation_groups(
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
) -> dict[str, Any]:
    """Supprime la personnalisation : retour aux groupes automatiques."""
    from core import remediation_groups as rg

    ctx = _scope_data(base_dir, classe, subject, eval_name)
    rg.delete_saved_groups(ctx["eval_dir"], ctx["storage_scope"])
    return get_remediation_groups(base_dir, classe, subject, eval_name)


def _target_skills(raw: dict[str, Any], skill_ids: list[str]) -> list[dict[str, Any]]:
    by_id = {sk["skill_id"]: sk for sk in raw.get("skills", [])}
    unknown = [s for s in skill_ids if s not in by_id]
    if unknown:
        raise TrackingNotFoundError(f"Compétence(s) inconnue(s) pour cette classe : {', '.join(unknown[:5])}.")
    return [
        {
            "skill_id": s,
            "label": by_id[s].get("label") or "",
            "theme": by_id[s].get("theme") or "",
            "qids": list(by_id[s].get("qids") or []),
        }
        for s in skill_ids
    ]


def _stable_seed(*parts: Any) -> int:
    import zlib

    return zlib.crc32("|".join(str(p) for p in parts).encode("utf-8")) or 1


def preview_group_exercises(
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    skill_ids: list[str],
    nb_questions: int = 6,
    answer_format: str = "short",
) -> dict[str, Any]:
    """Aperçu (texte) des exercices qui seraient sélectionnés pour un groupe."""
    from core.remediation_generator import _select_remediation_items

    wanted = _validate_remediation_params(skill_ids, nb_questions, answer_format)
    ctx = _scope_data(base_dir, classe, subject, eval_name)
    raw = ctx["raw"]
    targets = _target_skills(raw, wanted)
    items = _select_remediation_items(
        str(Path(base_dir).resolve()),
        targets,
        min(nb_questions, MAX_GROUP_PREVIEW),
        subject=ctx["subject"] or "",
        answer_format=answer_format,
        seed=_stable_seed(ctx["storage_scope"], *wanted),
        level=raw.get("level") or "",
        exclude_qids=raw.get("seen_qids") or [],
    )
    return {
        "level": raw.get("level") or "",
        "excluded_count": len(raw.get("seen_qids") or []),
        "items": [
            {k: it[k] for k in ("qid", "source", "skill_id", "theme", "preview")}
            for it in items
        ],
    }


def _build_lot_plan(
    base_dir: Path,
    ctx: dict[str, Any],
    nb_questions: int,
    answer_format: str,
    group_ids: list[str] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Plan de génération d'un lot + groupes bruts correspondants (IDs d'élèves inclus, usage local)."""
    from core import remediation_groups as rg

    raw = ctx["raw"]
    roster = raw.get("roster") or {}
    groups, _customized = _current_groups(ctx)
    if group_ids:
        wanted = set(group_ids)
        groups = [g for g in groups if g["id"] in wanted]
    groups = [g for g in groups if g.get("skill_ids") or g.get("ai_variant_ids")]
    if not groups:
        raise TrackingError("Aucun groupe avec des compétences à travailler.")
    variants = {str(v.get("id")): v for v in rg.load_ai_variants(ctx["eval_dir"]) if v.get("valid")}
    plan_groups = []
    for g in groups:
        plan_groups.append(
            {
                "id": g["id"],
                "name": g["name"],
                "kind": g["kind"],
                "skills": _target_skills(raw, list(g.get("skill_ids") or [])),
                "member_labels": [roster.get(sid, sid) for sid in g.get("student_ids") or []],
                "extra_blocks": [
                    variants[vid]["latex"]
                    for vid in g.get("ai_variant_ids") or []
                    if vid in variants and isinstance(variants[vid].get("latex"), str)
                ],
                "seed": _stable_seed(ctx["storage_scope"], *(g.get("skill_ids") or [])),
            }
        )
    plan = {
        "base_dir": str(Path(base_dir).resolve()),
        "eval_dir": str(ctx["eval_dir"]),
        "classe": ctx["classe"],
        "subject": ctx["subject"] or "",
        "level": raw.get("level") or "",
        "scope_label": _scope_label(ctx),
        "nb_questions": nb_questions,
        "answer_format": answer_format,
        "exclude_qids": list(raw.get("seen_qids") or []),
        "groups": plan_groups,
    }
    return plan, groups


def prepare_remediation_lot(
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    nb_questions: int = 6,
    answer_format: str = "short",
    group_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Valide une demande de lot (synchrone, sans compilation) et prépare le plan de génération."""
    if isinstance(nb_questions, bool) or not isinstance(nb_questions, int) or not 1 <= nb_questions <= 30:
        raise TrackingError("Nombre de questions invalide (1 à 30).")
    if answer_format not in ANSWER_FORMATS:
        raise TrackingError("Format de réponse invalide.")
    ctx = _scope_data(base_dir, classe, subject, eval_name)
    plan, _groups = _build_lot_plan(base_dir, ctx, nb_questions, answer_format, group_ids)
    return plan


def _lot_result(classe: str, manifest: dict[str, Any]) -> dict[str, Any]:
    """Résultat JSON d'un lot (URLs de téléchargement confinées à la classe)."""
    from urllib.parse import quote

    base_url = f"/api/suivi/classes/{quote(classe, safe='')}/remediation/lots/{manifest['lot_id']}"
    groups = []
    for g in manifest.get("groups", []):
        files = g.get("files") or {}
        groups.append(
            {
                "id": g.get("id"),
                "name": g.get("name"),
                "count": g.get("count", 0),
                "source": g.get("source") or "bank",
                "has_memo": bool(g.get("has_memo")),
                "warning": g.get("warning") or g.get("error") or "",
                "fiche_url": f"{base_url}/{files['fiche']}" if files.get("fiche") else "",
                "corrige_url": f"{base_url}/{files['corrige']}" if files.get("corrige") else "",
            }
        )
    return {
        "lot_id": manifest["lot_id"],
        "groups": groups,
        "recap_url": f"{base_url}/{manifest['recap']}",
        "zip_url": f"{base_url}/{manifest['zip']}",
    }


def run_remediation_lot_job(reporter: Any, plan: dict[str, Any]) -> dict[str, Any]:
    """Tâche de fond : compile le lot (fiches + corrigés par groupe, récapitulatif, ZIP)."""
    from core.remediation_generator import generate_remediation_lot

    try:
        manifest = generate_remediation_lot(
            plan["base_dir"],
            plan["eval_dir"],
            plan["classe"],
            plan["subject"],
            plan["groups"],
            nb_questions=plan["nb_questions"],
            answer_format=plan["answer_format"],
            level=plan["level"],
            exclude_qids=plan["exclude_qids"],
            scope_label=plan["scope_label"],
            reporter=reporter,
        )
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("[Suivi web] Lot de remédiation impossible : %s", exc)
        first_line = (str(exc).strip().splitlines() or [""])[0][:200]
        raise TrackingGenerationError(f"Échec de la génération du lot. {first_line}".strip()) from exc
    return _lot_result(plan["classe"], manifest)


def resolve_lot_file(base_dir: Path, classe: str, lot_id: str, filename: str) -> Path:
    """Fichier d'un lot de remédiation (PDF ou ZIP), confiné au dossier de la classe."""
    clean_class = _validate_token(classe, "Classe")
    if not _LOT_ID_RE.fullmatch(lot_id or "") or not _LOT_FILE_RE.fullmatch(filename or ""):
        raise TrackingNotFoundError("Fichier de lot introuvable.")
    root = _evals_root(base_dir)
    class_dir = (root / clean_class).resolve()
    if not class_dir.is_relative_to(root) or not class_dir.is_dir():
        raise TrackingNotFoundError(f"Classe introuvable : {clean_class}.")
    for cand in class_dir.glob(f"*/exports/remediation/{lot_id}/{filename}"):
        resolved = cand.resolve()
        if resolved.is_relative_to(class_dir) and resolved.is_file():
            return resolved
    raise TrackingNotFoundError("Fichier de lot introuvable.")


# --------------------------------------------------------------------------- variantes IA (option explicite)


def _check_ai_engine(privacy_state: Any, engine: str, consent: bool, consent_message: str) -> str:
    """Moteur d'IA autorisé : verrou « local uniquement » (403) et confirmation explicite si distant."""
    from web.services.conception_service import AI_ENGINES, AI_REMOTE_ENGINES

    eng = str(engine or "").strip().lower()
    if eng not in AI_ENGINES:
        raise TrackingError("Moteur d'IA inconnu.")
    if eng in AI_REMOTE_ENGINES:
        if privacy_state is not None and privacy_state.local_only:
            raise TrackingForbiddenError(
                "Mode « local uniquement » actif : moteur d'IA distant refusé (RGPD). Utilisez Ollama local."
            )
        if not consent:
            raise TrackingError(consent_message)
    return eng


def check_ai_variant_request(
    base_dir: Path,
    privacy_state: Any,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    qid: str,
    count: int = 2,
    engine: str = "ollama",
    consent: bool = False,
) -> dict[str, Any]:
    """Contrôles synchrones avant génération IA : moteur, verrou local, confirmation RGPD, question."""
    eng = _check_ai_engine(
        privacy_state,
        engine,
        consent,
        "Confirmation requise : l'énoncé de la question sera envoyé à un service d'IA en ligne "
        "(aucune donnée d'élève).",
    )
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= AI_VARIANT_MAX:
        raise TrackingError(f"Nombre de variantes invalide (1 à {AI_VARIANT_MAX}).")
    clean_qid = (qid or "").strip()
    if not _QID_RE.fullmatch(clean_qid):
        raise TrackingError("Question invalide.")
    ctx = _scope_data(base_dir, classe, subject, eval_name)
    raw = ctx["raw"]
    from core.short_mosaic_helpers import normalize_skill_id

    norm = normalize_skill_id(clean_qid) or clean_qid
    if norm not in set(raw.get("seen_qids") or []):
        raise TrackingNotFoundError("Question inconnue pour cette évaluation.")
    skill = next((sk for sk in raw.get("skills", []) if norm in {normalize_skill_id(q) for q in sk.get("qids") or []}), None)
    return {
        "engine": eng,
        "qid": clean_qid,
        "count": count,
        "eval_dir": str(ctx["eval_dir"]),
        "available": [ev["name"] for ev in reversed(raw.get("available_evaluations") or [])],
        "classe": ctx["classe"],
        # Statistiques agrégées de classe uniquement (aucun nom ni identifiant d'élève)
        "stats": {"rate": skill["rate"], "attempts": skill["attempts"], "skill_label": skill.get("label", "")}
        if skill
        else {},
        "skill_id": skill["skill_id"] if skill else "",
    }


def _eval_dir_with_question(base_dir: Path, classe: str, names: list[str], qid: str) -> Path | None:
    """Premier dossier d'évaluation (le plus récent d'abord) dont ``source.tex`` contient ``qid``."""
    root = _evals_root(base_dir)
    from core.short_mosaic_helpers import normalize_skill_id

    base_qid = normalize_skill_id(qid) or qid
    for name in names:
        cand = (root / classe / name).resolve()
        if not cand.is_relative_to(root):
            continue
        src = cand / "source.tex"
        try:
            text = src.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if f"{{{qid}}}" in text or f"{{{base_qid}}}" in text or f"{{{base_qid}-A}}" in text:
            return cand
    return None


def run_ai_variant_job(
    reporter: Any,
    base_dir: Path,
    privacy_state: Any,
    request: dict[str, Any],
    answer_format: str | None = None,
) -> dict[str, Any]:
    """Tâche de fond : génère des variantes IA d'une question ratée et les enregistre (sans donnée élève)."""
    import uuid
    from datetime import datetime

    from core import ai_service
    from core import remediation_groups as rg
    from core.latex_engine import latex_to_plain_display
    from web.services.conception_service import AI_REMOTE_ENGINES

    eng = request["engine"]
    source_dir = _eval_dir_with_question(base_dir, request["classe"], request["available"], request["qid"])
    if source_dir is None:
        raise TrackingNotFoundError("Énoncé de la question introuvable (source.tex absent).")
    reporter.update(5, "Préparation de la demande (énoncé seul, sans donnée élève)…")
    if eng in AI_REMOTE_ENGINES and privacy_state is not None:
        try:
            privacy_state.record_call(eng, "Suivi · variantes de remédiation")
        except RuntimeError as exc:
            raise TrackingForbiddenError(str(exc)) from exc
    reporter.update(20, "Génération IA en cours…")
    try:
        result = ai_service.generate_similar_questions(
            str(Path(base_dir).resolve()),
            str(source_dir),
            request["qid"],
            count=request["count"],
            engine=eng,
            question_format=answer_format,
            stats=request.get("stats") or None,
            on_status_callback=lambda message: reporter.log(str(message)),
        )
    except ValueError as exc:
        raise TrackingError(str(exc)) from exc
    except Exception as exc:  # moteur indisponible, quota, délai…
        logger.warning("[Suivi web] Variantes IA impossibles : %s", exc)
        first_line = (str(exc).strip().splitlines() or [""])[0][:200]
        raise TrackingGenerationError(f"Échec de la génération IA. {first_line}".strip()) from exc
    reporter.update(90, "Enregistrement des variantes…")
    now = datetime.now().isoformat(timespec="seconds")
    stored = []
    for card in result.get("cards") or []:
        preview = re.sub(r"\s+", " ", str(latex_to_plain_display(card.get("statement", "")))).strip()[:200]
        stored.append(
            {
                "id": f"v-{uuid.uuid4().hex[:10]}",
                "source_qid": result.get("source_qid") or request["qid"],
                "skill_id": request.get("skill_id", ""),
                "latex": card.get("raw_latex", ""),
                "preview": preview,
                "valid": bool(card.get("valid")),
                "error": card.get("error") or "",
                "engine": str(result.get("engine") or eng)[:80],
                "format": result.get("format") or "",
                "created_at": now,
            }
        )
    if stored:
        rg.append_ai_variants(request["eval_dir"], stored)
    return {
        "engine": str(result.get("engine") or eng)[:80],
        "variants": [
            {k: v[k] for k in ("id", "source_qid", "skill_id", "preview", "valid", "error")} for v in stored
        ],
    }


# --------------------------------------------------------------------------- fiches 100 % IA (option explicite)

LOT_SOURCES = frozenset({"bank", "ai"})
AI_SHEET_MAX = 12
AI_SHEET_MAX_QUESTIONS = 8
_BANK_THEME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,59}$")
_VARIANT_ID_RE = re.compile(r"^[a-z0-9-]{1,64}$")


class _ScaledReporter:
    """Projette la progression d'une sous-étape sur ``[start, start + span]`` du reporter parent."""

    def __init__(self, inner: Any, start: float, span: float) -> None:
        self._inner, self._start, self._span = inner, start, span

    def update(self, pct: float, message: str = "", **data: Any) -> None:
        self._inner.update(self._start + self._span * max(0.0, min(100.0, float(pct))) / 100.0, message)

    def log(self, line: str, level: str = "info") -> None:
        self._inner.log(line, level)

    def cancelled(self) -> bool:
        return bool(self._inner.cancelled())


def _ai_group_context(raw: dict[str, Any], group: dict[str, Any]) -> dict[str, Any]:
    """Contexte pédagogique **agrégé** d'un groupe pour l'IA (aucun nom ni identifiant d'élève).

    Compétences (intitulé, taux classe, taux moyen du groupe) et questions ratées par le groupe,
    classées par fréquence (identifiants de questions uniquement, résolus en énoncés dans la tâche)."""
    from core.short_mosaic_helpers import normalize_skill_id

    by_id = {sk["skill_id"]: sk for sk in raw.get("skills", [])}
    rates = raw.get("student_rates") or {}
    student_qids = raw.get("student_qids") or {}
    members = list(group.get("student_ids") or [])
    skills = []
    qid_skill: dict[str, str] = {}
    for sid in group.get("skill_ids") or []:
        sk = by_id.get(sid)
        if sk is None:
            continue
        vals = [rates.get(m, {}).get(sid) for m in members]
        vals = [v for v in vals if isinstance(v, int | float)]
        label = sk.get("label") or sid
        skills.append(
            {
                "skill_id": sid,
                "label": label,
                "class_rate": sk.get("rate"),
                "group_rate": round(sum(vals) / len(vals), 1) if vals else None,
            }
        )
        for q in sk.get("qids") or []:
            qid_skill.setdefault(normalize_skill_id(str(q)) or str(q), label)
    counts: dict[str, int] = {}
    for m in members:
        for q in (student_qids.get(m) or {}).get("missed") or []:
            norm = normalize_skill_id(str(q)) or str(q)
            if norm in qid_skill:
                counts[norm] = counts.get(norm, 0) + 1
    ranked = sorted(counts, key=lambda q: (-counts[q], q))
    if not ranked and group.get("kind") != "deepening":
        # Groupe sans réponse propre (ex. absents) : questions ratées par la classe sur ces compétences
        for sid in group.get("skill_ids") or []:
            for q in (by_id.get(sid) or {}).get("missed_qids") or []:
                if q not in ranked:
                    ranked.append(q)
    return {
        "kind": group.get("kind") or "custom",
        "skills": skills,
        "missed_qids": ranked[:AI_SHEET_MAX_QUESTIONS],
        "qid_skill": {q: qid_skill.get(q, "") for q in ranked[:AI_SHEET_MAX_QUESTIONS]},
    }


def check_ai_sheet_request(
    base_dir: Path,
    privacy_state: Any,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    nb_questions: int = 6,
    answer_format: str = "short",
    group_ids: list[str] | None = None,
    engine: str = "ollama",
    consent: bool = False,
    include_memo: bool = True,
) -> dict[str, Any]:
    """Contrôles synchrones d'une fiche 100 % IA (un groupe ou tout le lot) et plan de génération.

    Garde RGPD : verrou « local uniquement » (403) et confirmation explicite pour un moteur en ligne."""
    eng = _check_ai_engine(
        privacy_state,
        engine,
        consent,
        "Confirmation requise : niveau, matière, compétences, énoncés des questions ratées et taux agrégés "
        "seront envoyés à un service d'IA en ligne (aucune donnée d'élève).",
    )
    if isinstance(nb_questions, bool) or not isinstance(nb_questions, int) or not 1 <= nb_questions <= AI_SHEET_MAX:
        raise TrackingError(f"Nombre d'exercices IA invalide (1 à {AI_SHEET_MAX}).")
    if answer_format not in ANSWER_FORMATS:
        raise TrackingError("Format de réponse invalide.")
    ctx = _scope_data(base_dir, classe, subject, eval_name)
    plan, groups = _build_lot_plan(base_dir, ctx, nb_questions, answer_format, group_ids)
    by_id = {g["id"]: g for g in groups}
    plan["groups"] = [g for g in plan["groups"] if g["skills"]]
    if not plan["groups"]:
        raise TrackingError("Aucun groupe avec des compétences à travailler : la fiche IA a besoin de compétences.")
    raw = ctx["raw"]
    plan.update(
        {
            "source": "ai",
            "engine": eng,
            "include_memo": bool(include_memo),
            "storage_scope": ctx["storage_scope"],
            "available": [ev["name"] for ev in reversed(raw.get("available_evaluations") or [])],
            "ai_context": {g["id"]: _ai_group_context(raw, by_id[g["id"]]) for g in plan["groups"]},
        }
    )
    return plan


def _missed_questions_payload(base_dir: Path, plan: dict[str, Any], ai_ctx: dict[str, Any], cache: dict[str, Any]):
    """Énoncés (LaTeX) et réponses des questions ratées, + code des snippets cités (contenu pédagogique)."""
    from core import ai_service

    questions = []
    snippets: list[tuple[str, str]] = []
    for qid in ai_ctx.get("missed_qids") or []:
        if qid not in cache:
            cache[qid] = None
            src = _eval_dir_with_question(base_dir, plan["classe"], plan["available"], qid)
            if src is not None:
                try:
                    _data, q = ai_service._find_evaluation_question(str(src), qid)
                except (OSError, ValueError) as exc:
                    logger.info("[Suivi web] Énoncé illisible pour %s : %s", qid, exc)
                    q = None
                if q:
                    cache[qid] = {
                        "statement_tex": q.get("statement_tex") or "",
                        "correct_choices": list(q.get("correct_choices") or q.get("expected_answers") or []),
                        "wrong_choices": list(q.get("wrong_choices") or []),
                    }
        q = cache[qid]
        if q:
            questions.append({**q, "skill_label": (ai_ctx.get("qid_skill") or {}).get(qid, "")})
            for sn in ai_service._snippet_sources(plan["base_dir"], q["statement_tex"]):
                if sn not in snippets:
                    snippets.append(sn)
    return questions, snippets[:3]


def run_ai_sheet_job(reporter: Any, base_dir: Path, privacy_state: Any, plan: dict[str, Any]) -> dict[str, Any]:
    """Tâche de fond : conçoit par IA chaque fiche de groupe, valide chaque exercice puis compile le lot.

    Aucune question n'est piochée dans la banque. Les exercices sont enregistrés comme variantes IA
    (aperçu, affectation, sauvegarde en banque) et la fiche est tracée dans ``ai_sheets.json``."""
    import uuid
    from datetime import datetime

    from core import ai_service
    from core import remediation_groups as rg
    from core.latex_engine import latex_to_plain_display
    from core.remediation_generator import generate_remediation_lot
    from web.services.conception_service import AI_REMOTE_ENGINES

    eng = plan["engine"]
    groups = plan["groups"]
    total = len(groups)
    cache: dict[str, Any] = {}
    now = datetime.now().isoformat(timespec="seconds")
    exercises: dict[str, list[dict[str, Any]]] = {}
    sheets: dict[str, dict[str, Any]] = {}
    ai_errors: dict[str, str] = {}
    engine_info = eng
    from concurrent.futures import ThreadPoolExecutor

    prepared: list[tuple[int, dict[str, Any], list[dict[str, Any]], dict[str, str]]] = []
    for index, grp in enumerate(groups):
        if reporter.cancelled():
            raise TrackingGenerationError("Génération annulée.")
        ai_ctx = plan["ai_context"][grp["id"]]
        questions, snippets = _missed_questions_payload(base_dir, plan, ai_ctx, cache)
        if eng in AI_REMOTE_ENGINES and privacy_state is not None:
            try:
                privacy_state.record_call(eng, "Suivi · fiche de remédiation 100 % IA")
            except RuntimeError as exc:
                raise TrackingForbiddenError(str(exc)) from exc
        prepared.append((index, grp, questions, snippets))

    def _run_group(item: tuple[int, dict[str, Any], list[dict[str, Any]], dict[str, str]]) -> tuple[dict[str, Any] | None, Exception | None]:
        _idx, grp_item, questions, snippets = item
        ai_ctx = plan["ai_context"][grp_item["id"]]
        try:
            res = ai_service.generate_full_remediation_sheet(
                plan["base_dir"],
                plan["level"],
                plan["subject"],
                ai_ctx["skills"],
                missed_questions=questions,
                count=plan["nb_questions"],
                engine=eng,
                question_format=plan["answer_format"],
                group_kind=ai_ctx["kind"],
                include_memo=plan["include_memo"],
                snippets=snippets,
                on_status_callback=lambda message: reporter.log(str(message)),
            )
            return res, None
        except Exception as exc:
            return None, exc

    if len(prepared) > 1 and eng != "ollama":
        reporter.update(5, f"Conception IA en parallèle ({len(prepared)} groupes)…")
        with ThreadPoolExecutor(max_workers=min(3, len(prepared))) as pool:
            outcomes = list(pool.map(_run_group, prepared))
    else:
        outcomes = []
        for item in prepared:
            if reporter.cancelled():
                raise TrackingGenerationError("Génération annulée.")
            idx, grp_item, _q, _s = item
            reporter.update(3 + 57 * idx / total, f"Conception IA « {grp_item['name']} » ({idx + 1}/{total})…")
            outcomes.append(_run_group(item))

    for (_index, grp, _q, _s), (result, exc) in zip(prepared, outcomes, strict=True):
        if exc is not None:
            if isinstance(exc, ValueError):
                raise TrackingError(str(exc)) from exc
            logger.warning("[Suivi web] Fiche IA impossible (%s) : %s", grp["id"], exc)
            ai_errors[grp["id"]] = "Échec IA : " + ((str(exc).strip().splitlines() or [""])[0][:180])
            grp.update({"ai_only": True, "extra_blocks": [], "memo": ""})
            continue
        assert result is not None
        engine_info = str(result.get("engine") or eng)[:80]
        sheet_id = f"s-{uuid.uuid4().hex[:10]}"
        stored = []
        for card in result.get("cards") or []:
            preview = re.sub(r"\s+", " ", str(latex_to_plain_display(card.get("statement", "")))).strip()[:200]
            stored.append(
                {
                    "id": f"v-{uuid.uuid4().hex[:10]}",
                    "source_qid": "",
                    "origin": "sheet",
                    "sheet_id": sheet_id,
                    "group_id": grp["id"],
                    "skill_id": "",
                    "latex": card.get("raw_latex", ""),
                    "preview": preview,
                    "valid": bool(card.get("valid")),
                    "error": card.get("error") or "",
                    "engine": engine_info,
                    "format": result.get("format") or plan["answer_format"],
                    "created_at": now,
                }
            )
        if stored:
            rg.append_ai_variants(plan["eval_dir"], stored)
        valid = [v for v in stored if v["valid"]]
        if not stored:
            ai_errors[grp["id"]] = "L'IA n'a renvoyé aucun exercice exploitable."
        elif not valid:
            ai_errors[grp["id"]] = "Aucun exercice IA n'a passé la validation LaTeX."
        grp.update({"ai_only": True, "extra_blocks": [v["latex"] for v in valid], "memo": result.get("memo") or ""})
        exercises[grp["id"]] = [
            {k: v[k] for k in ("id", "preview", "valid", "error")} for v in stored
        ]
        sheets[grp["id"]] = {
            "id": sheet_id,
            "scope": plan["storage_scope"],
            "group_id": grp["id"],
            "group_name": grp["name"],
            "skill_ids": [sk["skill_id"] for sk in grp["skills"]],
            "variant_ids": [v["id"] for v in stored],
            "valid_count": len(valid),
            "memo": result.get("memo") or "",
            "engine": engine_info,
            "format": result.get("format") or plan["answer_format"],
            "created_at": now,
        }

    reporter.update(60, "Compilation des fiches IA…")
    manifest = None
    try:
        manifest = generate_remediation_lot(
            plan["base_dir"],
            plan["eval_dir"],
            plan["classe"],
            plan["subject"],
            plan["groups"],
            nb_questions=plan["nb_questions"],
            answer_format=plan["answer_format"],
            level=plan["level"],
            exclude_qids=plan["exclude_qids"],
            scope_label=plan["scope_label"],
            reporter=_ScaledReporter(reporter, 60, 40),
        )
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("[Suivi web] Lot de fiches IA impossible : %s", exc)
        details = "; ".join(dict.fromkeys(ai_errors.values())) or (str(exc).strip().splitlines() or [""])[0][:200]
        raise TrackingGenerationError(f"Échec de la fiche 100 % IA. {details}".strip()) from exc
    finally:
        if sheets:
            lot_files = {g.get("id"): g for g in (manifest or {}).get("groups", [])}
            for gid, sheet in sheets.items():
                files = (lot_files.get(gid) or {}).get("files") or {}
                if manifest and files:
                    sheet.update({"lot_id": manifest["lot_id"], "files": files})
            rg.append_ai_sheets(plan["eval_dir"], list(sheets.values()))

    out = _lot_result(plan["classe"], manifest)
    out["source"] = "ai"
    out["engine"] = engine_info
    for g in out["groups"]:
        g["exercises"] = exercises.get(g["id"], [])
        if g["id"] in ai_errors and not g["fiche_url"]:
            g["warning"] = ai_errors[g["id"]]
    return out


def _ai_sheet_summary(classe: str, sheet: dict[str, Any]) -> dict[str, Any]:
    from urllib.parse import quote

    files = sheet.get("files") or {}
    lot_id = str(sheet.get("lot_id") or "")
    base_url = f"/api/suivi/classes/{quote(classe, safe='')}/remediation/lots/{lot_id}"
    ok = bool(lot_id) and _LOT_ID_RE.fullmatch(lot_id) is not None
    return {
        "id": sheet.get("id"),
        "created_at": sheet.get("created_at", ""),
        "engine": sheet.get("engine", ""),
        "count": len(sheet.get("variant_ids") or []),
        "valid_count": int(sheet.get("valid_count") or 0),
        "has_memo": bool(sheet.get("memo")),
        "fiche_url": f"{base_url}/{files['fiche']}" if ok and files.get("fiche") else "",
        "corrige_url": f"{base_url}/{files['corrige']}" if ok and files.get("corrige") else "",
    }


def _rewrite_variant_for_bank(latex: str, theme: str, qid: str) -> str:
    """Bloc de variante IA réécrit pour la banque : groupe ``\\element{theme}`` et nouvel identifiant."""
    block = latex.strip()
    block = re.sub(r"^\\element\s*\{[^{}]*\}", lambda _m: f"\\element{{{theme}}}", block, count=1)
    return re.sub(
        r"\\begin\{(question(?:mult)?)\}\{[^}]*\}",
        lambda m: f"\\begin{{{m.group(1)}}}{{{qid}}}",
        block,
        count=1,
    )


def save_ai_variant_to_bank(
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    variant_id: str,
    theme: str,
) -> dict[str, Any]:
    """Enregistre un exercice IA validé dans la banque (``<niveau>/<matière>/<thème>.tex``)."""
    import json
    import uuid

    from core import remediation_groups as rg
    from web.services.conception_service import ConceptionError, save_generated_question

    vid = (variant_id or "").strip()
    if not _VARIANT_ID_RE.fullmatch(vid):
        raise TrackingError("Exercice IA invalide.")
    clean_theme = (theme or "").strip().lower()
    if not _BANK_THEME_RE.fullmatch(clean_theme):
        raise TrackingError("Thème invalide (minuscules, chiffres et tirets, sans underscore).")
    ctx = _scope_data(base_dir, classe, subject, eval_name)
    variant = next((v for v in rg.load_ai_variants(ctx["eval_dir"]) if str(v.get("id")) == vid), None)
    if variant is None:
        raise TrackingNotFoundError("Exercice IA introuvable.")
    if not variant.get("valid") or not isinstance(variant.get("latex"), str):
        raise TrackingError("Seul un exercice dont le LaTeX est valide peut être enregistré dans la banque.")
    if variant.get("saved_qid"):
        raise TrackingError(f"Exercice déjà enregistré dans la banque ({variant['saved_qid']}).")
    try:
        meta = json.loads((Path(ctx["eval_dir"]) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    level = str(ctx["raw"].get("level") or meta.get("level") or "")
    subj = str(ctx["subject"] or meta.get("subject") or "")
    if not level or not subj:
        raise TrackingError("Niveau ou matière de l'évaluation inconnus : impossible de choisir le dossier de banque.")
    qid = f"{clean_theme}-ia-{uuid.uuid4().hex[:6]}"
    block = _rewrite_variant_for_bank(variant["latex"], clean_theme, qid)
    try:
        saved = save_generated_question(Path(base_dir), level, subj, clean_theme, block)
    except ConceptionError as exc:
        raise TrackingError(str(exc)) from exc
    rg.update_ai_variant(ctx["eval_dir"], vid, saved_qid=saved["id"], saved_theme=clean_theme)
    return {"ok": True, "qid": saved["id"], "theme": clean_theme, "level": level, "subject": subj,
            "created": bool(saved.get("created"))}


def get_remediation_elea_defaults(
    base_dir: Path,
    classe: str,
    subject: str | None = None,
    eval_name: str | None = None,
) -> dict[str, Any]:
    """Valeurs par défaut pour la diffusion d'un lot de remédiation sur Éléa."""
    import json

    from core import config
    from web.services.correction_service import validate_elea_url

    ctx = _scope_data(base_dir, classe, subject, eval_name)
    try:
        meta = json.loads((Path(ctx["eval_dir"]) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    saved_url = str(meta.get("elea_url") or "").strip()
    default_url = saved_url or str(config.get("integrations", "elea_url", "") or "").strip()
    url_kind = None
    if default_url:
        try:
            url_kind = validate_elea_url(default_url)["kind"]
        except ValueError:
            url_kind = None
    scope_label = ctx["scope"] or "Entraînement"
    return {
        "default_url": default_url,
        "url_kind": url_kind,
        "suggested_title": f"Entraînement — {ctx['classe']} ({scope_label})"[:120],
    }


def _remediation_student_assignments(
    ctx: dict[str, Any],
    lot_dir: Path,
    manifest: dict[str, Any],
) -> list[dict[str, str]]:
    """Associe chaque élève des groupes à la fiche PDF de son groupe dans ``lot_dir``."""
    from core.grader import read_csv_rows
    from core.roster import read_roster

    groups, _customized = _current_groups(ctx)
    pdf_by_gid: dict[str, dict[str, Path]] = {}
    for g in manifest.get("groups") or []:
        gid = str(g.get("id") or "")
        files = g.get("files") or {}
        fname = str(files.get("fiche") or "")
        if gid and fname:
            pdf = (lot_dir / fname).resolve()
            if pdf.parent == lot_dir.resolve() and pdf.is_file():
                entry_files: dict[str, Path] = {"fiche": pdf}
                cname = str(files.get("corrige") or "")
                if cname:
                    cpdf = (lot_dir / cname).resolve()
                    if cpdf.parent == lot_dir.resolve() and cpdf.is_file():
                        entry_files["corrige"] = cpdf
                pdf_by_gid[gid] = entry_files

    roster = ctx["raw"].get("roster") or {}
    emails: dict[str, str] = {}
    students_csv = Path(ctx["eval_dir"]) / "students.csv"
    if students_csv.is_file():
        try:
            r_rows = read_roster(str(students_csv), sort=False, format_names=False, keep_raw_ids=True)
            _sep, raw_rows = read_csv_rows(str(students_csv))
            if raw_rows:
                hdr = [str(c).strip().lower() for c in raw_rows[0]]
                email_col = next((i for i, h in enumerate(hdr) if h in ("email", "courriel", "mail")), -1)
                if email_col >= 0:
                    for idx, st in enumerate(r_rows, start=1):
                        sid = str(st.get("id") or "").strip()
                        if sid and idx < len(raw_rows) and email_col < len(raw_rows[idx]):
                            emails[sid] = str(raw_rows[idx][email_col] or "").strip().lower()
        except Exception:
            pass

    assignments: list[dict[str, str]] = []
    for grp in groups:
        grp_files = pdf_by_gid.get(str(grp.get("id") or ""))
        if not grp_files:
            continue
        for sid in grp.get("student_ids") or []:
            display = str(roster.get(sid) or "").strip()
            if not display:
                continue
            assignments.append(
                {
                    "nom": display,
                    "prenom": "",
                    "email": emails.get(sid, ""),
                    "pdf_path": str(grp_files["fiche"]),
                    "corrige_path": str(grp_files["corrige"]) if "corrige" in grp_files else "",
                }
            )
    return assignments


def run_remediation_elea_sync_job(
    reporter: Any,
    base_dir: Path,
    classe: str,
    subject: str | None,
    eval_name: str | None,
    lot_id: str,
    target_url: str,
    create_title: str = "",
    section: str = "",
    include_corrige: bool = True,
) -> dict[str, Any]:
    """Diffuse un lot de fiches d'entraînement vers un devoir Éléa (ZIP ciblé par élève, sans notes)."""
    import json

    from core.elea_client import sync_to_elea
    from core.remediation_generator import build_remediation_elea_zip
    from web.services.correction_service import _save_meta_elea_url, validate_elea_url

    lid = (lot_id or "").strip()
    if not _LOT_ID_RE.fullmatch(lid):
        raise TrackingError("Identifiant de lot invalide.")
    try:
        info = validate_elea_url(target_url)
    except ValueError as exc:
        raise TrackingError(str(exc)) from exc
    if info["kind"] in ("course", "section") and not (create_title or "").strip():
        raise TrackingError("Indiquez un titre de devoir à créer sur Éléa.")

    ctx = _scope_data(base_dir, classe, subject, eval_name)
    rem_root = (Path(ctx["eval_dir"]) / "exports" / "remediation").resolve()
    lot_dir = (rem_root / lid).resolve()
    if lot_dir.parent != rem_root or not lot_dir.is_dir():
        raise TrackingNotFoundError("Lot d'entraînement introuvable.")
    manifest_path = lot_dir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrackingNotFoundError("Manifeste du lot introuvable.") from exc

    assignments = _remediation_student_assignments(ctx, lot_dir, manifest)
    if not assignments:
        raise TrackingError("Aucune fiche élève exploitable dans ce lot pour Éléa.")

    _save_meta_elea_url(Path(ctx["eval_dir"]), target_url.strip())
    profile_dir = str(Path(base_dir).resolve() / "data" / "elea_chrome_profile")
    out_dir = str(lot_dir / "elea_export")

    def _status(msg: str) -> None:
        if reporter is not None:
            reporter.log(str(msg))

    if reporter is not None:
        reporter.update(10, "Connexion à Éléa…")

    def _build_bundle(downloaded_csv: str, _out_csv: str, out_zip: str) -> dict[str, Any]:
        if reporter is not None:
            reporter.update(55, "Préparation du ZIP ciblé par élève…")
        return build_remediation_elea_zip(
            downloaded_csv,
            assignments,
            out_zip,
            include_corrige=bool(include_corrige),
        )

    res = sync_to_elea(
        target_url.strip(),
        profile_dir,
        out_dir,
        _build_bundle,
        create_title=(create_title or "").strip() or None,
        section=(section or "").strip() or None,
        max_grade=0.0,
        upload_grades=False,
        status_cb=_status,
    )
    bundle = res.get("bundle") or {}
    if reporter is not None:
        reporter.update(100, "Diffusion Éléa terminée.")
    return {
        "assign_url": res.get("assign_url") or target_url.strip(),
        "elea_total": int(bundle.get("elea_total") or 0),
        "matched_count": int(bundle.get("matched_count") or 0),
        "pdfs_added": int(bundle.get("pdfs_added") or 0),
        "zip_summary": res.get("zip_summary") or "",
    }
