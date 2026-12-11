# SPDX-License-Identifier: AGPL-3.0-or-later
"""Constitution et persistance des groupes de besoins pour la remédiation.

À partir des taux de réussite par élève et par compétence (voir
:func:`core.student_tracker.collect_class_skills_tracking`) :

- **non acquis** : taux < 40 % ; **fragile** : 40 % ≤ taux < 70 % ; **acquis** : taux ≥ 70 % ;
- chaque élève évalué ayant au moins une compétence non acquise ou fragile rejoint le groupe de
  sa compétence la plus faible (groupes disjoints, utilisables directement en classe) ;
- les élèves dont toutes les compétences sont acquises forment le groupe « Approfondissement » ;
- les élèves absents / non évalués forment le groupe « À rattraper ».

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

    buckets: dict[tuple[str, str], list[str]] = {}
    deepening: list[str] = []
    for sid in sorted(evaluated):
        rates = {k: v for k, v in student_rates[sid].items() if k in skill_by_id and v is not None}
        weak = sorted(
            ((v, class_rate.get(k, 0.0), k) for k, v in rates.items() if v < THRESHOLD_ACQUIRED),
        )
        if not weak:
            deepening.append(sid)
            continue
        rate, _cr, skill_id = weak[0]
        kind = "need" if rate < THRESHOLD_NOT_ACQUIRED else "fragile"
        buckets.setdefault((skill_id, kind), []).append(sid)

    # Ordre : non acquis avant fragile, puis compétence la plus faible de la classe, puis effectif
    ordered = sorted(
        buckets.items(),
        key=lambda kv: (0 if kv[0][1] == "need" else 1, class_rate.get(kv[0][0], 0.0), -len(kv[1]), kv[0][0]),
    )
    limit = max(1, int(max_groups))
    kept = ordered[:limit]
    overflow = ordered[limit:]

    groups: list[dict[str, Any]] = []
    for (skill_id, kind), members in kept:
        label = skill_by_id[skill_id].get("label") or skill_id
        prefix = "Non acquis" if kind == "need" else "Fragile"
        groups.append(
            {
                "id": f"{kind}-{_slug(skill_id)}",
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
    """Compétence principale + compétences non acquises/fragiles pour la majorité du groupe."""
    counts: dict[str, int] = {}
    for sid in members:
        for k, v in (student_rates.get(sid) or {}).items():
            if k != main_skill and k in skill_by_id and v is not None and v < THRESHOLD_ACQUIRED:
                counts[k] = counts.get(k, 0) + 1
    half = len(members) / 2.0
    extra = sorted((k for k, c in counts.items() if c > half), key=lambda k: (-counts[k], k))
    return [main_skill, *extra][:MAX_SKILLS_PER_GROUP]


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
