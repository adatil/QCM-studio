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
