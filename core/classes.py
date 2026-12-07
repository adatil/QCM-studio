#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Gestion métier des classes (sans interface graphique).

Fonctions historiquement définies dans ``gui/class_manager.py`` (interface Tkinter retirée) :
inférence niveau/matière, métadonnées ``data/classes_meta.json``, lecture robuste des CSV
Pronote/Siècle, sauvegarde avant suppression et fusion de classes.
"""

import csv
import json
import logging
import os
import re
import shutil
import time
import unicodedata

from core.roster import format_student_name
from utils.csv_helper import (
    clean_csv,
    find_student_columns,
    load_student_id_map,
    normalize_key,
    read_csv_rows,
    read_text_with_fallback,
    split_full_name,
    student_key,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CLASS_FILE_SUFFIXES",
    "attach_existing_ids",
    "backup_class_files",
    "format_student_name",
    "get_classes_meta",
    "infer_default_level_subject",
    "merge_classes",
    "parse_students_from_csv",
    "save_classes_meta",
]


def infer_default_level_subject(class_name):
    """Infère intelligemment le niveau et la matière par défaut d'après le nom de classe."""
    nl = class_name.lower().strip()
    clean_nl = re.sub(r"202\d", "", nl).strip()

    lvl = "2nde"
    subj = "maths"

    # Terminale
    if any(k in clean_nl for k in ["terminale", "term", "tnsi"]) or re.search(r"\b(tle|tg\d*|t\d+)\b", clean_nl) or clean_nl.startswith(("tle", "tg")):
        lvl = "Terminale"
    # 1ère
    elif any(k in clean_nl for k in ["premiere", "première", "1ere", "1ère"]) or re.search(r"\b(1g\d*|1re\d*|1spe)\b", clean_nl) or clean_nl.startswith(("1ere", "1ère", "1g")):
        lvl = "1ere"
    # Seconde
    elif any(k in clean_nl for k in ["seconde", "2nde", "2de", "2nd"]):
        lvl = "2nde"
    # 3ème
    elif any(k in clean_nl for k in ["troisieme", "troisième"]) or re.search(r"(?:^|[_\-\s]|histoire|geo)3(?:eme|ème|e|[a-z]|\b)", clean_nl):
        lvl = "3eme"
    # 4ème
    elif any(k in clean_nl for k in ["quatrieme", "quatrième"]) or re.search(r"(?:^|[_\-\s]|histoire|geo)4(?:eme|ème|e|[a-z]|\b)", clean_nl):
        lvl = "4eme"
    # 5ème
    elif any(k in clean_nl for k in ["cinquieme", "cinquième"]) or re.search(r"(?:^|[_\-\s]|histoire|geo)5(?:eme|ème|e|[a-z]|\b)", clean_nl):
        lvl = "5eme"
    # 6ème
    elif any(k in clean_nl for k in ["sixieme", "sixième"]) or re.search(r"(?:^|[_\-\s]|histoire|geo|classe)6(?:eme|ème|e|[a-z]|_|-|\b)", clean_nl):
        lvl = "6eme"
    else:
        # Fallback premier chiffre du niveau
        m = re.search(r"(?:^|classe|\b)([1-6])(?:eme|ème|re|er|nde|de|e|\b|_|-)", clean_nl)
        if m:
            digit = m.group(1)
            mapping = {"1": "1ere", "2": "2nde", "3": "3eme", "4": "4eme", "5": "5eme", "6": "6eme"}
            lvl = mapping.get(digit, "2nde")

    # Matières
    if "nsi" in clean_nl or "tnsi" in clean_nl:
        subj = "nsi"
    elif "snt" in clean_nl:
        subj = "snt"
    elif "hist" in clean_nl or "geo" in clean_nl:
        subj = "histoire"

    return lvl, subj


def get_classes_meta(base_dir):
    """Charge les métadonnées des classes (niveau et matière associés)."""
    meta_path = os.path.join(base_dir, "data", "classes_meta.json")
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning("Lecture classes_meta.json (%s) impossible : %s", meta_path, exc)
    return {}


def save_classes_meta(base_dir, meta):
    """Enregistre les métadonnées des classes."""
    data_dir = os.path.join(base_dir, "data")
    os.makedirs(data_dir, exist_ok=True)
    meta_path = os.path.join(data_dir, "classes_meta.json")
    try:
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=4, ensure_ascii=False)
    except Exception as e:
        logger.error("Erreur sauvegarde classes_meta.json (%s) : %s", meta_path, e)


def parse_students_from_csv(csv_path):
    """Parse de façon robuste un fichier CSV (Pronote brut ou déjà nettoyé).
    Retourne (liste_élèves, métadonnées_structure)."""
    students = []
    meta = {"header": None, "nom_idx": -1, "prenom_idx": -1, "sep": ";"}
    if not os.path.exists(csv_path):
        return students, meta

    # Lecture et détection des colonnes communes (utils.csv_helper). Le séparateur
    # reste « ; si présent, sinon , » car il sert à réécrire le fichier à l'identique.
    content = read_text_with_fallback(csv_path)
    first_line = next((ln for ln in content.strip().splitlines() if ln.strip()), "")
    if not first_line:
        return students, meta
    sep = ";" if ";" in first_line else ","
    meta["sep"] = sep
    header, data_rows, _sep = read_csv_rows(csv_path, delimiter=sep)
    if not header:
        return students, meta

    meta["header"] = header

    cols = find_student_columns(header)
    nom_idx, prenom_idx, id_idx = cols["nom"], cols["prenom"], cols["id"]
    meta["nom_idx"] = nom_idx
    meta["prenom_idx"] = prenom_idx
    # Colonne d'ID stable (ajoutée par _save_students_list)
    meta["id_idx"] = id_idx

    def _row_id(row):
        if 0 <= id_idx < len(row):
            val = row[id_idx].strip()
            return int(val) if val.isdigit() and int(val) > 0 else None
        return None

    if nom_idx != -1 and prenom_idx != -1:
        for row in data_rows:
            if not row or len(row) <= max(nom_idx, prenom_idx):
                continue
            nom, prenom = format_student_name(row[nom_idx], row[prenom_idx])
            if nom or prenom:
                students.append({"nom": nom, "prenom": prenom, "id": _row_id(row), "_raw_row": row})
        return students, meta

    # Cas des exports avec colonne unique "Élèves" / "NOM Prénom"
    for row in data_rows:
        if not row or not row[0].strip():
            continue
        raw_nom, raw_prenom = split_full_name(row[0].strip('" '), style="display")
        nom, prenom = format_student_name(raw_nom, raw_prenom)
        students.append({"nom": nom, "prenom": prenom, "id": _row_id(row), "_raw_row": row})

    return students, meta


CLASS_FILE_SUFFIXES = (".csv", "_amc.csv", "_amc_pronote.csv", "_pronote.csv")


def backup_class_files(base_dir, class_name, class_meta=None):
    """Copie les fichiers d'une classe dans scratch/backups/deleted_classes/<horodatage>_<classe>/.

    Retourne le dossier de sauvegarde (None si aucun fichier à sauvegarder).
    Lève une exception si la copie échoue (l'appelant ne doit alors rien supprimer).
    """
    data_dir = os.path.join(base_dir, "data")
    files = [
        os.path.join(data_dir, f"{class_name}{suffix}")
        for suffix in CLASS_FILE_SUFFIXES
        if os.path.exists(os.path.join(data_dir, f"{class_name}{suffix}"))
    ]
    if not files and not class_meta:
        return None
    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_dir = os.path.join(base_dir, "scratch", "backups", "deleted_classes", f"{ts}_{class_name}")
    counter = 2
    while os.path.exists(backup_dir):
        backup_dir = os.path.join(base_dir, "scratch", "backups", "deleted_classes", f"{ts}_{class_name}_{counter}")
        counter += 1
    os.makedirs(backup_dir)
    for src in files:
        shutil.copy2(src, os.path.join(backup_dir, os.path.basename(src)))
    if class_meta:
        with open(os.path.join(backup_dir, "classes_meta_entry.json"), "w", encoding="utf-8") as f:
            json.dump({class_name: class_meta}, f, indent=2, ensure_ascii=False)
    return backup_dir


def attach_existing_ids(students, amc_csv_path):
    """Complète l'ID des élèves qui n'en ont pas, en le retrouvant par le nom dans
    le fichier AMC existant. Les élèves inconnus gardent id=None (nouvel ID attribué
    par clean_csv à l'enregistrement)."""
    id_map, _ = load_student_id_map(amc_csv_path)
    used = {st["id"] for st in students if st.get("id")}
    for st in students:
        if st.get("id"):
            continue
        for sid in id_map.get(student_key(st.get("nom"), st.get("prenom")), []):
            if sid not in used:
                st["id"] = sid
                used.add(sid)
                break
    return students


def _sort_student_key(st):
    """Clé de tri alphabétique insensible à la casse et aux accents."""
    def _strip(s):
        return "".join(
            c for c in unicodedata.normalize("NFD", (s or "").lower())
            if unicodedata.category(c) != "Mn"
        )
    return (_strip(st.get("nom", "")), _strip(st.get("prenom", "")))


def merge_classes(
    base_dir,
    source_classes,
    target_name,
    delete_sources=False,
    level=None,
    subject=None,
    overwrite=False,
):
    """Fusionne plusieurs classes de data/ en une seule classe triée et dédoublonnée.

    Préserve toutes les colonnes Pronote lorsque les fichiers sources partagent le même en-tête.
    Régénère automatiquement `<target>_amc.csv`, `<target>_amc_pronote.csv` et `classes_meta.json`.
    """
    unique_sources = []
    for c in source_classes:
        if c and c not in unique_sources:
            unique_sources.append(c)
    if len(unique_sources) < 2:
        raise ValueError("Sélectionnez au moins 2 classes différentes à fusionner.")

    clean_target = re.sub(r"[^a-zA-Z0-9_\-]", "", (target_name or "").strip().replace(" ", "_"))
    if not clean_target:
        raise ValueError("Le nom de la classe fusionnée est invalide.")

    data_dir = os.path.join(base_dir, "data")
    os.makedirs(data_dir, exist_ok=True)
    dest_csv = os.path.join(data_dir, f"{clean_target}.csv")
    dest_amc = os.path.join(data_dir, f"{clean_target}_amc.csv")

    if os.path.exists(dest_csv) and not overwrite:
        raise FileExistsError(f"La classe '{clean_target}' existe déjà.")

    parsed_sources = []
    for src in unique_sources:
        src_path = os.path.join(data_dir, f"{src}.csv")
        if not os.path.exists(src_path):
            raise FileNotFoundError(f"Fichier introuvable pour la classe '{src}' : {src_path}")
        students, meta = parse_students_from_csv(src_path)
        parsed_sources.append((src, students, meta))

    # Vérifier si tous les fichiers sources partagent le même en-tête Pronote riche (> 2 colonnes)
    first_meta = parsed_sources[0][2]
    first_header = first_meta.get("header")
    preserve_rich = bool(
        first_header
        and len(first_header) > 2
        and all(m.get("header") == first_header for _, _, m in parsed_sources)
    )

    # Agrégation + dédoublonnage
    seen_keys = set()
    merged_students = []
    duplicates_removed = 0
    for _, students, _ in parsed_sources:
        for st in students:
            key = normalize_key(f"{st.get('nom', '')} {st.get('prenom', '')}")
            if key and key in seen_keys:
                duplicates_removed += 1
                continue
            if key:
                seen_keys.add(key)
            merged_students.append(st)

    merged_students.sort(key=_sort_student_key)

    # Écriture du CSV fusionné
    if preserve_rich:
        sep = first_meta.get("sep", ";")
        nom_idx = first_meta.get("nom_idx", -1)
        prenom_idx = first_meta.get("prenom_idx", -1)
        with open(dest_csv, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=sep)
            writer.writerow(first_header)
            for st in merged_students:
                raw = list(st.get("_raw_row") or [""] * len(first_header))
                while len(raw) < len(first_header):
                    raw.append("")
                if not st.get("_raw_row"):
                    if nom_idx >= 0 and prenom_idx >= 0:
                        raw[nom_idx] = st.get("nom", "")
                        raw[prenom_idx] = st.get("prenom", "")
                    else:
                        raw[0] = f"{st.get('nom', '').strip()} {st.get('prenom', '').strip()}".strip()
                writer.writerow(raw)
    else:
        with open(dest_csv, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Nom", "Prénom"])
            for st in merged_students:
                writer.writerow([st.get("nom", ""), st.get("prenom", "")])

    # Régénérer les fichiers AMC et Pronote associés
    clean_csv(dest_csv, dest_amc)

    # Mettre à jour classes_meta.json
    classes_meta = get_classes_meta(base_dir)
    first_src_meta = classes_meta.get(unique_sources[0], {})
    inferred_lvl, inferred_subj = infer_default_level_subject(clean_target)
    final_lvl = level or first_src_meta.get("level") or inferred_lvl
    final_subj = subject or first_src_meta.get("subject") or inferred_subj
    classes_meta[clean_target] = {"level": final_lvl, "subject": final_subj}

    deleted_sources = []
    if delete_sources:
        for src in unique_sources:
            if src == clean_target:
                continue
            for suffix in (".csv", "_amc.csv", "_amc_pronote.csv", "_pronote.csv"):
                p = os.path.join(data_dir, f"{src}{suffix}")
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError as exc:
                        logger.warning("Suppression fichier source %s impossible : %s", p, exc)
            classes_meta.pop(src, None)
            deleted_sources.append(src)

    save_classes_meta(base_dir, classes_meta)

    return {
        "target": clean_target,
        "count": len(merged_students),
        "duplicates_removed": duplicates_removed,
        "preserved_pronote_columns": preserve_rich,
        "deleted_sources": deleted_sources,
        "level": final_lvl,
        "subject": final_subj,
    }
