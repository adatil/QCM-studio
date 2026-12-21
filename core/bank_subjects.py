# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gestion personnalisée des matières de la banque (``subjects.json``).

Stocke la liste des matières personnalisées dans ``<banque>/subjects.json`` afin qu'elle
voyage avec la banque de l'enseignant (synchro WebDAV, archive, dépôt Git) sans modifier
le code de l'application.

Format de ``subjects.json`` ::

    {
      "subjects": [
        {"slug": "maths", "label": "Mathématiques"},
        {"slug": "histoire-geo", "label": "Histoire-Géographie"}
      ]
    }
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_SUBJECT_LABELS",
    "SUBJECTS_FILENAME",
    "delete_subject",
    "list_subjects",
    "load_custom_subjects",
    "normalize_subject_slug",
    "subject_slugs",
    "upsert_subject",
]

SUBJECTS_FILENAME = "subjects.json"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
MAX_LABEL_LEN = 80
MAX_CUSTOM_SUBJECTS = 200

DEFAULT_SUBJECT_LABELS: dict[str, str] = {
    "maths": "Mathématiques",
    "nsi": "NSI",
    "snt": "SNT",
    "physique-chimie": "Physique-Chimie",
    "svt": "SVT",
    "histoire-geo": "Histoire-Géographie",
    "emc": "EMC",
    "ses": "SES",
    "francais": "Français",
    "philosophie": "Philosophie",
    "anglais": "Anglais",
    "espagnol": "Espagnol",
    "allemand": "Allemand",
    "italien": "Italien",
    "technologie": "Technologie",
    "eps": "EPS",
    "hggsp": "HGGSP",
    "llce": "LLCE",
}


def normalize_subject_slug(raw: str) -> str:
    """Normalise un nom ou identifiant de matière en slug valide (minuscules, tirets)."""
    text = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().casefold()).strip("-")
    if not _SLUG_RE.fullmatch(slug):
        raise ValueError(
            "Identifiant de matière invalide : utilisez 1 à 60 lettres, chiffres ou tirets."
        )
    return slug


def _subjects_file(bank_dir: str | Path) -> Path:
    return Path(bank_dir) / SUBJECTS_FILENAME


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".subjects.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.chmod(tmp_name, 0o644)  # mkstemp crée en 0o600 : garder subjects.json lisible
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_custom_subjects(bank_dir: str | Path) -> list[dict[str, str]]:
    """Lit les matières personnalisées depuis ``<banque>/subjects.json`` (liste vide si absent/invalide)."""
    path = _subjects_file(bank_dir)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("subjects") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_slug = str(item.get("slug") or "").strip()
        try:
            slug = normalize_subject_slug(raw_slug)
        except ValueError:
            continue
        if slug in seen:
            continue
        seen.add(slug)
        label = str(item.get("label") or "").strip()[:MAX_LABEL_LEN] or DEFAULT_SUBJECT_LABELS.get(slug, slug)
        out.append({"slug": slug, "label": label})
    return out


def subject_slugs(bank_dir: str | Path) -> frozenset[str]:
    """Slugs des matières personnalisées déclarées dans ``subjects.json``."""
    return frozenset(item["slug"] for item in load_custom_subjects(bank_dir))


def list_subjects(bank_dir: str | Path, discovered: list[str] | None = None) -> list[dict[str, Any]]:
    """Fusionne ``subjects.json``, les matières découvertes dans la banque et le catalogue par défaut."""
    custom_items = load_custom_subjects(bank_dir)
    by_slug: dict[str, dict[str, Any]] = {}
    for slug, label in DEFAULT_SUBJECT_LABELS.items():
        by_slug[slug] = {"slug": slug, "label": label, "custom": False}
    for raw in discovered or []:
        s = str(raw or "").strip()
        if not s:
            continue
        key = s.casefold()
        if key not in by_slug:
            by_slug[key] = {"slug": s, "label": DEFAULT_SUBJECT_LABELS.get(key, s), "custom": False}
    for item in custom_items:
        by_slug[item["slug"]] = {"slug": item["slug"], "label": item["label"], "custom": True}
    return sorted(by_slug.values(), key=lambda entry: (entry["label"].casefold(), entry["slug"]))


def upsert_subject(bank_dir: str | Path, slug_or_name: str, label: str = "") -> dict[str, str]:
    """Ajoute ou met à jour une matière dans ``<banque>/subjects.json``."""
    slug = normalize_subject_slug(slug_or_name)
    clean_label = " ".join(str(label or "").split())[:MAX_LABEL_LEN]
    if not clean_label:
        clean_label = str(slug_or_name or "").strip()[:MAX_LABEL_LEN] or slug
    items = load_custom_subjects(bank_dir)
    updated = False
    for item in items:
        if item["slug"] == slug:
            item["label"] = clean_label
            updated = True
            break
    if not updated:
        if len(items) >= MAX_CUSTOM_SUBJECTS:
            raise ValueError(f"Limite atteinte ({MAX_CUSTOM_SUBJECTS} matières personnalisées).")
        items.append({"slug": slug, "label": clean_label})
    items.sort(key=lambda it: it["slug"])
    _atomic_write_json(_subjects_file(bank_dir), {"subjects": items})
    return {"slug": slug, "label": clean_label}


def delete_subject(bank_dir: str | Path, slug: str) -> bool:
    """Supprime une matière personnalisée de ``subjects.json`` (ne touche pas aux fichiers ``.tex``)."""
    clean_slug = normalize_subject_slug(slug)
    items = load_custom_subjects(bank_dir)
    remaining = [it for it in items if it["slug"] != clean_slug]
    if len(remaining) == len(items):
        return False
    _atomic_write_json(_subjects_file(bank_dir), {"subjects": remaining})
    return True
