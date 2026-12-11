# SPDX-License-Identifier: AGPL-3.0-or-later
"""Constitution et persistance des groupes de besoins pour la remédiation.

À partir des taux de réussite par élève et par compétence (voir
:func:`core.student_tracker.collect_class_skills_tracking`) :

- **non acquis** : taux < 40 % ; **fragile** : 40 % ≤ taux < 70 % ; **acquis** : taux ≥ 70 % ;
- chaque élève évalué reçoit un **profil de gravité** (nombre de compétences non acquises et
  fragiles) qui détermine un groupe unique (groupes disjoints, utilisables directement en classe) :

  * « Remise à niveau globale » (``need-global``) : élèves en difficulté sur l'ensemble du
    programme (≥ 3 compétences non acquises représentant au moins la moitié de leurs compétences
    évaluées, lorsque la classe a au moins 3 compétences évaluées). Le groupe couvre les
    compétences non acquises les plus fréquentes / faibles de ces élèves (jusqu'à 6) ;
  * « Non acquis — X » (``need-*``) : 1 ou 2 lacunes ciblées, regroupées par compétence non
    acquise principale ;
  * « Fragile — X » (``fragile-*``) : aucune compétence non acquise, au moins une fragile ;
  * « Approfondissement » : toutes les compétences sont acquises ;
  * « À rattraper » : élèves absents / non évalués.

Les groupes personnalisés par l'enseignant sont persistés dans
``<eval_dir>/exports/remediation/groups.json`` avec **uniquement des identifiants** (élèves,
compétences) : aucun nom d'élève n'y est écrit en clair.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from typing import Any

THRESHOLD_NOT_ACQUIRED = 40.0
THRESHOLD_ACQUIRED = 70.0
MAX_AUTO_GROUPS = 6
MAX_GROUPS = 12
MAX_SKILLS_PER_GROUP = 4
MAX_SKILLS_GLOBAL_GROUP = 6
GLOBAL_MIN_NOT_ACQUIRED = 3
GLOBAL_MIN_CLASS_SKILLS = 3
GROUP_KINDS = ("need", "fragile", "deepening", "catchup", "custom")
GROUPS_FILENAME = "groups.json"
GROUPS_VERSION = 1

_GROUP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_SCOPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,80}$")


def mastery_status(rate: float | None) -> str:
    """Statut de maîtrise d'un taux de réussite (0..100) : ``non-acquis``, ``fragile``, ``acquis``, ``na``."""
    if rate is None:
        return "na"
    if rate < THRESHOLD_NOT_ACQUIRED:
        return "non-acquis"
    if rate < THRESHOLD_ACQUIRED:
        return "fragile"
    return "acquis"


def _slug(text: str, max_len: int = 48) -> str:
    import unicodedata

    norm = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    out = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return out[:max_len].strip("-") or "x"


def build_need_groups(
    skills: list[dict[str, Any]],
    student_rates: dict[str, dict[str, float]],
    roster_ids: list[str] | None = None,
    *,
    max_groups: int = MAX_AUTO_GROUPS,
) -> list[dict[str, Any]]:
    """Construit automatiquement les groupes de besoins.

    ``skills`` : ``[{skill_id, label, rate, ...}]`` ; ``student_rates`` : ``{sid: {skill_id: taux}}``
    (élèves évalués) ; ``roster_ids`` : effectif complet (les élèves sans taux sont « à rattraper »).

    Retourne ``[{id, name, kind, skill_ids, student_ids, auto: True}]`` (groupes disjoints).
    """
    skill_by_id = {sk["skill_id"]: sk for sk in skills if sk.get("skill_id")}
    class_rate = {sid: float(sk.get("rate") or 0.0) for sid, sk in skill_by_id.items()}
    evaluated = [sid for sid, rates in student_rates.items() if any(k in skill_by_id for k in rates)]
    global_enabled = len(skill_by_id) >= GLOBAL_MIN_CLASS_SKILLS

    global_members: list[str] = []
    buckets: dict[tuple[str, str], list[str]] = {}
    deepening: list[str] = []
    for sid in sorted(evaluated):
        profile = severity_profile(student_rates[sid], skill_by_id)
        if profile["total"] == 0:
            deepening.append(sid)
            continue
        if global_enabled and _is_global_difficulty(profile):
            global_members.append(sid)
            continue
        # Besoin ciblé : compétence non acquise principale ; sinon compétence fragile principale
        pool = profile["not_acquired"] or profile["fragile"]
        kind = "need" if profile["not_acquired"] else "fragile"
        skill_id = min(pool, key=lambda k: (profile["rates"][k], class_rate.get(k, 0.0), k))
        buckets.setdefault((skill_id, kind), []).append(sid)

    # Ordre : non acquis avant fragile, puis compétence la plus faible de la classe, puis effectif
    ordered = sorted(
        buckets.items(),
        key=lambda kv: (0 if kv[0][1] == "need" else 1, class_rate.get(kv[0][0], 0.0), -len(kv[1]), kv[0][0]),
    )
    limit = max(1, int(max_groups))
    if global_members:
        limit = max(0, limit - 1)  # la remise à niveau globale est toujours conservée
    kept = ordered[:limit]
    overflow = ordered[limit:]

    groups: list[dict[str, Any]] = []
    used_ids = {"need-global", "need-mixed", "deepening", "catchup"}
    if global_members:
        groups.append(
            {
                "id": "need-global",
                "name": "Remise à niveau globale",
                "kind": "need",
                "skill_ids": _global_skills(global_members, student_rates, skill_by_id, class_rate),
                "student_ids": list(global_members),
                "auto": True,
            }
        )
    for (skill_id, kind), members in kept:
        label = skill_by_id[skill_id].get("label") or skill_id
        prefix = "Non acquis" if kind == "need" else "Fragile"
        gid = base_id = f"{kind}-{_slug(skill_id)}"
        n = 2
        while gid in used_ids:
            gid = f"{base_id}-{n}"
            n += 1
        used_ids.add(gid)
        groups.append(
            {
                "id": gid,
                "name": f"{prefix} — {label}"[:80],
                "kind": kind,
                "skill_ids": _group_skills(skill_id, members, student_rates, skill_by_id),
                "student_ids": list(members),
                "auto": True,
            }
        )
    if overflow:
        members = [sid for _key, mem in overflow for sid in mem]
        main_skills = [key[0] for key, _mem in overflow]
        skill_ids = list(dict.fromkeys(main_skills))[:MAX_SKILLS_PER_GROUP]
        groups.append(
            {
                "id": "need-mixed",
                "name": "Besoins variés",
                "kind": "need" if any(key[1] == "need" for key, _m in overflow) else "fragile",
                "skill_ids": skill_ids,
                "student_ids": sorted(members),
                "auto": True,
            }
        )
    if deepening:
        strongest = sorted(skill_by_id, key=lambda k: (-class_rate.get(k, 0.0), k))[:MAX_SKILLS_PER_GROUP]
        groups.append(
            {
                "id": "deepening",
                "name": "Approfondissement",
                "kind": "deepening",
                "skill_ids": strongest,
                "student_ids": deepening,
                "auto": True,
            }
        )
    evaluated_set = set(evaluated)
    catchup = [sid for sid in (roster_ids or []) if sid not in evaluated_set]
    if catchup:
        weakest = sorted(skill_by_id, key=lambda k: (class_rate.get(k, 0.0), k))[:MAX_SKILLS_PER_GROUP]
        groups.append(
            {
                "id": "catchup",
                "name": "À rattraper (absents / non évalués)",
                "kind": "catchup",
                "skill_ids": weakest,
                "student_ids": list(dict.fromkeys(catchup)),
                "auto": True,
            }
        )
    return groups


def _group_skills(
    main_skill: str,
    members: list[str],
    student_rates: dict[str, dict[str, float]],
    skill_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Compétence principale + compétences non acquises/fragiles partagées par au moins 1/3 du groupe."""
    counts: dict[str, int] = {}
    worst: dict[str, float] = {}
    for sid in members:
        for k, v in (student_rates.get(sid) or {}).items():
            if k != main_skill and k in skill_by_id and v is not None and v < THRESHOLD_ACQUIRED:
                counts[k] = counts.get(k, 0) + 1
                worst[k] = min(worst.get(k, 100.0), float(v))
    extra = sorted(
        (k for k, c in counts.items() if c * 3 >= len(members)),
        key=lambda k: (-counts[k], worst[k], k),
    )
    return [main_skill, *extra][:MAX_SKILLS_PER_GROUP]


def severity_profile(rates: dict[str, float], skill_by_id: dict[str, Any]) -> dict[str, Any]:
    """Profil de gravité d'un élève : compétences non acquises (< 40 %) et fragiles (40–70 %)."""
    clean = {k: float(v) for k, v in (rates or {}).items() if k in skill_by_id and v is not None}
    not_acquired = sorted(k for k, v in clean.items() if v < THRESHOLD_NOT_ACQUIRED)
    fragile = sorted(k for k, v in clean.items() if THRESHOLD_NOT_ACQUIRED <= v < THRESHOLD_ACQUIRED)
    return {
        "rates": clean,
        "evaluated": len(clean),
        "not_acquired": not_acquired,
        "fragile": fragile,
        "total": len(not_acquired) + len(fragile),
    }


def _is_global_difficulty(profile: dict[str, Any]) -> bool:
    """Difficulté globale : ≥ 3 compétences non acquises, soit au moins la moitié des évaluées."""
    n_na = len(profile["not_acquired"])
    return n_na >= GLOBAL_MIN_NOT_ACQUIRED and n_na * 2 >= profile["evaluated"]


def _global_skills(
    members: list[str],
    student_rates: dict[str, dict[str, float]],
    skill_by_id: dict[str, dict[str, Any]],
    class_rate: dict[str, float],
) -> list[str]:
    """Compétences non acquises les plus fréquentes puis les plus faibles des élèves en difficulté globale."""
    counts: dict[str, int] = {}
    totals: dict[str, float] = {}
    for sid in members:
        for k, v in (student_rates.get(sid) or {}).items():
            if k in skill_by_id and v is not None and v < THRESHOLD_NOT_ACQUIRED:
                counts[k] = counts.get(k, 0) + 1
                totals[k] = totals.get(k, 0.0) + float(v)
    ordered = sorted(counts, key=lambda k: (-counts[k], totals[k] / counts[k], class_rate.get(k, 0.0), k))
    return ordered[:MAX_SKILLS_GLOBAL_GROUP]


# --------------------------------------------------------------------------- validation & persistance


class GroupsValidationError(ValueError):
    """Groupes personnalisés invalides."""


def validate_groups(
    groups: Any,
    known_skills: set[str],
    known_students: set[str],
) -> list[dict[str, Any]]:
    """Valide et normalise des groupes saisis par l'enseignant (IDs uniquement)."""
    if not isinstance(groups, list):
        raise GroupsValidationError("Liste de groupes invalide.")
    if len(groups) > MAX_GROUPS:
        raise GroupsValidationError(f"Trop de groupes (maximum {MAX_GROUPS}).")
    seen_ids: set[str] = set()
    assigned: set[str] = set()
    out = []
    for raw in groups:
        if not isinstance(raw, dict):
            raise GroupsValidationError("Groupe invalide.")
        gid = str(raw.get("id") or "").strip()
        if not _GROUP_ID_RE.fullmatch(gid) or gid in seen_ids:
            raise GroupsValidationError("Identifiant de groupe invalide ou en double.")
        seen_ids.add(gid)
        name = " ".join(str(raw.get("name") or "").split())
        if not name or len(name) > 80:
            raise GroupsValidationError("Nom de groupe requis (80 caractères maximum).")
        kind = str(raw.get("kind") or "custom")
        if kind not in GROUP_KINDS:
            raise GroupsValidationError("Type de groupe invalide.")
        skill_ids = raw.get("skill_ids") or []
        student_ids = raw.get("student_ids") or []
        if not isinstance(skill_ids, list) or not isinstance(student_ids, list):
            raise GroupsValidationError("Compétences ou élèves invalides.")
        skill_ids = list(dict.fromkeys(str(s) for s in skill_ids))
        student_ids = list(dict.fromkeys(str(s) for s in student_ids))
        if len(skill_ids) > 12:
            raise GroupsValidationError("Trop de compétences dans un groupe (maximum 12).")
        unknown_sk = [s for s in skill_ids if s not in known_skills]
        if unknown_sk:
            raise GroupsValidationError(f"Compétence inconnue : {unknown_sk[0][:60]}.")
        unknown_st = [s for s in student_ids if s not in known_students]
        if unknown_st:
            raise GroupsValidationError("Élève inconnu dans un groupe.")
        dup = assigned.intersection(student_ids)
        if dup:
            raise GroupsValidationError("Un élève ne peut appartenir qu'à un seul groupe.")
        assigned.update(student_ids)
        variant_ids = raw.get("ai_variant_ids") or []
        if not isinstance(variant_ids, list) or len(variant_ids) > 20:
            raise GroupsValidationError("Variantes IA invalides.")
        variant_ids = [str(v) for v in variant_ids if re.fullmatch(r"[a-z0-9-]{1,64}", str(v))]
        out.append(
            {
                "id": gid,
                "name": name,
                "kind": kind,
                "skill_ids": skill_ids,
                "student_ids": student_ids,
                "ai_variant_ids": variant_ids,
                "auto": False,
            }
        )
    return out


def groups_path(eval_dir: str | os.PathLike[str]) -> str:
    return os.path.join(os.fspath(eval_dir), "exports", "remediation", GROUPS_FILENAME)


def _read_json(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".groups_", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _check_scope(scope: str) -> str:
    clean = str(scope or "").strip()
    if not _SCOPE_RE.fullmatch(clean):
        raise GroupsValidationError("Portée de groupes invalide.")
    return clean


def load_saved_groups(eval_dir: str | os.PathLike[str], scope: str) -> list[dict[str, Any]] | None:
    """Groupes personnalisés enregistrés pour ``scope`` (nom d'évaluation ou ``all``), ou ``None``."""
    data = _read_json(groups_path(eval_dir))
    entry = (data.get("scopes") or {}).get(_check_scope(scope))
    if not isinstance(entry, dict) or not isinstance(entry.get("groups"), list):
        return None
    return [g for g in entry["groups"] if isinstance(g, dict)]


def save_groups(eval_dir: str | os.PathLike[str], scope: str, groups: list[dict[str, Any]]) -> str:
    """Enregistre les groupes (IDs uniquement) ; retourne le chemin de ``groups.json``."""
    path = groups_path(eval_dir)
    data = _read_json(path)
    scopes = data.get("scopes") if isinstance(data.get("scopes"), dict) else {}
    safe_groups = [
        {
            "id": g["id"],
            "name": g["name"],
            "kind": g["kind"],
            "skill_ids": list(g.get("skill_ids") or []),
            "student_ids": list(g.get("student_ids") or []),
            "ai_variant_ids": list(g.get("ai_variant_ids") or []),
        }
        for g in groups
    ]
    scopes[_check_scope(scope)] = {"updated_at": datetime.now().isoformat(timespec="seconds"), "groups": safe_groups}
    _atomic_write_json(path, {"version": GROUPS_VERSION, "scopes": scopes})
    return path


def delete_saved_groups(eval_dir: str | os.PathLike[str], scope: str) -> bool:
    """Supprime la personnalisation de ``scope`` (retour aux groupes automatiques)."""
    path = groups_path(eval_dir)
    data = _read_json(path)
    scopes = data.get("scopes") if isinstance(data.get("scopes"), dict) else {}
    if _check_scope(scope) not in scopes:
        return False
    del scopes[scope]
    _atomic_write_json(path, {"version": GROUPS_VERSION, "scopes": scopes})
    return True


# --------------------------------------------------------------------------- variantes IA stockées

AI_VARIANTS_FILENAME = "ai_variants.json"
MAX_STORED_VARIANTS = 200


def ai_variants_path(eval_dir: str | os.PathLike[str]) -> str:
    return os.path.join(os.fspath(eval_dir), "exports", "remediation", AI_VARIANTS_FILENAME)


def load_ai_variants(eval_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    data = _read_json(ai_variants_path(eval_dir))
    items = data.get("variants")
    return [v for v in items if isinstance(v, dict)] if isinstance(items, list) else []


def append_ai_variants(eval_dir: str | os.PathLike[str], variants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ajoute des variantes IA (aucune donnée d'élève) ; conserve les plus récentes."""
    current = load_ai_variants(eval_dir)
    current.extend(variants)
    current = current[-MAX_STORED_VARIANTS:]
    _atomic_write_json(ai_variants_path(eval_dir), {"version": 1, "variants": current})
    return current


def update_ai_variant(eval_dir: str | os.PathLike[str], variant_id: str, **changes: Any) -> dict[str, Any] | None:
    """Met à jour une variante IA stockée (ex. ``saved_qid`` après sauvegarde en banque)."""
    current = load_ai_variants(eval_dir)
    found = None
    for v in current:
        if str(v.get("id")) == variant_id:
            v.update(changes)
            found = v
    if found is not None:
        _atomic_write_json(ai_variants_path(eval_dir), {"version": 1, "variants": current})
    return found


# --------------------------------------------------------------------------- fiches 100 % IA stockées

AI_SHEETS_FILENAME = "ai_sheets.json"
MAX_STORED_SHEETS = 60


def ai_sheets_path(eval_dir: str | os.PathLike[str]) -> str:
    return os.path.join(os.fspath(eval_dir), "exports", "remediation", AI_SHEETS_FILENAME)


def load_ai_sheets(eval_dir: str | os.PathLike[str]) -> list[dict[str, Any]]:
    data = _read_json(ai_sheets_path(eval_dir))
    items = data.get("sheets")
    return [s for s in items if isinstance(s, dict)] if isinstance(items, list) else []


def append_ai_sheets(eval_dir: str | os.PathLike[str], sheets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enregistre des fiches 100 % IA (identifiants de groupe, de compétences et de variantes, mémo :
    aucune donnée d'élève) ; conserve les plus récentes."""
    current = load_ai_sheets(eval_dir)
    current.extend(sheets)
    current = current[-MAX_STORED_SHEETS:]
    _atomic_write_json(ai_sheets_path(eval_dir), {"version": 1, "sheets": current})
    return current


def latest_ai_sheets(eval_dir: str | os.PathLike[str], scope: str) -> dict[str, dict[str, Any]]:
    """Dernière fiche 100 % IA par identifiant de groupe pour une portée donnée."""
    out: dict[str, dict[str, Any]] = {}
    for sheet in load_ai_sheets(eval_dir):
        if sheet.get("scope") == scope and sheet.get("group_id"):
            out[str(sheet["group_id"])] = sheet
    return out
