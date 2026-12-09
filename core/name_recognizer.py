#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Module de reconnaissance des noms manuscrits et d'association de copies anonymes.
Combine prétraitement OpenCV, OCR local (Tesseract) / Vision IA optionnelle,
et fuzzy matching sur la liste fermée de la classe (students.csv).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from difflib import SequenceMatcher

import cv2
import numpy as np

# Normalisation des noms factorisée (P1c) ; normalize_text reste importable d'ici.
from core import config
from utils.csv_helper import normalize_text, read_csv_rows  # noqa: F401

TEMPLATE_STOPWORDS = {
    "ecrire", "votre", "voire", "nom", "prenom", "lisiblement", "lisiblerment",
    "en", "et", "majuscules", "majusoules", "majuscoules",
    "classe", "sujet", "copie", "evaluation",
    "mathematiques", "nsi", "snt", "histoire", "geographie",
    "seconde", "seconde5", "secondey", "secondes", "secondee",
}

def _is_dotfill_noise(token):
    """Détecte les artefacts OCR produits par les pointillés (\\dotfill)."""
    if not token:
        return False
    # Jetons sans aucune lettre (suites de points, tirets, underscores, symboles, chiffres)
    if not any(c.isalpha() for c in token):
        return True
    # Suites de points/tirets/underscores ou artefacts non-alphabétiques
    if re.search(r"[.\-_•·…]{2,}", token):
        return True
    # >= 3 mêmes caractères consécutifs (ex: eee, iii, ssss, ...)
    if re.search(r"(.)\1\1", token):
        return True
    return False


def _extract_name_tokens(text):
    """Découpe un nom ou prénom en sous-tokens normalisés."""
    norm = normalize_text(text)
    if not norm:
        return []
    return [t for t in norm.split() if t]


def load_students(students_csv_path):
    """Charge la liste des élèves depuis students.csv."""
    students = []
    if not students_csv_path or not os.path.exists(students_csv_path):
        return students

    # Lecture commune (encodage + séparateur détectés) : utils.csv_helper.
    # Format AMC strict : en-têtes exacts id / nom / prenom (un export Pronote brut
    # n'est volontairement pas interprété ici, faute d'ID élève).
    header, rows, _delim = read_csv_rows(students_csv_path)
    cols = {k: (header.index(k) if k in header else -1) for k in ("id", "nom", "prenom")}

    def _cell(row, idx):
        return row[idx].strip() if 0 <= idx < len(row) else ""

    for row in rows:
        sid = _cell(row, cols["id"])
        nom = _cell(row, cols["nom"])
        prenom = _cell(row, cols["prenom"])
        if not (sid or nom or prenom):
            continue
        norm_nom = normalize_text(nom)
        norm_prenom = normalize_text(prenom)
        students.append({
            "id": sid,
            "nom": nom,
            "prenom": prenom,
            "norm_nom": norm_nom,
            "norm_prenom": norm_prenom,
            "nom_tokens": _extract_name_tokens(norm_nom),
            "prenom_tokens": _extract_name_tokens(norm_prenom),
        })
    return students


def _load_students_with_roster_fallback(students_csv_path):
    """Charge ``students.csv`` au format AMC strict, avec repli sur ``read_roster`` (Pronote brut)."""
    students = load_students(students_csv_path)
    if students or not students_csv_path or not os.path.exists(students_csv_path):
        return students
    from core.roster import read_roster

    enriched = []
    for st in read_roster(students_csv_path, sort=False, format_names=False):
        nom = str(st.get("nom") or "").strip()
        prenom = str(st.get("prenom") or "").strip()
        norm_nom = normalize_text(nom)
        norm_prenom = normalize_text(prenom)
        enriched.append({
            "id": str(st.get("id") or "").strip(),
            "nom": nom,
            "prenom": prenom,
            "norm_nom": norm_nom,
            "norm_prenom": norm_prenom,
            "nom_tokens": _extract_name_tokens(norm_nom),
            "prenom_tokens": _extract_name_tokens(norm_prenom),
        })
    return enriched


def _remove_printed_lines_and_dots(inv):
    """
    Supprime les traits horizontaux imprimés et les rangées de pointillés (\\dotfill)
    d'une image binaire inversée (encre=255, fond=0) tout en préservant l'écriture manuscrite.
    """
    h, w = inv.shape[:2]
    if h < 8 or w < 16:
        return inv

    cleaned = inv.copy()

    # 1. Suppression des traits horizontaux imprimés (ex: lignes de formulaire / cadres)
    # tout en restaurant les pixels de croisement appartenant à un trait manuscrit vertical/oblique.
    h_len = max(18, min(55, w // 6))
    if w >= h_len:
        horiz_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1))
        horiz_lines = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, horiz_kernel)
        if np.any(horiz_lines):
            pure_ink = cv2.subtract(cleaned, horiz_lines)
            above_kernel = np.zeros((7, 3), dtype=np.uint8)
            above_kernel[:3, :] = 1
            below_kernel = np.zeros((7, 3), dtype=np.uint8)
            below_kernel[4:, :] = 1
            has_above = cv2.dilate(pure_ink, above_kernel)
            has_below = cv2.dilate(pure_ink, below_kernel)
            crossings = cv2.bitwise_and(horiz_lines, cv2.bitwise_and(has_above, has_below))
            cleaned = cv2.bitwise_or(pure_ink, crossings)

    # 2. Suppression des pointillés (\dotfill) et tirets horizontaux alignés
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(cleaned, connectivity=8)
    if num_labels > 1:
        max_dot_dim = max(6, min(12, int(round(h * 0.08))))
        max_dot_area = max_dot_dim * max_dot_dim
        max_dash_h = max(4, min(8, int(round(h * 0.05))))

        dot_candidates = []
        for lbl in range(1, num_labels):
            bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
            bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            area = int(stats[lbl, cv2.CC_STAT_AREA])
            is_dot = bw <= max_dot_dim and bh <= max_dot_dim and area <= max_dot_area
            is_thin_dash = (
                bh <= max_dash_h
                and bw <= max_dot_dim * 3
                and bw >= bh * 2
                and area <= max_dot_dim * max_dash_h * 2
            )
            if is_dot or is_thin_dash:
                cx, cy = float(centroids[lbl][0]), float(centroids[lbl][1])
                dot_candidates.append((lbl, cx, cy))

        if len(dot_candidates) >= 4:
            band_tol = max(4.0, h * 0.04)
            min_span = max(24.0, w * 0.12)
            dot_candidates.sort(key=lambda item: item[2])
            to_remove = set()
            n_cand = len(dot_candidates)
            for idx in range(n_cand):
                cy_ref = dot_candidates[idx][2]
                band = []
                for j in range(idx, n_cand):
                    if dot_candidates[j][2] - cy_ref <= band_tol:
                        band.append(dot_candidates[j])
                    else:
                        break
                if len(band) >= 4:
                    xs = [item[1] for item in band]
                    if (max(xs) - min(xs)) >= min_span:
                        for item in band:
                            to_remove.add(item[0])

            if to_remove:
                remove_mask = np.isin(labels, list(to_remove))
                cleaned[remove_mask] = 0

    return cleaned


def preprocess_name_crop(img_bgr):
    """Prépare le crop de la zone de nom pour améliorer l'OCR manuscrit."""
    if img_bgr.ndim == 2:
        gray = img_bgr.copy()
    else:
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    # Légère augmentation de contraste local
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    # Suppression des très petits bruits
    denoised = cv2.bilateralFilter(enhanced, 5, 40, 40)
    # Binarisation adaptative douce
    thresh = cv2.adaptiveThreshold(
        denoised, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12
    )
    # Suppression morphologique des traits horizontaux imprimés et pointillés (\dotfill)
    inv = cv2.bitwise_not(thresh)
    cleaned_inv = _remove_printed_lines_and_dots(inv)
    return cv2.bitwise_not(cleaned_inv)


_CLASS_STOPWORD_RE = re.compile(
    r"^(?:seconde\d*|1ere[a-z0-9]*|terminale[a-z0-9]*|specif\d*|maths|automatismes)$"
)


def _clean_ocr_lines(raw_text):
    """Filtre les mots imprimés du template pour ne garder que la saisie manuscrite."""
    cleaned_tokens = []
    for line in (raw_text or "").splitlines():
        norm_line = normalize_text(line)
        if not norm_line:
            continue
        tokens = [
            t for t in norm_line.split()
            if t not in TEMPLATE_STOPWORDS
            and not _CLASS_STOPWORD_RE.match(t)
            and len(t) >= 2
            and not t.isdigit()
            and not _is_dotfill_noise(t)
        ]
        if tokens:
            cleaned_tokens.extend(tokens)
    return " ".join(cleaned_tokens)


def ocr_tesseract(img_bgr):
    """Exécute Tesseract OCR localement sur le crop prétraité."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        return ""

    prep = preprocess_name_crop(img_bgr)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        cv2.imwrite(tmp_path, prep)
        proc = subprocess.run(
            [tesseract_bin, tmp_path, "stdout", "-l", "fra", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        raw = proc.stdout if proc.returncode == 0 else ""
        return _clean_ocr_lines(raw)
    except Exception:
        return ""
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


_RAPIDOCR_ENGINE = None


def _get_rapidocr_engine():
    """Initialise paresseusement le moteur RapidOCR ONNX (ou False si absent)."""
    global _RAPIDOCR_ENGINE
    if _RAPIDOCR_ENGINE is not None:
        return _RAPIDOCR_ENGINE if _RAPIDOCR_ENGINE is not False else None
    try:
        from rapidocr_onnxruntime import RapidOCR
        _RAPIDOCR_ENGINE = RapidOCR()
        return _RAPIDOCR_ENGINE
    except Exception:
        _RAPIDOCR_ENGINE = False
        return None


def ocr_rapidocr(img_bgr):
    """
    Exécute RapidOCR (PP-OCRv4 en ONNX, ~15 Mo, 100 % local) sur le bandeau de nom.
    Teste d'abord le crop original (meilleur pour le tracé manuscrit), puis le crop
    nettoyé sans pointillés si aucun texte n'a été extrait.
    """
    if img_bgr is None or getattr(img_bgr, "size", 0) == 0:
        return ""
    engine = _get_rapidocr_engine()
    if engine is None:
        return ""

    def _run_once(img):
        try:
            res, _ = engine(img)
        except Exception:
            return ""
        if not res:
            return ""
        # Trier approximativement par ligne puis gauche -> droite
        items = []
        for entry in res:
            if not entry or len(entry) < 3:
                continue
            box, text, conf = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
            if not text or conf < 0.25:
                continue
            try:
                x0 = min(pt[0] for pt in box)
                y0 = min(pt[1] for pt in box)
            except Exception:
                x0, y0 = 0.0, 0.0
            items.append((round(y0 / 24.0), x0, text))
        items.sort(key=lambda t: (t[0], t[1]))
        raw_text = "\n".join(t[2] for t in items)
        return _clean_ocr_lines(raw_text)

    text = _run_once(img_bgr)
    if text:
        return text

    # Repli sur le crop nettoyé (lignes/pointillés supprimés)
    try:
        prep = preprocess_name_crop(img_bgr)
        prep_bgr = cv2.cvtColor(prep, cv2.COLOR_GRAY2BGR)
        return _run_once(prep_bgr)
    except Exception:
        return ""


def ocr_local_name(img_bgr, students=None, aliases=None):
    """
    OCR local hybride Passe 1 : utilise Tesseract en priorité (~0,24 s/copie), puis
    RapidOCR ONNX uniquement si Tesseract n'a pas trouvé de correspondance claire (< 78).
    """
    tess_text = ocr_tesseract(img_bgr)
    if tess_text and students:
        _, tess_score, _ = match_student(tess_text, students, aliases=aliases)
        if tess_score >= 78.0:
            return tess_text
    else:
        tess_score = 0.0

    rapid_text = ocr_rapidocr(img_bgr)
    if not rapid_text:
        return tess_text
    if not tess_text:
        return rapid_text

    if students:
        _, rapid_score, _ = match_student(rapid_text, students, aliases=aliases)
        return rapid_text if rapid_score > tess_score else tess_text
    return tess_text


NAME_ALIASES_FILENAME = "name_aliases.json"
_GLOBAL_ALIAS_KEY = "_global"


def _aliases_file_path(base_dir):
    return os.path.join(base_dir, "data", NAME_ALIASES_FILENAME)


def load_name_aliases(base_dir, class_name=None):
    """
    Charge la table des alias de noms manuscrits persistée dans `data/name_aliases.json`.
    Retourne un dict `{alias_normalise: student_id}`.
    Si `class_name` est fourni, fusionne les alias globaux avec ceux spécifiques à la classe.
    """
    if not base_dir:
        return {}
    path = _aliases_file_path(base_dir)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}

    merged = {}
    global_map = raw.get(_GLOBAL_ALIAS_KEY)
    if isinstance(global_map, dict):
        for k, v in global_map.items():
            nk = normalize_text(k)
            sv = str(v or "").strip()
            if nk and sv:
                merged[nk] = sv

    cls = str(class_name).strip() if class_name else ""
    if cls:
        class_map = raw.get(cls)
        if isinstance(class_map, dict):
            for k, v in class_map.items():
                nk = normalize_text(k)
                sv = str(v or "").strip()
                if nk and sv:
                    merged[nk] = sv

    return merged


def save_name_alias(base_dir, ocr_or_alias_text, student_id, class_name=None):
    """
    Enregistre un alias persistant (`ocr_or_alias_text` -> `student_id`) dans `data/name_aliases.json`,
    cloisonné par `class_name` (ou dans `_global` si `class_name` est omis).
    Retourne True si sauvegardé, False si les paramètres sont vides/invalides.
    """
    if not base_dir:
        return False
    norm_alias = normalize_text(ocr_or_alias_text)
    sid = str(student_id or "").strip()
    if not norm_alias or not sid:
        return False

    path = _aliases_file_path(base_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    data = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
        except Exception:
            data = {}

    bucket = str(class_name).strip() if class_name else _GLOBAL_ALIAS_KEY
    if not isinstance(data.get(bucket), dict):
        data[bucket] = {}
    data[bucket][norm_alias] = sid

    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
    os.replace(tmp_path, path)
    return True


def _get_student_tokens(student):
    """Retourne (nom_tokens, prenom_tokens) pour un élève (avec fallback rétrocompatible)."""
    nom_tokens = student.get("nom_tokens")
    if nom_tokens is None:
        nom_tokens = _extract_name_tokens(student.get("norm_nom") or student.get("nom", ""))
    prenom_tokens = student.get("prenom_tokens")
    if prenom_tokens is None:
        prenom_tokens = _extract_name_tokens(student.get("norm_prenom") or student.get("prenom", ""))
    return nom_tokens, prenom_tokens


def _compute_unique_tokens(students):
    """
    Calcule l'ensemble des tokens (>= 3 lettres) qui n'apparaissent que chez
    un seul élève de la classe (prénoms ou sous-noms discriminants).
    """
    if not students or len(students) < 2:
        return set()
    counts = {}
    for st in students:
        nom_toks, pre_toks = _get_student_tokens(st)
        st_tokens = {t for t in (nom_toks + pre_toks) if len(t) >= 3}
        for tok in st_tokens:
            counts[tok] = counts.get(tok, 0) + 1
    return {tok for tok, cnt in counts.items() if cnt == 1}


def _score_student(ocr_clean, ocr_tokens, student, unique_tokens=None):
    """Calcule un score de similarité [0..100] entre un texte OCR et un élève."""
    if not ocr_clean:
        return 0.0

    nom = student.get("norm_nom") if "norm_nom" in student else normalize_text(student.get("nom", ""))
    prenom = student.get("norm_prenom") if "norm_prenom" in student else normalize_text(student.get("prenom", ""))
    nom_tokens, prenom_tokens = _get_student_tokens(student)

    full_np = f"{nom} {prenom}".strip()
    full_pn = f"{prenom} {nom}".strip()

    s_np = SequenceMatcher(None, ocr_clean, full_np).ratio()
    s_pn = SequenceMatcher(None, ocr_clean, full_pn).ratio()
    s_nom_only = (
        SequenceMatcher(None, ocr_clean, nom).ratio() * 0.92
        if nom and len(ocr_tokens) >= 2 and len(nom_tokens) >= 2
        else 0.0
    )
    best_seq = max(s_np, s_pn, s_nom_only)

    # Meilleure correspondance par token individuel (gère aussi les sous-tokens de noms composés)
    best_full_nom = (
        max((SequenceMatcher(None, t, nom).ratio() for t in ocr_tokens), default=0.0)
        if nom
        else 0.0
    )
    sig_nom_tokens = [nt for nt in nom_tokens if len(nt) >= 3]
    if len(nom_tokens) > 1 and sig_nom_tokens:
        long_ocr_tokens = [t for t in ocr_tokens if len(t) >= 3]
        best_sub_nom = max(
            (SequenceMatcher(None, t, nt).ratio() for t in long_ocr_tokens for nt in sig_nom_tokens),
            default=0.0,
        )
        best_nom_tok = max(best_full_nom, best_sub_nom * 0.94)
    else:
        best_nom_tok = best_full_nom

    best_full_pre = (
        max((SequenceMatcher(None, t, prenom).ratio() for t in ocr_tokens), default=0.0)
        if prenom
        else 0.0
    )
    sig_pre_tokens = [pt for pt in prenom_tokens if len(pt) >= 3]
    if len(prenom_tokens) > 1 and sig_pre_tokens:
        long_ocr_tokens = [t for t in ocr_tokens if len(t) >= 3]
        best_sub_pre = max(
            (SequenceMatcher(None, t, pt).ratio() for t in long_ocr_tokens for pt in sig_pre_tokens),
            default=0.0,
        )
        best_pre_tok = max(best_full_pre, best_sub_pre * 0.94)
    else:
        best_pre_tok = best_full_pre

    if len(ocr_tokens) == 1:
        token_score = max(best_nom_tok, best_pre_tok * 0.9)
    else:
        token_score = (best_nom_tok * 0.65) + (best_pre_tok * 0.35)

    combined = max(best_seq, token_score * 0.98)
    score = min(100.0, combined * 100.0)

    # Bonus d'unicité sur la classe (uniquement pour les tokens >= 3 lettres)
    if unique_tokens:
        st_unique = {t for t in (nom_tokens + prenom_tokens) if len(t) >= 3 and t in unique_tokens}
        if st_unique:
            valid_ocr_toks = [t for t in ocr_tokens if len(t) >= 3]
            exact_unique = {t for t in valid_ocr_toks if t in st_unique}
            if exact_unique:
                bonus = 8.0 if len(exact_unique) == 1 else 10.0
                score = min(100.0, score + bonus)
            else:
                # Légère tolérance OCR sur les tokens uniques longs (>= 5 lettres)
                has_fuzzy_unique = any(
                    len(ot) >= 5 and len(ut) >= 5 and SequenceMatcher(None, ot, ut).ratio() >= 0.88
                    for ot in valid_ocr_toks
                    for ut in st_unique
                )
                if has_fuzzy_unique:
                    score = min(100.0, score + 5.0)

    return round(min(100.0, score), 1)


def _compute_alias_boosts(ocr_clean, ocr_tokens, aliases):
    """Calcule un dict `{student_id: bonus_score}` depuis la table d'alias."""
    if not ocr_clean or not aliases:
        return {}

    boosts = {}
    for raw_alias, raw_sid in aliases.items():
        alias_key = normalize_text(raw_alias)
        sid = str(raw_sid or "").strip()
        if not alias_key or not sid:
            continue

        alias_score = 0.0
        if ocr_clean == alias_key:
            alias_score = 98.0
        elif len(alias_key) >= 3 and alias_key in ocr_tokens:
            alias_score = 92.0
        elif len(alias_key) >= 4 and len(ocr_clean) >= 4:
            ratio = SequenceMatcher(None, ocr_clean, alias_key).ratio()
            if ratio >= 0.90:
                alias_score = round(ratio * 96.0, 1)

        if alias_score > boosts.get(sid, 0.0):
            boosts[sid] = alias_score

    return boosts


def match_student(ocr_text, students, aliases=None):
    """Associe un texte OCR au meilleur élève de la classe par fuzzy matching (+ unicité et alias)."""
    if not students:
        return None, 0.0, []

    ocr_clean = normalize_text(ocr_text)
    ocr_tokens = [t for t in ocr_clean.split() if len(t) >= 2]
    unique_tokens = _compute_unique_tokens(students)
    alias_boosts = _compute_alias_boosts(ocr_clean, ocr_tokens, aliases)

    scored = []
    for st in students:
        score = _score_student(ocr_clean, ocr_tokens, st, unique_tokens=unique_tokens)
        sid = str(st.get("id") or "").strip()
        if sid and sid in alias_boosts and alias_boosts[sid] > score:
            score = alias_boosts[sid]
        scored.append((st, score))

    scored.sort(key=lambda x: x[1], reverse=True)
    best_student, best_score = scored[0]
    return best_student, best_score, scored


def decode_crop_bytes(crop_data):
    """Décode un crop PNG/JPG stocké en mémoire vers un tableau BGR."""
    if crop_data is None:
        return None
    if isinstance(crop_data, np.ndarray) and crop_data.ndim == 1:
        return cv2.imdecode(crop_data, cv2.IMREAD_COLOR)
    if isinstance(crop_data, np.ndarray):
        return crop_data
    return None


def _sanitize_bank_token(value, default="default"):
    cleaned = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(value or "").strip()).strip("_-")
    return cleaned or default


def _handwriting_bank_dir(base_dir, class_name):
    return os.path.join(
        base_dir,
        "data",
        "handwriting_bank",
        _sanitize_bank_token(class_name, default="_global"),
    )


def _extract_ink_mask_and_aspect(img_bgr):
    """Extrait le masque binaire d'encre recadré au plus près (hors lignes/pointillés) + ratio L/H."""
    if img_bgr is None or img_bgr.size == 0:
        return None, 0.0
    prep = preprocess_name_crop(img_bgr)
    ink = (255 - prep) > 127
    if int(np.count_nonzero(ink)) < 35:
        return None, 0.0

    ys, xs = np.where(ink)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    h = max(1, y1 - y0)
    w = max(1, x1 - x0)
    tight = ink[y0:y1, x0:x1].astype(np.uint8) * 255
    return tight, float(w) / float(h)


def save_handwriting_sample(base_dir, class_name, student_id, crop_data, max_samples=3):
    """
    Enregistre un exemple de bandeau de nom validé dans data/handwriting_bank/<classe>/<student_id>/.
    Évite les doublons exacts (hash SHA-1) et conserve au plus `max_samples` exemples récents.
    Retourne le chemin du fichier enregistré (ou existant), ou None si crop vide/invalide.
    """
    if not base_dir or not class_name or not student_id:
        return None
    crop_bgr = decode_crop_bytes(crop_data)
    if crop_bgr is None or crop_bgr.size == 0:
        return None

    mask, _ = _extract_ink_mask_and_aspect(crop_bgr)
    if mask is None:
        return None

    ok, buf = cv2.imencode(".png", crop_bgr)
    if not ok:
        return None
    png_bytes = buf.tobytes()
    digest = hashlib.sha1(png_bytes).hexdigest()[:10]

    sid_dir = os.path.join(
        _handwriting_bank_dir(base_dir, class_name),
        _sanitize_bank_token(student_id, default="unknown"),
    )
    os.makedirs(sid_dir, exist_ok=True)

    # Éviter de dupliquer exactement le même bandeau (ex: re-sauvegarde de la même évaluation)
    existing = sorted(f for f in os.listdir(sid_dir) if f.lower().endswith(".png"))
    for fn in existing:
        if f"_{digest}.png" in fn:
            return os.path.join(sid_dir, fn)

    ts = int(time.time() * 1000)
    out_name = f"sample_{ts}_{digest}.png"
    out_path = os.path.join(sid_dir, out_name)
    with open(out_path, "wb") as f:
        f.write(png_bytes)

    # Conserver au plus max_samples fichiers les plus récents
    max_keep = max(1, int(max_samples or 3))
    all_files = sorted(f for f in os.listdir(sid_dir) if f.lower().endswith(".png"))
    while len(all_files) > max_keep:
        oldest = all_files.pop(0)
        try:
            os.remove(os.path.join(sid_dir, oldest))
        except OSError:
            pass

    return out_path


def load_handwriting_bank(base_dir, class_name, student_ids=None):
    """
    Charge les exemples visuels d'écritures enregistrés pour une classe.
    Retourne `{student_id: [crop_bgr_recent, ...]}` (du plus récent au plus ancien).
    """
    if not base_dir or not class_name:
        return {}
    bank_dir = _handwriting_bank_dir(base_dir, class_name)
    if not os.path.isdir(bank_dir):
        return {}

    wanted = {str(s).strip() for s in student_ids} if student_ids is not None else None
    bank = {}
    for sid_entry in sorted(os.listdir(bank_dir)):
        sid_path = os.path.join(bank_dir, sid_entry)
        if not os.path.isdir(sid_path):
            continue
        if wanted is not None and sid_entry not in wanted:
            continue
        pngs = sorted(
            (f for f in os.listdir(sid_path) if f.lower().endswith(".png")),
            reverse=True,
        )
        samples = []
        for fn in pngs:
            img = cv2.imread(os.path.join(sid_path, fn), cv2.IMREAD_COLOR)
            if img is not None and img.size > 0:
                samples.append(img)
        if samples:
            bank[sid_entry] = samples
    return bank


def compute_visual_name_similarity(crop_bgr, sample_bgr):
    """
    Calcule une similarité visuelle locale [0..100] entre deux bandeaux de noms manuscrits
    (comparaison d'enveloppe d'encre, recouvrement Dice tolérant et corrélation des projections).
    """
    m1, ar1 = _extract_ink_mask_and_aspect(crop_bgr)
    m2, ar2 = _extract_ink_mask_and_aspect(sample_bgr)
    if m1 is None or m2 is None or ar1 <= 0 or ar2 <= 0:
        return 0.0

    ar_ratio = min(ar1, ar2) / max(ar1, ar2)
    if ar_ratio < 0.35:
        return round(ar_ratio * 35.0, 1)

    target_w, target_h = 240, 64
    r1 = (cv2.resize(m1, (target_w, target_h), interpolation=cv2.INTER_AREA) > 40).astype(np.uint8)
    r2 = (cv2.resize(m2, (target_w, target_h), interpolation=cv2.INTER_AREA) > 40).astype(np.uint8)

    # Légère dilatation 3x3 pour tolérer les micro-décalages de tracé manuscrit
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    d1 = cv2.dilate(r1, k)
    d2 = cv2.dilate(r2, k)

    inter = float(np.count_nonzero((r1 & d2) | (r2 & d1)))
    denom = float(np.count_nonzero(r1) + np.count_nonzero(r2))
    dice = (inter / denom) if denom > 0 else 0.0

    def _corr(v1, v2):
        s1 = float(np.std(v1))
        s2 = float(np.std(v2))
        if s1 < 1e-6 or s2 < 1e-6:
            return 0.0
        c = float(np.corrcoef(v1, v2)[0, 1])
        return max(0.0, c) if not np.isnan(c) else 0.0

    proj_x1 = r1.mean(axis=0)
    proj_x2 = r2.mean(axis=0)
    proj_y1 = r1.mean(axis=1)
    proj_y2 = r2.mean(axis=1)
    corr_score = 0.65 * _corr(proj_x1, proj_x2) + 0.35 * _corr(proj_y1, proj_y2)

    raw = (0.55 * dice + 0.45 * corr_score) * (0.45 + 0.55 * ar_ratio)
    return round(max(0.0, min(100.0, raw * 100.0)), 1)


def _build_reference_contact_sheet(students, handwriting_bank, cols=2, max_refs=18):
    """
    Assemble une planche-contact de référence des écritures manuscrites DÉJÀ VALIDÉES
    pour les élèves candidats présents dans `handwriting_bank`.
    Retourne `(sheet_bgr, included_student_ids)` ou `(None, [])`.
    """
    if not students or not handwriting_bank:
        return None, []

    ref_items = []
    included_sids = []
    for st in students:
        sid = str(st.get("id") or "").strip()
        samples = handwriting_bank.get(sid) if sid else None
        if not samples:
            continue
        crop_bgr = decode_crop_bytes(samples[0])
        if crop_bgr is None or crop_bgr.size == 0:
            continue
        label = f"ID {sid} : {st.get('nom', '')} {st.get('prenom', '')}".strip()
        ref_items.append((label, crop_bgr))
        included_sids.append(sid)
        if len(ref_items) >= max_refs:
            break

    if not ref_items:
        return None, []

    cell_w = 720
    header_h = 34
    crop_max_h = 140
    cell_h = header_h + crop_max_h + 16
    margin = 16

    rows = (len(ref_items) + cols - 1) // cols
    sheet_w = cols * cell_w + (cols + 1) * margin
    sheet_h = rows * cell_h + (rows + 1) * margin + 40

    sheet = np.full((sheet_h, sheet_w, 3), 236, dtype=np.uint8)
    cv2.putText(
        sheet,
        f"REFERENCE - Ecritures deja validees ({len(ref_items)} eleves)",
        (margin, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.72,
        (20, 60, 50),
        2,
    )

    for idx, (label, crop_bgr) in enumerate(ref_items):
        r = idx // cols
        c = idx % cols
        x0 = margin + c * (cell_w + margin)
        y0 = 40 + margin + r * (cell_h + margin)

        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (255, 255, 255), -1)
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (120, 160, 150), 2)
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + header_h), (22, 92, 78), -1)
        # ASCII safe pour cv2.putText
        ascii_label = "".join(
            ch for ch in unicodedata.normalize("NFKD", label) if not unicodedata.combining(ch)
        )[:48]
        cv2.putText(
            sheet,
            ascii_label,
            (x0 + 10, y0 + 24),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.64,
            (255, 255, 255),
            2,
        )

        ch, cw = crop_bgr.shape[:2]
        avail_w = cell_w - 16
        avail_h = crop_max_h
        scale = min(avail_w / max(1, cw), avail_h / max(1, ch))
        nw = max(1, int(cw * scale))
        nh = max(1, int(ch * scale))
        resized = cv2.resize(
            crop_bgr,
            (nw, nh),
            interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC,
        )
        px = x0 + (cell_w - nw) // 2
        py = y0 + header_h + 8 + (avail_h - nh) // 2
        sheet[py : py + nh, px : px + nw] = resized

    return sheet, included_sids


def _build_names_contact_sheet(items, cols=2):
    """Assemble des bandeaux de noms en une planche-contact annotée C01..Cnn."""
    cell_w = 720
    header_h = 34
    crop_max_h = 150
    cell_h = header_h + crop_max_h + 16
    margin = 16

    rows = (len(items) + cols - 1) // cols
    sheet_w = cols * cell_w + (cols + 1) * margin
    sheet_h = rows * cell_h + (rows + 1) * margin + 40

    sheet = np.full((sheet_h, sheet_w, 3), 240, dtype=np.uint8)
    cv2.putText(
        sheet,
        f"Identification des noms manuscrits - {len(items)} copies",
        (margin, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.75,
        (30, 30, 30),
        2,
    )

    cell_to_copy_id = {}
    for idx, (copy_id, crop_bgr) in enumerate(items):
        cell_label = f"C{idx + 1:02d}"
        cell_to_copy_id[cell_label] = copy_id

        r = idx // cols
        c = idx % cols
        x0 = margin + c * (cell_w + margin)
        y0 = 40 + margin + r * (cell_h + margin)

        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (255, 255, 255), -1)
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + cell_h), (160, 160, 160), 2)
        cv2.rectangle(sheet, (x0, y0), (x0 + cell_w, y0 + header_h), (45, 62, 80), -1)
        cv2.putText(
            sheet,
            cell_label,
            (x0 + 12, y0 + 25),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (255, 255, 255),
            2,
        )

        if crop_bgr is not None and crop_bgr.size > 0:
            ch, cw = crop_bgr.shape[:2]
            avail_w = cell_w - 16
            avail_h = crop_max_h
            scale = min(avail_w / max(1, cw), avail_h / max(1, ch))
            nw = max(1, int(cw * scale))
            nh = max(1, int(ch * scale))
            resized = cv2.resize(
                crop_bgr,
                (nw, nh),
                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC,
            )
            px = x0 + (cell_w - nw) // 2
            py = y0 + header_h + 8 + (avail_h - nh) // 2
            sheet[py : py + nh, px : px + nw] = resized

    return sheet, cell_to_copy_id


def ocr_ollama_single_crop(crop_bgr, model=None, timeout_seconds=60):
    """
    Transcrit un bandeau de nom manuscrit individuel via Ollama local (/api/chat).
    Particulièrement adapté aux modèles OCR dédiés (glm-ocr, deepseek-ocr) et comme
    repli haute précision pour les petits VLM locaux (qwen2.5vl:3b).
    """
    if crop_bgr is None or crop_bgr.size == 0:
        return ""
    model = model or config.ollama_vision_model()
    from core.short_answer_grader import _run_ollama_vision

    tmp_dir = tempfile.mkdtemp(prefix="amc_ollama_name_")
    try:
        cv2.imwrite(os.path.join(tmp_dir, "name_crop.png"), crop_bgr)
        if "ocr" in (model or "").lower():
            prompt = "Text Recognition:"
        else:
            prompt = (
                "Transcris UNIQUEMENT le nom et le prénom manuscrits sur cette image "
                "(sans aucun commentaire, sans ponctuation inutile, uniquement le nom et prénom)."
            )
        raw, _ = _run_ollama_vision(prompt, tmp_dir, model=model, timeout_seconds=timeout_seconds)
        # Nettoyer d'éventuelles balises markdown / sauts de ligne
        cleaned = " ".join((raw or "").replace("*", "").replace("`", "").splitlines()).strip()
        return _clean_ocr_lines(cleaned) or cleaned
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def ocr_batch_vision_names(
    unmatched_items,
    students,
    engine="ollama",  # RGPD : local par défaut (Ollama glm-ocr) ; "auto"/"agy"/"claude" = IA en ligne
    agy_model=None,
    timeout_seconds=120,
    raise_on_error=False,
    batch_size=18,
    elimination_mode=False,
    handwriting_bank=None,
    rgpd_consent=False,
):
    """
    RGPD : les noms (bandeaux + liste de classe) sont des données directement identifiantes. Pour un
    profil OpenAI-compatible, ``check_student_data_allowed`` est appliqué avant tout appel réseau
    (local 🟢 autorisé, Albert 🟡 avec ``rgpd_consent``, UE 🟠 / hors UE 🔴 refusés).

    Assemble les bandeaux de noms des copies DOUBT/UNMATCHED en lots de planches-contact
    (batch_size=18 max par planche) et interroge Claude CLI ou Antigravity CLI (agy).
    Au fil des lots, les élèves déjà reconnus avec confiance >= 88 sont retirés de la liste
    fermée envoyée au lot suivant afin de réduire la confusion sur les grandes classes.

    unmatched_items: iterable de (copy_id, crop_bgr_ou_bytes_ou_copy_data)
    Retourne {copy_id: {"ocr_text": str, "student_id": str, "confidence": float}}.
    Par défaut, ne lève pas d'exception si l'IA est indisponible (retourne {}).
    Avec raise_on_error=True, toute erreur (CLI absente, timeout, JSON invalide…)
    est remontée sous forme de RuntimeError afin que l'interface puisse l'afficher.
    """
    if not unmatched_items or not students:
        return {}

    valid_items = []
    for copy_id, raw_item in unmatched_items:
        if isinstance(raw_item, dict):
            crop_bgr = decode_crop_bytes(raw_item.get("name_crop"))
        else:
            crop_bgr = decode_crop_bytes(raw_item)
        if crop_bgr is not None and crop_bgr.size > 0:
            valid_items.append((copy_id, crop_bgr))

    if not valid_items:
        return {}

    try:
        from core import llm_openai_compat as llm
        from core.short_answer_grader import (
            _consent_kwargs,
            _parse_ai_json_array,
            _run_vision_cli,
            is_local_engine,
            resolve_ai_model,
        )
    except Exception as exc:
        if raise_on_error:
            raise RuntimeError(f"Module IA Vision indisponible : {exc}") from exc
        return {}

    if llm.is_compat_engine(engine):
        # Garde-fou RGPD avant toute préparation / tout envoi (LLMBlockedError hérite de RuntimeError)
        try:
            llm.student_data_guard(engine, consent=rgpd_consent)
        except llm.LLMBlockedError:
            if raise_on_error:
                raise
            return {}

    effective_batch_size = max(1, int(batch_size or 18))
    if is_local_engine(engine):
        # Pour un VLM local 3B-4B, limiter à 8 cellules par planche garantit une haute lisibilité
        effective_batch_size = min(effective_batch_size, 8)

    if not agy_model:
        agy_model = config.ollama_ocr_model() if engine == "ollama" else resolve_ai_model(engine)

    # Mode OCR dédié par crop individuel pour les modèles OCR purs (ex: glm-ocr, deepseek-ocr)
    if engine == "ollama" and "ocr" in (agy_model or "").lower():
        all_results = {}
        claimed_sids = set()
        try:
            for copy_id, crop_bgr in valid_items:
                batch_students = [s for s in students if s.get("id") not in claimed_sids] or students
                ocr_txt = ocr_ollama_single_crop(
                    crop_bgr,
                    model=agy_model,
                    timeout_seconds=min(timeout_seconds, 90),
                )
                best_st, score, _ = match_student(ocr_txt, batch_students)
                sid = best_st["id"] if (best_st and score >= 45.0) else ""
                all_results[copy_id] = {
                    "ocr_text": ocr_txt,
                    "student_id": sid,
                    "confidence": float(score if sid else 0.0),
                }
                if sid and score >= 88.0:
                    claimed_sids.add(sid)
            return all_results
        except Exception as exc:
            if raise_on_error:
                raise RuntimeError(f"Échec de la lecture Ollama OCR ({agy_model}) : {exc}") from exc
            return all_results

    chunks = [
        valid_items[i : i + effective_batch_size]
        for i in range(0, len(valid_items), effective_batch_size)
    ]

    all_results = {}
    claimed_sids = set()

    tmp_dir = tempfile.mkdtemp(prefix="amc_names_vision_")
    try:
        for chunk_idx, chunk in enumerate(chunks):
            batch_students = [s for s in students if s.get("id") not in claimed_sids]
            if not batch_students:
                batch_students = students

            sheet, cell_to_copy_id = _build_names_contact_sheet(chunk, cols=2)
            cell_labels = list(cell_to_copy_id.keys())
            roster_lines = [f"- {s['id']}: {s['nom']} {s['prenom']}" for s in batch_students]
            roster_txt = "\n".join(roster_lines)

            img_name = (
                "names_contact_sheet.png"
                if len(chunks) == 1
                else f"names_contact_sheet_{chunk_idx + 1:02d}.png"
            )
            img_path = os.path.join(tmp_dir, img_name)
            cv2.imwrite(img_path, sheet)

            ref_hint = ""
            if handwriting_bank:
                ref_sheet, ref_sids = _build_reference_contact_sheet(
                    batch_students, handwriting_bank, cols=2, max_refs=18
                )
                if ref_sheet is not None and ref_sids:
                    ref_name = (
                        "names_reference_sheet.png"
                        if len(chunks) == 1
                        else f"names_reference_sheet_{chunk_idx + 1:02d}.png"
                    )
                    cv2.imwrite(os.path.join(tmp_dir, ref_name), ref_sheet)
                    ref_hint = (
                        f"De plus, consulte l'image '{ref_name}' dans le répertoire courant : "
                        f"elle contient des exemples d'écritures manuscrites DÉJÀ VALIDÉES lors de devoirs "
                        f"précédents pour {len(ref_sids)} élève(s) de la liste. Compare visuellement le style "
                        f"d'écriture et la signature entre '{img_name}' et '{ref_name}' pour identifier "
                        f"les écritures difficiles.\n"
                    )

            elim_hint = (
                "ATTENTION : seuls ces quelques élèves restent non associés, procède par élimination stricte.\n"
                if elimination_mode
                else ""
            )
            prompt = (
                f"Analyse l'image '{img_name}' dans le répertoire courant. "
                f"C'est une planche-contact de bandeaux de noms manuscrits ({', '.join(cell_labels)}).\n"
                f"{ref_hint}"
                f"{elim_hint}"
                f"Pour chaque cellule, lis le nom et prénom manuscrit et associe-le à l'élève le plus probable "
                f"dans cette liste fermée (sans réutiliser le même élève si possible) :\n{roster_txt}\n\n"
                "Si une cellule est illisible ou vide, mets student_id=\"\" et confidence=0.\n"
                "Réponds UNIQUEMENT par un tableau JSON valide (sans texte autour, sans bloc markdown) "
                f"contenant exactement un objet par cellule ({', '.join(cell_labels)}) :\n"
                '[{"cell": "C01", "ocr_text": "...", "student_id": "...", "confidence": 0}]'
            )

            raw_out, _ = _run_vision_cli(
                prompt,
                tmp_dir,
                engine=engine,
                agy_model=agy_model,
                timeout_seconds=timeout_seconds,
                **_consent_kwargs(engine, rgpd_consent),
            )
            try:
                entries = _parse_ai_json_array(raw_out)
            except Exception:
                if engine == "ollama":
                    # Repli propre par crop individuel si le petit VLM local n'a pas respecté le JSON
                    for copy_id, crop_bgr in chunk:
                        ocr_txt = ocr_ollama_single_crop(
                            crop_bgr,
                            model=agy_model or config.ollama_vision_model(),
                            timeout_seconds=min(timeout_seconds, 90),
                        )
                        best_st, score, _ = match_student(ocr_txt, batch_students)
                        sid = best_st["id"] if (best_st and score >= 45.0) else ""
                        all_results[copy_id] = {
                            "ocr_text": ocr_txt,
                            "student_id": sid,
                            "confidence": float(score if sid else 0.0),
                        }
                        if sid and score >= 88.0:
                            claimed_sids.add(sid)
                    continue
                raise

            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                cell = str(entry.get("cell") or "").strip().upper()
                copy_id = cell_to_copy_id.get(cell)
                if copy_id is None:
                    continue
                try:
                    conf = float(entry.get("confidence") or 0.0)
                except (TypeError, ValueError):
                    conf = 0.0
                clamped_conf = max(0.0, min(100.0, conf))
                sid = str(entry.get("student_id") or "").strip()
                all_results[copy_id] = {
                    "ocr_text": str(entry.get("ocr_text") or "").strip(),
                    "student_id": sid,
                    "confidence": clamped_conf,
                }
                if sid and clamped_conf >= 88.0:
                    claimed_sids.add(sid)

        return all_results
    except Exception as exc:
        if raise_on_error:
            raise RuntimeError(f"Échec de la lecture IA Vision des noms : {exc}") from exc
        return all_results
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _optimal_assign_copies(copy_candidates, used_students, auto_threshold=80.0):
    """
    Couplage biparti optimal (algorithme hongrois / Kuhn-Munkres) maximisant la somme
    globale des scores de similarité (1 élève = max 1 copie), avec colonnes fictives
    pour permettre à une copie sous le seuil (< 45) de rester non associée.
    """
    copy_ids = sorted(copy_candidates.keys(), key=lambda c: str(c))
    if not copy_ids:
        return {}

    # Collecter les élèves disponibles
    student_by_id = {}
    for cand_list in copy_candidates.values():
        for st, _ in cand_list:
            sid = st["id"]
            if sid and sid not in used_students and sid not in student_by_id:
                student_by_id[sid] = st
    avail_sids = sorted(student_by_id.keys())
    if not avail_sids:
        return {}

    n = len(copy_ids)
    m = len(avail_sids)
    cols = m + n  # m élèves réels + n colonnes fictives (non associé = poids 0)

    # Construire matrice de coûts (1-indexée pour l'algorithme hongrois)
    max_weight = 100.0
    cost = [[max_weight] * (cols + 1) for _ in range(n + 1)]
    raw_scores = {}

    sid_to_col = {sid: j + 1 for j, sid in enumerate(avail_sids)}
    for i, cid in enumerate(copy_ids, start=1):
        score_map = {st["id"]: sc for st, sc in copy_candidates[cid]}
        for sid, j in sid_to_col.items():
            sc = score_map.get(sid, 0.0)
            if sc >= 45.0:
                cost[i][j] = max_weight - sc
                raw_scores[(i, j)] = sc
            else:
                cost[i][j] = max_weight + 1e6
        # Colonne fictive dédiée (coût = max_weight - 0.0)
        cost[i][m + i] = max_weight

    # Algorithme hongrois O(n^2 * cols) — < 5 ms pour 30x65
    inf = 1e12
    u = [0.0] * (n + 1)
    v = [0.0] * (cols + 1)
    p = [0] * (cols + 1)
    way = [0] * (cols + 1)

    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (cols + 1)
        used = [False] * (cols + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row_cost = cost[i0]
            u_i0 = u[i0]
            for j in range(1, cols + 1):
                if not used[j]:
                    cur = row_cost[j] - u_i0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    row_to_col = {}
    for j in range(1, cols + 1):
        if p[j] > 0:
            row_to_col[p[j]] = j

    assigned = {}
    for i, cid in enumerate(copy_ids, start=1):
        j = row_to_col.get(i, 0)
        if 1 <= j <= m and (i, j) in raw_scores:
            sid = avail_sids[j - 1]
            assigned[cid] = (student_by_id[sid], raw_scores[(i, j)])

    return assigned


_greedy_assign_copies = _optimal_assign_copies


def _second_best_available_score(candidates, assigned_sid, unavailable_sids):
    """Retourne le score du 2e meilleur élève disponible (hors assigned_sid et unavailable_sids)."""
    best_other = 0.0
    for st, sc in candidates:
        sid = st.get("id", "")
        if sid and sid != assigned_sid and sid not in unavailable_sids:
            if sc > best_other:
                best_other = sc
    return best_other


def _is_clear_auto(best_st, conf, candidates, unavailable_sids, auto_threshold, ambiguity_margin):
    """Vérifie qu'une association atteint le seuil AUTO avec une marge d'ambiguïté suffisante."""
    if best_st is None or conf < auto_threshold:
        return False
    second_best = _second_best_available_score(candidates, best_st.get("id", ""), unavailable_sids)
    return (conf - second_best) >= ambiguity_margin


def _merge_ai_results_into_candidates(
    ai_results,
    target_candidates,
    anon_candidates,
    anon_ocr,
    students,
    aliases=None,
):
    """Fusionne les résultats Vision IA avec les scores fuzzy existants."""
    for copy_id, ai_res in ai_results.items():
        ai_sid = ai_res.get("student_id", "")
        ai_ocr = ai_res.get("ocr_text", "")
        ai_conf = ai_res.get("confidence", 0.0)
        if ai_ocr:
            anon_ocr[copy_id] = ai_ocr

        # Fusionner le score IA avec le fuzzy matching sur le texte lu par l'IA
        _, _, ai_cands = match_student(ai_ocr, students, aliases=aliases)
        merged_scores = {s["id"]: sc for s, sc in target_candidates.get(copy_id, [])}
        for s, sc in ai_cands:
            if sc > merged_scores.get(s["id"], 0.0):
                merged_scores[s["id"]] = sc
        if ai_sid and ai_sid in merged_scores and ai_conf > merged_scores[ai_sid]:
            merged_scores[ai_sid] = ai_conf

        new_cands = sorted(
            ((s, merged_scores.get(s["id"], 0.0)) for s in students),
            key=lambda x: x[1],
            reverse=True,
        )
        target_candidates[copy_id] = new_cands
        anon_candidates[copy_id] = new_cands


def associate_copies(
    scan_results,
    students_csv_path,
    use_ai_fallback=False,
    auto_threshold=80.0,
    ai_engine="ollama",  # RGPD : local par défaut (Ollama glm-ocr), jamais de cloud implicite
    agy_model=None,
    ambiguity_margin=8.0,
    pre_used_students=None,
    aliases=None,
    handwriting_bank=None,
    rgpd_consent=False,
):
    """
    Pour chaque copie sans student_id pré-encodé dans le QR code, tente une
    reconnaissance manuscrite du nom et réalise un couplage global sans doublon
    (1 élève = max 1 copie).

    ``rgpd_consent`` est transmis au garde-fou RGPD des profils OpenAI-compatibles
    (voir :func:`ocr_batch_vision_names`).
    """
    if not agy_model:
        if ai_engine == "ollama":
            agy_model = config.ollama_ocr_model()
        else:
            from core.short_answer_grader import resolve_ai_model

            agy_model = resolve_ai_model(ai_engine)
    students = _load_students_with_roster_fallback(students_csv_path)
    if not students:
        return scan_results

    used_students = {str(s).strip() for s in (pre_used_students or ()) if str(s).strip()}
    anon_ocr = {}         # copy_id -> ocr_text
    anon_candidates = {}  # copy_id -> [(student_dict, score), ...]
    anon_crops = {}       # copy_id -> crop_bgr

    for copy_id, copy_data in scan_results.items():
        current_sid = str(copy_data.get("student_id") or "").strip()
        if current_sid and not current_sid.upper().startswith("ANON"):
            existing_assoc = copy_data.get("association")
            if not (isinstance(existing_assoc, dict) and existing_assoc.get("status") in ("MANUAL", "AUTO")):
                copy_data["association"] = {
                    "status": "QR",
                    "confidence": 100.0,
                    "ocr_text": "",
                    "candidates": [],
                }
            used_students.add(current_sid)
            continue

        crop_bgr = decode_crop_bytes(copy_data.get("name_crop"))
        if crop_bgr is None:
            copy_data["student_id"] = ""
            copy_data["association"] = {
                "status": "UNMATCHED",
                "confidence": 0.0,
                "ocr_text": "",
                "candidates": [(s, 0.0) for s in students],
            }
            continue

        if use_ai_fallback:
            # Si une passe Vision IA / glm-ocr suit, inutile de lancer RapidOCR sur CPU (~2,6 s/copie) :
            # Tesseract (~0,24 s/copie) suffit pour la passe 1 et l'IA/glm-ocr traite les doutes plus vite.
            ocr_text = ocr_tesseract(crop_bgr)
        else:
            ocr_text = ocr_local_name(crop_bgr, students=students, aliases=aliases)
        _, _, candidates = match_student(ocr_text, students, aliases=aliases)

        # Bonus visuel local si une banque d'écritures de la classe est disponible
        if handwriting_bank:
            boosted = []
            for st, sc in candidates:
                sid = st.get("id", "")
                samples = handwriting_bank.get(sid) if sid else None
                new_sc = sc
                if samples:
                    best_vis = max(
                        (compute_visual_name_similarity(crop_bgr, smp) for smp in samples[:3]),
                        default=0.0,
                    )
                    if best_vis >= 62.0:
                        # Bonus conservateur sur score OCR + plancher visuel plafonné à 84 (évite faux AUTO sans OCR)
                        vis_floor = min(84.0, best_vis * 0.82)
                        new_sc = round(min(100.0, max(sc + (best_vis - 55.0) * 0.45, vis_floor)), 1)
                boosted.append((st, new_sc))
            boosted.sort(key=lambda x: x[1], reverse=True)
            candidates = boosted

        anon_ocr[copy_id] = ocr_text
        anon_candidates[copy_id] = candidates
        anon_crops[copy_id] = crop_bgr

    # Passe 1 : couplage biparti optimal sans doublon sur les scores Tesseract
    assigned = _optimal_assign_copies(anon_candidates, used_students, auto_threshold=auto_threshold)
    locked_assigned = {}
    locked_students = set(used_students)

    # Passe 2 optionnelle : Vision IA par lots sur les copies DOUBT / UNMATCHED
    if use_ai_fallback:
        doubt_or_unmatched = []
        for copy_id in anon_candidates:
            st, conf = assigned.get(copy_id, (None, 0.0))
            if not _is_clear_auto(st, conf, anon_candidates[copy_id], used_students, auto_threshold, ambiguity_margin):
                doubt_or_unmatched.append((copy_id, anon_crops[copy_id]))

        if doubt_or_unmatched:
            # Conserver les copies déjà AUTO sans ambiguïté pour ne pas perturber leurs attributions
            remaining_candidates = {}
            for copy_id, cands in anon_candidates.items():
                st, conf = assigned.get(copy_id, (None, 0.0))
                if _is_clear_auto(st, conf, cands, used_students, auto_threshold, ambiguity_margin):
                    locked_assigned[copy_id] = (st, conf)
                    locked_students.add(st["id"])
                else:
                    remaining_candidates[copy_id] = cands

            remaining_students = [s for s in students if s["id"] not in locked_students]
            ai_results = ocr_batch_vision_names(
                doubt_or_unmatched,
                remaining_students or students,
                engine=ai_engine,
                agy_model=agy_model,
                # L'utilisateur a explicitement activé l'IA : l'échec doit être visible
                # (correction_view.py l'affiche puis relance sans IA).
                raise_on_error=True,
                handwriting_bank=handwriting_bank,
                rgpd_consent=rgpd_consent,
            )

            _merge_ai_results_into_candidates(
                ai_results,
                remaining_candidates,
                anon_candidates,
                anon_ocr,
                students,
                aliases=aliases,
            )

            reassigned = _optimal_assign_copies(
                remaining_candidates,
                locked_students,
                auto_threshold=auto_threshold,
            )
            assigned = {**locked_assigned, **reassigned}

            # Passe 3 (mini-passe d'élimination ciblée) :
            # Verrouiller les copies résolues en AUTO lors de la passe 2, puis s'il reste des copies
            # en DOUBT/UNMATCHED et <= 12 élèves non associés, relancer une passe ciblée sur ce reliquat.
            still_unresolved = []
            elim_candidates = {}
            for copy_id, cands in remaining_candidates.items():
                st, conf = reassigned.get(copy_id, (None, 0.0))
                if _is_clear_auto(st, conf, cands, locked_students, auto_threshold, ambiguity_margin):
                    locked_assigned[copy_id] = (st, conf)
                    locked_students.add(st["id"])
                else:
                    still_unresolved.append((copy_id, anon_crops[copy_id]))
                    elim_candidates[copy_id] = cands

            unassigned_students = [s for s in students if s["id"] not in locked_students]
            is_pure_ocr_ollama = (ai_engine == "ollama" and "ocr" in (agy_model or "").lower())
            if still_unresolved and 0 < len(unassigned_students) <= 12 and not is_pure_ocr_ollama:
                elim_results = ocr_batch_vision_names(
                    still_unresolved,
                    unassigned_students,
                    engine=ai_engine,
                    agy_model=agy_model,
                    raise_on_error=False,
                    elimination_mode=True,
                    handwriting_bank=handwriting_bank,
                    rgpd_consent=rgpd_consent,
                )
                if elim_results:
                    _merge_ai_results_into_candidates(
                        elim_results,
                        elim_candidates,
                        anon_candidates,
                        anon_ocr,
                        students,
                        aliases=aliases,
                    )
                    reassigned_elim = _optimal_assign_copies(
                        elim_candidates,
                        locked_students,
                        auto_threshold=auto_threshold,
                    )
                    assigned = {**locked_assigned, **reassigned_elim}

    # Application finale des résultats sur scan_results
    for copy_id, candidates in anon_candidates.items():
        copy_data = scan_results[copy_id]
        ocr_text = anon_ocr.get(copy_id, "")
        best_st, conf = assigned.get(copy_id, (None, 0.0))

        if best_st and conf >= 45.0:
            copy_data["student_id"] = best_st["id"]
            if copy_id in locked_assigned:
                status = "AUTO"
            else:
                status = (
                    "AUTO"
                    if _is_clear_auto(best_st, conf, candidates, locked_students, auto_threshold, ambiguity_margin)
                    else "DOUBT"
                )
        else:
            copy_data["student_id"] = ""
            status = "UNMATCHED"
            # Conserver la meilleure confiance disponible (< 45) à titre indicatif
            if candidates:
                conf = min(44.9, candidates[0][1])

        copy_data["association"] = {
            "status": status,
            "confidence": conf,
            "ocr_text": ocr_text,
            "candidates": candidates,
        }

    return scan_results


def get_missing_students(scan_results, students_csv_path):
    """
    Retourne la liste triée des élèves présents dans `students_csv_path`
    qui n'ont aucune copie associée dans `scan_results`.
    """
    students = _load_students_with_roster_fallback(students_csv_path)
    if not students:
        return []

    associated_ids = set()
    for copy_data in (scan_results or {}).values():
        if not isinstance(copy_data, dict):
            continue
        assoc = copy_data.get("association")
        if isinstance(assoc, dict) and assoc.get("status") == "UNMATCHED":
            continue
        sid = str(copy_data.get("student_id") or "").strip()
        if sid and not sid.upper().startswith("ANON"):
            associated_ids.add(sid)

    missing = [st for st in students if st.get("id") not in associated_ids]
    missing.sort(key=lambda st: (st.get("norm_nom", ""), st.get("norm_prenom", ""), st.get("id", "")))
    return missing
