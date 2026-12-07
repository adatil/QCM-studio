# SPDX-License-Identifier: AGPL-3.0-or-later
import csv
import os
import re
import sys
import unicodedata

# ---------------------------------------------------------------------------
# Primitives communes : normalisation des noms et lecture des CSV d'élèves
# (factorisées depuis core/name_recognizer.py, core/grader.py et core/classes.py, ex-gui/class_manager.py)
# ---------------------------------------------------------------------------
CSV_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
NOM_HEADERS = ("nom", "nom de famille")
PRENOM_HEADERS = ("prenom", "prénom", "prenom 1", "prénom 1")
CLASSE_HEADERS = ("classe", "class")
FULL_NAME_HEADERS = ("élèves", "eleves", "élève", "eleve", "nom complet", "full name")


def strip_accents(text, form="NFKD"):
    """Retire les accents (décomposition Unicode puis suppression des diacritiques)."""
    if not text:
        return ""
    decomposed = unicodedata.normalize(form, str(text))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def name_tokens(text, ascii_only=True, form="NFKD"):
    """Mots d'un nom, sans accents et en minuscules, dans l'ordre d'origine.

    ascii_only=True : seuls [a-z0-9] sont conservés (les autres caractères séparent).
    ascii_only=False : toute lettre/chiffre Unicode est conservée (ex. « ø », « ß »).
    """
    if not text:
        return []
    s = strip_accents(text, form=form).lower()
    return re.findall(r"[a-z0-9]+" if ascii_only else r"[^\W_]+", s)


def normalize_text(text):
    """Texte normalisé : sans accents, minuscules, alphanumérique ASCII, espaces simples.

    (anciennement core.name_recognizer.normalize_text, ré-exporté là-bas)
    """
    return " ".join(name_tokens(text, ascii_only=True))


def norm_student_key(text):
    """Clé d'élève : tuple trié des mots ASCII (anciennement core.grader._norm_student_key)."""
    return tuple(sorted(name_tokens(text, ascii_only=True)))


def read_text_with_fallback(path, encodings=CSV_ENCODINGS):
    """Lit un fichier texte en essayant plusieurs encodages ("" si illisible)."""
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    return ""


def find_student_columns(header, first_match=False, full_name_aware=False):
    """Repère les colonnes d'un en-tête CSV d'élèves.

    Retourne un dict {"id", "nom", "prenom", "classe", "full"} d'index (-1 si absent).
    first_match : en cas de doublon exact, garder la première colonne (sinon la dernière).
    full_name_aware : une colonne « nom complet » n'est pas prise pour la colonne nom.
    """
    cols = {"id": -1, "nom": -1, "prenom": -1, "classe": -1, "full": -1}
    for idx, h in enumerate(header):
        hc = h.strip().lower()
        if hc == "id" and cols["id"] == -1:
            cols["id"] = idx
        if hc in NOM_HEADERS and (cols["nom"] == -1 or not first_match):
            cols["nom"] = idx
        if hc in PRENOM_HEADERS and (cols["prenom"] == -1 or not first_match):
            cols["prenom"] = idx
        if hc in CLASSE_HEADERS and cols["classe"] == -1:
            cols["classe"] = idx
        if hc in FULL_NAME_HEADERS and cols["full"] == -1:
            cols["full"] = idx
    if cols["nom"] == -1:
        for idx, h in enumerate(header):
            hc = h.strip().lower()
            if "nom" in hc and "prenom" not in hc and "prénom" not in hc and not (
                full_name_aware and "complet" in hc
            ):
                cols["nom"] = idx
                break
    if cols["prenom"] == -1:
        for idx, h in enumerate(header):
            hc = h.strip().lower()
            if "prenom" in hc or "prénom" in hc:
                cols["prenom"] = idx
                break
    return cols


def split_full_name(full_name, style="amc"):
    """Découpe « NOM Prénom » (export Pronote une colonne) en (nom, prenom).

    Un mot tout en MAJUSCULES va dans le nom, un mot contenant une minuscule dans le prénom.
    style="amc" (clean_csv, exports) : mots sans lettre -> nom ; un seul mot -> nom « INCONNU ».
    style="display" (gestionnaire de classes) : mots sans lettre -> prénom ; un seul mot
    en majuscules -> prénom vide.
    """
    cleaned = (full_name or "").strip().strip('"').strip()
    if not cleaned:
        return "", ""
    nom_parts, prenom_parts = [], []
    for part in cleaned.split():
        alpha = "".join(c for c in part if c.isalpha())
        if not alpha:
            (prenom_parts if style == "display" else nom_parts).append(part)
        elif any(c.islower() for c in alpha):
            prenom_parts.append(part)
        else:
            nom_parts.append(part)

    if style == "display":
        if not nom_parts and prenom_parts:
            nom_parts = [prenom_parts.pop(0)]
        elif not prenom_parts and nom_parts:
            prenom_parts = [nom_parts.pop()] if len(nom_parts) > 1 else [""]
    else:
        if not nom_parts and prenom_parts:
            nom_parts = [prenom_parts.pop(0)]
        if not prenom_parts and nom_parts:
            if len(nom_parts) > 1:
                prenom_parts = [nom_parts.pop()]
            else:
                prenom_parts = nom_parts
                nom_parts = ["INCONNU"]
    return " ".join(nom_parts), " ".join(prenom_parts)


def read_csv_rows(path, delimiter=None):
    """Lit un CSV d'élèves quelconque : (en-tête, lignes, séparateur).

    Encodage détecté (CSV_ENCODINGS), lignes vides ignorées. ([], [], ';') si vide.
    """
    if not path or not os.path.exists(path):
        return [], [], ";"
    text = read_text_with_fallback(path)
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return [], [], ";"
    delim = delimiter or detect_delimiter(lines[0])
    rows = list(csv.reader(lines, delimiter=delim))
    return (rows[0] if rows else []), rows[1:], delim


# Colonnes générées par clean_csv : elles ne doivent jamais être écrasées par
# une colonne homonyme du fichier source.
RESERVED_COLUMNS = ("id", "nom", "prenom")


def student_key(nom, prenom):
    """Clé d'identité d'un élève (insensible à la casse, aux accents et à l'ordre nom/prénom)."""
    return normalize_key(f"{nom or ''} {prenom or ''}")


def _parse_positive_id(value):
    try:
        v = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def default_id_reference_path(input_path):
    """Fichier de référence des ID existants : data/<classe>.csv -> data/<classe>_amc.csv."""
    base, ext = os.path.splitext(input_path)
    if base.endswith("_amc"):
        return None
    return f"{base}_amc{ext or '.csv'}"


def load_student_id_map(amc_csv_path):
    """Lit un fichier AMC (id,nom,prenom) et retourne ({clé: [ids...]}, id_max)."""
    id_map = {}
    max_id = 0
    if not amc_csv_path or not os.path.exists(amc_csv_path):
        return id_map, max_id
    try:
        with open(amc_csv_path, "r", encoding="utf-8-sig", newline="") as f:
            first = f.readline()
            f.seek(0)
            delim = ";" if first.count(";") > first.count(",") else ","
            for row in csv.DictReader(f, delimiter=delim):
                sid = _parse_positive_id(row.get("id"))
                if sid is None:
                    continue
                max_id = max(max_id, sid)
                key = student_key(row.get("nom", ""), row.get("prenom", ""))
                if key:
                    id_map.setdefault(key, []).append(sid)
    except (OSError, csv.Error, UnicodeDecodeError) as exc:
        print(f"Avertissement : lecture des ID existants impossible ({amc_csv_path}) : {exc}")
    return id_map, max_id


def assign_stable_ids(students, reference_map=None, reference_max=0):
    """Attribue des ID stables à une liste de dicts {nom, prenom, explicit_id}.

    Priorité : 1) ID explicite valide et non dupliqué (colonne `id` du fichier source),
    2) ID existant retrouvé par le nom dans le fichier de référence,
    3) nouvel ID = max(ID connus) + 1. Un ID n'est jamais attribué deux fois.
    Modifie `students` en place (clé 'id') et le retourne.
    """
    ref = {k: list(v) for k, v in (reference_map or {}).items()}
    used = set()

    for st in students:
        sid = _parse_positive_id(st.get("explicit_id"))
        if sid is not None and sid not in used:
            st["id"] = sid
            used.add(sid)
        else:
            st["id"] = None

    for st in students:
        if st["id"] is not None:
            continue
        candidates = ref.get(student_key(st.get("nom"), st.get("prenom")), [])
        while candidates:
            sid = candidates.pop(0)
            if sid not in used:
                st["id"] = sid
                used.add(sid)
                break

    next_id = max([reference_max or 0] + list(used)) + 1
    for st in students:
        if st["id"] is None:
            st["id"] = next_id
            used.add(next_id)
            next_id += 1
    return students


CANDIDATE_DELIMITERS = ";,\t|"


def detect_delimiter(header_line, default=";"):
    """Détecte le séparateur d'une ligne d'en-tête CSV sans jamais lever d'exception.

    csv.Sniffer est limité aux séparateurs plausibles ; s'il échoue (csv.Error, par
    ex. fichier à une seule colonne), on prend le candidat le plus fréquent, sinon `default`.
    """
    if not header_line or len(header_line) <= 1:
        return default
    try:
        return csv.Sniffer().sniff(header_line, delimiters=CANDIDATE_DELIMITERS).delimiter
    except csv.Error:
        counts = {d: header_line.count(d) for d in CANDIDATE_DELIMITERS}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else default


def clean_csv(input_path, output_path, id_reference_path=None):
    """
    Prépare un export CSV Pronote pour AMC.
    Génère DEUX fichiers :
    - output_path          : id, nom, prenom uniquement (pour AMC)
    - output_path + '.pronote.csv' : toutes les colonnes Pronote + id (pour réimport)

    Les ID élèves sont STABLES : un élève garde son ID (colonne `id` du fichier source,
    sinon ID retrouvé par son nom dans `id_reference_path`, par défaut
    data/<classe>_amc.csv) ; seuls les nouveaux élèves reçoivent max+1.
    """
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Le fichier {input_path} n'existe pas.")

    if not read_text_with_fallback(input_path).strip():
        raise ValueError("Impossible de lire le fichier (vide ou encodage inconnu).")

    original_header, data_rows, _delimiter = read_csv_rows(input_path)
    if not original_header:
        return

    # Colonnes Nom / Prénom / id (compatible Pronote, Siècle et format standard)
    cols = find_student_columns(original_header)
    nom_idx, prenom_idx, id_idx = cols["nom"], cols["prenom"], cols["id"]

    # ID existants (lus AVANT toute écriture : output_path peut être la référence)
    ref_path = id_reference_path or default_id_reference_path(input_path)
    reference_map, reference_max = load_student_id_map(ref_path)

    new_rows = []
    has_split_columns = (nom_idx != -1 and prenom_idx != -1)

    for row in data_rows:
        if not row:
            continue

        if has_split_columns:
            if len(row) <= max(nom_idx, prenom_idx):
                continue
            nom = row[nom_idx].strip('" ')
            prenom = row[prenom_idx].strip('" ')
            if not nom and not prenom:
                continue
        else:
            if not row[0]:
                continue
            nom, prenom = split_full_name(row[0].strip('" '), style="amc")

        new_row = {}
        for j, col_name in enumerate(original_header):
            # Ne jamais écraser les colonnes générées id / nom / prenom
            # (les colonnes Pronote « Nom » / « Prénom » sont des clés distinctes et conservées)
            if col_name in RESERVED_COLUMNS:
                continue
            new_row[col_name] = row[j] if j < len(row) else ""
        new_row['nom'] = nom
        new_row['prenom'] = prenom
        new_row['explicit_id'] = row[id_idx] if 0 <= id_idx < len(row) else None

        new_rows.append(new_row)

    assign_stable_ids(new_rows, reference_map, reference_max)
    for r in new_rows:
        r.pop('explicit_id', None)

    fieldnames_amc = ['id', 'nom', 'prenom']
    with open(output_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames_amc, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(new_rows)
    print(f"AMC : {len(new_rows)} élèves → {output_path}")

    pronote_path = output_path.replace('.csv', '_pronote.csv')
    pronote_extra = [c for c in original_header if c not in RESERVED_COLUMNS]
    fieldnames_pronote = ['id', 'nom', 'prenom'] + pronote_extra
    with open(pronote_path, 'w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames_pronote, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(new_rows)
    print(f"Pronote : {len(new_rows)} élèves → {pronote_path}")

def normalize_key(s):
    """Clé de correspondance d'un nom : mots sans accents, minuscules, triés puis concaténés
    (insensible à la casse, aux accents, à la ponctuation et à l'ordre nom/prénom)."""
    return "".join(sorted(name_tokens(str(s).lower(), ascii_only=False, form="NFD")))
