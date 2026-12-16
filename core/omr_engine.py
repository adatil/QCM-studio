#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
OMR Engine Autonome - Détection et correction optique de QCM.
100% indépendant d'Auto-Multiple-Choice.
"""

import concurrent.futures
import csv
import json
import os
import re

import cv2
import numpy as np
import pymupdf

try:
    from pyzbar.pyzbar import decode as pyzbar_decode
except ImportError:
    pyzbar_decode = None

SP_TO_PT = 65536.0
DPI = 300.0
PT_TO_PX = DPI / 72.27
# Hauteur A4 exacte en points TeX : 297 mm / 25.4 * 72.27 pt/in = 845.05 pt (R1)
PAGE_H_PT = 845.05
PAGE_W_PX = 2480
PAGE_H_PX = 3508
BOX_SIZE_PX = int(4.0 / 25.4 * DPI)  # 4mm ~ 47 px
PARALLEL_MIN_PAGES = 4
DEFAULT_BLACKOUT_CANCEL_THRESHOLD = 0.90

# Marges autour des cadres découpés lors de l'analyse des scans (à 300 DPI : ~11,8 px/mm)
SHORT_CROP_PAD_LEFT_PX = 40    # ~3,4 mm
SHORT_CROP_PAD_RIGHT_PX = 60   # ~5,1 mm (débordements manuscrits fréquents à droite)
SHORT_CROP_PAD_TOP_PX = 40     # ~3,4 mm (exposants, fractions, léger décalage de scan)
SHORT_CROP_PAD_BOTTOM_PX = 40  # ~3,4 mm (jambages, fractions, léger décalage de scan)

NAME_CROP_PAD_LEFT_PX = 45     # ~3,8 mm
NAME_CROP_PAD_RIGHT_PX = 55    # ~4,7 mm
NAME_CROP_PAD_TOP_PX = 70      # ~5,9 mm (au-dessus de la ligne de base)
NAME_CROP_PAD_BOTTOM_PX = 50   # ~4,2 mm

_WORKER_ENGINE_CACHE = {}
_ORPHAN_HINT_OCR = None
_ORPHAN_HINT_OCR_UNAVAILABLE = False
_COPIE_PAGE_RE = re.compile(r"copie\s*(\d+)\s*[-–—]+\s*page\s*(\d+)", re.IGNORECASE)
_COPIE_ONLY_RE = re.compile(r"copie\s*(\d+)", re.IGNORECASE)
_PAGE_ONLY_RE = re.compile(r"page\s*(\d+)", re.IGNORECASE)


def _get_orphan_hint_ocr():
    """Retourne une instance RapidOCR mise en cache (ou ``None`` si indisponible)."""
    global _ORPHAN_HINT_OCR, _ORPHAN_HINT_OCR_UNAVAILABLE
    if _ORPHAN_HINT_OCR is not None:
        return _ORPHAN_HINT_OCR
    if _ORPHAN_HINT_OCR_UNAVAILABLE:
        return None
    try:
        from rapidocr_onnxruntime import RapidOCR

        _ORPHAN_HINT_OCR = RapidOCR()
    except Exception:
        _ORPHAN_HINT_OCR_UNAVAILABLE = True
        return None
    return _ORPHAN_HINT_OCR


def extract_copy_page_hint_ocr(img_bgr) -> tuple[str | None, int | None]:
    """Lit la mention imprimée ``Copie N -- Page P`` dans l'en-tête haut-droit d'une page orpheline."""
    if img_bgr is None or not hasattr(img_bgr, "shape") or len(img_bgr.shape) < 2:
        return None, None
    h, w = img_bgr.shape[:2]
    if h < 20 or w < 20:
        return None, None
    crop = img_bgr[0:max(1, int(h * 0.28)), int(w * 0.45):w]
    if crop.size == 0:
        return None, None
    ocr = _get_orphan_hint_ocr()
    if ocr is None:
        return None, None
    try:
        res, _ = ocr(crop)
    except Exception:
        return None, None
    if not res:
        return None, None
    text = " ".join(str(item[1]) for item in res if isinstance(item, (list, tuple)) and len(item) >= 2)
    if not text:
        return None, None
    m = _COPIE_PAGE_RE.search(text)
    if m:
        return m.group(1), int(m.group(2))
    mc = _COPIE_ONLY_RE.search(text)
    mp = _PAGE_ONLY_RE.search(text)
    cid = mc.group(1) if mc else None
    pnum = int(mp.group(1)) if mp else None
    return cid, pnum

PAPER_SPECS = {
    "A4": {
        "page_h_pt": 845.05,
        "page_w_px": 2480,
        "page_h_px": 3508,
        "marker_margin_mm": 12.0,
        "marker_radius_mm": 3.0,
        "col_split_sp": 10_000_000,
    },
    "A5": {
        "page_h_pt": 597.51,   # 210 mm / 25.4 * 72.27 pt/in
        "page_w_px": 1748,     # 148 mm @ 300 DPI
        "page_h_px": 2480,     # 210 mm @ 300 DPI
        "marker_margin_mm": 9.0,
        "marker_radius_mm": 2.5,
        "col_split_sp": 7_000_000,
    },
}


def _render_pdf_page_to_bgr(page):
    """Rend une page PyMuPDF en image OpenCV BGR à 300 DPI."""
    pix = page.get_pixmap(dpi=300)
    img_data = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.h, pix.w, pix.n))
    if pix.n == 4:
        return cv2.cvtColor(img_data, cv2.COLOR_RGBA2BGR)
    return cv2.cvtColor(img_data, cv2.COLOR_RGB2BGR)


def _get_worker_engine(layout_path, paper_format, allow_blackout_cancel, blackout_cancel_threshold):
    """Met en cache l'instance OMREngine par processus worker pour éviter de relire layout.csv."""
    key = (
        layout_path,
        paper_format,
        bool(allow_blackout_cancel),
        float(blackout_cancel_threshold),
    )
    engine = _WORKER_ENGINE_CACHE.get(key)
    if engine is None:
        engine = OMREngine(
            layout_path,
            paper_format=paper_format,
            allow_blackout_cancel=allow_blackout_cancel,
            blackout_cancel_threshold=blackout_cancel_threshold,
        )
        _WORKER_ENGINE_CACHE[key] = engine
    return engine


def _process_pdf_page_worker(task):
    """Point d'entrée picklable pour le traitement OMR parallèle d'une page PDF."""
    (
        scan_pdf_path,
        page_idx,
        layout_path,
        paper_format,
        allow_blackout_cancel,
        blackout_cancel_threshold,
    ) = task
    engine = _get_worker_engine(
        layout_path, paper_format, allow_blackout_cancel, blackout_cancel_threshold
    )
    doc = pymupdf.open(scan_pdf_path)
    try:
        img_bgr = _render_pdf_page_to_bgr(doc[page_idx])
    finally:
        doc.close()
    return engine._analyze_page_image(img_bgr, page_idx)


class OMREngine:
    def __init__(
        self,
        layout_csv_path,
        paper_format="A4",
        allow_blackout_cancel=False,
        blackout_cancel_threshold=DEFAULT_BLACKOUT_CANCEL_THRESHOLD,
    ):
        self.layout_path = layout_csv_path
        fmt = str(paper_format or "A4").strip().upper()
        if fmt not in PAPER_SPECS:
            fmt = "A4"
        self.paper_format = fmt
        spec = PAPER_SPECS[fmt]
        self.page_h_pt = spec["page_h_pt"]
        self.page_w_px = spec["page_w_px"]
        self.page_h_px = spec["page_h_px"]
        self.marker_margin_mm = spec["marker_margin_mm"]
        self.marker_radius_mm = spec["marker_radius_mm"]
        self.col_split_sp = spec["col_split_sp"]
        self.allow_blackout_cancel = bool(allow_blackout_cancel)
        self.blackout_cancel_threshold = float(blackout_cancel_threshold)

        self.boxes = []
        self.name_fields = {}  # {(copy, page): {0: (x_sp, y_sp), 1: (x_sp, y_sp)}}
        self.short_fields = {}  # {(copy, page, qid): {0: (x_sp, y_sp), 1: (x_sp, y_sp)}}
        self.short_zones = []
        self.last_orphan_pages = []
        self.last_duplicate_pages = []
        self.load_layout(layout_csv_path)
        self.qr_detector = cv2.QRCodeDetector()

    def load_layout(self, layout_csv_path):
        """Charge le catalogue des coordonnées de cases et zones de réponses courtes généré par LaTeX."""
        self.boxes = []
        self.name_fields = {}
        self.short_fields = {}
        self.short_zones = []
        if not os.path.exists(layout_csv_path):
            raise FileNotFoundError(f"Layout introuvable : {layout_csv_path}")

        # État de réparation des numéros de page (ancien bug zref en mode multicols{2})
        copy_page_state = {}  # copy_num -> [true_page, prev_x_sp, prev_y_sp]
        short_qid_page = {}   # (copy_num, qid) -> true_page

        with open(layout_csv_path, encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                qid = row["qid"]
                copy_num = int(row["copy"])
                page_num = int(row["page"])
                rid = int(row["rid"])
                is_multi = int(row.get("is_multi", 0))
                x_sp = int(row["x_sp"])
                y_sp = int(row["y_sp"])

                if qid == "NAMEFIELD":
                    self.name_fields.setdefault((copy_num, page_num), {})[rid] = (x_sp, y_sp)
                    continue

                if is_multi == 2 and rid != 0:
                    true_page = short_qid_page.get((copy_num, qid), copy_page_state.get(copy_num, [page_num])[0])
                else:
                    if copy_num not in copy_page_state:
                        copy_page_state[copy_num] = [page_num, x_sp, y_sp]
                    else:
                        true_page, prev_x_sp, prev_y_sp = copy_page_state[copy_num]
                        if (prev_x_sp > self.col_split_sp and x_sp < self.col_split_sp) or (
                            prev_x_sp < self.col_split_sp and x_sp < self.col_split_sp and y_sp > prev_y_sp
                        ):
                            true_page += 1
                        copy_page_state[copy_num] = [true_page, x_sp, y_sp]
                    true_page = copy_page_state[copy_num][0]
                    if is_multi == 2:
                        short_qid_page[(copy_num, qid)] = true_page

                if is_multi == 2:
                    self.short_fields.setdefault((copy_num, true_page, qid), {})[rid] = (x_sp, y_sp)
                else:
                    self.boxes.append({
                        "copy": copy_num,
                        "page": true_page,
                        "qid": qid,
                        "rid": rid,
                        "is_multi": is_multi,
                        "correct": int(row["correct"]),
                        "x_sp": x_sp,
                        "y_sp": y_sp,
                    })

        for (copy_num, page_num, qid), pts in self.short_fields.items():
            if 0 in pts and 1 in pts:
                x0_sp, y0_sp = pts[0]
                x1_sp, y1_sp = pts[1]
                self.short_zones.append({
                    "copy": copy_num,
                    "page": page_num,
                    "qid": qid,
                    "x0_sp": x0_sp,
                    "y0_sp": y0_sp,
                    "x1_sp": x1_sp,
                    "y1_sp": y1_sp,
                })

    @staticmethod
    def _layout_copy_id(copy_id):
        """Normalise un identifiant de copie en entier si possible pour la recherche dans le layout."""
        if isinstance(copy_id, int):
            return copy_id
        s = str(copy_id).strip()
        if s.isdigit():
            return int(s)
        return copy_id

    def get_copy_layout_pages(self, copy_id):
        """Retourne les numéros de pages triés définis dans layout.csv pour la copie."""
        cid = self._layout_copy_id(copy_id)
        pages = set()
        for b in self.boxes:
            if b["copy"] == cid:
                pages.add(int(b["page"]))
        for z in self.short_zones:
            if z["copy"] == cid:
                pages.add(int(z["page"]))
        for (c_num, p_num) in self.name_fields:
            if c_num == cid:
                pages.add(int(p_num))
        return sorted(pages)

    def resolve_layout_page(self, copy_id, page_num):
        """Convertit un numéro de page relatif (1..N) en numéro de page global du layout si besoin."""
        layout_pages = self.get_copy_layout_pages(copy_id)
        if not layout_pages:
            return page_num
        if page_num in layout_pages:
            return page_num
        if isinstance(page_num, int) and 1 <= page_num <= len(layout_pages):
            return layout_pages[page_num - 1]
        return page_num

    def decode_qr(self, img_bgr, header_only=False):
        """Décode le QR code sur l'image pour identifier la copie et l'élève.
        Prend en charge les formats avec délimiteur pipe (|) et JSON.
        Utilise une stratégie multi-passes (PyZBar + OpenCV + CLAHE + seuil adaptatif)
        pour garantir la lecture même en cas d'impression pâle, floue ou dégradée.

        Si header_only=True, ne cherche que dans la zone d'en-tête supérieure droite
        (indispensable pour distinguer une page à l'endroit d'une page retournée à 180°).
        """
        h, w = img_bgr.shape[:2]
        header = img_bgr[0:int(h * 0.35), int(w * 0.5):]

        def parse_payload(raw_text):
            if not raw_text:
                return None
            clean_text = raw_text.strip()
            # 1. Format JSON
            if clean_text.startswith("{") and clean_text.endswith("}"):
                try:
                    data = json.loads(clean_text)
                    meta = {str(k).strip().lower(): str(v).strip() for k, v in data.items()}
                    if "c" in meta or "copy" in meta:
                        return meta
                except Exception:
                    pass
            # 2. Format standard délimité par des pipes (|)
            try:
                parts = clean_text.split("|")
                meta = {}
                for p in parts:
                    if ":" in p:
                        k, v = p.split(":", 1)
                        meta[k.strip().lower()] = v.strip()
                if "c" in meta or "copy" in meta:
                    return meta
            except Exception:
                pass
            return None

        def try_decode(candidate_img):
            if pyzbar_decode is not None:
                for r in pyzbar_decode(candidate_img):
                    m = parse_payload(r.data.decode("utf-8", errors="ignore"))
                    if m:
                        return m
            val, _, _ = self.qr_detector.detectAndDecode(candidate_img)
            return parse_payload(val)

        # 1. Passe rapide sur l'en-tête (puis page complète si header_only=False)
        rois = (header,) if header_only else (header, img_bgr)
        for roi in rois:
            m = try_decode(roi)
            if m:
                return m

        # 2. Passe CLAHE pour toners pâles
        gray_header = cv2.cvtColor(header, cv2.COLOR_BGR2GRAY) if header.ndim == 3 else header
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        boosted = clahe.apply(gray_header)
        m = try_decode(boosted)
        if m:
            return m

        # 3. Repli multi-échelle + lissage (contre le grain de trame laser à 300 DPI)
        for scale in (0.65, 0.50, 0.40):
            small = cv2.resize(gray_header, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            small_blur = cv2.GaussianBlur(small, (3, 3), 0)
            small_med = cv2.medianBlur(small, 3)
            _, small_otsu = cv2.threshold(small_blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            for candidate in (small, small_blur, small_med, small_otsu):
                m = try_decode(candidate)
                if m:
                    return m

        # 4. Passes de seuillage binaire fixe + adaptatif (ombres / plis / toner pâle)
        for thresh_val in (120, 150, 180, 205):
            _, th = cv2.threshold(gray_header, thresh_val, 255, cv2.THRESH_BINARY)
            m = try_decode(th)
            if m:
                return m

        adap = cv2.adaptiveThreshold(
            gray_header, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10
        )
        m = try_decode(adap)
        if m:
            return m

        # 5. Morphologie (fermeture/ouverture sur 0.65x Otsu + marge blanche de zone calme)
        small65 = cv2.resize(gray_header, None, fx=0.65, fy=0.65, interpolation=cv2.INTER_AREA)
        _, otsu65 = cv2.threshold(small65, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        kernel = np.ones((3, 3), np.uint8)
        for morph in (
            cv2.morphologyEx(otsu65, cv2.MORPH_CLOSE, kernel),
            cv2.morphologyEx(otsu65, cv2.MORPH_OPEN, kernel),
        ):
            padded = cv2.copyMakeBorder(morph, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
            m = try_decode(padded)
            if m:
                return m

        if header_only:
            return None

        # 6. Dernier recours sur page entière réduite (si le QR est décalé hors en-tête)
        gray_full = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
        full_small = cv2.resize(gray_full, None, fx=0.50, fy=0.50, interpolation=cv2.INTER_AREA)
        for candidate in (full_small, cv2.GaussianBlur(full_small, (3, 3), 0)):
            m = try_decode(candidate)
            if m:
                return m

        return None

    @staticmethod
    def _is_valid_quad(tl_pt, tr_pt, br_pt, bl_pt):
        width_top = np.hypot(tr_pt[0] - tl_pt[0], tr_pt[1] - tl_pt[1])
        width_bot = np.hypot(br_pt[0] - bl_pt[0], br_pt[1] - bl_pt[1])
        height_left = np.hypot(bl_pt[0] - tl_pt[0], bl_pt[1] - tl_pt[1])
        height_right = np.hypot(br_pt[0] - tr_pt[0], br_pt[1] - tr_pt[1])
        aspect_ratio = width_top / max(1.0, height_left)
        return (
            tl_pt[0] < tr_pt[0] and bl_pt[0] < br_pt[0]
            and tl_pt[1] < bl_pt[1] and tr_pt[1] < br_pt[1]
            and abs(width_top - width_bot) / max(width_top, width_bot, 1.0) < 0.15
            and abs(height_left - height_right) / max(height_left, height_right, 1.0) < 0.15
            and 0.58 < aspect_ratio < 0.78
        )

    @staticmethod
    def _order_quad_points(pts):
        """Ordonne 4 points (x, y) en (tl, tr, br, bl)."""
        by_y = sorted(pts, key=lambda p: p[1])
        top = sorted(by_y[:2], key=lambda p: p[0])
        bot = sorted(by_y[2:], key=lambda p: p[0])
        return top[0], top[1], bot[1], bot[0]

    def _find_markers_unconstrained(self, thresh_list, w, h, theo_area, scale):
        """Repli sans contrainte de quadrants pour feuille plus petite que le scan
        (ex. sujet A5 posé sur une vitre A4/Letter, ou photo prise avec marge autour).
        """
        fb_min_area = max(120.0, 0.15 * theo_area)
        fb_max_area = 2.50 * theo_area * max(1.0, scale ** 2)
        min_quad_h = 0.25 * min(h, w)

        for thresh in thresh_list:
            contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            candidates = []
            for c in contours:
                area = cv2.contourArea(c)
                if fb_min_area < area < fb_max_area:
                    perimeter = cv2.arcLength(c, True)
                    if perimeter > 0:
                        circularity = 4 * np.pi * area / (perimeter * perimeter)
                        if circularity > 0.76:
                            (cx, cy), _ = cv2.minEnclosingCircle(c)
                            candidates.append((cx, cy, area, circularity))

            if len(candidates) < 3:
                continue

            # Garder les 18 meilleurs candidats (surface * circularité) pour borner la combinatoire
            candidates.sort(key=lambda item: item[2] * item[3], reverse=True)
            candidates = candidates[:18]

            def _areas_consistent(areas, quad_h):
                if quad_h < min_quad_h:
                    return False
                if max(areas) > 1.8 * min(areas):
                    return False
                quad_scale = quad_h / float(self.page_h_px)
                expected_area = theo_area * (quad_scale ** 2)
                mean_area = sum(areas) / len(areas)
                return 0.30 * expected_area <= mean_area <= 2.30 * expected_area

            def _quad_score(tl, tr, br, bl, min_circ, bonus=1.0):
                w_top = np.hypot(tr[0] - tl[0], tr[1] - tl[1])
                w_bot = np.hypot(br[0] - bl[0], br[1] - bl[1])
                h_left = np.hypot(bl[0] - tl[0], bl[1] - tl[1])
                h_right = np.hypot(br[0] - tr[0], br[1] - tr[1])
                asym = max(
                    abs(w_top - w_bot) / max(w_top, w_bot, 1.0),
                    abs(h_left - h_right) / max(h_left, h_right, 1.0),
                )
                return bonus * w_top * h_left * (min_circ ** 2) * max(0.1, 1.0 - 3.0 * asym)

            # 1. Essayer toutes les combinaisons de 4 mires et retenir la meilleure
            n = len(candidates)
            best_quad = None
            best_score = -1.0
            if n >= 4:
                for i in range(n):
                    for j in range(i + 1, n):
                        for k in range(j + 1, n):
                            for m in range(k + 1, n):
                                group = [candidates[i], candidates[j], candidates[k], candidates[m]]
                                areas = [g[2] for g in group]
                                if max(areas) > 1.8 * min(areas):
                                    continue
                                tl, tr, br, bl = self._order_quad_points([(g[0], g[1]) for g in group])
                                if not self._is_valid_quad(tl, tr, br, bl):
                                    continue
                                quad_h = np.hypot(bl[0] - tl[0], bl[1] - tl[1])
                                if _areas_consistent(areas, quad_h):
                                    min_circ = min(g[3] for g in group)
                                    score = _quad_score(tl, tr, br, bl, min_circ, bonus=1.05)
                                    if score > best_score:
                                        best_score = score
                                        best_quad = np.float32([tl, tr, br, bl])

            # 2. Repli 3 mires sur 4 (sans contrainte de quadrants)
            for i in range(n):
                for j in range(i + 1, n):
                    for k in range(j + 1, n):
                        g3 = [candidates[i], candidates[j], candidates[k]]
                        areas = [g[2] for g in g3]
                        if max(areas) > 1.8 * min(areas):
                            continue
                        pts3 = [(g[0], g[1]) for g in g3]
                        min_circ = min(g[3] for g in g3)
                        for corner_idx in range(3):
                            a = pts3[corner_idx]
                            b, c = pts3[(corner_idx + 1) % 3], pts3[(corner_idx + 2) % 3]
                            v1 = (b[0] - a[0], b[1] - a[1])
                            v2 = (c[0] - a[0], c[1] - a[1])
                            len1 = np.hypot(v1[0], v1[1])
                            len2 = np.hypot(v2[0], v2[1])
                            if len1 < min_quad_h * 0.5 or len2 < min_quad_h * 0.5:
                                continue
                            cos_ang = abs(v1[0] * v2[0] + v1[1] * v2[1]) / (len1 * len2)
                            if cos_ang > 0.15:
                                continue
                            d = (b[0] + c[0] - a[0], b[1] + c[1] - a[1])
                            if not (-0.05 * w <= d[0] <= 1.05 * w and -0.05 * h <= d[1] <= 1.05 * h):
                                continue
                            tl, tr, br, bl = self._order_quad_points([a, b, c, d])
                            if not self._is_valid_quad(tl, tr, br, bl):
                                continue
                            quad_h = np.hypot(bl[0] - tl[0], bl[1] - tl[1])
                            if _areas_consistent(areas, quad_h):
                                score = _quad_score(tl, tr, br, bl, min_circ, bonus=1.0)
                                if score > best_score:
                                    best_score = score
                                    best_quad = np.float32([tl, tr, br, bl])
            if best_quad is not None:
                return best_quad
        return None

    def find_fiducial_markers(self, img_bgr):
        """Détecte les 4 mires rondes aux 4 coins de la page de façon ultra-robuste.
        Utilise un double seuillage (Otsu + seuil fixe) et filtre par circularité (>0.70)
        et géométrie A4/A5 stricte (R6), avec repli sans contrainte de quadrants si la
        feuille n'occupe qu'une partie du scan (ex. A5 scanné sur vitre A4).
        """
        h, w = img_bgr.shape[:2]
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        scale = h / float(self.page_h_px)
        # Aire théorique d'une mire ronde à 300 DPI (rayon 3mm en A4, 2.5mm en A5)
        r_px = self.marker_radius_mm / 25.4 * DPI
        theo_area = np.pi * (r_px ** 2)
        min_area = 0.30 * theo_area * (scale ** 2)
        max_area = 2.30 * theo_area * (scale ** 2)

        # Multi-passes : d'abord Otsu, sinon seuil fixe (180 puis 205 pour photocopies pâles)
        thresh_list = []
        _, th_otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        thresh_list.append(th_otsu)
        _, th_fixed = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY_INV)
        thresh_list.append(th_fixed)
        _, th_pale = cv2.threshold(gray, 205, 255, cv2.THRESH_BINARY_INV)
        thresh_list.append(th_pale)

        fallback_3of4 = None

        for thresh in thresh_list:
            contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

            # Quadrants de recherche (30% des bords)
            quadrants = {
                "tl": [],
                "tr": [],
                "br": [],
                "bl": []
            }

            for c in contours:
                area = cv2.contourArea(c)
                if min_area < area < max_area:
                    perimeter = cv2.arcLength(c, True)
                    if perimeter > 0:
                        circularity = 4 * np.pi * area / (perimeter * perimeter)
                        # R6 : Rejeter les carrés (0.785) et motifs QR, n'accepter que les ronds
                        if circularity > 0.70:
                            (cx, cy), radius = cv2.minEnclosingCircle(c)
                            # Assignation au quadrant
                            if cx < w * 0.30 and cy < h * 0.30:
                                quadrants["tl"].append((cx, cy, area, circularity))
                            elif cx > w * 0.70 and cy < h * 0.30:
                                quadrants["tr"].append((cx, cy, area, circularity))
                            elif cx > w * 0.70 and cy > h * 0.70:
                                quadrants["br"].append((cx, cy, area, circularity))
                            elif cx < w * 0.30 and cy > h * 0.70:
                                quadrants["bl"].append((cx, cy, area, circularity))

            # Si chaque quadrant a au moins 1 candidat, prendre le plus proche du coin absolu
            if all(len(cand) > 0 for cand in quadrants.values()):
                tl = min(quadrants["tl"], key=lambda p: (p[0]**2 + p[1]**2))[0:2]
                tr = min(quadrants["tr"], key=lambda p: ((w - p[0])**2 + p[1]**2))[0:2]
                br = min(quadrants["br"], key=lambda p: ((w - p[0])**2 + (h - p[1])**2))[0:2]
                bl = min(quadrants["bl"], key=lambda p: (p[0]**2 + (h - p[1])**2))[0:2]

                # R6 : Validation géométrique de cohérence et rapport d'aspect A4/A5
                if self._is_valid_quad(tl, tr, br, bl):
                    return np.float32([tl, tr, br, bl])

            # Repli géométrique 3 mires sur 4 (ex: coin agrafé/abîmé ou faux positif dans 1 quadrant)
            if fallback_3of4 is None:
                best_by_q = {}
                if quadrants["tl"]:
                    best_by_q["tl"] = min(quadrants["tl"], key=lambda p: (p[0]**2 + p[1]**2))[0:2]
                if quadrants["tr"]:
                    best_by_q["tr"] = min(quadrants["tr"], key=lambda p: ((w - p[0])**2 + p[1]**2))[0:2]
                if quadrants["br"]:
                    best_by_q["br"] = min(quadrants["br"], key=lambda p: ((w - p[0])**2 + (h - p[1])**2))[0:2]
                if quadrants["bl"]:
                    best_by_q["bl"] = min(quadrants["bl"], key=lambda p: (p[0]**2 + (h - p[1])**2))[0:2]

                for missing in ("tl", "tr", "br", "bl"):
                    present_keys = [k for k in ("tl", "tr", "br", "bl") if k != missing]
                    if all(k in best_by_q for k in present_keys):
                        pts = {k: best_by_q[k] for k in present_keys}
                        if missing == "tl":
                            pts["tl"] = (pts["bl"][0] + pts["tr"][0] - pts["br"][0],
                                         pts["bl"][1] + pts["tr"][1] - pts["br"][1])
                        elif missing == "tr":
                            pts["tr"] = (pts["tl"][0] + pts["br"][0] - pts["bl"][0],
                                         pts["tl"][1] + pts["br"][1] - pts["bl"][1])
                        elif missing == "br":
                            pts["br"] = (pts["bl"][0] + pts["tr"][0] - pts["tl"][0],
                                         pts["bl"][1] + pts["tr"][1] - pts["tl"][1])
                        elif missing == "bl":
                            pts["bl"] = (pts["tl"][0] + pts["br"][0] - pts["tr"][0],
                                         pts["tl"][1] + pts["br"][1] - pts["tr"][1])

                        tl, tr, br, bl = pts["tl"], pts["tr"], pts["br"], pts["bl"]
                        in_bounds = all(-0.05 * w <= p[0] <= 1.05 * w and -0.05 * h <= p[1] <= 1.05 * h for p in (tl, tr, br, bl))
                        if in_bounds and self._is_valid_quad(tl, tr, br, bl):
                            fallback_3of4 = np.float32([tl, tr, br, bl])
                            break

        if fallback_3of4 is not None:
            return fallback_3of4

        unconstrained = self._find_markers_unconstrained(thresh_list, w, h, theo_area, scale)
        if unconstrained is not None:
            return unconstrained

        return self._find_markers_clipped_fallback(thresh_list, w, h, theo_area, scale)

    def _find_markers_clipped_fallback(self, thresh_list, w, h, theo_area, scale):
        """Repli ultime pour pages dont 1 ou 2 mires sont légèrement rognées au bord du scanner.

        1. Accepte les demi-mires collées au bord de l'image (circularité >= 0.42, aire >= 0.15×)
           et vérifie la géométrie stricte A4/A5 (4/4 puis 3/4).
        2. En dernier recours, reconstruit le rectangle à partir de 2 mires intactes sur un même
           bord (ex. haut-gauche + haut-droite) en utilisant le rapport d'aspect théorique A4/A5.
        """
        m_px = self.marker_margin_mm / 25.4 * DPI
        span_w = max(1.0, float(self.page_w_px) - 2.0 * m_px)
        span_h = max(1.0, float(self.page_h_px) - 2.0 * m_px)
        aspect = span_h / span_w  # > 1 en portrait (A4/A5)

        min_area_intact = 0.30 * theo_area * (scale ** 2)
        min_area_clipped = 0.15 * theo_area * (scale ** 2)
        max_area = 2.30 * theo_area * (scale ** 2)
        border_tol = 16

        def _pick_corner(cands, target_x, target_y):
            return min(cands, key=lambda p: (p[0] - target_x) ** 2 + (p[1] - target_y) ** 2)[0:2]

        for thresh in thresh_list:
            contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            quad_relaxed = {"tl": [], "tr": [], "br": [], "bl": []}
            quad_intact = {"tl": [], "tr": [], "br": [], "bl": []}

            for c in contours:
                area = cv2.contourArea(c)
                if not (min_area_clipped < area < max_area):
                    continue
                perimeter = cv2.arcLength(c, True)
                if perimeter <= 0:
                    continue
                circularity = 4.0 * np.pi * area / (perimeter * perimeter)
                bx, by, bw, bh = cv2.boundingRect(c)
                touches_border = (
                    bx <= border_tol
                    or by <= border_tol
                    or (bx + bw) >= (w - border_tol)
                    or (by + bh) >= (h - border_tol)
                )
                is_intact = (area > min_area_intact) and (circularity > 0.70)
                is_clipped = touches_border and (circularity > 0.42)
                if not (is_intact or is_clipped):
                    continue

                (cx, cy), _radius = cv2.minEnclosingCircle(c)
                qname = None
                if cx < w * 0.30 and cy < h * 0.30:
                    qname = "tl"
                elif cx > w * 0.70 and cy < h * 0.30:
                    qname = "tr"
                elif cx > w * 0.70 and cy > h * 0.70:
                    qname = "br"
                elif cx < w * 0.30 and cy > h * 0.70:
                    qname = "bl"
                if qname is None:
                    continue
                quad_relaxed[qname].append((cx, cy, area, circularity))
                if is_intact:
                    quad_intact[qname].append((cx, cy, area, circularity))

            # 1. 4/4 avec demi-mires de bord autorisées
            if all(len(c) > 0 for c in quad_relaxed.values()):
                tl = _pick_corner(quad_relaxed["tl"], 0, 0)
                tr = _pick_corner(quad_relaxed["tr"], w, 0)
                br = _pick_corner(quad_relaxed["br"], w, h)
                bl = _pick_corner(quad_relaxed["bl"], 0, h)
                if self._is_valid_quad(tl, tr, br, bl):
                    return np.float32([tl, tr, br, bl])

            # 2. 3/4 avec demi-mires de bord autorisées
            best_r = {}
            if quad_relaxed["tl"]:
                best_r["tl"] = _pick_corner(quad_relaxed["tl"], 0, 0)
            if quad_relaxed["tr"]:
                best_r["tr"] = _pick_corner(quad_relaxed["tr"], w, 0)
            if quad_relaxed["br"]:
                best_r["br"] = _pick_corner(quad_relaxed["br"], w, h)
            if quad_relaxed["bl"]:
                best_r["bl"] = _pick_corner(quad_relaxed["bl"], 0, h)

            for missing in ("tl", "tr", "br", "bl"):
                present = [k for k in ("tl", "tr", "br", "bl") if k != missing]
                if all(k in best_r for k in present):
                    pts = {k: best_r[k] for k in present}
                    if missing == "tl":
                        pts["tl"] = (pts["bl"][0] + pts["tr"][0] - pts["br"][0], pts["bl"][1] + pts["tr"][1] - pts["br"][1])
                    elif missing == "tr":
                        pts["tr"] = (pts["tl"][0] + pts["br"][0] - pts["bl"][0], pts["tl"][1] + pts["br"][1] - pts["bl"][1])
                    elif missing == "br":
                        pts["br"] = (pts["bl"][0] + pts["tr"][0] - pts["tl"][0], pts["bl"][1] + pts["tr"][1] - pts["tl"][1])
                    elif missing == "bl":
                        pts["bl"] = (pts["tl"][0] + pts["br"][0] - pts["tr"][0], pts["tl"][1] + pts["br"][1] - pts["tr"][1])
                    tl, tr, br, bl = pts["tl"], pts["tr"], pts["br"], pts["bl"]
                    in_bounds = all(-0.08 * w <= p[0] <= 1.08 * w and -0.08 * h <= p[1] <= 1.08 * h for p in (tl, tr, br, bl))
                    if in_bounds and self._is_valid_quad(tl, tr, br, bl):
                        return np.float32([tl, tr, br, bl])

            # 3. 2/4 sur un même bord ou en diagonale → reconstruction par rapport d'aspect A4/A5
            #    (d'abord avec mires intactes, sinon en tolérant des demi-mires de bord)
            best_i = {}
            for qk, tx, ty in (("tl", 0, 0), ("tr", w, 0), ("br", w, h), ("bl", 0, h)):
                if quad_intact[qk]:
                    best_i[qk] = _pick_corner(quad_intact[qk], tx, ty)

            for pts_map in (best_i, best_r):
                quad = self._reconstruct_quad_from_two(pts_map, w, h, aspect)
                if quad is not None:
                    return quad

        return None

    def _reconstruct_quad_from_two(self, pts_map, w, h, aspect):
        """Reconstruit les 4 coins à partir de 2 mires (même bord ou diagonale) et du ratio A4/A5."""
        edge_pairs = [
            ("tl", "tr", "horiz_top"),
            ("bl", "br", "horiz_bot"),
            ("tl", "bl", "vert_left"),
            ("tr", "br", "vert_right"),
        ]
        for k1, k2, kind in edge_pairs:
            if k1 not in pts_map or k2 not in pts_map:
                continue
            p1, p2 = pts_map[k1], pts_map[k2]
            vx, vy = p2[0] - p1[0], p2[1] - p1[1]
            if float(np.hypot(vx, vy)) < 10.0:
                continue
            if kind == "horiz_top":
                nx, ny = -vy * aspect, vx * aspect
                tl, tr = p1, p2
                bl, br = (tl[0] + nx, tl[1] + ny), (tr[0] + nx, tr[1] + ny)
            elif kind == "horiz_bot":
                nx, ny = vy * aspect, -vx * aspect
                bl, br = p1, p2
                tl, tr = (bl[0] + nx, bl[1] + ny), (br[0] + nx, br[1] + ny)
            elif kind == "vert_left":
                nx, ny = vy / aspect, -vx / aspect
                tl, bl = p1, p2
                tr, br = (tl[0] + nx, tl[1] + ny), (bl[0] + nx, bl[1] + ny)
            else:
                nx, ny = -vy / aspect, vx / aspect
                tr, br = p1, p2
                tl, bl = (tr[0] + nx, tr[1] + ny), (br[0] + nx, br[1] + ny)

            in_bounds = all(-0.08 * w <= p[0] <= 1.08 * w and -0.08 * h <= p[1] <= 1.08 * h for p in (tl, tr, br, bl))
            if in_bounds and self._is_valid_quad(tl, tr, br, bl):
                return np.float32([tl, tr, br, bl])

        denom = 1.0 + aspect * aspect
        if "tl" in pts_map and "br" in pts_map:
            tl, br = pts_map["tl"], pts_map["br"]
            dx, dy = br[0] - tl[0], br[1] - tl[1]
            if float(np.hypot(dx, dy)) >= 10.0:
                ux, uy = (dx + aspect * dy) / denom, (dy - aspect * dx) / denom
                tr = (tl[0] + ux, tl[1] + uy)
                bl = (br[0] - ux, br[1] - uy)
                in_bounds = all(-0.08 * w <= p[0] <= 1.08 * w and -0.08 * h <= p[1] <= 1.08 * h for p in (tl, tr, br, bl))
                if in_bounds and self._is_valid_quad(tl, tr, br, bl):
                    return np.float32([tl, tr, br, bl])

        if "tr" in pts_map and "bl" in pts_map:
            tr, bl = pts_map["tr"], pts_map["bl"]
            dx, dy = bl[0] - tr[0], bl[1] - tr[1]
            if float(np.hypot(dx, dy)) >= 10.0:
                ux, uy = (-dx + aspect * dy) / denom, (-dy - aspect * dx) / denom
                tl = (tr[0] - ux, tr[1] - uy)
                br = (bl[0] + ux, bl[1] + uy)
                in_bounds = all(-0.08 * w <= p[0] <= 1.08 * w and -0.08 * h <= p[1] <= 1.08 * h for p in (tl, tr, br, bl))
                if in_bounds and self._is_valid_quad(tl, tr, br, bl):
                    return np.float32([tl, tr, br, bl])

        return None

    def unwarp_page(self, img_bgr, markers):
        """Redresse la perspective pour caler l'image au millimètre près sur le repère standard (A4 ou A5)."""
        m_px = self.marker_margin_mm / 25.4 * DPI
        target_pts = np.float32([
            [m_px, m_px],                                       # Top-Left
            [self.page_w_px - m_px, m_px],                      # Top-Right
            [self.page_w_px - m_px, self.page_h_px - m_px],     # Bottom-Right
            [m_px, self.page_h_px - m_px]                       # Bottom-Left
        ])

        H = cv2.getPerspectiveTransform(markers, target_pts)
        unwarped = cv2.warpPerspective(img_bgr, H, (self.page_w_px, self.page_h_px))
        return unwarped

    def read_checkboxes(
        self,
        unwarped_bgr,
        copy_id,
        page_num,
        allow_blackout_cancel=None,
        blackout_cancel_threshold=None,
    ):
        """Mesure le noircissement des cases de la page selon le layout (B3 fix).
        Utilise une mesure photométrique normalisée par le fond du papier pour une
        immunité totale contre le jaunissement ou la sous-exposition des scanners.

        Si allow_blackout_cancel est activé, une case entièrement noircie
        (dark_ratio >= blackout_cancel_threshold) reçoit le statut "CANCELLED"
        et is_checked=False (convention « case entièrement noircie = annulée »).
        """
        gray = cv2.cvtColor(unwarped_bgr, cv2.COLOR_BGR2GRAY)
        img_h, img_w = gray.shape[:2]
        cid = self._layout_copy_id(copy_id)
        page_boxes = [b for b in self.boxes if b["copy"] == cid and b["page"] == page_num]
        results = []

        cancel_enabled = (
            getattr(self, "allow_blackout_cancel", False)
            if allow_blackout_cancel is None
            else bool(allow_blackout_cancel)
        )
        cancel_thresh = (
            getattr(self, "blackout_cancel_threshold", DEFAULT_BLACKOUT_CANCEL_THRESHOLD)
            if blackout_cancel_threshold is None
            else float(blackout_cancel_threshold)
        )

        # Estimation dynamique du niveau de blanc du papier (percentile 95)
        paper_white = float(np.percentile(gray, 95))
        paper_white = max(180.0, min(255.0, paper_white))
        dark_thresh = paper_white * 0.70  # Pixels significativement plus sombres que le papier

        margin = 8  # Marge interne pour exclure les bordures de la case imprimée

        for b in page_boxes:
            x_pt = b["x_sp"] / SP_TO_PT
            y_pt = b["y_sp"] / SP_TO_PT

            x_px = int(x_pt * PT_TO_PX)
            y_baseline_px = int((self.page_h_pt - y_pt) * PT_TO_PX)
            # La case est centrée avec le texte : le haut est à +2.75mm de la baseline
            y_px = y_baseline_px - int(2.75 / 25.4 * DPI)

            # E11 : Si le bbox d'une case sort de l'image, marquer AMBIGUOUS plutôt que UNCHECKED
            out_of_bounds = (
                x_px < 0
                or y_px < 0
                or (x_px + BOX_SIZE_PX) > img_w
                or (y_px + BOX_SIZE_PX) > img_h
            )

            dark_ratio = 0.0
            if out_of_bounds:
                fill_score = 0.0
                status = "AMBIGUOUS"
            else:
                patch_gray = gray[
                    y_px + margin : y_px + BOX_SIZE_PX - margin,
                    x_px + margin : x_px + BOX_SIZE_PX - margin
                ]

                if patch_gray.size > 0:
                    dark_ratio = float(np.mean(patch_gray < dark_thresh))
                    mean_darkness = float(max(0.0, (paper_white - np.mean(patch_gray)) / paper_white))
                    fill_score = max(dark_ratio, mean_darkness * 1.5)
                    # Seuils calibrés : annulée si entièrement noircie (optionnel),
                    # cochée (>=0.14), vide (<0.07), doute entre les deux
                    if cancel_enabled and dark_ratio >= cancel_thresh:
                        status = "CANCELLED"
                    elif fill_score >= 0.14:
                        status = "CHECKED"
                    elif fill_score < 0.07:
                        status = "UNCHECKED"
                    else:
                        status = "AMBIGUOUS"
                else:
                    fill_score = 0.0
                    status = "AMBIGUOUS"

            results.append({
                "copy": copy_id,
                "page": page_num,
                "qid": b["qid"],
                "rid": b["rid"],
                "is_multi": b["is_multi"],
                "correct": b["correct"],
                "fill": fill_score,
                "dark_ratio": dark_ratio,
                "status": status,
                "is_checked": (status == "CHECKED"),
                "bbox": (x_px, y_px, BOX_SIZE_PX, BOX_SIZE_PX)
            })

        return results

    def read_short_answers(self, unwarped_bgr, copy_id, page_num):
        """Découpe les cadres de réponses courtes (SHORTANS) et détecte les cadres vides."""
        cid = self._layout_copy_id(copy_id)
        page_zones = [z for z in self.short_zones if z["copy"] == cid and z["page"] == page_num]
        if not page_zones:
            return []

        gray = cv2.cvtColor(unwarped_bgr, cv2.COLOR_BGR2GRAY)
        paper_white = float(np.percentile(gray, 95))
        paper_white = max(180.0, min(255.0, paper_white))
        ink_thresh = paper_white * 0.78

        results = []
        inner_margin = 12
        img_h, img_w = unwarped_bgr.shape[:2]
        max_w = min(self.page_w_px, img_w)
        max_h = min(self.page_h_px, img_h)

        for z in page_zones:
            x0_px = int((z["x0_sp"] / SP_TO_PT) * PT_TO_PX)
            y_bot_px = int((self.page_h_pt - (z["y0_sp"] / SP_TO_PT)) * PT_TO_PX)
            x1_px = int((z["x1_sp"] / SP_TO_PT) * PT_TO_PX)
            y_top_px = int((self.page_h_pt - (z["y1_sp"] / SP_TO_PT)) * PT_TO_PX)

            left = max(0, min(x0_px, x1_px))
            right = min(max_w, max(x0_px, x1_px))
            top = max(0, min(y_top_px, y_bot_px))
            bottom = min(max_h, max(y_top_px, y_bot_px))

            crop_l = max(0, left - SHORT_CROP_PAD_LEFT_PX)
            crop_r = min(max_w, right + SHORT_CROP_PAD_RIGHT_PX)
            crop_t = max(0, top - SHORT_CROP_PAD_TOP_PX)
            crop_b = min(max_h, bottom + SHORT_CROP_PAD_BOTTOM_PX)

            enc_crop = None
            if crop_r > crop_l and crop_b > crop_t:
                crop_bgr = unwarped_bgr[crop_t:crop_b, crop_l:crop_r].copy()
                ok_c, enc = cv2.imencode(".png", crop_bgr)
                if ok_c:
                    enc_crop = enc

            in_l = left + inner_margin
            in_r = right - inner_margin
            in_t = top + inner_margin
            in_b = bottom - inner_margin

            if in_r > in_l and in_b > in_t:
                inner_gray = gray[in_t:in_b, in_l:in_r]
                ink_mask = inner_gray < ink_thresh
                ink_pixels = int(np.sum(ink_mask))
                ink_ratio = float(np.mean(ink_mask))
            else:
                ink_pixels = 0
                ink_ratio = 0.0

            if ink_pixels < 35:
                is_blank = True
                status = "BLANK"
                confidence = 100.0
                reason = "Cadre vide"
            else:
                is_blank = False
                status = "PENDING"
                confidence = 0.0
                reason = ""

            results.append({
                "copy": copy_id,
                "page": page_num,
                "qid": z["qid"],
                "bbox": (left, top, max(1, right - left), max(1, bottom - top)),
                "ink_pixels": ink_pixels,
                "ink_ratio": ink_ratio,
                "is_blank": is_blank,
                "status": status,
                "is_correct": False,
                "confidence": confidence,
                "ai_latex": "",
                "reason": reason,
                "crop_png": enc_crop,
            })

        return results

    def extract_name_crop(self, unwarped_bgr, copy_id, page_num):
        """Découpe la zone du nom manuscrit si les bornes NAMEFIELD sont dans le layout."""
        cid = self._layout_copy_id(copy_id)
        marks = self.name_fields.get((cid, page_num))
        if not marks or 0 not in marks or 1 not in marks:
            return None

        x0_sp, y0_sp = marks[0]
        x1_sp, y1_sp = marks[1]

        x0_px = int((x0_sp / SP_TO_PT) * PT_TO_PX)
        y0_px = int((self.page_h_pt - (y0_sp / SP_TO_PT)) * PT_TO_PX)
        x1_px = int((x1_sp / SP_TO_PT) * PT_TO_PX)
        y1_px = int((self.page_h_pt - (y1_sp / SP_TO_PT)) * PT_TO_PX)

        img_h, img_w = unwarped_bgr.shape[:2]
        max_w = min(self.page_w_px, img_w)
        max_h = min(self.page_h_px, img_h)

        left = max(0, min(x0_px, x1_px) - NAME_CROP_PAD_LEFT_PX)
        right = min(max_w, max(x0_px, x1_px) + NAME_CROP_PAD_RIGHT_PX)
        top = max(0, min(y0_px, y1_px) - NAME_CROP_PAD_TOP_PX)
        bottom = min(max_h, max(y0_px, y1_px) + NAME_CROP_PAD_BOTTOM_PX)

        if right <= left or bottom <= top:
            return None
        return unwarped_bgr[top:bottom, left:right].copy()

    def _detect_and_orient_page(self, img_bgr, page_idx):
        """Détecte les 4 mires, redresse la page et lit le QR code en gérant automatiquement
        les rotations 0°, 90°, 180° et 270° (ex. A5 avalé en paysage par un chargeur).
        Retourne (unwarped_bgr, meta_dict, has_markers).
        """
        h, w = img_bgr.shape[:2]
        if w > h:
            # Page scannée en paysage : tester 90° horaire / anti-horaire en priorité
            orientations = [
                ("90° horaire", cv2.rotate(img_bgr, cv2.ROTATE_90_CLOCKWISE)),
                ("270° (90° anti-horaire)", cv2.rotate(img_bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)),
                ("0°", img_bgr),
            ]
        else:
            orientations = [
                ("0°", img_bgr),
                ("90° horaire", cv2.rotate(img_bgr, cv2.ROTATE_90_CLOCKWISE)),
                ("270° (90° anti-horaire)", cv2.rotate(img_bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)),
            ]

        first_unwarped = None
        for label, cand_img in orientations:
            markers = self.find_fiducial_markers(cand_img)
            if markers is None:
                continue

            unwarped = self.unwarp_page(cand_img, markers)
            if first_unwarped is None:
                first_unwarped = unwarped

            # Utiliser header_only=True pour vérifier que le QR est bien dans le coin
            # supérieur droit : sinon un QR à l'envers (coin inférieur gauche) serait
            # décodé en passe page entière sans jamais déclencher la rotation 180°.
            meta = self.decode_qr(unwarped, header_only=True)
            if meta:
                if label != "0°":
                    print(f"[Info] Page de scan {page_idx + 1} pivotée automatiquement ({label}).")
                return unwarped, meta, True

            rotated = cv2.rotate(unwarped, cv2.ROTATE_180)
            meta = self.decode_qr(rotated, header_only=True)
            if meta:
                print(f"[Info] Page de scan {page_idx + 1} retournée automatiquement ({label} + 180°).")
                return rotated, meta, True

            meta = self.decode_qr(cand_img, header_only=True)
            if meta:
                if label != "0°":
                    print(f"[Info] Page de scan {page_idx + 1} récupérée via scan brut ({label}).")
                return unwarped, meta, True

            meta_rot = self.decode_qr(cv2.rotate(cand_img, cv2.ROTATE_180), header_only=True)
            if meta_rot:
                print(f"[Info] Page de scan {page_idx + 1} récupérée via scan brut ({label} + 180°).")
                return cv2.rotate(unwarped, cv2.ROTATE_180), meta_rot, True

        if first_unwarped is not None:
            # Repli ultime page entière si le QR code est placé hors en-tête standard
            meta_fallback = self.decode_qr(first_unwarped, header_only=False)
            if meta_fallback:
                return first_unwarped, meta_fallback, True
            return first_unwarped, None, True

        # Repli si trop de mires ont été mangées (< 2 mires) mais que le QR reste lisible
        for label, cand_img in orientations:
            for extra_rot, img_cand in (("", cand_img), (" + 180°", cv2.rotate(cand_img, cv2.ROTATE_180))):
                meta = self.decode_qr(img_cand, header_only=True)
                if meta:
                    resized = cv2.resize(img_cand, (self.page_w_px, self.page_h_px))
                    print(
                        f"[Avertissement] Page de scan {page_idx + 1} recalée sans mires "
                        f"(QR lu, {label}{extra_rot}) — vérifiez les cases si besoin."
                    )
                    return resized, meta, True

        return img_bgr, None, False

    def _analyze_page_image(self, img_bgr, page_idx):
        """Exécute le pipeline OMR complet sur une image de page unique et retourne un dict sérialisable."""
        unwarped, meta, has_markers = self._detect_and_orient_page(img_bgr, page_idx)
        if not has_markers:
            ok_o, enc_o = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            return {
                "page_idx": page_idx,
                "kind": "orphan",
                "reason": "Mires introuvables",
                "image_jpg": enc_o if ok_o else None,
                "has_markers": False,
                "log": f"[Erreur] Mires non trouvées sur la page de scan {page_idx + 1}",
            }

        if not meta:
            ok_o, enc_o = cv2.imencode(".jpg", unwarped, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            return {
                "page_idx": page_idx,
                "kind": "orphan",
                "reason": "QR code illisible",
                "image_jpg": enc_o if ok_o else None,
                "has_markers": True,
                "log": f"[Avertissement] QR code non détecté sur la page de scan {page_idx + 1}",
            }

        try:
            raw_copy = meta.get("c") if "c" in meta else meta.get("copy")
            raw_page = meta.get("p") if "p" in meta else meta.get("page")
            if (
                raw_copy is None
                or raw_page is None
                or str(raw_copy).strip() == ""
                or str(raw_page).strip() == ""
            ):
                raise ValueError("Champs c/copy ou p/page manquants dans le QR code")
            copy_id = int(raw_copy)
            page_num = int(raw_page)
        except (ValueError, TypeError):
            ok_o, enc_o = cv2.imencode(".jpg", unwarped, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            return {
                "page_idx": page_idx,
                "kind": "orphan",
                "reason": "QR code corrompu",
                "image_jpg": enc_o if ok_o else None,
                "has_markers": True,
                "log": (
                    f"[Avertissement] QR code corrompu ou valeurs non entières "
                    f"sur la page {page_idx + 1}"
                ),
            }

        student_id = str(meta.get("id", ""))
        page_boxes = self.read_checkboxes(unwarped, copy_id, page_num)
        page_short = self.read_short_answers(unwarped, copy_id, page_num)

        name_crop_png = None
        crop_bgr = self.extract_name_crop(unwarped, copy_id, page_num)
        if crop_bgr is not None:
            ok_c, enc_crop = cv2.imencode(".png", crop_bgr)
            if ok_c:
                name_crop_png = enc_crop

        # R8 : Compression JPEG en mémoire pour réduire l'empreinte RAM (de 26Mo à 400Ko par page)
        success, enc_jpg = cv2.imencode(".jpg", unwarped, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        page_img = enc_jpg if success else unwarped

        return {
            "page_idx": page_idx,
            "kind": "ok",
            "copy_id": copy_id,
            "page_num": page_num,
            "student_id": student_id,
            "exam": meta.get("e", meta.get("exam", "")),
            "page_boxes": page_boxes,
            "page_short": page_short,
            "name_crop_png": name_crop_png,
            "page_img": page_img,
        }

    def _merge_page_analysis(self, page_data, scan_results, seen_pages):
        """Intègre le résultat d'analyse d'une page dans scan_results dans l'ordre strict des pages."""
        page_idx = page_data["page_idx"]
        if page_data["kind"] == "orphan":
            log_msg = page_data.get("log")
            if log_msg:
                print(log_msg)
            if page_data.get("image_jpg") is not None:
                self.last_orphan_pages.append({
                    "scan_page_idx": page_idx + 1,
                    "reason": page_data["reason"],
                    "image_jpg": page_data["image_jpg"],
                    "has_markers": page_data["has_markers"],
                })
            return

        copy_id = page_data["copy_id"]
        page_num = page_data["page_num"]

        # R10 / E9 : Déduplication - enregistrer et ignorer si la même page de la même copie a déjà été scannée
        page_key = (copy_id, page_num)
        if page_key in seen_pages:
            print(f"[Avertissement] Page {page_num} de la copie {copy_id} en double. Page ignorée.")
            self.last_duplicate_pages.append({
                "scan_page_idx": page_idx + 1,
                "copy_id": copy_id,
                "page_num": page_num,
            })
            return
        seen_pages.add(page_key)

        if copy_id not in scan_results:
            scan_results[copy_id] = {
                "student_id": page_data["student_id"],
                "exam": page_data["exam"],
                "pages_unwarped": {},
                "boxes": [],
                "short_answers": [],
                "name_crop": None,
            }

        if scan_results[copy_id]["name_crop"] is None and page_data.get("name_crop_png") is not None:
            scan_results[copy_id]["name_crop"] = page_data["name_crop_png"]

        scan_results[copy_id]["pages_unwarped"][page_num] = page_data["page_img"]
        scan_results[copy_id]["boxes"].extend(page_data["page_boxes"])
        scan_results[copy_id]["short_answers"].extend(page_data["page_short"])

    def process_pdf(
        self,
        scan_pdf_path,
        already_seen_pages=None,
        max_workers=None,
        progress_callback=None,
    ):
        """Traite l'ensemble d'un PDF scanné et retourne les données complètes par élève.
        already_seen_pages : ensemble optionnel de tuples (copy_id, page_num) déjà présents
        dans une session existante (pour l'ajout incrémental de scans).
        max_workers : nombre de processus parallèles (auto >= 4 pages si None, 1 = séquentiel).
        progress_callback : callable optionnel (done_pages, total_pages) appelé dans l'ordre des pages.
        """
        doc = pymupdf.open(scan_pdf_path)
        total_pages = len(doc)

        if max_workers is not None:
            effective_workers = max(1, int(max_workers))
        elif total_pages >= PARALLEL_MIN_PAGES:
            effective_workers = min(total_pages, max(1, os.cpu_count() or 1))
        else:
            effective_workers = 1

        use_parallel = (
            total_pages >= PARALLEL_MIN_PAGES
            and effective_workers > 1
            and bool(self.layout_path)
            and os.path.exists(self.layout_path)
        )

        if use_parallel:
            doc.close()
            doc = None
            tasks = [
                (
                    scan_pdf_path,
                    page_idx,
                    self.layout_path,
                    self.paper_format,
                    self.allow_blackout_cancel,
                    self.blackout_cancel_threshold,
                )
                for page_idx in range(total_pages)
            ]
            try:
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=effective_workers
                ) as executor:
                    futures = [
                        executor.submit(_process_pdf_page_worker, task)
                        for task in tasks
                    ]
                    page_results = [future.result() for future in futures]

                scan_results = {}
                seen_pages = set(already_seen_pages or ())
                self.last_orphan_pages = []
                self.last_duplicate_pages = []
                for idx, page_data in enumerate(page_results):
                    self._merge_page_analysis(page_data, scan_results, seen_pages)
                    if progress_callback is not None:
                        progress_callback(idx + 1, total_pages)
                return scan_results
            except Exception as exc:
                print(
                    f"[Avertissement] Échec du traitement OMR parallèle ({exc}), "
                    "repli en mode séquentiel."
                )

        # Traitement séquentiel (ou repli propre en cas d'erreur de pool)
        scan_results = {}
        seen_pages = set(already_seen_pages or ())  # R10 : Déduplication intra et inter-scans
        self.last_orphan_pages = []
        self.last_duplicate_pages = []

        if doc is None:
            doc = pymupdf.open(scan_pdf_path)
        try:
            for page_idx in range(total_pages):
                img_bgr = _render_pdf_page_to_bgr(doc[page_idx])
                page_data = self._analyze_page_image(img_bgr, page_idx)
                self._merge_page_analysis(page_data, scan_results, seen_pages)
                if progress_callback is not None:
                    progress_callback(page_idx + 1, total_pages)
        finally:
            doc.close()

        return scan_results

    def apply_orphan_page(self, scan_results, orphan_entry, copy_id, page_num, rotate_180=False):
        """Associe manuellement une page orpheline à (copy_id, page_num) et lit ses cases."""
        img = cv2.imdecode(orphan_entry["image_jpg"], cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Impossible de décoder l'image de la page orpheline.")
        if rotate_180:
            img = cv2.rotate(img, cv2.ROTATE_180)

        if orphan_entry.get("has_markers"):
            if img.shape[1] != self.page_w_px or img.shape[0] != self.page_h_px:
                unwarped = cv2.resize(img, (self.page_w_px, self.page_h_px))
            else:
                unwarped = img
        else:
            markers = self.find_fiducial_markers(img)
            unwarped = self.unwarp_page(img, markers) if markers is not None else cv2.resize(img, (self.page_w_px, self.page_h_px))

        effective_page = self.resolve_layout_page(copy_id, page_num)
        page_boxes = self.read_checkboxes(unwarped, copy_id, effective_page)
        page_short = self.read_short_answers(unwarped, copy_id, effective_page)

        if copy_id not in scan_results:
            scan_results[copy_id] = {
                "student_id": "",
                "exam": "",
                "pages_unwarped": {},
                "boxes": [],
                "short_answers": [],
                "name_crop": None,
            }

        entry = scan_results[copy_id]
        if entry.get("name_crop") is None:
            crop_bgr = self.extract_name_crop(unwarped, copy_id, effective_page)
            if crop_bgr is not None:
                ok_c, enc_crop = cv2.imencode(".png", crop_bgr)
                if ok_c:
                    entry["name_crop"] = enc_crop

        ok_j, enc_jpg = cv2.imencode(".jpg", unwarped, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        entry["pages_unwarped"][effective_page] = enc_jpg if ok_j else unwarped
        entry["boxes"] = [b for b in entry.get("boxes", []) if b.get("page") != effective_page] + page_boxes
        entry["short_answers"] = [sa for sa in entry.get("short_answers", []) if sa.get("page") != effective_page] + page_short
        return entry

    def rotate_copy_page_180(self, scan_results, copy_id, page_num):
        """Pivote une page déjà scannée de 180° et relit ses cases, réponses courtes et cadre nom."""
        if copy_id not in scan_results:
            raise KeyError(f"Copie {copy_id} introuvable.")
        entry = scan_results[copy_id]
        pages = entry.get("pages_unwarped", {})
        if page_num not in pages:
            raise KeyError(f"Page {page_num} introuvable dans la copie {copy_id}.")

        raw_img = pages[page_num]
        if isinstance(raw_img, np.ndarray) and raw_img.ndim == 1:
            img = cv2.imdecode(raw_img, cv2.IMREAD_COLOR)
        elif isinstance(raw_img, np.ndarray):
            img = raw_img.copy()
        else:
            img = None

        if img is None:
            raise ValueError(f"Impossible de décoder l'image de la page {page_num} (copie {copy_id}).")

        rotated = cv2.rotate(img, cv2.ROTATE_180)
        page_boxes = self.read_checkboxes(rotated, copy_id, page_num)
        page_short = self.read_short_answers(rotated, copy_id, page_num)

        crop_bgr = self.extract_name_crop(rotated, copy_id, page_num)
        if crop_bgr is not None:
            ok_c, enc_crop = cv2.imencode(".png", crop_bgr)
            if ok_c:
                entry["name_crop"] = enc_crop

        ok_j, enc_jpg = cv2.imencode(".jpg", rotated, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        entry["pages_unwarped"][page_num] = enc_jpg if ok_j else rotated
        entry["boxes"] = [b for b in entry.get("boxes", []) if b.get("page") != page_num] + page_boxes
        entry["short_answers"] = [sa for sa in entry.get("short_answers", []) if sa.get("page") != page_num] + page_short
        return entry


def merge_incremental_scan_results(existing_scan_results, new_scan_results):
    """Fusionne les copies d'un scan additionnel dans une session existante sans écraser
    les décisions déjà prises (levées de doute QCM, associations de noms, réponses courtes).
    Retourne (merged_results, added_copy_ids, completed_copy_ids).
    """
    merged = dict(existing_scan_results or {})
    added_copy_ids = []
    completed_copy_ids = []

    for copy_id, new_data in (new_scan_results or {}).items():
        if copy_id not in merged:
            merged[copy_id] = new_data
            added_copy_ids.append(copy_id)
            continue

        # Copie déjà existante (ex. copie incomplète dont on scanne une page manquante)
        existing = merged[copy_id]
        existing_pages = set(existing.get("pages_unwarped", {}).keys())
        new_pages = [p for p in new_data.get("pages_unwarped", {}).keys() if p not in existing_pages]
        if not new_pages:
            continue

        new_pages_set = set(new_pages)
        for p in new_pages:
            existing.setdefault("pages_unwarped", {})[p] = new_data["pages_unwarped"][p]

        existing_boxes = list(existing.get("boxes", []))
        existing_boxes.extend(b for b in new_data.get("boxes", []) if b.get("page") in new_pages_set)
        existing["boxes"] = existing_boxes

        existing_short = list(existing.get("short_answers", []))
        existing_short.extend(sa for sa in new_data.get("short_answers", []) if sa.get("page") in new_pages_set)
        existing["short_answers"] = existing_short

        if existing.get("name_crop") is None and new_data.get("name_crop") is not None:
            existing["name_crop"] = new_data["name_crop"]

        if not str(existing.get("student_id") or "").strip() and str(new_data.get("student_id") or "").strip():
            existing["student_id"] = new_data["student_id"]

        completed_copy_ids.append(copy_id)

    return merged, added_copy_ids, completed_copy_ids
