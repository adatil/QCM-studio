# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lecture unifiée des listes d'élèves (``data/<classe>.csv``, ``students.csv`` d'évaluation).

Formats acceptés : UTF-8 (avec ou sans BOM), CP1252, Latin-1 ; séparateur ``;`` ou ``,`` ;
colonnes ``nom`` / ``prenom`` (Pronote, Siècle, format AMC) ou colonne unique « Élèves »
(« NOM Prénom »). Les identifiants sont stables : colonne ``id`` si valide, sinon numérotation
continue à partir du plus grand identifiant rencontré.
"""

from __future__ import annotations

import csv
import logging
import os
import re
from pathlib import Path
from typing import Any

from utils.csv_helper import find_student_columns, read_text_with_fallback, split_full_name

__all__ = [
    "find_class_csv",
    "format_student_name",
    "list_classes",
    "read_roster",
]

logger = logging.getLogger(__name__)

_CLASS_NAME_RE = re.compile(r"^\w[\w.-]{0,99}$")
_EXCLUDED_SUFFIXES = ("_amc", "_pronote")


def format_student_name(nom: str, prenom: str) -> tuple[str, str]:
    """``(NOM, Prénom)`` : nom en majuscules, prénom capitalisé (composés ``-`` / espace inclus)."""
    nom_clean = (nom or "").strip().upper()

    def _cap(word: str) -> str:
        return "-".join(part.capitalize() for part in word.split("-"))

    prenom_clean = " ".join(_cap(w) for w in (prenom or "").strip().split())
    return nom_clean, prenom_clean


def _positive_int(value: str) -> int | None:
    value = value.strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def read_roster(
    csv_path: str | os.PathLike[str],
    *,
    sort: bool = True,
    format_names: bool = True,
    keep_raw_ids: bool = False,
) -> list[dict[str, Any]]:
    """Élèves d'un CSV : ``[{"id": str, "nom": str, "prenom": str}, ...]``.

    :param sort: trie par (nom, prénom, id) ; sinon conserve l'ordre du fichier.
    :param format_names: applique :func:`format_student_name` (sinon simple ``strip``).
    :param keep_raw_ids: conserve l'``id`` du fichier tel quel et ignore les lignes sans ``id``
        (``students.csv`` d'une évaluation) au lieu d'attribuer des identifiants numériques.
    """
    path = Path(csv_path)
    if not path.is_file():
        return []
    try:
        text = read_text_with_fallback(str(path))
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            return []
        sep = ";" if ";" in lines[0] else ","
        rows = list(csv.reader(lines, delimiter=sep))
    except (OSError, csv.Error) as exc:
        logger.warning("Liste d'élèves illisible (%s) : %s", path.name, exc)
        return []
    if not rows:
        return []

    header, data_rows = rows[0], rows[1:]
    cols = find_student_columns(header)
    nom_idx, prenom_idx, id_idx = cols["nom"], cols["prenom"], cols["id"]
    if cols["full"] != -1:
        full_idx = cols["full"]
    else:
        full_idx = 1 if id_idx == 0 and len(header) > 1 else 0

    def _clean(nom: str, prenom: str) -> tuple[str, str]:
        if format_names:
            return format_student_name(nom, prenom)
        return (nom or "").strip(), (prenom or "").strip()

    students: list[dict[str, Any]] = []
    next_id = 1
    for row in data_rows:
        if not row or not any(cell.strip() for cell in row):
            continue
        if nom_idx != -1 and prenom_idx != -1 and len(row) > max(nom_idx, prenom_idx):
            nom, prenom = _clean(row[nom_idx], row[prenom_idx])
        elif full_idx < len(row):
            raw_nom, raw_prenom = split_full_name(row[full_idx].strip('" '), style="display")
            nom, prenom = _clean(raw_nom, raw_prenom)
        else:
            nom, prenom = "", ""
        raw_id = row[id_idx].strip() if 0 <= id_idx < len(row) else ""

        if keep_raw_ids:
            if raw_id:
                students.append({"id": raw_id, "nom": nom, "prenom": prenom})
            continue
        if not nom and not prenom:
            continue
        sid = _positive_int(raw_id) or next_id
        next_id = max(next_id, sid + 1)
        students.append({"id": sid, "nom": nom, "prenom": prenom})

    if sort:
        students.sort(key=lambda s: (s["nom"].lower(), s["prenom"].lower(), _id_sort_key(s["id"])))
    for st in students:
        st["id"] = str(st["id"])
    return students


def _id_sort_key(sid: Any) -> tuple[int, int | str]:
    text = str(sid)
    return (0, int(text)) if text.isdigit() else (1, text)


def _class_folders(base_dir: str | os.PathLike[str]) -> tuple[Path, Path]:
    data = Path(base_dir).resolve() / "data"
    return data, data / "classes"


def list_classes(base_dir: str | os.PathLike[str]) -> list[str]:
    """Noms des classes (``data/*.csv`` et ``data/classes/*.csv``), sans lire les élèves.

    Les fichiers dérivés ``*_amc.csv`` / ``*_pronote.csv`` et les noms non sûrs sont ignorés.
    """
    names: set[str] = set()
    for folder in _class_folders(base_dir):
        if not folder.is_dir():
            continue
        for path in folder.glob("*.csv"):
            stem = path.stem
            if not path.is_file() or stem.endswith(_EXCLUDED_SUFFIXES):
                continue
            if _CLASS_NAME_RE.fullmatch(stem):
                names.add(stem)
    return sorted(names)


def find_class_csv(base_dir: str | os.PathLike[str], classe: str) -> Path | None:
    """CSV d'une classe : ``data/<classe>.csv`` puis ``data/classes/<classe>.csv`` (ou ``None``)."""
    if not _CLASS_NAME_RE.fullmatch(classe or "") or ".." in classe:
        return None
    for folder in _class_folders(base_dir):
        candidate = folder / f"{classe}.csv"
        if candidate.is_file():
            return candidate
    return None
