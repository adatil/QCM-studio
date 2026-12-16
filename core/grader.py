#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Moteur de notation, export Pronote et génération de copies corrigées annotées.
100% autonome en Python.
"""

import csv
import logging
import os
import re
import unicodedata
import zipfile

logger = logging.getLogger(__name__)
import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

from core.latex_engine import latex_to_plain_display
from core.short_mosaic_helpers import get_short_answer_points, normalize_skill_id
from utils.csv_helper import (
    find_student_columns,
    norm_student_key,
    read_csv_rows,
    split_full_name,
)


def _load_utf8_font(size=22, bold=True):
    """Charge une police TrueType supportant l'UTF-8 (€, ², √, accents) pour l'annotation PDF."""
    if bold:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
        ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def _wrap_text_to_width(draw, text, font, max_width, max_lines=3):
    """Découpe un texte en au plus `max_lines` lignes tenant dans `max_width` pixels."""
    text = (text or "").strip()
    if not text:
        return []
    if max_width <= 30:
        return [text[:12] + ("..." if len(text) > 12 else "")]

    def _text_w(s):
        bb = draw.textbbox((0, 0), s, font=font)
        return bb[2] - bb[0]

    if _text_w(text) <= max_width:
        return [text]

    words = text.split()
    lines = []
    cur = ""
    idx = 0
    while idx < len(words):
        w = words[idx]
        candidate = f"{cur} {w}".strip() if cur else w
        if _text_w(candidate) <= max_width:
            cur = candidate
            idx += 1
        else:
            if cur:
                lines.append(cur)
                cur = ""
                if len(lines) >= max_lines:
                    break
            else:
                # Mot seul plus large que max_width : troncature caractère par caractère
                cut = w
                while len(cut) > 1 and _text_w(cut + "...") > max_width:
                    cut = cut[:-1]
                lines.append(cut + "...")
                idx += 1
                if len(lines) >= max_lines:
                    break

    if cur and len(lines) < max_lines:
        lines.append(cur)

    # Si du texte reste non consommé, tronquer proprement la dernière ligne avec "..."
    if idx < len(words) and lines:
        last = lines[-1]
        while len(last) > 1 and _text_w(last + "...") > max_width:
            last = last[:-1].rstrip()
        if not last.endswith("..."):
            last = last + "..."
        lines[-1] = last

    return lines[:max_lines]


class Grader:
    def __init__(self, scoring_mode="mz1", grade_scale=None):
        """
        scoring_mode:
            - 'mz1' : Tout ou rien (+1 pt si parfait, 0 sinon).
            - 'standard' : Simple (+1 si juste, 0 si vide, -0.5 si faux).
            - 'proportional' : Points partiels proportionnels pour questions multiples.
        grade_scale:
            - None (ou <= 0) : note brute sur le total de points de l'épreuve (ex: /5 pour 5 questions).
            - float > 0 : ramène la note sur ce barème (ex: 20, 10, 5, 6...).
        """
        self.scoring_mode = scoring_mode
        try:
            gs = float(grade_scale) if grade_scale is not None else None
            self.grade_scale = gs if (gs is not None and gs > 0) else None
        except (TypeError, ValueError):
            self.grade_scale = None
        # Copies exclues du dernier export Pronote faute d'élève associé
        self.last_pronote_unmatched = []

    @staticmethod
    def format_grade(val):
        """Formate proprement un nombre de points/note sans .0 superflu (ex: 4.0 -> '4', 4.5 -> '4.5')."""
        try:
            f = round(float(val), 2)
        except (TypeError, ValueError):
            return str(val)
        if abs(f - round(f)) < 1e-6:
            return str(int(round(f)))
        return f"{f:g}"

    @staticmethod
    def get_score_grade(score_data):
        """Retourne (grade, grade_max) en restant rétrocompatible avec les anciennes sessions (/20)."""
        if "grade" in score_data and "grade_max" in score_data:
            return float(score_data["grade"]), float(score_data["grade_max"])
        return float(score_data.get("note_20", 0.0)), 20.0

    @staticmethod
    def score_qcm_question(q_boxes, scoring_mode="mz1"):
        """Calcule (pts, max_pts) pour une question QCM donnée."""
        is_multi = any(b.get("is_multi", 0) == 1 for b in q_boxes)

        if scoring_mode == "mz1":
            perfect = all(b["is_checked"] == (b["correct"] == 1) for b in q_boxes)
            return (1.0 if perfect else 0.0), 1.0

        if scoring_mode == "standard":
            if not is_multi:
                checked_boxes = [b for b in q_boxes if b["is_checked"]]
                if len(checked_boxes) == 0:
                    pts = 0.0
                elif len(checked_boxes) == 1 and checked_boxes[0]["correct"] == 1:
                    pts = 1.0
                else:
                    pts = -0.5
                return pts, 1.0
            correct_positives = sum(1 for b in q_boxes if b["correct"] == 1)
            student_good = sum(1 for b in q_boxes if b["correct"] == 1 and b["is_checked"])
            student_bad = sum(1 for b in q_boxes if b["correct"] == 0 and b["is_checked"])
            if correct_positives > 0:
                pts = max(0.0, (student_good - 0.5 * student_bad) / correct_positives)
            else:
                pts = 1.0 if student_bad == 0 else 0.0
            return pts, 1.0

        # proportional
        if not is_multi:
            perfect = all(b["is_checked"] == (b["correct"] == 1) for b in q_boxes)
            return (1.0 if perfect else 0.0), 1.0
        correct_positives = sum(1 for b in q_boxes if b["correct"] == 1)
        student_good = sum(1 for b in q_boxes if b["correct"] == 1 and b["is_checked"])
        student_bad = sum(1 for b in q_boxes if b["correct"] == 0 and b["is_checked"])
        if correct_positives > 0:
            pts = max(0.0, (student_good - 0.5 * student_bad) / correct_positives)
        else:
            pts = 1.0 if student_bad == 0 else 0.0
        return pts, 1.0

    @classmethod
    def get_relevant_ambiguous_boxes(cls, boxes, scoring_mode="mz1"):
        """
        Retourne uniquement les cases AMBIGUOUS qui peuvent réellement changer la note.
        Exemple : un doute entre deux mauvaises réponses (ou sur une mauvaise réponse alors
        qu'une autre mauvaise réponse est déjà cochée / que la bonne n'est pas cochée en mz1)
        donne 0 point dans tous les cas et n'est donc pas un vrai doute.
        """
        by_qid = {}
        for b in boxes or []:
            by_qid.setdefault(b.get("qid"), []).append(b)

        relevant = []
        for q_boxes in by_qid.values():
            amb_indices = [i for i, b in enumerate(q_boxes) if b.get("status") == "AMBIGUOUS"]
            if not amb_indices:
                continue
            if len(amb_indices) > 6:
                relevant.extend(q_boxes[i] for i in amb_indices)
                continue

            scores = set()
            n_amb = len(amb_indices)
            for mask in range(1 << n_amb):
                sim_boxes = []
                amb_pos = {idx: bool((mask >> bit) & 1) for bit, idx in enumerate(amb_indices)}
                for i, b in enumerate(q_boxes):
                    if i in amb_pos:
                        sim_boxes.append({**b, "is_checked": amb_pos[i]})
                    else:
                        sim_boxes.append(b)
                pts, _ = cls.score_qcm_question(sim_boxes, scoring_mode=scoring_mode)
                scores.add(round(pts, 6))
                if len(scores) > 1:
                    break

            if len(scores) > 1:
                relevant.extend(q_boxes[i] for i in amb_indices)

        return relevant

    def score_copy(self, student_copy_data, expected_boxes=None, copy_id=None, expected_short_zones=None):
        """Calcule les points et la note /20 d'une copie (QCM, Réponses courtes binaires 0/1, ou mixte) avec détection d'incomplétude (C4)."""
        boxes = student_copy_data.get("boxes", [])
        short_answers = student_copy_data.get("short_answers", [])

        # C4 : Contrôle d'exhaustivité à partir du layout attendu
        is_complete = True
        status_msg = "Complète"
        missing_pages = set()

        if (expected_boxes is not None or expected_short_zones is not None) and copy_id is not None:
            copy_expected_boxes = [b for b in (expected_boxes or []) if b["copy"] == copy_id]
            copy_expected_short = [z for z in (expected_short_zones or []) if z["copy"] == copy_id]
            expected_qcm_qids = list(dict.fromkeys(b["qid"] for b in copy_expected_boxes))
            expected_short_qids = list(dict.fromkeys(z["qid"] for z in copy_expected_short))
            expected_pages = {b["page"] for b in copy_expected_boxes} | {z["page"] for z in copy_expected_short}
            scanned_pages = set(student_copy_data.get("pages_unwarped", {}).keys())
            missing_pages = expected_pages - scanned_pages
            if missing_pages:
                is_complete = False
                status_msg = f"⚠️ Incomplète (page(s) manquante(s) : {', '.join(map(str, sorted(missing_pages)))})"
        else:
            expected_qcm_qids = list(dict.fromkeys(b["qid"] for b in boxes))
            expected_short_qids = list(dict.fromkeys(sa["qid"] for sa in short_answers))

        questions_score = {}
        total_possible = 0.0
        total_points = 0.0

        for qid in expected_qcm_qids:
            q_boxes = [b for b in boxes if b["qid"] == qid]

            if not q_boxes:
                # Question absente du scan (page manquante ou illisible)
                questions_score[qid] = {
                    "points": 0.0,
                    "max": 1.0,
                    "is_correct": False,
                    "missing": True,
                    "type": "qcm",
                }
                total_possible += 1.0
                continue

            pts, max_pts = self.score_qcm_question(q_boxes, scoring_mode=self.scoring_mode)

            questions_score[qid] = {
                "points": pts,
                "max": max_pts,
                "is_correct": (pts == max_pts),
                "missing": False,
                "type": "qcm",
            }
            total_points += pts
            total_possible += max_pts

        # Notation binaire stricte (0 ou 1 pt) pour les réponses courtes
        short_by_qid = {sa["qid"]: sa for sa in short_answers}
        for qid in expected_short_qids:
            sa = short_by_qid.get(qid)
            if sa is None:
                questions_score[qid] = {
                    "points": 0.0,
                    "max": 1.0,
                    "is_correct": False,
                    "missing": True,
                    "type": "short",
                    "status": "MISSING",
                }
                total_possible += 1.0
                continue

            pts = get_short_answer_points(sa)
            is_corr = (pts >= 0.999)
            questions_score[qid] = {
                "points": pts,
                "max": 1.0,
                "is_correct": is_corr,
                "missing": False,
                "type": "short",
                "status": sa.get("status", "PENDING"),
            }
            total_points += pts
            total_possible += 1.0

        # M5 : Plancher à 0 pour garder total_points cohérent avec grade / note_20
        total_points = max(0.0, total_points)
        note_20 = round((total_points / total_possible * 20.0), 2) if total_possible > 0 else 0.0
        if self.grade_scale is not None and self.grade_scale > 0:
            grade_max = float(self.grade_scale)
        else:
            grade_max = float(total_possible) if total_possible > 0 else 20.0
        grade = round((total_points / total_possible * grade_max), 2) if total_possible > 0 else 0.0

        return {
            "student_id": student_copy_data.get("student_id", ""),
            "copy_id": copy_id if copy_id is not None else student_copy_data.get("copy_id", 0),
            "total_points": round(total_points, 2),
            "total_possible": total_possible,
            "grade": max(0.0, grade),
            "grade_max": round(grade_max, 2),
            "note_20": max(0.0, note_20),
            "is_complete": is_complete,
            "status": status_msg,
            "questions": questions_score
        }

    def compute_class_statistics(self, all_scores):
        """Calcule la moyenne, médiane et le taux de réussite par question sans plantage (R2)."""
        if not all_scores:
            return {}

        grade_pairs = [self.get_score_grade(s) for s in all_scores.values()]
        notes = [g for g, _ in grade_pairs]
        grade_max = max((gm for _, gm in grade_pairs), default=20.0)
        mean = float(np.mean(notes))
        median = float(np.median(notes))
        mini = float(np.min(notes))
        maxi = float(np.max(notes))

        # R2 : Collecte sécurisée de tous les IDs de questions à travers toutes les copies
        all_qids = sorted(list(set(qid for s in all_scores.values() for qid in s.get("questions", {}))))
        stats_per_q = {}
        skill_totals = {}
        for qid in all_qids:
            candidates = [s for s in all_scores.values() if qid in s.get("questions", {})]
            if candidates:
                success_count = sum(1 for s in candidates if s["questions"][qid]["is_correct"])
                stats_per_q[qid] = round((success_count / len(candidates)) * 100.0, 1)
            else:
                success_count = 0
                stats_per_q[qid] = 0.0

            skill_id = normalize_skill_id(qid)
            ok_acc, cand_acc = skill_totals.get(skill_id, (0, 0))
            skill_totals[skill_id] = (ok_acc + success_count, cand_acc + len(candidates))

        skill_rates = {}
        for skill_id in sorted(skill_totals.keys()):
            total_ok, total_candidates = skill_totals[skill_id]
            if total_candidates > 0:
                skill_rates[skill_id] = round((total_ok / total_candidates) * 100.0, 1)
            else:
                skill_rates[skill_id] = 0.0

        return {
            "count": len(notes),
            "mean": round(mean, 2),
            "median": round(median, 2),
            "min": mini,
            "max": maxi,
            "grade_max": round(grade_max, 2),
            "question_success_rates": stats_per_q,
            "skill_success_rates": skill_rates,
            "has_ab_skill_groups": bool(len(skill_rates) < len(stats_per_q)),
        }

    def export_pronote_csv(self, all_scores, students_csv_path, output_csv_path):
        """Exporte les notes au format compatible avec Pronote."""
        students_info = {}
        if os.path.exists(students_csv_path):
            with open(students_csv_path, encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    sid = row.get("id", "").strip()
                    if sid:
                        students_info[sid] = {
                            "nom": row.get("nom", "").strip(),
                            "prenom": row.get("prenom", "").strip(),
                        }

        # M6 : Dédupliquer si un même student_id (non vide) apparaît sur plusieurs copies
        # On privilégie une copie complète face à une copie incomplète.
        dedup_entries = []
        sid_to_index = {}
        for copy_id, score_data in all_scores.items():
            sid = str(score_data.get("student_id") or "").strip()
            if sid:
                if sid in sid_to_index:
                    prev_idx = sid_to_index[sid]
                    prev_complete = dedup_entries[prev_idx][1].get("is_complete", True)
                    cur_complete = score_data.get("is_complete", True)
                    if cur_complete and not prev_complete:
                        dedup_entries[prev_idx] = (copy_id, score_data)
                    continue
                sid_to_index[sid] = len(dedup_entries)
            dedup_entries.append((copy_id, score_data))

        # Écriture du fichier Pronote
        out_dir = os.path.dirname(output_csv_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(output_csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["ID", "Nom", "Prénom", "Note", "Barème", "Remarque"])

            # Élèves ayant composé
            # Les copies sans identifiant élève (UNMATCHED / non associées) ne sont PAS
            # écrites : une ligne « Copie N » sans ID créerait un faux doublon avec l'élève
            # réel marqué « Abs ». Elles sont listées dans self.last_pronote_unmatched.
            scored_ids = set()
            unmatched = []
            default_bareme = "20"
            if dedup_entries:
                _, first_gm = self.get_score_grade(dedup_entries[0][1])
                default_bareme = self.format_grade(first_gm).replace(".", ",")
            elif self.grade_scale is not None and self.grade_scale > 0:
                default_bareme = self.format_grade(self.grade_scale).replace(".", ",")

            for copy_id, score_data in dedup_entries:
                sid = str(score_data.get("student_id") or "").strip()
                if not sid or sid.upper() == "UNMATCHED":
                    unmatched.append(copy_id)
                    continue
                scored_ids.add(sid)
                info = students_info.get(sid, {"nom": f"Copie {copy_id}", "prenom": ""})
                grade_val, grade_max = self.get_score_grade(score_data)
                note_num = round(max(0.0, float(grade_val)), 2)
                note_val = self.format_grade(note_num).replace(".", ",")
                bareme_val = self.format_grade(grade_max).replace(".", ",")
                remarque = "" if score_data.get("is_complete", True) else "Incomplète"
                writer.writerow([sid, info["nom"], info["prenom"], note_val, bareme_val, remarque])

            # Élèves absents
            for sid, info in students_info.items():
                if sid not in scored_ids:
                    writer.writerow([sid, info["nom"], info["prenom"], "Abs", default_bareme, ""])

        self.last_pronote_unmatched = unmatched
        if unmatched:
            logger.warning(
                "[Pronote] %d copie(s) sans élève associé exclue(s) du CSV : %s",
                len(unmatched),
                ", ".join(str(c) for c in unmatched),
            )
        return output_csv_path

    def build_pronote_clipboard_column(self, all_scores, students_csv_path, absent_token="Abs"):
        """Construit la colonne de notes prête à coller (Ctrl+V) dans Pronote.

        Respecte l'ordre exact des élèves dans students_csv_path (ordre alphabétique Pronote).
        Retourne un dict :
            {
                "text": str,
                "total": int,
                "present": int,
                "absent": int,
                "incomplete": list[str],
                "first_label": str,
                "last_label": str,
            }
        """
        if not students_csv_path or not os.path.exists(students_csv_path):
            raise FileNotFoundError(f"Liste d'élèves introuvable : {students_csv_path}")

        students = []
        with open(students_csv_path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                sid = (row.get("id") or "").strip()
                if sid:
                    students.append({
                        "id": sid,
                        "nom": (row.get("nom") or "").strip(),
                        "prenom": (row.get("prenom") or "").strip(),
                    })

        # Indexer par student_id en privilégiant les copies complètes
        by_sid = {}
        for _copy_id, score_data in (all_scores or {}).items():
            sid = str(score_data.get("student_id") or "").strip()
            if not sid or sid.upper() == "UNMATCHED":
                continue
            prev = by_sid.get(sid)
            if prev is None or (
                score_data.get("is_complete", True) and not prev.get("is_complete", True)
            ):
                by_sid[sid] = score_data

        lines = []
        present = 0
        absent = 0
        incomplete = []
        labels = []
        for st in students:
            sc = by_sid.get(st["id"])
            full_name = f"{st['nom']} {st['prenom']}".strip()
            if sc is None:
                val = absent_token
                absent += 1
            elif not sc.get("is_complete", True):
                val = ""
                incomplete.append(full_name or st["id"])
            else:
                grade_val, _ = self.get_score_grade(sc)
                note_num = round(max(0.0, float(grade_val)), 2)
                val = self.format_grade(note_num).replace(".", ",")
                present += 1
            lines.append(val)
            labels.append(f"{full_name} ({val or 'vide'})")

        return {
            "text": "\n".join(lines),
            "total": len(students),
            "present": present,
            "absent": absent,
            "incomplete": incomplete,
            "first_label": labels[0] if labels else "",
            "last_label": labels[-1] if labels else "",
        }

    def _write_pronote_group_csv(self, output_csv_path, group_students, scored_by_sid, default_bareme):
        """Écrit un fichier CSV Pronote pour un sous-ensemble d'élèves donné."""
        out_dir = os.path.dirname(output_csv_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)

        scored_rows = []
        absent_rows = []
        assigned_sids = set()

        for st in group_students:
            sid = str(st.get("id") or "").strip()
            nom = st.get("nom", "")
            prenom = st.get("prenom", "")
            if sid and sid in scored_by_sid:
                copy_id, score_data = scored_by_sid[sid]
                assigned_sids.add(sid)
                grade_val, grade_max = self.get_score_grade(score_data)
                note_num = round(max(0.0, float(grade_val)), 2)
                note_val = self.format_grade(note_num).replace(".", ",")
                bareme_val = self.format_grade(grade_max).replace(".", ",")
                remarque = "" if score_data.get("is_complete", True) else "Incomplète"
                scored_rows.append([sid, nom, prenom, note_val, bareme_val, remarque])
            else:
                if sid:
                    assigned_sids.add(sid)
                absent_rows.append([sid, nom, prenom, "Abs", default_bareme, ""])

        with open(output_csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["ID", "Nom", "Prénom", "Note", "Barème", "Remarque"])
            writer.writerows(scored_rows)
            writer.writerows(absent_rows)

        return {
            "total": len(scored_rows) + len(absent_rows),
            "scored": len(scored_rows),
            "absent": len(absent_rows),
            "assigned_sids": assigned_sids,
        }

    def export_pronote_split(
        self,
        results_dict,
        output_dir,
        students_pronote_csv=None,
        split_by="auto",
        source_group_csvs=None,
        base_filename="notes_pronote",
        base_dir=None,
        class_name=None,
    ):
        """
        Exporte les notes Pronote en fichiers éclatés par sous-groupes ou par colonne `Classe`.

        Args:
            results_dict: dict {copy_id: score_data} (même format que `all_scores`).
            output_dir: dossier de destination des CSV générés.
            students_pronote_csv: chemin vers le CSV élèves/Pronote de la classe courante
                (ex. `data/maths-specif_amc_pronote.csv`, `data/maths-specif.csv`, ou `students.csv`).
            split_by: "auto" (défaut), "groups", ou "classe".
            source_group_csvs: dict optionnel {group_name: csv_path} pour le mode "groups"/"auto".
            base_filename: préfixe des fichiers générés (défaut: "notes_pronote").
            base_dir: dossier racine du projet (optionnel, inféré depuis `students_pronote_csv` si absent).
            class_name: nom de la classe courante (optionnel, inféré depuis `students_pronote_csv` si absent).

        Returns:
            dict: {
                "mode": "groups" | "classe" | "single",
                "files": [{"label": str, "path": str, "count": int, "scored_count": int, "absent_count": int}],
                "unassigned_count": int,
            }
        """
        mode_norm = (split_by or "auto").strip().lower()
        if mode_norm == "class":
            mode_norm = "classe"
        elif mode_norm == "group":
            mode_norm = "groups"
        if mode_norm not in ("auto", "groups", "classe"):
            raise ValueError(f"Mode split_by invalide : {split_by!r} (attendu: 'auto', 'groups' ou 'classe').")

        clean_base = (base_filename or "notes_pronote").strip()
        if clean_base.lower().endswith(".csv"):
            clean_base = clean_base[:-4]
        clean_base = clean_base or "notes_pronote"

        inferred_base, inferred_class = _infer_base_dir_and_class(students_pronote_csv)
        eff_base_dir = base_dir or inferred_base
        eff_class_name = class_name or inferred_class

        # 1. Résoudre le roster principal de la classe
        roster_path = students_pronote_csv
        if (not roster_path or not os.path.exists(roster_path)) and eff_base_dir and eff_class_name:
            data_dir = os.path.join(eff_base_dir, "data")
            for cand in (
                f"{eff_class_name}_amc_pronote.csv",
                f"{eff_class_name}_amc.csv",
                f"{eff_class_name}.csv",
            ):
                p = os.path.join(data_dir, cand)
                if os.path.exists(p):
                    roster_path = p
                    break

        roster_students = _read_students_csv(roster_path) if (roster_path and os.path.exists(roster_path)) else []

        # Enrichir la colonne `Classe` depuis le fichier Pronote frère si le roster actif ne la contient pas
        if roster_students and not any(st.get("classe") for st in roster_students):
            pronote_candidates = []
            if roster_path:
                r_dir = os.path.dirname(os.path.abspath(roster_path))
                r_name = os.path.basename(roster_path)
                if r_name.lower().endswith("_amc.csv"):
                    stem = r_name[:-8]
                    pronote_candidates.append(os.path.join(r_dir, f"{stem}_amc_pronote.csv"))
                    pronote_candidates.append(os.path.join(r_dir, f"{stem}.csv"))
            if eff_base_dir and eff_class_name:
                d_dir = os.path.join(eff_base_dir, "data")
                pronote_candidates.append(os.path.join(d_dir, f"{eff_class_name}_amc_pronote.csv"))
                pronote_candidates.append(os.path.join(d_dir, f"{eff_class_name}.csv"))

            for p_cand in pronote_candidates:
                if p_cand and os.path.exists(p_cand) and os.path.abspath(p_cand) != os.path.abspath(roster_path or ""):
                    extra_rows = _read_students_csv(p_cand)
                    classe_by_key = {st["key"]: st["classe"] for st in extra_rows if st.get("key") and st.get("classe")}
                    if classe_by_key:
                        for st in roster_students:
                            if not st.get("classe") and st.get("key") in classe_by_key:
                                st["classe"] = classe_by_key[st["key"]]
                        break

        students_by_id = {}
        students_by_key = {}
        for st in roster_students:
            sid = str(st.get("id") or "").strip()
            if sid:
                students_by_id[sid] = st
            if st.get("key") and st["key"] not in students_by_key:
                students_by_key[st["key"]] = st

        # 2. Dédupliquer results_dict (même règle que export_pronote_csv)
        dedup_entries = []
        sid_to_index = {}
        for copy_id, score_data in (results_dict or {}).items():
            sid = str(score_data.get("student_id") or "").strip()
            if sid:
                if sid in sid_to_index:
                    prev_idx = sid_to_index[sid]
                    prev_complete = dedup_entries[prev_idx][1].get("is_complete", True)
                    cur_complete = score_data.get("is_complete", True)
                    if cur_complete and not prev_complete:
                        dedup_entries[prev_idx] = (copy_id, score_data)
                    continue
                sid_to_index[sid] = len(dedup_entries)
            dedup_entries.append((copy_id, score_data))

        scored_by_sid = {}
        unmatched_copies = []
        default_bareme = "20"
        if dedup_entries:
            _, first_gm = self.get_score_grade(dedup_entries[0][1])
            default_bareme = self.format_grade(first_gm).replace(".", ",")
        elif self.grade_scale is not None and self.grade_scale > 0:
            default_bareme = self.format_grade(self.grade_scale).replace(".", ",")

        for copy_id, score_data in dedup_entries:
            sid = str(score_data.get("student_id") or "").strip()
            if not sid or sid.upper() == "UNMATCHED":
                unmatched_copies.append(copy_id)
                continue
            scored_by_sid[sid] = (copy_id, score_data)

        self.last_pronote_unmatched = unmatched_copies

        # 3. Résoudre les sous-groupes candidats et les classes candidates
        groups_map = {}
        if source_group_csvs:
            groups_map = {str(k): v for k, v in source_group_csvs.items() if v and os.path.exists(v)}
        elif mode_norm in ("groups", "auto") and eff_base_dir and eff_class_name:
            groups_map = detect_matching_subgroups(eff_base_dir, eff_class_name)

        classes_map = {}
        for st in roster_students:
            cls_val = (st.get("classe") or "").strip()
            if cls_val:
                classes_map.setdefault(cls_val, []).append(st)

        # 4. Déterminer le mode effectif
        if mode_norm == "groups":
            effective_mode = "groups"
        elif mode_norm == "classe":
            effective_mode = "classe"
        else:
            if len(groups_map) >= 2:
                effective_mode = "groups"
            elif len(classes_map) >= 2:
                effective_mode = "classe"
            else:
                effective_mode = "single"

        os.makedirs(output_dir, exist_ok=True)
        exported_files = []
        assigned_sids = set()

        if effective_mode == "groups":
            for grp_label in sorted(groups_map.keys()):
                grp_csv = groups_map[grp_label]
                grp_raw_students = _read_students_csv(grp_csv)
                resolved_group = []
                for gst in grp_raw_students:
                    matched_roster = students_by_key.get(gst.get("key"))
                    if matched_roster is not None:
                        resolved_group.append(matched_roster)
                    elif not students_by_id and gst.get("id"):
                        resolved_group.append(gst)
                    else:
                        # Élève présent dans le sous-groupe mais absent du roster fusionné
                        resolved_group.append({
                            "id": "",
                            "nom": gst.get("nom", ""),
                            "prenom": gst.get("prenom", ""),
                            "classe": gst.get("classe", ""),
                            "key": gst.get("key", ()),
                        })

                safe_lbl = _sanitize_export_label(grp_label)
                out_path = os.path.join(output_dir, f"{clean_base}_{safe_lbl}.csv")
                stats_w = self._write_pronote_group_csv(out_path, resolved_group, scored_by_sid, default_bareme)
                assigned_sids.update(stats_w["assigned_sids"])
                exported_files.append({
                    "label": grp_label,
                    "path": out_path,
                    "count": stats_w["total"],
                    "scored_count": stats_w["scored"],
                    "absent_count": stats_w["absent"],
                })

        elif effective_mode == "classe":
            for cls_label in sorted(classes_map.keys()):
                cls_students = classes_map[cls_label]
                safe_lbl = _sanitize_export_label(cls_label)
                out_path = os.path.join(output_dir, f"{clean_base}_{safe_lbl}.csv")
                stats_w = self._write_pronote_group_csv(out_path, cls_students, scored_by_sid, default_bareme)
                assigned_sids.update(stats_w["assigned_sids"])
                exported_files.append({
                    "label": cls_label,
                    "path": out_path,
                    "count": stats_w["total"],
                    "scored_count": stats_w["scored"],
                    "absent_count": stats_w["absent"],
                })

        else:
            # Fallback "single" : export Pronote standard dans un fichier unique
            out_path = os.path.join(output_dir, f"{clean_base}.csv")
            single_label = eff_class_name or (next(iter(classes_map.keys())) if len(classes_map) == 1 else "classe")
            single_students = list(roster_students)
            known_sids = {str(st.get("id") or "").strip() for st in single_students}
            for sid, (copy_id, _) in scored_by_sid.items():
                if sid not in known_sids:
                    single_students.append({"id": sid, "nom": f"Copie {copy_id}", "prenom": "", "classe": "", "key": ()})
            stats_w = self._write_pronote_group_csv(out_path, single_students, scored_by_sid, default_bareme)
            assigned_sids.update(stats_w["assigned_sids"])
            exported_files.append({
                "label": single_label,
                "path": out_path,
                "count": stats_w["total"],
                "scored_count": stats_w["scored"],
                "absent_count": stats_w["absent"],
            })

        all_known_sids = set(students_by_id.keys()) | set(scored_by_sid.keys())
        unassigned_sids = all_known_sids - assigned_sids
        unassigned_count = len(unassigned_sids) + len(unmatched_copies)

        return {
            "mode": effective_mode,
            "files": exported_files,
            "unassigned_count": unassigned_count,
        }

    @staticmethod
    def _norm_elea_tokens(text):
        """Normalise un nom complet en tuple trié de mots sans accents ni ponctuation."""
        if not text:
            return ()
        nfkd = unicodedata.normalize("NFKD", str(text))
        ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
        tokens = re.findall(r"[a-z0-9]+", ascii_str.lower())
        return tuple(sorted(tokens))

    def export_elea_bundle(
        self,
        all_scores,
        students_csv_path,
        elea_worksheet_csv_path,
        copies_dir,
        output_csv_path,
        output_zip_path,
    ):
        """
        Génère le CSV de notes complété et le ZIP des copies PDF associées pour un Devoir Éléa (Moodle).
        Format attendu par Moodle dans le ZIP :
            <Nom complet>_<id_participant>_assignsubmission_file_copie_corrigee.pdf
        """
        from core.roster import read_roster

        students_info = {}
        if students_csv_path and os.path.exists(students_csv_path):
            roster = read_roster(students_csv_path, sort=False, format_names=False, keep_raw_ids=True)
            if not roster:
                roster = read_roster(students_csv_path, sort=False, format_names=False, keep_raw_ids=False)
            emails_by_idx: dict[int, str] = {}
            try:
                _sep, raw_rows = read_csv_rows(students_csv_path)
                if raw_rows:
                    hdr = [str(c).strip().lower() for c in raw_rows[0]]
                    email_col = next((i for i, h in enumerate(hdr) if h in ("email", "courriel", "mail")), -1)
                    if email_col >= 0:
                        for row_idx, r in enumerate(raw_rows[1:], start=1):
                            if email_col < len(r):
                                emails_by_idx[row_idx] = str(r[email_col] or "").strip().lower()
            except Exception:
                pass
            for idx, st in enumerate(roster, start=1):
                sid = str(st.get("id") or "").strip()
                if sid:
                    students_info[sid] = {
                        "nom": str(st.get("nom") or "").strip(),
                        "prenom": str(st.get("prenom") or "").strip(),
                        "email": emails_by_idx.get(idx, ""),
                    }

        by_email = {}
        by_tokens = {}
        all_roster_emails = set()
        all_roster_tokens = set()
        for info in students_info.values():
            if info.get("email"):
                all_roster_emails.add(info["email"])
            tok_all = self._norm_elea_tokens(f"{info['nom']} {info['prenom']}")
            if tok_all:
                all_roster_tokens.add(tok_all)
        unmatched_copies = []
        for copy_id, score_data in all_scores.items():
            sid = str(score_data.get("student_id") or "").strip()
            info = students_info.get(sid)
            if not sid or not info:
                unmatched_copies.append(copy_id)
                continue
            entry = {
                "copy_id": copy_id,
                "sid": sid,
                "score_data": score_data,
                "nom": info["nom"],
                "prenom": info["prenom"],
            }
            if info.get("email"):
                # Plusieurs copies pour un même e-mail : priorité à la copie complète
                # (même règle que la déduplication Pronote).
                prev = by_email.get(info["email"])
                if prev is None or (
                    score_data.get("is_complete", True)
                    and not prev["score_data"].get("is_complete", True)
                ):
                    by_email[info["email"]] = entry
            tok = self._norm_elea_tokens(f"{info['nom']} {info['prenom']}")
            if tok:
                by_tokens.setdefault(tok, []).append(entry)

        raw_text = None
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                with open(elea_worksheet_csv_path, encoding=enc) as f:
                    raw_text = f.read()
                break
            except UnicodeDecodeError:
                continue
        if raw_text is None:
            raise ValueError("Impossible de décoder le CSV Éléa (encodage inconnu).")

        first_line = raw_text.splitlines()[0] if raw_text.splitlines() else ""
        delimiter = ";" if first_line.count(";") > first_line.count(",") else ","

        rows = list(csv.reader(raw_text.splitlines(), delimiter=delimiter))
        if not rows:
            raise ValueError("La feuille d'évaluation Éléa est vide.")

        headers = rows[0]
        header_map = {h.strip().lower(): i for i, h in enumerate(headers)}

        def _col(*candidates):
            for c in candidates:
                if c.lower() in header_map:
                    return header_map[c.lower()]
            return None

        idx_id = _col("Identifiant", "Identifier")
        idx_name = _col("Nom complet", "Full name")
        idx_email = _col("Adresse de courriel", "Email address", "Courriel", "Email")
        idx_grade = _col("Note", "Grade")
        idx_max = _col("Note maximale", "Maximum Grade")

        if idx_name is None or idx_grade is None:
            raise ValueError(
                "Colonnes 'Nom complet' et 'Note' introuvables dans le CSV Éléa.\n"
                f"Colonnes détectées : {', '.join(headers)}"
            )

        use_comma = True
        if idx_max is not None:
            for r in rows[1:]:
                if idx_max < len(r) and "." in r[idx_max]:
                    use_comma = False
                    break

        matched_count = 0
        pdfs_added = 0
        elea_total = 0
        used_copy_ids = set()
        used_arcnames = set()
        detected_max_grade = None
        incomplete_skipped = []
        elea_only_participants = []

        with zipfile.ZipFile(output_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for r in rows[1:]:
                if not any(cell.strip() for cell in r):
                    continue
                elea_total += 1
                while len(r) < len(headers):
                    r.append("")

                row_max_grade = None
                if idx_max is not None and idx_max < len(r) and r[idx_max].strip():
                    try:
                        row_max_grade = float(r[idx_max].strip().replace(",", "."))
                        if detected_max_grade is None:
                            detected_max_grade = row_max_grade
                    except ValueError:
                        pass

                full_name = r[idx_name].strip()
                email_val = r[idx_email].strip().lower() if idx_email is not None else ""
                raw_ident = r[idx_id].strip() if idx_id is not None else ""
                m_pid = re.search(r"(\d+)", raw_ident)
                participant_id = m_pid.group(1) if m_pid else raw_ident

                entry = None
                if email_val and email_val in by_email:
                    entry = by_email[email_val]
                else:
                    tok = self._norm_elea_tokens(full_name)
                    cands = by_tokens.get(tok, [])
                    if len(cands) == 1:
                        entry = cands[0]
                    elif len(cands) > 1:
                        for c in cands:
                            if c["copy_id"] not in used_copy_ids:
                                entry = c
                                break

                if students_info:
                    tok_row = self._norm_elea_tokens(full_name)
                    in_roster = (email_val and email_val in all_roster_emails) or (
                        tok_row and tok_row in all_roster_tokens
                    )
                    if not in_roster and full_name:
                        elea_only_participants.append({"name": full_name, "participant_id": participant_id})

                if entry is not None:
                    matched_count += 1
                    used_copy_ids.add(entry["copy_id"])
                    score_data = entry["score_data"]
                    if score_data.get("is_complete", True):
                        raw_pts = max(0.0, float(score_data.get("total_points", 0.0)))
                        raw_max = float(score_data.get("total_possible", 0.0))
                        target_max = row_max_grade if (row_max_grade is not None and row_max_grade > 0) else None
                        if target_max is not None and raw_max > 0:
                            if abs(target_max - raw_max) < 0.01:
                                exported_val = raw_pts
                            elif abs(target_max - 20.0) < 0.01:
                                exported_val = float(score_data.get("note_20", 0.0))
                            else:
                                exported_val = round((raw_pts / raw_max) * target_max, 2)
                        else:
                            exported_val = raw_pts
                        exported_val = max(0.0, exported_val)
                        note_str = f"{exported_val:.2f}"
                        if use_comma:
                            note_str = note_str.replace(".", ",")
                        r[idx_grade] = note_str
                    else:
                        # Copie incomplète : note laissée vide dans Éléa (PDF tout de même ajouté)
                        incomplete_skipped.append(full_name or entry["copy_id"])

                    pdf_path = os.path.join(copies_dir, f"copie_{entry['copy_id']}_corrige.pdf") if copies_dir else ""
                    if pdf_path and os.path.exists(pdf_path) and participant_id:
                        safe_name = re.sub(r'[:*?"<>|/\\]+', "-", full_name).strip() or "eleve"
                        safe_pid = re.sub(r'[:*?"<>|/\\]+', "-", str(participant_id)).strip()
                        arcname = f"{safe_name}_{safe_pid}_assignsubmission_file_copie_corrigee.pdf"
                        dup_idx = 2
                        while arcname in used_arcnames:
                            arcname = f"{safe_name}_{safe_pid}_{dup_idx}_assignsubmission_file_copie_corrigee.pdf"
                            dup_idx += 1
                        used_arcnames.add(arcname)
                        zf.write(pdf_path, arcname=arcname)
                        pdfs_added += 1

        with open(output_csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=delimiter)
            writer.writerows(rows)

        missing_from_elea = []
        for copy_id, score_data in all_scores.items():
            if copy_id in used_copy_ids:
                continue
            sid = str(score_data.get("student_id") or "").strip()
            info = students_info.get(sid)
            if not sid or not info:
                continue
            full = f"{info['nom']} {info['prenom']}".strip()
            missing_from_elea.append({"copy_id": str(copy_id), "student_id": sid, "name": full})

        return {
            "elea_total": elea_total,
            "matched": matched_count,
            "pdfs_added": pdfs_added,
            "unmatched_copies": unmatched_copies,
            "incomplete_skipped": incomplete_skipped,
            "missing_from_elea": missing_from_elea,
            "missing_from_elea_copies": [m["copy_id"] for m in missing_from_elea],
            "elea_only_participants": elea_only_participants,
            "elea_only_count": len(elea_only_participants),
            "max_grade": detected_max_grade,
        }

    @staticmethod
    def _compute_short_side_region(sa_bbox, page_short, img_w):
        """Calcule la zone horizontale libre à droite d'un cadre de réponse courte."""
        x, y, w, h = sa_bbox
        side_gap = 14
        side_x = x + w + side_gap
        max_right = img_w - 20
        for other in page_short:
            ox, oy, ow, oh = other["bbox"]
            if ox > x + w and oy < (y + h + 40) and (oy + oh) > (y - 40):
                max_right = min(max_right, ox - 16)
        avail_w = max(0, max_right - side_x)
        return side_x, avail_w, max_right

    @classmethod
    def annotate_page_image(cls, img_bgr, page_boxes, page_short, answer_key=None, highlight_qid=None, show_doubt=False):
        """
        Annote une page redressée (cases QCM + cadres réponses courtes avec badges/attendus sur le côté).
        Si show_doubt=True (visionneuse enseignant), les réponses en statut DOUBT sont encadrées en orange.
        Retourne une nouvelle image BGR annotée.
        """
        annotated = img_bgr.copy()
        img_h, img_w = annotated.shape[:2]

        # 1. Annoter chaque case QCM
        for b in page_boxes:
            x, y, w, h = b["bbox"]
            is_checked = b["is_checked"]
            is_correct = (b["correct"] == 1)

            if is_checked and is_correct:
                cv2.rectangle(annotated, (x - 2, y - 2), (x + w + 2, y + h + 2), (0, 180, 0), 3)
                cv2.putText(annotated, "V", (x + 8, y + h - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 180, 0), 2)
            elif is_checked and not is_correct:
                cv2.rectangle(annotated, (x - 2, y - 2), (x + w + 2, y + h + 2), (0, 0, 220), 3)
                cv2.line(annotated, (x, y), (x + w, y + h), (0, 0, 220), 2)
                cv2.line(annotated, (x + w, y), (x, y + h), (0, 0, 220), 2)
            elif not is_checked and is_correct:
                cv2.rectangle(annotated, (x - 3, y - 3), (x + w + 3, y + h + 3), (220, 100, 0), 3)

        # 1b. Annoter chaque cadre de réponse courte (0 / 0,5 / 1 pt + corrigé UTF-8 SUR LE CÔTÉ du cadre)
        if page_short:
            for sa in page_short:
                x, y, w, h = sa["bbox"]
                pts = get_short_answer_points(sa)
                is_doubt = show_doubt and (sa.get("status") == "DOUBT")
                if is_doubt:
                    color_bgr = (0, 140, 255)  # Orange vif : à vérifier par l'enseignant
                elif pts >= 0.999:
                    color_bgr = (0, 170, 0)
                elif pts > 0.0:
                    color_bgr = (0, 140, 235)
                else:
                    color_bgr = (0, 0, 210)
                cv2.rectangle(annotated, (x - 2, y - 2), (x + w + 2, y + h + 2), color_bgr, 4)
                if highlight_qid and sa.get("qid") == highlight_qid:
                    cv2.rectangle(annotated, (x - 10, y - 10), (x + w + 10, y + h + 10), (0, 140, 255), 6)

            pil_page = Image.fromarray(cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB))
            draw = ImageDraw.Draw(pil_page)
            font_status_lg = _load_utf8_font(size=24, bold=True)
            font_exp_lg = _load_utf8_font(size=21, bold=False)
            font_status_sm = _load_utf8_font(size=20, bold=True)
            font_exp_sm = _load_utf8_font(size=18, bold=False)

            for sa in page_short:
                x, y, w, h = sa["bbox"]
                pts = get_short_answer_points(sa)
                is_corr = (pts >= 0.999)
                is_partial = (0.0 < pts < 0.999)
                side_x, avail_w, max_right = cls._compute_short_side_region((x, y, w, h), page_short, img_w)

                use_side = avail_w >= 145
                if use_side and avail_w >= 260:
                    f_status, f_exp = font_status_lg, font_exp_lg
                else:
                    f_status, f_exp = font_status_sm, font_exp_sm

                max_txt_w = (avail_w - 10) if use_side else max(200, w)
                line_specs = []
                is_doubt = show_doubt and (sa.get("status") == "DOUBT")
                if is_doubt:
                    pts_lbl = cls.format_grade(pts).replace(".", ",")
                    line_specs.append((f"? Doute ({pts_lbl} pt)", (215, 105, 0), f_status))
                    exp_rgb = (180, 90, 0)
                elif is_corr:
                    line_specs.append(("✓ +1 pt", (0, 145, 0), f_status))
                else:
                    if is_partial:
                        pts_lbl = cls.format_grade(pts).replace(".", ",")
                        line_specs.append((f"◐ +{pts_lbl} pt", (205, 105, 0), f_status))
                        exp_rgb = (180, 90, 0)
                    else:
                        line_specs.append(("✗ 0 pt", (200, 0, 0), f_status))
                        exp_rgb = (185, 0, 0)
                if is_doubt or not is_corr:
                    expected_disp = ""
                    raw_disp = ""
                    raw_latex = ""
                    if answer_key and sa["qid"] in answer_key:
                        ak_entry = answer_key[sa["qid"]]
                        raw_disp = (ak_entry.get("expected_display") or "").strip()
                        raw_latex = (ak_entry.get("expected_latex") or "").strip()
                        if raw_latex and (not raw_disp or "\\" in raw_disp):
                            expected_disp = latex_to_plain_display(raw_latex)
                        else:
                            expected_disp = raw_disp or latex_to_plain_display(raw_latex)
                    from core.math_render import render_expected_line_image

                    exp_px = 20 if use_side else 18
                    exp_img = render_expected_line_image(
                        "Attendu : ",
                        raw_latex or raw_disp,
                        font=f_exp,
                        font_px=exp_px,
                        color=exp_rgb,
                        max_width=max_txt_w,
                    )
                    if exp_img is not None:
                        line_specs.append(("__IMG__", exp_img, None))
                    elif expected_disp:
                        wrapped = _wrap_text_to_width(
                            draw,
                            f"Attendu : {expected_disp}",
                            f_exp,
                            max_width=max_txt_w,
                            max_lines=3,
                        )
                        for wline in wrapped:
                            line_specs.append((wline, exp_rgb, f_exp))

                # Mesurer chaque ligne pour centrer verticalement le bloc à côté du cadre
                line_gap = 4
                measured = []
                total_h = 0
                max_line_w = 0
                for txt, col, fnt in line_specs:
                    if txt == "__IMG__":
                        im_item = col
                        measured.append(("__IMG__", im_item, None, im_item.width, im_item.height, 0, 0))
                        total_h += im_item.height
                        max_line_w = max(max_line_w, im_item.width)
                        continue
                    bb = draw.textbbox((0, 0), txt, font=fnt)
                    lw = bb[2] - bb[0]
                    lh = bb[3] - bb[1]
                    measured.append((txt, col, fnt, lw, lh, bb[0], bb[1]))
                    total_h += lh
                    max_line_w = max(max_line_w, lw)
                if len(measured) > 1:
                    total_h += line_gap * (len(measured) - 1)

                if use_side:
                    badge_x = side_x
                    badge_y = y + (h - total_h) // 2
                    badge_y = max(6, min(img_h - total_h - 6, badge_y))
                else:
                    # Fallback en dessous du cadre (jamais au-dessus sur l'énoncé)
                    badge_x = x
                    badge_y = min(img_h - total_h - 6, y + h + 6)

                bg_x0 = max(4, badge_x - 5)
                bg_y0 = max(4, badge_y - 4)
                bg_x1 = min(max_right if use_side else (img_w - 4), badge_x + max_line_w + 6)
                bg_y1 = min(img_h - 4, badge_y + total_h + 5)
                draw.rectangle((bg_x0, bg_y0, bg_x1, bg_y1), fill=(255, 255, 255))

                cur_y = badge_y
                for txt, col, fnt, _lw, lh, ox, oy in measured:
                    if txt == "__IMG__":
                        pil_page.paste(col, (badge_x, cur_y), col)
                    else:
                        draw.text((badge_x - ox, cur_y - oy), txt, fill=col, font=fnt)
                    cur_y += lh + line_gap

            annotated = cv2.cvtColor(np.array(pil_page), cv2.COLOR_RGB2BGR)

        return annotated

    def generate_annotated_pdf(self, student_copy_data, score_data, output_pdf_path, answer_key=None):
        """Génère la copie corrigée annotée (JPEG léger, bandeau sur 1re page de chaque copie)."""
        unwarped_pages = student_copy_data["pages_unwarped"]
        boxes = student_copy_data.get("boxes", [])
        short_answers = student_copy_data.get("short_answers", [])

        annotated_images = []
        first_page_idx = min(unwarped_pages.keys()) if unwarped_pages else 1

        for page_num, raw_img in sorted(unwarped_pages.items()):
            # R8 : Décodage JPEG à la volée si compressé
            if isinstance(raw_img, np.ndarray) and raw_img.ndim == 1:
                img = cv2.imdecode(raw_img, cv2.IMREAD_COLOR)
            else:
                img = raw_img.copy() if raw_img is not None else None
            if img is None:
                logger.warning("[Annotation] Page %s non décodable : ignorée.", page_num)
                continue

            page_boxes = [b for b in boxes if b["page"] == page_num]
            page_short = [sa for sa in short_answers if sa["page"] == page_num]
            annotated = self.annotate_page_image(img, page_boxes, page_short, answer_key=answer_key)

            # 2. Bannière de score sur la première page de chaque copie (R4)
            # Positionnée à droite de la mire TL et à gauche du QR TR (adaptée A4 / A5)
            if page_num == first_page_idx:
                grade_val, grade_max = self.get_score_grade(score_data)
                g_str = self.format_grade(grade_val)
                gm_str = self.format_grade(grade_max)
                tot_pts = float(score_data.get("total_points", grade_val))
                tot_pos = float(score_data.get("total_possible", grade_max))
                same_scale = abs(grade_max - tot_pos) < 0.01

                if score_data.get("is_complete", True):
                    if same_scale:
                        note_str = f"Note : {g_str} / {gm_str}"
                    else:
                        note_str = (
                            f"Note : {g_str} / {gm_str}  "
                            f"({self.format_grade(tot_pts)}/{self.format_grade(tot_pos)} pts)"
                        )
                    banner_color = (0, 150, 0)
                else:
                    note_str = f"Note : {g_str} / {gm_str}  [INCOMPLETE]"
                    banner_color = (0, 100, 220)

                img_w = annotated.shape[1]
                is_a5_img = (img_w < 2100)
                if is_a5_img:
                    bx0, by0, bx1, by1 = 210, 32, min(img_w - 430, 1280), 108
                    cv2.rectangle(annotated, (bx0, by0), (bx1, by1), (245, 245, 245), -1)
                    cv2.rectangle(annotated, (bx0, by0), (bx1, by1), banner_color, 3)
                    cv2.putText(annotated, note_str, (bx0 + 16, by0 + 52), cv2.FONT_HERSHEY_SIMPLEX, 0.78, banner_color, 2)
                else:
                    cv2.rectangle(annotated, (320, 45), (1750, 135), (245, 245, 245), -1)
                    cv2.rectangle(annotated, (320, 45), (1750, 135), banner_color, 3)
                    cv2.putText(annotated, note_str, (340, 105), cv2.FONT_HERSHEY_SIMPLEX, 1.1, banner_color, 3)

            annotated_images.append(annotated)

        # R9 : Enregistrement léger à ~160 DPI en JPEG qualité 80
        # Format géométrique standardisé en A4 (595.28 x 841.89 pt) ou A5 (419.53 x 595.28 pt)
        is_a5_doc = bool(annotated_images) and (annotated_images[0].shape[1] < 2100)
        if is_a5_doc:
            pdf_w, pdf_h = 419.53, 595.28
            target_wh = (934, 1320)
        else:
            pdf_w, pdf_h = 595.28, 841.89
            target_wh = (1320, 1867)

        doc = pymupdf.open()
        page_rect = pymupdf.Rect(0, 0, pdf_w, pdf_h)
        for img in annotated_images:
            resized = cv2.resize(img, target_wh, interpolation=cv2.INTER_AREA)
            success, encoded = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if success:
                img_bytes = encoded.tobytes()
                pdf_page = doc.new_page(width=pdf_w, height=pdf_h)
                pdf_page.insert_image(page_rect, stream=img_bytes)

        if doc.page_count == 0:
            # Aucune page exploitable : PyMuPDF refuse d'enregistrer un PDF vide.
            doc.new_page(width=pdf_w, height=pdf_h)

        doc.save(output_pdf_path)
        doc.close()
        return output_pdf_path

    @staticmethod
    def merge_annotated_pdfs(copies_dir, output_pdf_path, ordered_copy_ids=None):
        """Fusionne les copies corrigées PDF dans l'ordre demandé en un seul fichier PDF."""
        if not copies_dir or not os.path.isdir(copies_dir):
            raise FileNotFoundError(f"Dossier des copies introuvable : {copies_dir}")

        if ordered_copy_ids is not None:
            pdf_files = []
            for cid in ordered_copy_ids:
                cand = os.path.join(copies_dir, f"copie_{cid}_corrige.pdf")
                if os.path.exists(cand):
                    pdf_files.append(cand)
        else:
            pdf_files = sorted(
                os.path.join(copies_dir, f)
                for f in os.listdir(copies_dir)
                if f.lower().endswith(".pdf")
            )

        if not pdf_files:
            raise RuntimeError("Aucune copie corrigée PDF disponible à fusionner.")

        parent = os.path.dirname(output_pdf_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        merged = pymupdf.open()
        try:
            for p in pdf_files:
                src = pymupdf.open(p)
                try:
                    merged.insert_pdf(src)
                finally:
                    src.close()
            merged.save(output_pdf_path, deflate=True)
        finally:
            merged.close()
        return output_pdf_path, len(pdf_files)

    @classmethod
    def export_class_report_pdf(
        cls,
        stats,
        all_scores,
        students_info,
        output_pdf_path,
        eval_title="",
        group_ab=True,
    ):
        """Génère un bilan de classe PDF (KPIs + histogramme + taux par compétence + tableau des élèves)."""
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.figure import Figure

        parent = os.path.dirname(output_pdf_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        grade_pairs = [cls.get_score_grade(s) for s in all_scores.values()]
        notes = [g for g, _ in grade_pairs]
        grade_max = float(stats.get("grade_max") or max((gm for _, gm in grade_pairs), default=20.0))
        gm_str = cls.format_grade(grade_max)

        with PdfPages(output_pdf_path) as pdf:
            # --- Page 1 : KPIs + Graphiques ---
            fig1 = Figure(figsize=(8.27, 11.69), dpi=150)  # A4 portrait
            fig1.patch.set_facecolor("white")
            title_txt = f"Bilan de Classe — {eval_title}" if eval_title else "Bilan de Classe"
            fig1.suptitle(title_txt, fontsize=14, fontweight="bold", y=0.96, color="#1a237e")

            kpi_txt = (
                f"Effectif : {stats.get('count', len(notes))} élèves   |   "
                f"Moyenne : {stats.get('mean', 0.0):.2f} / {gm_str}   |   "
                f"Médiane : {stats.get('median', 0.0):.2f} / {gm_str}   |   "
                f"Min : {cls.format_grade(stats.get('min', 0.0))}   |   "
                f"Max : {cls.format_grade(stats.get('max', 0.0))}"
            )
            fig1.text(0.5, 0.915, kpi_txt, ha="center", va="center", fontsize=10, fontweight="bold",
                      bbox=dict(boxstyle="round,pad=0.4", facecolor="#e8eaf6", edgecolor="#9fa8da"))

            ax1 = fig1.add_axes([0.11, 0.56, 0.80, 0.30])
            if grade_max <= 12:
                bins = [x - 0.5 for x in range(0, int(np.ceil(grade_max)) + 2)]
                xticks = list(range(0, int(np.ceil(grade_max)) + 1))
            else:
                step = 2 if grade_max <= 25 else max(2, int(round(grade_max / 10)))
                bins = list(range(0, int(np.ceil(grade_max)) + step + 1, step))
                xticks = list(range(0, int(np.ceil(grade_max)) + 1, step))
            if notes:
                ax1.hist(notes, bins=bins, color="#3498db", edgecolor="#1a5276", linewidth=1.0, alpha=0.85)
                ax1.axvline(stats.get("mean", 0), color="#e74c3c", linestyle="--", linewidth=1.8, label=f"Moyenne ({stats.get('mean', 0):.2f})")
                ax1.axvline(stats.get("median", 0), color="#27ae60", linestyle=":", linewidth=1.8, label=f"Médiane ({stats.get('median', 0):.2f})")
                ax1.legend(loc="upper left", fontsize=8)
            ax1.set_title(f"Distribution des notes (/{gm_str})", fontsize=11, fontweight="bold")
            ax1.set_xlabel("Note obtenue", fontsize=9)
            ax1.set_ylabel("Nombre d'élèves", fontsize=9)
            ax1.set_xticks(xticks)
            ax1.grid(True, linestyle=":", alpha=0.6)

            ax2 = fig1.add_axes([0.28, 0.09, 0.64, 0.39])
            skill_rates = stats.get("skill_success_rates") or {}
            q_rates = stats.get("question_success_rates") or {}
            rates = skill_rates if (group_ab and skill_rates) else q_rates
            if rates:
                sorted_items = sorted(rates.items(), key=lambda kv: kv[1])
                labels = [k for k, _ in sorted_items]
                vals = [v for _, v in sorted_items]
                colors = ["#27ae60" if v >= 70 else ("#f39c12" if v >= 40 else "#e74c3c") for v in vals]
                ax2.barh(labels, vals, color=colors, edgecolor="#333", height=0.65)
                ax2.set_xlim(0, 112)
                ax2.set_xlabel("Taux de réussite (%)", fontsize=9)
                ax2.set_title("Réussite par compétence / question", fontsize=11, fontweight="bold")
                ax2.tick_params(axis="y", labelsize=8)
                ax2.grid(True, axis="x", linestyle=":", alpha=0.6)
                for idx, v in enumerate(vals):
                    ax2.text(v + 2, idx, f"{v:.0f}%", va="center", fontsize=8, fontweight="bold")
            else:
                ax2.text(0.5, 0.5, "Aucune question analysée", ha="center", va="center")
                ax2.set_xticks([])
                ax2.set_yticks([])

            pdf.savefig(fig1)

            # --- Page 2 : Tableau récapitulatif des élèves ---
            rows_data = []
            for copy_id, sc in all_scores.items():
                sid = str(sc.get("student_id") or "").strip()
                st_label = students_info.get(sid, f"Copie #{copy_id}") if sid else f"Copie #{copy_id}"
                g_val, gm_val = cls.get_score_grade(sc)
                rows_data.append((
                    st_label,
                    str(copy_id),
                    f"{cls.format_grade(g_val).replace('.', ',')} / {cls.format_grade(gm_val)}",
                    f"{cls.format_grade(sc.get('total_points', 0)).replace('.', ',')} / {cls.format_grade(sc.get('total_possible', 0))}",
                    "Complète" if sc.get("is_complete", True) else "Incomplète",
                ))
            rows_data.sort(key=lambda r: r[0].lower())

            rows_per_page = 34
            for chunk_idx in range(0, max(1, len(rows_data)), rows_per_page):
                chunk = rows_data[chunk_idx:chunk_idx + rows_per_page]
                fig_t = Figure(figsize=(8.27, 11.69), dpi=150)
                fig_t.patch.set_facecolor("white")
                fig_t.suptitle(f"Résultats détaillés — {eval_title}", fontsize=13, fontweight="bold", y=0.96, color="#1a237e")
                ax_t = fig_t.add_axes([0.06, 0.05, 0.88, 0.87])
                ax_t.axis("off")
                if chunk:
                    tbl = ax_t.table(
                        cellText=chunk,
                        colLabels=["Élève", "Copie #", f"Note /{gm_str}", "Points", "Statut"],
                        colWidths=[0.40, 0.11, 0.16, 0.16, 0.17],
                        loc="upper center",
                        cellLoc="center",
                    )
                    tbl.auto_set_font_size(False)
                    tbl.set_fontsize(8.5)
                    tbl.scale(1.0, 1.35)
                    for (r, c), cell in tbl.get_celld().items():
                        if r == 0:
                            cell.set_facecolor("#1a237e")
                            cell.set_text_props(color="white", fontweight="bold")
                        elif r % 2 == 0:
                            cell.set_facecolor("#f5f7fa")
                        if r > 0 and c == 0:
                            cell.get_text().set_ha("left")
                pdf.savefig(fig_t)

        return output_pdf_path


def _norm_student_key(text):
    """Alias historique de utils.csv_helper.norm_student_key (tuple trié de mots ASCII)."""
    return norm_student_key(text)


def _split_full_name(full_name):
    """Alias historique : découpe « NOM Prénom » (utils.csv_helper.split_full_name, style AMC)."""
    return split_full_name(full_name, style="amc")


def _read_students_csv(csv_path):
    """
    Lit de manière robuste un CSV d'élèves (Pronote brut, `_amc_pronote.csv`, `_amc.csv`, `Nom;Prénom`).
    Retourne une liste de dicts: {"id", "nom", "prenom", "classe", "key"}.
    Lecture et détection des colonnes communes : utils.csv_helper.
    """
    header, rows, _delim = read_csv_rows(csv_path)
    if not header:
        return []

    cols = find_student_columns(header, first_match=True, full_name_aware=True)
    id_idx, nom_idx, prenom_idx = cols["id"], cols["nom"], cols["prenom"]
    classe_idx, full_idx = cols["classe"], cols["full"]

    has_split_cols = (nom_idx != -1 and prenom_idx != -1)
    if not has_split_cols and full_idx == -1:
        full_idx = 0

    students = []
    for row in rows:
        if not row or not any(cell.strip() for cell in row):
            continue

        if has_split_cols:
            if len(row) <= max(nom_idx, prenom_idx):
                continue
            nom = row[nom_idx].strip().strip('"').strip()
            prenom = row[prenom_idx].strip().strip('"').strip()
        else:
            if full_idx >= len(row):
                continue
            nom, prenom = split_full_name(row[full_idx], style="amc")

        if not nom and not prenom:
            continue

        if id_idx != -1 and id_idx < len(row) and row[id_idx].strip():
            sid = row[id_idx].strip()
        else:
            sid = str(len(students) + 1)

        classe = ""
        if classe_idx != -1 and classe_idx < len(row):
            classe = row[classe_idx].strip().strip('"').strip()

        students.append({
            "id": sid,
            "nom": nom,
            "prenom": prenom,
            "classe": classe,
            "key": norm_student_key(f"{nom} {prenom}"),
        })

    return students


def _sanitize_export_label(label):
    """Nettoie un label de classe ou de groupe pour l'utiliser dans un nom de fichier."""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(label or "").strip()).strip("_")
    return cleaned or "groupe"


def _infer_base_dir_and_class(csv_path):
    """Infère (base_dir, class_name) si csv_path pointe dans `<base_dir>/data/<class>[_amc[_pronote]].csv`."""
    if not csv_path:
        return None, None
    abs_p = os.path.abspath(csv_path)
    parent = os.path.dirname(abs_p)
    if os.path.basename(parent) != "data":
        return None, None
    base_dir = os.path.dirname(parent)
    fname = os.path.basename(abs_p)
    lower = fname.lower()
    for suffix in ("_amc_pronote.csv", "_pronote.csv", "_amc.csv", ".csv"):
        if lower.endswith(suffix):
            return base_dir, fname[:-len(suffix)]
    return base_dir, None


def detect_matching_subgroups(base_dir, class_name, min_overlap=0.8):
    """
    Inspecte `<base_dir>/data/*.csv` (hors `_amc.csv` / `_pronote.csv` et hors `class_name`)
    et détecte les classes sources dont au moins `min_overlap` (défaut 80%) des élèves
    appartiennent à `class_name`.

    Returns:
        dict[str, str]: mapping trié `{group_name: csv_path}` des sous-groupes détectés.
    """
    if not base_dir or not class_name:
        return {}
    data_dir = os.path.join(base_dir, "data")
    if not os.path.isdir(data_dir):
        return {}

    clean_name = str(class_name).strip()
    lower_cn = clean_name.lower()
    for suffix in ("_amc_pronote.csv", "_pronote.csv", "_amc.csv", ".csv"):
        if lower_cn.endswith(suffix):
            clean_name = clean_name[:-len(suffix)]
            break
    if not clean_name:
        return {}

    target_csv = None
    for cand in (f"{clean_name}.csv", f"{clean_name}_amc_pronote.csv", f"{clean_name}_amc.csv"):
        p = os.path.join(data_dir, cand)
        if os.path.exists(p):
            target_csv = p
            break
    if not target_csv:
        return {}

    target_students = _read_students_csv(target_csv)
    target_keys = {st["key"] for st in target_students if st.get("key")}
    if not target_keys:
        return {}

    matched = {}
    for fname in sorted(os.listdir(data_dir)):
        fl = fname.lower()
        if not fl.endswith(".csv"):
            continue
        if fl.endswith("_amc.csv") or fl.endswith("_pronote.csv"):
            continue
        cand_name = fname[:-4]
        if cand_name == clean_name:
            continue

        cand_path = os.path.join(data_dir, fname)
        if not os.path.isfile(cand_path):
            continue

        cand_students = _read_students_csv(cand_path)
        cand_keys = {st["key"] for st in cand_students if st.get("key")}
        if not cand_keys:
            continue
        # Un sous-groupe doit être strictement plus petit que la classe fusionnée
        if len(cand_keys) >= len(target_keys):
            continue

        overlap = len(cand_keys & target_keys) / float(len(cand_keys))
        if overlap >= float(min_overlap):
            matched[cand_name] = cand_path

    return matched


def export_pronote_split(
    results_dict,
    output_dir,
    students_pronote_csv=None,
    split_by="auto",
    source_group_csvs=None,
    base_filename="notes_pronote",
    base_dir=None,
    class_name=None,
    grader=None,
):
    """
    Fonction utilitaire publique déléguant à `Grader.export_pronote_split(...)`.
    """
    g = grader if grader is not None else Grader()
    return g.export_pronote_split(
        results_dict=results_dict,
        output_dir=output_dir,
        students_pronote_csv=students_pronote_csv,
        split_by=split_by,
        source_group_csvs=source_group_csvs,
        base_filename=base_filename,
        base_dir=base_dir,
        class_name=class_name,
    )
