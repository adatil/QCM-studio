#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Moteur de suivi longitudinal des élèves par classe à travers toutes les évaluations corrigées.
Lit en priorité scores.json (léger, écrit par core/session_store.py), puis
notes_pronote.csv, et n'ouvre la session complète (session.json, ou l'ancien
correction_session.pkl en lecture seule) qu'en dernier recours.
"""

import csv
import logging
import os

logger = logging.getLogger(__name__)

from core.evaluation_manager import list_evaluations
from core.session_store import load_scores, scores_json_path


def _load_students(path):
    from core.name_recognizer import load_students

    return load_students(path)


def _grader_cls():
    from core.grader import Grader

    return Grader


def _parse_float(val):
    if val is None:
        return None
    s = str(val).strip().replace(",", ".")
    if not s or s.lower() in ("abs", "absent", "disp", "nn", "n/a", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _read_eval_scores_from_pronote_csv(csv_path):
    """Lit les notes d'une évaluation depuis notes_pronote.csv (rapide, sans pickle)."""
    records = {}
    if not csv_path or not os.path.exists(csv_path):
        return records
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                sid = (row.get("ID") or row.get("id") or "").strip()
                nom = (row.get("Nom") or row.get("nom") or "").strip()
                prenom = (row.get("Prénom") or row.get("Prenom") or row.get("prenom") or "").strip()
                note_raw = (row.get("Note") or row.get("note") or "").strip()
                bareme_raw = (row.get("Barème") or row.get("Bareme") or row.get("bareme") or "20").strip()
                remarque = (row.get("Remarque") or row.get("remarque") or "").strip()

                if not sid:
                    continue

                is_abs = note_raw.lower() in ("abs", "absent", "")
                grade = None if is_abs else _parse_float(note_raw)
                grade_max = _parse_float(bareme_raw) or 20.0
                if grade_max <= 0:
                    grade_max = 20.0

                note_20 = round((grade / grade_max) * 20.0, 2) if (grade is not None and grade_max > 0) else None
                records[sid] = {
                    "id": sid,
                    "nom": nom,
                    "prenom": prenom,
                    "grade": grade,
                    "grade_max": grade_max,
                    "note_20": note_20,
                    "absent": grade is None,
                    "remarque": remarque,
                }
    except Exception as exc:
        logger.warning("[Suivi] Avertissement lecture %s : %s", csv_path, exc)
    return records


def _read_eval_scores_from_session(eval_dir, students_csv):
    """Lit all_scores via core/session_store.load_scores :
    scores.json → session.json (sans images) → ancien .pkl (lecture seule)."""
    records = {}
    if not eval_dir:
        return records
    try:
        store = load_scores(eval_dir)
        if not store:
            return records
        all_scores = store.get("all_scores") or {}
        if not all_scores:
            return records

        roster = {}
        if students_csv and os.path.exists(students_csv):
            for st in _load_students(students_csv):
                roster[st["id"]] = (st["nom"], st["prenom"])

        seen_sids = set()
        default_gm = 20.0
        Grader = _grader_cls()
        for sc in all_scores.values():
            sid = str(sc.get("student_id") or "").strip()
            if not sid or sid.upper() == "UNMATCHED" or sid.upper().startswith("ANON"):
                continue
            grade, gm = Grader.get_score_grade(sc)
            default_gm = gm
            nom, prenom = roster.get(sid, (f"Élève {sid}", ""))
            note_20 = round((grade / gm) * 20.0, 2) if gm > 0 else 0.0
            records[sid] = {
                "id": sid,
                "nom": nom,
                "prenom": prenom,
                "grade": round(grade, 2),
                "grade_max": round(gm, 2),
                "note_20": note_20,
                "absent": False,
                "remarque": "" if sc.get("is_complete", True) else "Incomplète",
            }
            seen_sids.add(sid)

        for sid, (nom, prenom) in roster.items():
            if sid not in seen_sids:
                records[sid] = {
                    "id": sid,
                    "nom": nom,
                    "prenom": prenom,
                    "grade": None,
                    "grade_max": round(default_gm, 2),
                    "note_20": None,
                    "absent": True,
                    "remarque": "",
                }
    except Exception as exc:
        logger.warning("[Suivi] Avertissement lecture de la session %s : %s", eval_dir, exc)
    return records


def list_tracked_classes(base_dir):
    """Retourne la liste triée des classes ayant au moins une évaluation."""
    evals = list_evaluations(base_dir)
    return sorted({e["classe"] for e in evals if e.get("classe")})


def collect_class_tracking(base_dir, classe, subject_filter=None):
    """
    Agrège dans l'ordre chronologique toutes les évaluations corrigées d'une classe.

    Retourne un dictionnaire :
      - classe: str
      - subjects: list[str] (matières disponibles pour cette classe)
      - evaluations: list[dict] (évaluations corrigées triées chronologiquement, avec moyenne classe /20)
      - students: list[dict] (fiches élèves avec historique, moyenne /20, tendance, absences)
      - class_mean_20: float | None
    """
    all_evals = [e for e in list_evaluations(base_dir) if e.get("classe") == classe]
    subjects = sorted({e.get("subject", "") for e in all_evals if e.get("subject")})

    if subject_filter and subject_filter != "Toutes":
        target_evals = [e for e in all_evals if e.get("subject") == subject_filter]
    else:
        target_evals = all_evals

    # Trier chronologiquement (du plus ancien au plus récent) pour les courbes d'évolution
    target_evals.sort(key=lambda e: (e.get("date") or "", e.get("created_at") or "", e.get("name") or ""))

    # Effectif de référence (data/classes/<classe>.csv si présent)
    roster = {}
    class_csv = os.path.join(base_dir, "data", "classes", f"{classe}.csv")
    if os.path.exists(class_csv):
        for st in _load_students(class_csv):
            roster[st["id"]] = {"id": st["id"], "nom": st["nom"], "prenom": st["prenom"]}

    eval_entries = []
    eval_scores_by_id = {}  # eval_id -> {sid: rec}

    for ev in target_evals:
        paths = ev["paths"]
        pronote_new = paths.get("pronote_csv", "")
        pronote_legacy = os.path.join(ev["dir"], "notes_pronote.csv")
        csv_src = pronote_new if os.path.exists(pronote_new) else (pronote_legacy if os.path.exists(pronote_legacy) else None)

        records = {}
        # 1) scores.json (léger)  2) notes_pronote.csv  3) session complète / ancien .pkl
        if os.path.exists(scores_json_path(ev["dir"])):
            records = _read_eval_scores_from_session(ev["dir"], paths.get("students"))
        if not records and csv_src:
            records = _read_eval_scores_from_pronote_csv(csv_src)
        if not records:
            records = _read_eval_scores_from_session(ev["dir"], paths.get("students"))

        if not records:
            continue

        # Compléter l'effectif avec tout élève présent dans l'évaluation
        for sid, rec in records.items():
            if sid not in roster:
                roster[sid] = {"id": sid, "nom": rec["nom"], "prenom": rec["prenom"]}
            elif not roster[sid]["nom"] and rec["nom"]:
                roster[sid]["nom"] = rec["nom"]
                roster[sid]["prenom"] = rec["prenom"]

        valid_20 = [r["note_20"] for r in records.values() if r["note_20"] is not None]
        class_mean_20 = round(sum(valid_20) / len(valid_20), 2) if valid_20 else None
        grade_max = max((r["grade_max"] for r in records.values()), default=20.0)

        eval_id = ev["id"]
        eval_entries.append({
            "id": eval_id,
            "name": ev["name"],
            "date": ev.get("date") or "",
            "subject": ev.get("subject") or "",
            "short_label": f"{ev.get('date', '')}\n{ev.get('subject', '')}".strip(),
            "grade_max": grade_max,
            "class_mean_20": class_mean_20,
            "present_count": len(valid_20),
        })
        eval_scores_by_id[eval_id] = records

    students_out = []
    for sid, info in sorted(roster.items(), key=lambda kv: (kv[1]["nom"].lower(), kv[1]["prenom"].lower(), kv[0])):
        history = []
        notes_20 = []
        nb_abs = 0
        for ev_entry in eval_entries:
            rec = eval_scores_by_id[ev_entry["id"]].get(sid)
            if rec is None or rec["absent"] or rec["note_20"] is None:
                nb_abs += 1
                history.append({
                    "eval_id": ev_entry["id"],
                    "eval_name": ev_entry["name"],
                    "date": ev_entry["date"],
                    "subject": ev_entry["subject"],
                    "grade": None,
                    "grade_max": ev_entry["grade_max"],
                    "note_20": None,
                    "class_mean_20": ev_entry["class_mean_20"],
                    "absent": True,
                    "remarque": rec["remarque"] if rec else "",
                })
            else:
                notes_20.append(rec["note_20"])
                history.append({
                    "eval_id": ev_entry["id"],
                    "eval_name": ev_entry["name"],
                    "date": ev_entry["date"],
                    "subject": ev_entry["subject"],
                    "grade": rec["grade"],
                    "grade_max": rec["grade_max"],
                    "note_20": rec["note_20"],
                    "class_mean_20": ev_entry["class_mean_20"],
                    "absent": False,
                    "remarque": rec["remarque"],
                })

        mean_20 = round(sum(notes_20) / len(notes_20), 2) if notes_20 else None
        trend = None
        if len(notes_20) >= 2:
            trend = round(notes_20[-1] - notes_20[0], 2)

        last_entry = None
        for h in reversed(history):
            if not h["absent"] and h["grade"] is not None:
                last_entry = h
                break

        students_out.append({
            "id": sid,
            "nom": info["nom"],
            "prenom": info["prenom"],
            "nb_evals": len(notes_20),
            "nb_total_evals": len(eval_entries),
            "nb_abs": nb_abs,
            "mean_20": mean_20,
            "trend_20": trend,
            "last_entry": last_entry,
            "history": history,
        })

    all_student_means = [s["mean_20"] for s in students_out if s["mean_20"] is not None]
    overall_class_mean = round(sum(all_student_means) / len(all_student_means), 2) if all_student_means else None

    return {
        "classe": classe,
        "subjects": subjects,
        "evaluations": eval_entries,
        "students": students_out,
        "class_mean_20": overall_class_mean,
    }


def export_class_tracking_csv(tracking_data, output_csv_path):
    """Exporte le tableau complet de suivi longitudinal d'une classe en CSV (Excel/LibreOffice)."""
    Grader = _grader_cls()
    evals = tracking_data.get("evaluations", [])
    students = tracking_data.get("students", [])

    header = ["ID", "Nom", "Prénom", "Évals faites", "Absences", "Moyenne (/20)", "Évolution (/20)"]
    for ev in evals:
        gm = Grader.format_grade(ev["grade_max"])
        header.append(f"{ev['date']} {ev['subject']} (/{gm})".strip())

    parent = os.path.dirname(output_csv_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    with open(output_csv_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(header)
        for st in students:
            mean_str = f"{st['mean_20']:.2f}".replace(".", ",") if st["mean_20"] is not None else ""
            trend_str = f"{st['trend_20']:+.2f}".replace(".", ",") if st["trend_20"] is not None else ""
            row = [st["id"], st["nom"], st["prenom"], st["nb_evals"], st["nb_abs"], mean_str, trend_str]
            for h in st["history"]:
                if h["absent"] or h["grade"] is None:
                    row.append("Abs")
                else:
                    row.append(Grader.format_grade(h["grade"]).replace(".", ","))
            writer.writerow(row)
    return output_csv_path


def collect_class_skills_tracking(base_dir, classe, subject_filter=None):
    """
    Agrège les réussites par compétence (normalize_skill_id) pour toute une classe
    à travers ses évaluations corrigées (pour heatmap élèves × compétences et remédiation).
    """
    import json

    all_evals = [e for e in list_evaluations(base_dir) if e.get("classe") == classe]
    if subject_filter and subject_filter != "Toutes":
        target_evals = [e for e in all_evals if e.get("subject") == subject_filter]
    else:
        target_evals = all_evals
    target_evals.sort(key=lambda e: (e.get("date") or "", e.get("created_at") or "", e.get("name") or ""))

    roster = {}
    class_csv = os.path.join(base_dir, "data", "classes", f"{classe}.csv")
    if os.path.exists(class_csv):
        for st in _load_students(class_csv):
            roster[st["id"]] = f"{st['nom']} {st['prenom']}".strip()

    from core.skills import build_skill_resolver

    skill_resolver = build_skill_resolver(base_dir)
    # skill_id -> {"pts": float, "max": float, "theme": str, "subject": str, "label": str, "qids": set}
    skill_meta = {}
    # (sid, skill_id) -> [pts, max_pts]
    student_skill = {}
    latest_eval_dir = None

    for ev in target_evals:
        paths = ev["paths"]
        # scores.json en priorité ; repli session.json / ancien .pkl sans charger d'images
        store = load_scores(ev["dir"])
        if not store:
            continue
        latest_eval_dir = ev["dir"]

        ak = {}
        ak_path = paths.get("answer_key", "")
        if ak_path and os.path.exists(ak_path):
            try:
                with open(ak_path, encoding="utf-8") as f:
                    ak = json.load(f)
            except Exception:
                ak = {}

        if paths.get("students") and os.path.exists(paths["students"]):
            for st in _load_students(paths["students"]):
                roster.setdefault(st["id"], f"{st['nom']} {st['prenom']}".strip())

        all_scores = store.get("all_scores")
        if not isinstance(all_scores, dict):
            continue

        for sc in all_scores.values():
            sid = str(sc.get("student_id") or "").strip()
            if not sid or sid.upper() == "UNMATCHED" or sid.upper().startswith("ANON"):
                continue
            roster.setdefault(sid, f"Élève {sid}")
            for qid, qinfo in (sc.get("questions") or {}).items():
                if qinfo.get("missing"):
                    continue
                theme_hint = (ak.get(qid) or {}).get("theme", "")
                sk_info = skill_resolver.resolve(qid, theme_hint=theme_hint)
                skill_id = sk_info.skill_id
                if not skill_id:
                    continue
                pts = float(qinfo.get("points", 1.0 if qinfo.get("is_correct") else 0.0))
                mx = float(qinfo.get("max", 1.0)) or 1.0

                sm = skill_meta.setdefault(skill_id, {
                    "skill_id": skill_id,
                    "label": sk_info.label or skill_id,
                    "pts": 0.0,
                    "max": 0.0,
                    "attempts": 0,
                    "theme": theme_hint or sk_info.theme,
                    "subject": ev.get("subject", ""),
                    "qids": set(),
                })
                sm["pts"] += pts
                sm["max"] += mx
                sm["attempts"] += 1
                sm["qids"].add(qid)
                if not sm["theme"] and (theme_hint or sk_info.theme):
                    sm["theme"] = theme_hint or sk_info.theme

                acc = student_skill.setdefault((sid, skill_id), [0.0, 0.0])
                acc[0] += pts
                acc[1] += mx

    skills_list = []
    for sm in skill_meta.values():
        rate = round((sm["pts"] / sm["max"]) * 100.0, 1) if sm["max"] > 0 else 0.0
        skills_list.append({
            "skill_id": sm["skill_id"],
            "label": sm["label"],
            "rate": rate,
            "attempts": sm["attempts"],
            "theme": sm["theme"],
            "subject": sm["subject"],
            "qids": sorted(sm["qids"]),
        })
    # Tri des compétences les plus fragiles en premier
    skills_list.sort(key=lambda x: (x["rate"], x["skill_id"]))

    active_sids = sorted(
        {sid for (sid, _) in student_skill.keys()},
        key=lambda s: roster.get(s, s).lower(),
    )
    student_labels = [roster.get(s, s) for s in active_sids]

    matrix = None
    import numpy as np

    matrix = np.full((len(active_sids), len(skills_list)), np.nan, dtype=float)
    for r_idx, sid in enumerate(active_sids):
        for c_idx, sk in enumerate(skills_list):
            acc = student_skill.get((sid, sk["skill_id"]))
            if acc and acc[1] > 0:
                matrix[r_idx, c_idx] = round((acc[0] / acc[1]) * 100.0, 1)

    return {
        "classe": classe,
        "skills": skills_list,
        "student_ids": active_sids,
        "student_labels": student_labels,
        "matrix": matrix,
        "weakest_skills": skills_list[:4],
        "latest_eval_dir": latest_eval_dir,
    }
