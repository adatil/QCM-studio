#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Orchestration de la correction, indépendante de l'interface (aucune dépendance graphique).

Enchaînement : lecture optique (OMR) → restauration des décisions déjà validées →
association des noms (100 % locale) → pré-correction IA des réponses courtes →
notation + copies annotées → persistance des décisions → statistiques → export Pronote.

L'interface fournit des callbacks :
  - on_status(message: str)                  : texte d'état à afficher ;
  - on_ai_progress(index, total, qid)        : progression de la pré-correction IA.
Ils sont appelés depuis le thread de travail : l'interface doit les relayer vers
son thread principal (ex. widget.after(0, ...)).
"""

import json
import logging
import os
import threading
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

from core import session_store
from core.grader import Grader
from core.latex_engine import latex_to_plain_display
from core.name_recognizer import (
    associate_copies,
    load_handwriting_bank,
    load_name_aliases,
    save_handwriting_sample,
)
from core.omr_engine import OMREngine, merge_incremental_scan_results
from core.short_answer_grader import grade_evaluation_short_answers
from core.short_mosaic_helpers import get_short_answer_points

# Moteur de reconnaissance des noms : RGPD, strictement local (jamais de LLM en ligne)
NAME_AI_ENGINE = ("ollama", "glm-ocr")
# Seuil de confiance pour enrichir la banque d'écritures manuscrites
HANDWRITING_SAMPLE_MIN_CONFIDENCE = 90.0

# Verrous partagés (interface + pipeline) pour les fichiers JSON fusionnés
_NAME_ASSOC_LOCK = threading.Lock()
_SHORT_GRADES_LOCK = threading.Lock()


class NoCopiesDetected(Exception):
    """Aucune copie exploitable dans le scan (QR-codes ou mires introuvables)."""


def _noop(*_args, **_kwargs):
    return None


@dataclass
class CorrectionContext:
    """Paramètres d'une correction (lus dans le thread de l'interface, puis figés)."""

    base_dir: str
    layout_csv: str
    active_eval: dict = None
    paper_format: str = "A4"
    scoring_mode: str = "mz1"
    grade_scale: float = None
    short_ai_choice: tuple = ("manual", "")
    use_name_ai: bool = False
    class_name: str = None
    on_status: object = field(default=_noop, repr=False)
    on_ai_progress: object = field(default=_noop, repr=False)

    @property
    def active_paths(self):
        return dict(self.active_eval["paths"]) if self.active_eval else None


# ---------------------------------------------------------------------------
# Barème / clé de correction
# ---------------------------------------------------------------------------
def heal_answer_key_display(answer_key):
    """Recalcule expected_display si un ancien answer_key.json contient des artefacts LaTeX."""
    if not isinstance(answer_key, dict):
        return answer_key
    for entry in answer_key.values():
        if not isinstance(entry, dict):
            continue
        raw_disp = (entry.get("expected_display") or "").strip()
        raw_latex = (entry.get("expected_latex") or "").strip()
        if raw_latex and (not raw_disp or "\\" in raw_disp):
            entry["expected_display"] = latex_to_plain_display(raw_latex)
    return answer_key


def load_answer_key(base_dir, active_eval):
    ak_path = None
    if active_eval and "answer_key" in active_eval.get("paths", {}):
        ak_path = active_eval["paths"]["answer_key"]
    elif base_dir and os.path.exists(os.path.join(base_dir, "answer_key.json")):
        ak_path = os.path.join(base_dir, "answer_key.json")
    if ak_path and os.path.exists(ak_path):
        try:
            with open(ak_path, encoding="utf-8") as f:
                return heal_answer_key_display(json.load(f))
        except Exception as exc:
            logger.warning("[Correction] answer_key.json illisible (%s) : %s", ak_path, exc)
    return {}


# ---------------------------------------------------------------------------
# Décisions des réponses courtes (short_answers_grades.json)
# ---------------------------------------------------------------------------
def load_saved_short_grades(active_eval):
    if active_eval and "short_grades" in active_eval.get("paths", {}):
        sg_path = active_eval["paths"]["short_grades"]
        if os.path.exists(sg_path):
            try:
                with open(sg_path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.warning("[Correction] %s illisible : %s", sg_path, exc)
    return {}


def apply_saved_short_grades(scan_results, saved_short):
    """Réapplique les décisions VALIDATED enregistrées. Retourne le nombre restauré."""
    restored = 0
    if not saved_short:
        return restored
    for copy_id, copy_data in scan_results.items():
        c_saved = saved_short.get(str(copy_id), {})
        for sa in copy_data.get("short_answers", []):
            entry = c_saved.get(sa["qid"])
            if entry and entry.get("status") == "VALIDATED":
                sa["status"] = "VALIDATED"
                sa["is_correct"] = bool(entry.get("is_correct", False))
                if "points" in entry and entry["points"] is not None:
                    sa["points"] = float(entry["points"])
                else:
                    sa["points"] = 1.0 if sa["is_correct"] else 0.0
                sa["ai_latex"] = entry.get("ai_latex", "")
                sa["confidence"] = entry.get("confidence", 100.0)
                sa["reason"] = entry.get("reason", "")
                restored += 1
    return restored


def _atomic_json_dump(path, data):
    tmp_path = path + ".tmp"
    try:
        parent_dir = os.path.dirname(path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def save_short_grades(sg_path, scan_results):
    """Fusionne atomiquement les décisions des réponses courtes dans sg_path."""
    if not sg_path or not scan_results:
        return
    payload = {}
    for copy_id, copy_data in scan_results.items():
        short_list = [
            sa for sa in copy_data.get("short_answers", [])
            if str(sa.get("qid") or "").strip().upper() != "NAMEFIELD"
        ]
        if not short_list:
            continue
        payload[str(copy_id)] = {
            sa["qid"]: {
                "status": sa.get("status", "PENDING"),
                "is_correct": bool(sa.get("is_correct", False)),
                "points": get_short_answer_points(sa),
                "ai_latex": sa.get("ai_latex", ""),
                "confidence": sa.get("confidence", 0.0),
                "reason": sa.get("reason", ""),
            }
            for sa in short_list
        }
    if not payload:
        return

    with _SHORT_GRADES_LOCK:
        try:
            merged = {}
            if os.path.exists(sg_path):
                try:
                    with open(sg_path, encoding="utf-8") as f:
                        existing = json.load(f)
                    if isinstance(existing, dict):
                        merged = existing
                except Exception as exc:
                    logger.warning("Avertissement lecture %s avant fusion : %s", sg_path, exc)
            for copy_key, q_map in payload.items():
                if isinstance(merged.get(copy_key), dict):
                    merged[copy_key].pop("NAMEFIELD", None)
                    merged[copy_key].update(q_map)
                else:
                    merged[copy_key] = q_map
            _atomic_json_dump(sg_path, merged)
        except Exception as exc:
            logger.error("Erreur sauvegarde short_answers_grades.json (%s) : %s", sg_path, exc)


# ---------------------------------------------------------------------------
# Associations copies ↔ noms (name_associations.json)
# ---------------------------------------------------------------------------
def _is_real_student_id(sid):
    return bool(sid) and sid.upper() != "UNMATCHED" and not sid.upper().startswith("ANON")


def name_associations_path(paths):
    if not paths:
        return None
    if paths.get("name_associations"):
        return paths["name_associations"]
    if paths.get("dir"):
        return os.path.join(paths["dir"], "name_associations.json")
    return None


def load_saved_name_associations(assoc_path, session_eval_dir=None):
    """name_associations.json, avec repli sur la session (sans charger les images)."""
    if assoc_path and os.path.exists(assoc_path):
        try:
            with open(assoc_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception as exc:
            logger.warning("[Noms] Avertissement lecture %s : %s", assoc_path, exc)

    if session_store.has_session(session_eval_dir):
        try:
            payload, _src = session_store.load_session(session_eval_dir, with_blobs=False)
            if isinstance(payload, dict) and isinstance(payload.get("scan_results"), dict):
                recovered = {}
                for copy_id, cdata in payload["scan_results"].items():
                    sid = str(cdata.get("student_id") or "").strip()
                    assoc = cdata.get("association") or {}
                    st = assoc.get("status", "")
                    if _is_real_student_id(sid) and st != "QR":
                        recovered[str(copy_id)] = {
                            "student_id": sid,
                            "status": st or "MANUAL",
                            "ocr_text": assoc.get("ocr_text", ""),
                            "confidence": assoc.get("confidence", 100.0),
                        }
                if recovered:
                    return recovered
        except Exception as exc:
            logger.warning("[Noms] Repli session impossible : %s", exc)
    return {}


def save_name_associations(assoc_path, scan_results):
    """Fusionne atomiquement les associations copies ↔ noms dans assoc_path."""
    if not assoc_path or not scan_results:
        return
    with _NAME_ASSOC_LOCK:
        try:
            merged = {}
            if os.path.exists(assoc_path):
                try:
                    with open(assoc_path, encoding="utf-8") as f:
                        existing = json.load(f)
                    if isinstance(existing, dict):
                        merged = existing
                except Exception as exc:
                    logger.warning("[Noms] Lecture %s avant fusion impossible : %s", assoc_path, exc)

            changed = False
            for copy_id, cdata in scan_results.items():
                key = str(copy_id)
                sid = str(cdata.get("student_id") or "").strip()
                assoc = cdata.get("association") or {}
                st = assoc.get("status", "")
                if st == "QR":
                    continue
                if _is_real_student_id(sid):
                    merged[key] = {
                        "student_id": sid,
                        "status": st or "MANUAL",
                        "ocr_text": assoc.get("ocr_text", ""),
                        "confidence": float(assoc.get("confidence", 100.0)),
                    }
                    changed = True
                elif st == "UNMATCHED" and key in merged:
                    del merged[key]
                    changed = True

            if not changed and not merged:
                return
            _atomic_json_dump(assoc_path, merged)
        except Exception as exc:
            logger.error("[Noms] Erreur sauvegarde %s : %s", assoc_path, exc)


def restore_saved_name_associations(scan_results, saved_names):
    """Réapplique les associations sauvegardées sur les copies anonymes avant l'OCR."""
    if not saved_names:
        return 0
    restored = 0
    for copy_id, copy_data in scan_results.items():
        cur_sid = str(copy_data.get("student_id") or "").strip()
        if cur_sid and not cur_sid.upper().startswith("ANON"):
            continue
        entry = saved_names.get(str(copy_id))
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("student_id") or "").strip()
        if not _is_real_student_id(sid):
            continue
        copy_data["student_id"] = sid
        copy_data["association"] = {
            "status": entry.get("status") or "MANUAL",
            "confidence": float(entry.get("confidence", 100.0)),
            "ocr_text": entry.get("ocr_text", ""),
            "duplicate": False,
            "candidates": [],
        }
        restored += 1
    return restored


def is_anonymous_copy(copy_data):
    sid = str(copy_data.get("student_id") or "").strip()
    return not sid or sid.upper().startswith("ANON")


# ---------------------------------------------------------------------------
# Étapes du pipeline
# ---------------------------------------------------------------------------
def resolve_students_csv(base_dir, active_eval):
    students_csv = active_eval["paths"]["students"] if active_eval else None
    if not students_csv or not os.path.exists(students_csv):
        students_csv = os.path.join(base_dir, "students.csv")
    return students_csv


def resolve_copies_dir(base_dir, active_eval, active_paths=None):
    if active_eval and "copies_dir" in active_eval.get("paths", {}):
        copies_dir = active_eval["paths"]["copies_dir"]
    elif active_paths and "copies_dir" in active_paths:
        copies_dir = active_paths["copies_dir"]
    else:
        copies_dir = os.path.join(base_dir, "exports", "copies_annotees")
    os.makedirs(copies_dir, exist_ok=True)
    return copies_dir


def associate_names_locally(ctx, copies, students_csv, warnings, pre_used_students=None):
    """Association des noms (OCR local) ; repli sans IA si l'OCR local échoue."""
    name_engine, name_model = NAME_AI_ENGINE
    aliases = load_name_aliases(ctx.base_dir, class_name=ctx.class_name)
    hw_bank = load_handwriting_bank(ctx.base_dir, ctx.class_name) if ctx.class_name else {}
    extra = {"pre_used_students": pre_used_students} if pre_used_students is not None else {}
    try:
        associate_copies(
            copies,
            students_csv,
            use_ai_fallback=ctx.use_name_ai,
            ai_engine=name_engine,
            agy_model=name_model,
            aliases=aliases,
            handwriting_bank=hw_bank,
            **extra,
        )
    except Exception as name_exc:
        warnings.append(f"OCR local glm-ocr noms indisponible : {name_exc}")
        associate_copies(
            copies,
            students_csv,
            use_ai_fallback=False,
            aliases=aliases,
            handwriting_bank=hw_bank,
            **extra,
        )
    if ctx.class_name:
        for cdata in copies.values():
            assoc = cdata.get("association") or {}
            sid = str(cdata.get("student_id") or "").strip()
            if (
                sid
                and assoc.get("status") == "AUTO"
                and float(assoc.get("confidence") or 0) >= HANDWRITING_SAMPLE_MIN_CONFIDENCE
            ):
                try:
                    save_handwriting_sample(ctx.base_dir, ctx.class_name, sid, cdata.get("name_crop"))
                except Exception as exc:
                    logger.warning("[Noms] Enregistrement échantillon manuscrit (élève %s) impossible : %s", sid, exc)


def has_pending_short_answers(scan_results):
    return any(
        not sa.get("is_blank", False) and sa.get("status") not in ("BLANK", "VALIDATED")
        for d in scan_results.values()
        for sa in d.get("short_answers", [])
    )


def precorrect_short_answers(ctx, scan_results, answer_key, warnings):
    """Pré-correction IA des réponses courtes non vides et non validées."""
    engine_mode, model = ctx.short_ai_choice
    if engine_mode == "manual" or not has_pending_short_answers(scan_results):
        return
    try:
        errs = grade_evaluation_short_answers(
            scan_results,
            answer_key,
            engine=engine_mode,
            agy_model=model,
            on_progress=ctx.on_ai_progress,
            skip_validated=True,
        )
        if errs:
            warnings.extend(errs)
    except Exception as exc:
        warnings.append(str(exc))


def score_and_annotate(grader, engine, scan_results, copy_ids, copies_dir, answer_key, all_scores):
    for copy_id in copy_ids:
        copy_data = scan_results[copy_id]
        score = grader.score_copy(
            copy_data,
            expected_boxes=engine.boxes,
            copy_id=copy_id,
            expected_short_zones=engine.short_zones,
        )
        all_scores[copy_id] = score
        annot_path = os.path.join(copies_dir, f"copie_{copy_id}_corrige.pdf")
        grader.generate_annotated_pdf(copy_data, score, annot_path, answer_key=answer_key)
    return all_scores


# ---------------------------------------------------------------------------
# Pipelines complets
# ---------------------------------------------------------------------------
def run_full_correction(ctx, scan_pdf):
    """Correction complète d'un scan. Retourne le dictionnaire de résultats.

    Lève NoCopiesDetected si aucune copie n'est lisible.
    """
    engine = OMREngine(ctx.layout_csv, paper_format=ctx.paper_format)
    active_paths = ctx.active_paths
    answer_key = load_answer_key(ctx.base_dir, ctx.active_eval)
    scan_results = engine.process_pdf(scan_pdf)
    orphan_pages = list(getattr(engine, "last_orphan_pages", []))
    warnings = []

    if not scan_results:
        raise NoCopiesDetected("Aucune copie valide détectée (vérifiez les QR-codes ou les mires).")

    apply_saved_short_grades(scan_results, load_saved_short_grades(ctx.active_eval))

    assoc_path = name_associations_path(active_paths)
    session_dir = (active_paths or {}).get("dir")
    restore_saved_name_associations(scan_results, load_saved_name_associations(assoc_path, session_dir))

    students_csv = resolve_students_csv(ctx.base_dir, ctx.active_eval)
    if any(is_anonymous_copy(d) for d in scan_results.values()) and os.path.exists(students_csv):
        ctx.on_status(
            "Reconnaissance des noms manuscrits (OCR + IA Vision)..." if ctx.use_name_ai
            else "Reconnaissance des noms manuscrits..."
        )
        associate_names_locally(ctx, scan_results, students_csv, warnings)

    save_name_associations(assoc_path, scan_results)
    precorrect_short_answers(ctx, scan_results, answer_key, warnings)

    grader = Grader(scoring_mode=ctx.scoring_mode, grade_scale=ctx.grade_scale)
    copies_dir = resolve_copies_dir(ctx.base_dir, ctx.active_eval)
    all_scores = score_and_annotate(grader, engine, scan_results, list(scan_results), copies_dir, answer_key, {})

    if active_paths and "short_grades" in active_paths:
        save_short_grades(active_paths["short_grades"], scan_results)
    stats = grader.compute_class_statistics(all_scores)

    if ctx.active_eval:
        pronote_students = ctx.active_eval["paths"]["students"]
        if not os.path.exists(pronote_students):
            pronote_students = os.path.join(ctx.base_dir, "students.csv")
        grader.export_pronote_csv(all_scores, pronote_students, ctx.active_eval["paths"]["pronote_csv"])

    return {
        "omr_engine": engine,
        "active_correction_paths": active_paths,
        "active_scoring_mode": ctx.scoring_mode,
        "active_grade_scale": ctx.grade_scale,
        "answer_key": answer_key,
        "scan_results": scan_results,
        "orphan_pages": orphan_pages,
        "all_scores": all_scores,
        "stats": stats,
        "ai_warnings": warnings,
    }


def run_incremental_scan(
    ctx,
    extra_pdf,
    existing_results,
    existing_orphans,
    existing_scores,
    existing_answer_key=None,
    fallback_paths=None,
):
    """Ajout d'un scan complémentaire sans toucher aux validations existantes.

    Retourne {"empty": True, "duplicates": n} si rien de nouveau, sinon le
    dictionnaire de résultats fusionnés (avec "summary").
    """
    engine = OMREngine(ctx.layout_csv, paper_format=ctx.paper_format)
    active_paths = ctx.active_paths or fallback_paths
    answer_key = existing_answer_key or load_answer_key(ctx.base_dir, ctx.active_eval)

    already_seen = {
        (cid, page_num)
        for cid, cdata in existing_results.items()
        for page_num in cdata.get("pages_unwarped", {}).keys()
    }
    new_scan_results = engine.process_pdf(extra_pdf, already_seen_pages=already_seen)
    new_orphans = list(getattr(engine, "last_orphan_pages", []))
    n_duplicates = len(getattr(engine, "last_duplicate_pages", []))
    warnings = []

    if not new_scan_results and not new_orphans:
        return {"empty": True, "duplicates": n_duplicates}

    apply_saved_short_grades(new_scan_results, load_saved_short_grades(ctx.active_eval))

    students_csv = resolve_students_csv(ctx.base_dir, ctx.active_eval)
    pre_used_students = {
        str(d.get("student_id") or "").strip()
        for d in existing_results.values()
        if str(d.get("student_id") or "").strip()
        and not str(d.get("student_id")).upper().startswith("ANON")
    }
    new_only = {cid: cdata for cid, cdata in new_scan_results.items() if cid not in existing_results}
    assoc_path = name_associations_path(active_paths)
    session_dir = (active_paths or {}).get("dir")
    restore_saved_name_associations(new_only, load_saved_name_associations(assoc_path, session_dir))
    if any(is_anonymous_copy(d) for d in new_only.values()) and os.path.exists(students_csv):
        ctx.on_status("Reconnaissance des noms manuscrits (nouvelles copies)...")
        associate_names_locally(ctx, new_only, students_csv, warnings, pre_used_students=pre_used_students)

    precorrect_short_answers(ctx, new_scan_results, answer_key, warnings)

    merged_results, added_ids, completed_ids = merge_incremental_scan_results(existing_results, new_scan_results)
    touched_ids = set(added_ids) | set(completed_ids)

    grader = Grader(scoring_mode=ctx.scoring_mode, grade_scale=ctx.grade_scale)
    copies_dir = resolve_copies_dir(ctx.base_dir, ctx.active_eval, active_paths)
    all_scores = score_and_annotate(
        grader, engine, merged_results, touched_ids, copies_dir, answer_key, dict(existing_scores)
    )

    if active_paths and "short_grades" in active_paths:
        save_short_grades(active_paths["short_grades"], merged_results)
    save_name_associations(assoc_path, merged_results)
    stats = grader.compute_class_statistics(all_scores)

    if active_paths and active_paths.get("pronote_csv") and os.path.exists(students_csv):
        grader.export_pronote_csv(all_scores, students_csv, active_paths["pronote_csv"])

    return {
        "omr_engine": engine,
        "active_correction_paths": active_paths,
        "active_scoring_mode": ctx.scoring_mode,
        "answer_key": answer_key,
        "scan_results": merged_results,
        "orphan_pages": list(existing_orphans) + new_orphans,
        "all_scores": all_scores,
        "stats": stats,
        "ai_warnings": warnings,
        "summary": {
            "added": len(added_ids),
            "completed": len(completed_ids),
            "duplicates": n_duplicates,
            "orphans": len(new_orphans),
            "added_ids": added_ids,
        },
    }
