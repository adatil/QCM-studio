# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service de gestion des classes (formats ``data/<classe>.csv`` et ``data/classes_meta.json``, cf. ``core/classes.py``)."""

from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from core.bank_levels import canon_subject
from core.roster import format_student_name, read_roster

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,80}$")
_SUFFIXES = (".csv", "_amc.csv", "_amc_pronote.csv", "_pronote.csv")


class ClassError(ValueError):
    """Paramètre invalide dans la gestion des classes."""


class ClassNotFoundError(ClassError):
    """Classe introuvable."""


def _validate_class_name(raw: str | None) -> str:
    value = (raw or "").strip()
    if (
        not value
        or ".." in value
        or "/" in value
        or "\\" in value
        or value.endswith(("_amc", "_pronote"))
        or not _NAME_RE.fullmatch(value)
    ):
        raise ClassError("Nom de classe invalide (lettres, chiffres, espaces, - et _ uniquement).")
    return value


_format_name = format_student_name


def _meta_path(base_dir: Path) -> Path:
    return Path(base_dir).resolve() / "data" / "classes_meta.json"


def _load_meta(base_dir: Path) -> dict[str, dict[str, Any]]:
    path = _meta_path(base_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_meta(base_dir: Path, meta: dict[str, dict[str, Any]]) -> None:
    path = _meta_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, indent=4, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _class_csv_path(base_dir: Path, classe: str) -> Path:
    data_dir = (Path(base_dir).resolve() / "data").resolve()
    target = (data_dir / f"{classe}.csv").resolve()
    if not target.is_relative_to(data_dir):
        raise ClassError("Chemin de classe invalide.")
    return target


def _parse_csv_file(csv_path: Path) -> list[dict[str, Any]]:
    """Élèves triés d'un CSV (identifiants entiers), via :func:`core.roster.read_roster`."""
    return [{**st, "id": int(st["id"])} for st in read_roster(csv_path)]


def list_classes_summary(base_dir: Path) -> list[dict[str, Any]]:
    """Liste les classes de ``data/*.csv`` avec effectif, niveau et matière."""
    data_dir = Path(base_dir).resolve() / "data"
    if not data_dir.is_dir():
        return []
    meta = _load_meta(base_dir)
    out = []
    for path in sorted(data_dir.glob("*.csv")):
        if not path.is_file():
            continue
        stem = path.stem
        if stem.endswith(("_amc", "_pronote")) or not _NAME_RE.fullmatch(stem):
            continue
        info = meta.get(stem) if isinstance(meta.get(stem), dict) else {}
        students = _parse_csv_file(path)
        out.append(
            {
                "name": stem,
                "student_count": len(students),
                "level": str(info.get("level") or ""),
                "subject": str(info.get("subject") or ""),
            }
        )
    return out


def get_class_detail(base_dir: Path, classe: str) -> dict[str, Any]:
    """Détail d'une classe : métadonnées + liste des élèves."""
    clean = _validate_class_name(classe)
    csv_path = _class_csv_path(base_dir, clean)
    if not csv_path.is_file():
        raise ClassNotFoundError(f"Classe introuvable : {clean}.")
    meta = _load_meta(base_dir)
    info = meta.get(clean) if isinstance(meta.get(clean), dict) else {}
    students = _parse_csv_file(csv_path)
    return {
        "name": clean,
        "level": str(info.get("level") or ""),
        "subject": str(info.get("subject") or ""),
        "students": students,
    }


def save_class(
    base_dir: Path,
    classe: str,
    students: list[dict[str, Any]],
    *,
    level: str = "",
    subject: str = "",
) -> dict[str, Any]:
    """Crée ou met à jour ``data/<classe>.csv`` et ``data/classes_meta.json``."""
    clean = _validate_class_name(classe)
    csv_path = _class_csv_path(base_dir, clean)
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    used_ids: set[int] = set()
    cleaned: list[dict[str, Any]] = []
    for st in students:
        if not isinstance(st, dict):
            continue
        nom, prenom = _format_name(str(st.get("nom") or ""), str(st.get("prenom") or ""))
        if not nom and not prenom:
            continue
        raw_id = st.get("id")
        sid = int(raw_id) if str(raw_id or "").isdigit() and int(raw_id) > 0 else None
        if sid is not None and sid in used_ids:
            sid = None
        if sid is not None:
            used_ids.add(sid)
        cleaned.append({"id": sid, "nom": nom, "prenom": prenom})

    next_id = max(used_ids, default=0) + 1
    for st in cleaned:
        if st["id"] is None:
            st["id"] = next_id
            next_id += 1

    cleaned.sort(key=lambda s: (s["nom"].lower(), s["prenom"].lower(), s["id"]))

    tmp = csv_path.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["id", "nom", "prenom"])
        for st in cleaned:
            writer.writerow([st["id"], st["nom"], st["prenom"]])
    os.replace(tmp, csv_path)

    meta = _load_meta(base_dir)
    entry = dict(meta.get(clean) or {})
    entry["level"] = (level or "").strip()
    # « automatismes » est un domaine des maths : la matière de la classe est ``maths``.
    entry["subject"] = canon_subject(subject)
    meta[clean] = entry
    _save_meta(base_dir, meta)

    return {
        "name": clean,
        "level": entry["level"],
        "subject": entry["subject"],
        "students": cleaned,
    }


def import_class_csv(
    base_dir: Path,
    classe: str,
    raw_bytes: bytes,
    *,
    level: str = "",
    subject: str = "",
) -> dict[str, Any]:
    """Importe un fichier CSV (Pronote ou standard) pour créer/mettre à jour une classe."""
    clean = _validate_class_name(classe)
    if not raw_bytes or len(raw_bytes) > 5 * 1024 * 1024:
        raise ClassError("Fichier CSV vide ou trop volumineux (max 5 Mo).")
    with tempfile.TemporaryDirectory(prefix="amc_web_cls_") as tmp_dir:
        tmp_csv = Path(tmp_dir) / "import.csv"
        tmp_csv.write_bytes(raw_bytes)
        students = _parse_csv_file(tmp_csv)
    if not students:
        raise ClassError("Aucun élève reconnu dans le fichier CSV.")
    return save_class(base_dir, clean, students, level=level, subject=subject)


def delete_class(base_dir: Path, classe: str) -> None:
    """Supprime une classe (fichiers CSV associés et entrée dans ``classes_meta.json``)."""
    clean = _validate_class_name(classe)
    csv_path = _class_csv_path(base_dir, clean)
    if not csv_path.is_file():
        raise ClassNotFoundError(f"Classe introuvable : {clean}.")
    data_dir = csv_path.parent
    for suffix in _SUFFIXES:
        candidate = (data_dir / f"{clean}{suffix}").resolve()
        if candidate.is_relative_to(data_dir) and candidate.is_file():
            candidate.unlink()
    meta = _load_meta(base_dir)
    if clean in meta:
        del meta[clean]
        _save_meta(base_dir, meta)
