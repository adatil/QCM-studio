#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fonctions utilitaires pures pour la mosaïque de correction des réponses courtes
et l'agrégation des statistiques par compétence (regroupement A/B et dyn-*).
"""

import json
import os
import re
import tempfile


def detect_version_badge(qid: str) -> str:
    """Retourne '[A]' si qid finit par '-A', '[B]' si '-B', sinon ''."""
    if not qid:
        return ""
    s = str(qid)
    if s.endswith("-A"):
        return "[A]"
    if s.endswith("-B"):
        return "[B]"
    return ""


def normalize_skill_id(qid: str) -> str:
    """
    Normalise un identifiant de question en identifiant de compétence :
    - retire le suffixe de version '-A' / '-B'
    - pour les IDs 'dyn-*', retire aussi un éventuel suffixe numérique de répétition
      ('-1', '-2', ...) avant '-A'/'-B' ou en fin de chaîne.

    Exemples :
        'dyn-calc-frac-add-2-A' -> 'dyn-calc-frac-add'
        'dyn-calc-frac-add-B'   -> 'dyn-calc-frac-add'
        'dyn-calc-frac-add-3'   -> 'dyn-calc-frac-add'
        '2nd-calc-01-A'         -> '2nd-calc-01'
    """
    if not qid:
        return ""
    s = str(qid).strip()
    if s.endswith("-A") or s.endswith("-B"):
        s = s[:-2]
    if s.startswith("dyn-"):
        s = re.sub(r"-\d+$", "", s)
    return s


def normalize_ai_text(raw: str) -> str:
    """
    Normalise légèrement une transcription IA (`ai_latex`) pour regrouper
    les réponses identiques : strip, suppression des '$' externes, espaces réduits.
    """
    if not raw:
        return ""
    s = str(raw).strip()
    while len(s) >= 2 and s.startswith("$") and s.endswith("$"):
        s = s[1:-1].strip()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def collect_global_doubts(scan_results: dict) -> list:
    """
    Retourne la liste triée de `(copy_id, copy_data, sa)` pour toutes les réponses
    courtes dont `sa.get("status") in ("DOUBT", "PENDING")` à travers tout le devoir,
    triée par `(qid, copy_id)`.
    """
    if not scan_results:
        return []
    items = []
    for copy_id, copy_data in scan_results.items():
        if not isinstance(copy_data, dict):
            continue
        for sa in copy_data.get("short_answers", []) or []:
            if sa.get("status", "PENDING") in ("DOUBT", "PENDING"):
                items.append((copy_id, copy_data, sa))
    items.sort(key=lambda x: (str(x[2].get("qid", "")), x[0]))
    return items


def confirm_all_ai_prechoices(scan_results: dict, qid: str | None = None) -> tuple[int, set]:
    """
    Passe `status = "VALIDATED"` sur les réponses courtes (de ``qid`` si fourni,
    sinon de tout le devoir) ayant `status in ("AUTO_CORRECT", "AUTO_INCORRECT")`.
    Retourne `(nb_confirmees, set_copy_ids_modifies)`.
    """
    if not scan_results:
        return 0, set()
    confirmed = 0
    modified_copies = set()
    for copy_id, copy_data in scan_results.items():
        if not isinstance(copy_data, dict):
            continue
        for sa in copy_data.get("short_answers", []) or []:
            if qid is not None and sa.get("qid") != qid:
                continue
            if sa.get("status") in ("AUTO_CORRECT", "AUTO_INCORRECT"):
                sa["status"] = "VALIDATED"
                confirmed += 1
                modified_copies.add(copy_id)
    return confirmed, modified_copies


def get_short_answer_points(sa: dict) -> float:
    """Retourne les points attribués à une réponse courte (0.0, 0.5 ou 1.0)."""
    if not isinstance(sa, dict):
        return 0.0
    if "points" in sa and sa["points"] is not None:
        try:
            return max(0.0, min(1.0, float(sa["points"])))
        except (TypeError, ValueError):
            pass
    return 1.0 if sa.get("is_correct") else 0.0


def apply_same_answer_decision(
    items: list, target_ai_latex: str, is_correct: bool = False, points: float = None
) -> tuple[int, set]:
    """
    Parmi `items` (liste de `(copy_id, copy_data, sa)`), pour tous ceux dont
    `normalize_ai_text(sa.get("ai_latex") or "") == normalize_ai_text(target_ai_latex)`
    (si non vide), attribue les points (`points` ou `1.0 if is_correct else 0.0`),
    met `sa["is_correct"]` et `sa["status"] = "VALIDATED"`.
    Retourne `(nb_modifies, set_copy_ids_modifies)`.
    """
    norm_target = normalize_ai_text(target_ai_latex)
    if not norm_target or not items:
        return 0, set()
    pts = (1.0 if bool(is_correct) else 0.0) if points is None else max(0.0, min(1.0, float(points)))
    decision = (pts >= 0.999)
    modified_count = 0
    modified_copies = set()
    for copy_id, _copy_data, sa in items:
        if normalize_ai_text(sa.get("ai_latex") or "") == norm_target:
            sa["points"] = pts
            sa["is_correct"] = decision
            sa["status"] = "VALIDATED"
            modified_count += 1
            modified_copies.add(copy_id)
    return modified_count, modified_copies


def group_identical_answers(items: list, min_count: int = 2) -> list:
    """
    Regroupe les réponses courtes ayant la même transcription IA normalisée non vide
    (avec au moins `min_count` copies), triées par effectif décroissant.
    """
    if not items:
        return []
    groups = {}
    for _copy_id, _copy_data, sa in items:
        raw = (sa.get("ai_latex") or "").strip()
        norm = normalize_ai_text(raw)
        if not norm:
            continue
        if norm not in groups:
            groups[norm] = {"norm": norm, "text": raw, "count": 0}
        groups[norm]["count"] += 1
    out = [g for g in groups.values() if g["count"] >= min_count]
    out.sort(key=lambda g: (-g["count"], g["text"]))
    return out


def count_same_answer(items: list, target_ai_latex: str) -> int:
    """Compte combien d'items ont la même transcription normalisée non vide."""
    norm_target = normalize_ai_text(target_ai_latex)
    if not norm_target or not items:
        return 0
    return sum(
        1
        for _copy_id, _copy_data, sa in items
        if normalize_ai_text(sa.get("ai_latex") or "") == norm_target
    )


def _detect_borderline_lazy(ai_latex: str, expected_latex: str, constraints: dict = None):
    """Appel paresseux à `detect_borderline_reason` pour éviter les imports lourds au chargement."""
    if not ai_latex or not expected_latex:
        return None, ""
    try:
        from core.short_answer_grader import detect_borderline_reason
        return detect_borderline_reason(ai_latex, expected_latex, constraints=constraints)
    except Exception:
        return None, ""


def collect_borderline_suggestions(items: list, q_meta: dict = None) -> list:
    """
    Regroupe les réponses non encore validées (`status != "VALIDATED"`) ayant soit un
    `borderline_code` / `detect_borderline_reason(...)` non nul, soit une fréquence >= 2
    parmi les réponses non correctes/douteuses.

    Retourne une liste triée par `(is_borderline desc, count desc)` de dicts :
        {"norm", "text", "count", "borderline_code", "borderline_reason", "copy_ids"}
    """
    if not items:
        return []

    q_meta = q_meta or {}
    expected_latex = q_meta.get("expected_latex") or ""
    constraints = q_meta.get("constraints") or {}

    groups = {}
    for copy_id, _copy_data, sa in items:
        if not isinstance(sa, dict):
            continue
        status = sa.get("status", "PENDING")
        if status == "VALIDATED" or status == "BLANK" or sa.get("is_blank", False):
            continue

        raw = (sa.get("ai_latex") or "").strip()
        norm = normalize_ai_text(raw)
        if not norm:
            continue

        is_auto_correct = (status == "AUTO_CORRECT" and bool(sa.get("is_correct")))
        bl_code = sa.get("borderline_code") or None
        bl_reason = (sa.get("borderline_reason") or "").strip()

        if not bl_code and not is_auto_correct and expected_latex:
            bl_code, bl_reason = _detect_borderline_lazy(raw, expected_latex, constraints=constraints)

        if is_auto_correct and not bl_code:
            continue

        if norm not in groups:
            groups[norm] = {
                "norm": norm,
                "text": raw,
                "count": 0,
                "borderline_code": bl_code,
                "borderline_reason": bl_reason,
                "copy_ids": [],
            }
        g = groups[norm]
        g["count"] += 1
        if copy_id not in g["copy_ids"]:
            g["copy_ids"].append(copy_id)
        if bl_code and not g["borderline_code"]:
            g["borderline_code"] = bl_code
            g["borderline_reason"] = bl_reason

    out = [
        g for g in groups.values()
        if g["borderline_code"] is not None or g["count"] >= 2
    ]
    out.sort(key=lambda g: (0 if g["borderline_code"] else 1, -g["count"], g["text"]))
    return out


def _normalize_accepted_variants_list(raw_list) -> list:
    """Normalise une liste de variantes acceptées en [{"latex": ..., "points": ...}] sans doublon."""
    if not isinstance(raw_list, list):
        return []
    out = []
    seen = {}
    for entry in raw_list:
        if isinstance(entry, dict):
            raw_latex = entry.get("latex") or ""
            try:
                pts = max(0.0, min(1.0, float(entry.get("points", 1.0))))
            except (TypeError, ValueError):
                pts = 1.0
        elif isinstance(entry, str):
            raw_latex = entry
            pts = 1.0
        else:
            continue
        norm = normalize_ai_text(raw_latex)
        if not norm:
            continue
        if norm in seen:
            out[seen[norm]]["points"] = pts
        else:
            seen[norm] = len(out)
            out.append({"latex": norm, "points": pts})
    return out


def load_accepted_variants(answer_key_path: str, qid: str) -> list:
    """
    Charge la liste des variantes acceptées pour `qid` depuis `answer_key.json`.
    Retourne une liste de dicts `[{"latex": str, "points": float}, ...]`.
    """
    if not answer_key_path or not qid or not os.path.exists(answer_key_path):
        return []
    try:
        with open(answer_key_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    q_meta = data.get(qid)
    if not isinstance(q_meta, dict):
        return []
    return _normalize_accepted_variants_list(q_meta.get("accepted_variants"))


def save_accepted_variant(
    answer_key_path: str, qid: str, variant_latex: str, points: float = 1.0
) -> list:
    """
    Persiste une variante acceptée dans `answer_key.json` sous `answer_key[qid]["accepted_variants"]`
    sans doublon (déduplication par `normalize_ai_text`).
    Retourne la liste à jour des variantes acceptées pour `qid`.
    """
    norm = normalize_ai_text(variant_latex)
    if not answer_key_path or not qid or not norm:
        return load_accepted_variants(answer_key_path, qid)

    try:
        pts = max(0.0, min(1.0, float(points)))
    except (TypeError, ValueError):
        pts = 1.0

    data = {}
    if os.path.exists(answer_key_path):
        try:
            with open(answer_key_path, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}

    if not isinstance(data.get(qid), dict):
        data[qid] = {"qid": qid}

    variants = _normalize_accepted_variants_list(data[qid].get("accepted_variants"))
    updated = False
    for v in variants:
        if normalize_ai_text(v["latex"]) == norm:
            v["points"] = pts
            updated = True
            break
    if not updated:
        variants.append({"latex": norm, "points": pts})

    data[qid]["accepted_variants"] = variants

    parent_dir = os.path.dirname(os.path.abspath(answer_key_path))
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".ak_", suffix=".json", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, answer_key_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return variants


def build_class_common_errors_report(
    scan_results: dict,
    answer_key: dict,
    class_name: str = "",
    eval_title: str = "",
    top_n: int = 3,
) -> tuple[str, dict]:
    """
    Génère un mini-bilan « Erreurs fréquentes de la classe » pour les questions courtes.

    Retourne `(markdown_str, report_dict)` où `report_dict` contient :
        {
            "class_name": str,
            "eval_title": str,
            "total_copies": int,
            "questions": [
                {
                    "qid": str,
                    "expected": str,
                    "statement": str,
                    "total": int,
                    "answered": int,
                    "blank_count": int,
                    "correct_count": int,
                    "partial_count": int,
                    "incorrect_count": int,
                    "success_rate": float,
                    "top_errors": [
                        {
                            "norm": str,
                            "text": str,
                            "count": int,
                            "pct": float,
                            "borderline_code": str | None,
                            "borderline_reason": str,
                        },
                        ...
                    ],
                },
                ...
            ],
        }
    """
    scan_results = scan_results or {}
    answer_key = answer_key or {}
    top_n = max(1, int(top_n))

    by_qid = {}
    total_copies = 0
    for _copy_id, copy_data in scan_results.items():
        if not isinstance(copy_data, dict):
            continue
        total_copies += 1
        for sa in copy_data.get("short_answers", []) or []:
            if not isinstance(sa, dict):
                continue
            qid = sa.get("qid")
            if not qid:
                continue
            by_qid.setdefault(qid, []).append(sa)

    ordered_qids = [qid for qid in answer_key.keys() if qid in by_qid]
    for qid in sorted(by_qid.keys()):
        if qid not in ordered_qids:
            ordered_qids.append(qid)

    questions_report = []
    for qid in ordered_qids:
        q_items = by_qid[qid]
        q_meta = answer_key.get(qid) if isinstance(answer_key.get(qid), dict) else {}
        expected_latex = q_meta.get("expected_latex") or ""
        expected_disp = (q_meta.get("expected_display") or expected_latex or "").strip()
        statement = (q_meta.get("statement_text") or q_meta.get("statement_latex") or "").strip()
        constraints = q_meta.get("constraints") or {}

        total = len(q_items)
        blank_count = 0
        correct_count = 0
        partial_count = 0
        incorrect_count = 0
        sum_points = 0.0
        err_groups = {}

        for sa in q_items:
            pts = get_short_answer_points(sa)
            sum_points += pts
            is_blank = bool(sa.get("is_blank", False)) or sa.get("status") == "BLANK"
            if is_blank:
                blank_count += 1
                continue
            if pts >= 0.999:
                correct_count += 1
                continue
            if pts > 0.0:
                partial_count += 1
            else:
                incorrect_count += 1

            raw = (sa.get("ai_latex") or "").strip()
            norm = normalize_ai_text(raw)
            if not norm:
                continue
            bl_code = sa.get("borderline_code") or None
            bl_reason = (sa.get("borderline_reason") or "").strip()
            if not bl_code and expected_latex:
                bl_code, bl_reason = _detect_borderline_lazy(raw, expected_latex, constraints=constraints)

            if norm not in err_groups:
                err_groups[norm] = {
                    "norm": norm,
                    "text": raw,
                    "count": 0,
                    "borderline_code": bl_code,
                    "borderline_reason": bl_reason,
                }
            g = err_groups[norm]
            g["count"] += 1
            if bl_code and not g["borderline_code"]:
                g["borderline_code"] = bl_code
                g["borderline_reason"] = bl_reason

        answered = total - blank_count
        success_rate = round(100.0 * sum_points / total, 1) if total > 0 else 0.0

        sorted_errs = sorted(err_groups.values(), key=lambda g: (-g["count"], g["text"]))[:top_n]
        top_errors = [
            {
                "norm": g["norm"],
                "text": g["text"],
                "count": g["count"],
                "pct": round(100.0 * g["count"] / total, 1) if total > 0 else 0.0,
                "borderline_code": g["borderline_code"],
                "borderline_reason": g["borderline_reason"],
            }
            for g in sorted_errs
        ]

        questions_report.append(
            {
                "qid": qid,
                "expected": expected_disp,
                "statement": statement,
                "total": total,
                "answered": answered,
                "blank_count": blank_count,
                "correct_count": correct_count,
                "partial_count": partial_count,
                "incorrect_count": incorrect_count,
                "success_rate": success_rate,
                "top_errors": top_errors,
            }
        )

    report_dict = {
        "class_name": class_name or "",
        "eval_title": eval_title or "",
        "total_copies": total_copies,
        "questions": questions_report,
    }

    # Génération du Markdown prêt à projeter au tableau
    header_parts = ["Erreurs fréquentes de la classe"]
    if class_name:
        header_parts.append(class_name)
    if eval_title:
        header_parts.append(eval_title)
    lines = [f"# {' — '.join(header_parts)}", ""]
    lines.append(
        f"*{total_copies} copie(s) analysée(s) · {len(questions_report)} question(s) courte(s)*"
    )
    lines.append("")

    if not questions_report:
        lines.append("Aucune réponse courte analysée.")
    else:
        for q in questions_report:
            lines.append(
                f"## {q['qid']} — Réussite : {q['success_rate']:.1f}% ({q['correct_count']}/{q['total']})"
            )
            if q["expected"]:
                lines.append(f"- **Attendu :** `{q['expected']}`")
            if q["blank_count"] > 0:
                lines.append(f"- **Non répondu :** {q['blank_count']} élève(s)")
            if q["top_errors"]:
                lines.append("- **Erreurs les plus fréquentes :**")
                for err in q["top_errors"]:
                    bl_suffix = f" — _{err['borderline_reason']}_" if err["borderline_reason"] else ""
                    lines.append(
                        f"  - `{err['text']}` : {err['count']} élève(s) ({err['pct']:.1f}%){bl_suffix}"
                    )
            else:
                lines.append("- Aucune erreur transcrite observée.")
            lines.append("")

    return "\n".join(lines).strip() + "\n", report_dict
