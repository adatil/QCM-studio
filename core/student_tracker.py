#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Moteur de suivi longitudinal des élèves par classe à travers toutes les évaluations corrigées.
Lit en priorité scores.json (léger, écrit par core/session_store.py), puis
notes_pronote.csv, et n'ouvre la session complète (session.json, ou l'ancien
correction_session.pkl en lecture seule) qu'en dernier recours.

Les données passent par l'index SQLite ``studio.db`` (core/studio_db.py), synchronisé de façon
incrémentale depuis evaluations/ : seuls les dossiers modifiés sont relus. Si l'index est
indisponible, repli transparent sur la lecture directe des fichiers (mêmes résultats).
"""

import csv
import json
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


def _eval_records(ev):
    """Notes par élève d'une évaluation : 1) scores.json  2) notes_pronote.csv  3) session complète."""
    paths = ev["paths"]
    pronote_new = paths.get("pronote_csv", "")
    pronote_legacy = os.path.join(ev["dir"], "notes_pronote.csv")
    csv_src = pronote_new if os.path.exists(pronote_new) else (pronote_legacy if os.path.exists(pronote_legacy) else None)

    records = {}
    if os.path.exists(scores_json_path(ev["dir"])):
        records = _read_eval_scores_from_session(ev["dir"], paths.get("students"))
    if not records and csv_src:
        records = _read_eval_scores_from_pronote_csv(csv_src)
    if not records:
        records = _read_eval_scores_from_session(ev["dir"], paths.get("students"))
    return records


def _read_answer_key(ev):
    """Contenu brut de answer_key.json (``{}`` si absent ou illisible)."""
    ak_path = (ev.get("paths") or {}).get("answer_key", "")
    if ak_path and os.path.exists(ak_path):
        try:
            with open(ak_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


class _FileSource:
    """Lecture directe des fichiers d'evaluations/ (comportement historique, repli)."""

    kind = "files"

    def __init__(self, base_dir):
        self.base_dir = base_dir

    def evaluations(self):
        return list_evaluations(self.base_dir)

    def records(self, ev):
        return _eval_records(ev)

    def store(self, ev):
        return load_scores(ev["dir"])

    def answer_key(self, ev):
        return _read_answer_key(ev)


class _DbSource:
    """Mêmes données servies par l'index studio.db (synchronisé à la construction)."""

    kind = "studio_db"

    def __init__(self, db, base_dir):
        db.sync_evaluations(base_dir)
        self.db = db

    def evaluations(self):
        return self.db.evaluations()

    def records(self, ev):
        return self.db.eval_records(ev["id"])

    def store(self, ev):
        return self.db.eval_store(ev["id"])

    def answer_key(self, ev):
        return self.db.eval_answer_key(ev["id"])


def _source(base_dir):
    """Source d'activité : index studio.db si disponible, sinon fichiers (repli sûr)."""
    from core import studio_db

    db = studio_db.open_db(base_dir)
    if db is not None:
        try:
            return _DbSource(db, base_dir)
        except Exception as exc:
            logger.warning("[Suivi] Index studio.db indisponible, lecture directe des fichiers : %s", exc)
    return _FileSource(base_dir)


def _with_source(base_dir, compute):
    """Exécute ``compute(source)`` via l'index, puis via les fichiers si l'index échoue."""
    src = _source(base_dir)
    if src.kind == "files":
        return compute(src)
    try:
        return compute(src)
    except Exception as exc:
        logger.warning("[Suivi] Lecture via studio.db en échec, repli sur les fichiers : %s", exc)
        return compute(_FileSource(base_dir))


def list_tracked_classes(base_dir):
    """Retourne la liste triée des classes ayant au moins une évaluation."""
    return _with_source(
        base_dir, lambda src: sorted({e["classe"] for e in src.evaluations() if e.get("classe")})
    )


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
    return _with_source(base_dir, lambda src: _collect_class_tracking(src, base_dir, classe, subject_filter))


def _collect_class_tracking(src, base_dir, classe, subject_filter):
    all_evals = [e for e in src.evaluations() if e.get("classe") == classe]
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
        # 1) scores.json (léger)  2) notes_pronote.csv  3) session complète / ancien .pkl
        records = src.records(ev)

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


# Portée d'agrégation des compétences : cumul de toutes les évaluations ou dernière évaluation
EVAL_SCOPE_ALL = "all"
EVAL_SCOPE_LATEST = "latest"


def _chrono_key(ev):
    return (ev.get("date") or "", ev.get("created_at") or "", ev.get("name") or "")


def list_scored_evaluations(base_dir, classe, subject_filter=None):
    """Évaluations corrigées (scores disponibles) d'une classe, triées chronologiquement.

    Retourne une liste de couples ``(evaluation, store)`` où ``store`` est le résultat de
    :func:`core.session_store.load_scores` (``all_scores`` non vide).
    """
    return _with_source(base_dir, lambda src: _list_scored_evaluations(src, classe, subject_filter))


def _list_scored_evaluations(src, classe, subject_filter=None):
    all_evals = [e for e in src.evaluations() if e.get("classe") == classe]
    if subject_filter and subject_filter != "Toutes":
        all_evals = [e for e in all_evals if e.get("subject") == subject_filter]
    all_evals.sort(key=_chrono_key)
    out = []
    for ev in all_evals:
        store = src.store(ev)
        if store and isinstance(store.get("all_scores"), dict) and store["all_scores"]:
            out.append((ev, store))
    return out


def collect_class_skills_tracking(base_dir, classe, subject_filter=None, eval_name=None):
    """
    Agrège les réussites par compétence (normalize_skill_id) pour toute une classe
    à travers ses évaluations corrigées (pour heatmap élèves × compétences et remédiation).

    ``eval_name`` : ``None`` / ``"all"`` → cumul de toutes les évaluations (historique),
    ``"latest"`` → dernière évaluation corrigée, sinon nom de dossier d'une évaluation précise.
    """
    return _with_source(
        base_dir, lambda src: _collect_class_skills_tracking(src, base_dir, classe, subject_filter, eval_name)
    )


def _collect_class_skills_tracking(src, base_dir, classe, subject_filter, eval_name):
    from core.short_mosaic_helpers import normalize_skill_id

    scored = _list_scored_evaluations(src, classe, subject_filter=subject_filter)
    available = [
        {
            "name": ev["name"],
            "date": ev.get("date") or "",
            "subject": ev.get("subject") or "",
            "level": str((ev.get("meta") or {}).get("level") or ""),
        }
        for ev, _store in scored
    ]
    scope = (eval_name or EVAL_SCOPE_ALL).strip() or EVAL_SCOPE_ALL
    if scope == EVAL_SCOPE_ALL:
        target = scored
    elif scope == EVAL_SCOPE_LATEST:
        target = scored[-1:]
    else:
        target = [(ev, st) for ev, st in scored if ev["name"] == scope]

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
    # sid -> {"seen": set, "missed": set}
    student_qids = {}
    latest_eval_dir = None
    level = ""

    for ev, store in target:
        paths = ev["paths"]
        latest_eval_dir = ev["dir"]
        ev_level = str((ev.get("meta") or {}).get("level") or "")
        if ev_level:
            level = ev_level

        ak = src.answer_key(ev)

        if paths.get("students") and os.path.exists(paths["students"]):
            for st in _load_students(paths["students"]):
                roster.setdefault(st["id"], f"{st['nom']} {st['prenom']}".strip())

        for sc in store["all_scores"].values():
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
                    "missed_qids": set(),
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

                sq = student_qids.setdefault(sid, {"seen": set(), "missed": set()})
                base_qid = normalize_skill_id(qid) or qid
                sq["seen"].add(base_qid)
                if pts < mx:
                    sq["missed"].add(base_qid)
                    sm["missed_qids"].add(base_qid)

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
            "missed_qids": sorted(sm["missed_qids"]),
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
    student_rates = {}
    for r_idx, sid in enumerate(active_sids):
        rates = student_rates.setdefault(sid, {})
        for c_idx, sk in enumerate(skills_list):
            acc = student_skill.get((sid, sk["skill_id"]))
            if acc and acc[1] > 0:
                val = round((acc[0] / acc[1]) * 100.0, 1)
                matrix[r_idx, c_idx] = val
                rates[sk["skill_id"]] = val

    seen_qids = sorted({q for sq in student_qids.values() for q in sq["seen"]})
    active_set = set(active_sids)
    absent_ids = sorted((sid for sid in roster if sid not in active_set), key=lambda s: roster.get(s, s).lower())

    return {
        "classe": classe,
        "scope": scope,
        "level": level,
        "evaluations": [
            {"name": ev["name"], "date": ev.get("date") or "", "subject": ev.get("subject") or ""}
            for ev, _st in target
        ],
        "available_evaluations": available,
        "skills": skills_list,
        "student_ids": active_sids,
        "student_labels": student_labels,
        "student_rates": student_rates,
        "student_qids": {
            sid: {"seen": sorted(v["seen"]), "missed": sorted(v["missed"])} for sid, v in student_qids.items()
        },
        "seen_qids": seen_qids,
        "roster": dict(roster),
        "absent_ids": absent_ids,
        "matrix": matrix,
        "weakest_skills": skills_list[:4],
        "latest_eval_dir": latest_eval_dir,
    }


def collect_class_questions_tracking(base_dir, classe, subject_filter=None):
    """Agrège l'historique des questions posées dans une classe à travers ses évaluations.

    Inclut les évaluations générées (``answer_key.json``) et/ou corrigées (``scores.json``),
    regroupées par identifiant normalisé (variantes A/B réunies).
    """
    return _with_source(
        base_dir, lambda src: _collect_class_questions_tracking(src, base_dir, classe, subject_filter)
    )


def _collect_class_questions_tracking(src, base_dir, classe, subject_filter):
    from core.short_mosaic_helpers import normalize_skill_id
    from core.skills import build_skill_resolver

    all_evals = [e for e in src.evaluations() if e.get("classe") == classe]
    if subject_filter and subject_filter != "Toutes":
        all_evals = [e for e in all_evals if e.get("subject") == subject_filter]
    all_evals.sort(key=_chrono_key)

    skill_resolver = build_skill_resolver(base_dir)
    # base_qid -> entry
    questions_map = {}

    def _ensure_entry(base_qid, raw_qid, ev, ak_meta):
        theme_hint = (ak_meta or {}).get("theme", "")
        sk_info = skill_resolver.resolve(raw_qid, theme_hint=theme_hint)
        prompt = ((ak_meta or {}).get("prompt") or (ak_meta or {}).get("text") or "").strip()
        entry = questions_map.get(base_qid)
        if entry is None:
            entry = {
                "qid": base_qid,
                "variants": set(),
                "theme": theme_hint or sk_info.theme or "",
                "skill_id": sk_info.skill_id or "",
                "skill_label": sk_info.label or sk_info.skill_id or "",
                "subject": ev.get("subject") or "",
                "prompt": prompt,
                "pts": 0.0,
                "max": 0.0,
                "attempts": 0,
                "evals": {},  # eval_name -> dict
            }
            questions_map[base_qid] = entry
        entry["variants"].add(raw_qid)
        if not entry["theme"] and (theme_hint or sk_info.theme):
            entry["theme"] = theme_hint or sk_info.theme
        if not entry["prompt"] and prompt:
            entry["prompt"] = prompt
        return entry

    for ev in all_evals:
        ak = src.answer_key(ev) or {}

        store = src.store(ev)
        all_scores = (store or {}).get("all_scores") or {}
        has_scores = bool(all_scores)

        for raw_qid, ak_meta in ak.items():
            base_qid = normalize_skill_id(raw_qid) or raw_qid
            entry = _ensure_entry(base_qid, raw_qid, ev, ak_meta)
            entry["evals"].setdefault(
                ev["name"],
                {
                    "name": ev["name"],
                    "date": ev.get("date") or "",
                    "subject": ev.get("subject") or "",
                    "scored": has_scores,
                },
            )

        if not has_scores:
            continue

        for sc in all_scores.values():
            sid = str(sc.get("student_id") or "").strip()
            if not sid or sid.upper() == "UNMATCHED" or sid.upper().startswith("ANON"):
                continue
            for raw_qid, qinfo in (sc.get("questions") or {}).items():
                if qinfo.get("missing"):
                    continue
                base_qid = normalize_skill_id(raw_qid) or raw_qid
                entry = _ensure_entry(base_qid, raw_qid, ev, ak.get(raw_qid))
                ev_rec = entry["evals"].setdefault(
                    ev["name"],
                    {
                        "name": ev["name"],
                        "date": ev.get("date") or "",
                        "subject": ev.get("subject") or "",
                        "scored": True,
                    },
                )
                ev_rec["scored"] = True
                pts = float(qinfo.get("points", 1.0 if qinfo.get("is_correct") else 0.0))
                mx = float(qinfo.get("max", 1.0)) or 1.0
                entry["pts"] += pts
                entry["max"] += mx
                entry["attempts"] += 1

    questions_list = []
    for entry in questions_map.values():
        rate = round((entry["pts"] / entry["max"]) * 100.0, 1) if entry["max"] > 0 else None
        evals_list = sorted(entry["evals"].values(), key=lambda x: (x["date"], x["name"]))
        last_date = evals_list[-1]["date"] if evals_list else ""
        questions_list.append({
            "qid": entry["qid"],
            "variants": sorted(entry["variants"]),
            "theme": entry["theme"],
            "skill_id": entry["skill_id"],
            "skill_label": entry["skill_label"],
            "subject": entry["subject"],
            "prompt": entry["prompt"][:160],
            "rate": rate,
            "attempts": entry["attempts"],
            "eval_count": len(evals_list),
            "last_date": last_date,
            "evaluations": evals_list,
        })

    questions_list.sort(
        key=lambda q: (
            q["rate"] is None,
            q["rate"] if q["rate"] is not None else 999.0,
            -q["eval_count"],
            q["qid"],
        )
    )

    return {
        "classe": classe,
        "eval_count": len(all_evals),
        "question_count": len(questions_list),
        "questions": questions_list,
    }
