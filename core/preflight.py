#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
r"""
Contrôle qualité automatique avant impression (Preflight) pour AMC Studio.
Vérifie :
1. L'absence de débordement involontaire (nombre de pages par copie homogène dans layout.csv).
2. Les avertissements LaTeX critiques (Overfull \hbox > 10pt / \vbox) si main.log est fourni.
3. La lisibilité optique des 4 mires de calage et du QR code sur un échantillon de pages du PDF.
"""

import csv
import os
import re
import cv2
import numpy as np
import pymupdf

from core.omr_engine import OMREngine


def run_preflight_check(pdf_path, layout_csv=None, log_path=None, paper_format="A4", max_sample_pages=6):
    """
    Exécute le contrôle qualité pré-impression sur un PDF sujet généré.
    Retourne un dict :
      - ok: bool (True si aucune erreur bloquante)
      - errors: list[str]
      - warnings: list[str]
      - total_pages: int
      - pages_checked: int
      - summary: str
    """
    errors = []
    warnings = []

    if not pdf_path or not os.path.exists(pdf_path):
        return {
            "ok": False,
            "errors": [f"Fichier PDF introuvable : {pdf_path}"],
            "warnings": [],
            "total_pages": 0,
            "pages_checked": 0,
            "summary": "❌ PDF introuvable.",
        }

    # 1. Vérification du nombre de pages et cohérence layout.csv (débordements de page)
    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    if total_pages == 0:
        doc.close()
        return {
            "ok": False,
            "errors": ["Le PDF généré ne contient aucune page."],
            "warnings": [],
            "total_pages": 0,
            "pages_checked": 0,
            "summary": "❌ PDF vide.",
        }

    if layout_csv and os.path.exists(layout_csv):
        pages_by_copy = {}
        try:
            with open(layout_csv, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f, delimiter=";")
                for r in reader:
                    try:
                        cid = int((r.get("copy") or "0").strip())
                        pg = int((r.get("page") or "0").strip())
                        if cid > 0 and pg > 0:
                            pages_by_copy.setdefault(cid, set()).add(pg)
                    except ValueError:
                        pass
            if pages_by_copy:
                counts = {cid: len(pgs) for cid, pgs in pages_by_copy.items()}
                min_p, max_p = min(counts.values()), max(counts.values())
                if min_p != max_p:
                    overflow_cids = [cid for cid, c in sorted(counts.items()) if c == max_p]
                    warnings.append(
                        f"Nombre de pages hétérogène entre copies ({min_p} à {max_p} pages/copie) — "
                        f"débordement probable sur copie(s) : {', '.join(map(str, overflow_cids[:8]))}."
                    )
        except Exception as exc:
            warnings.append(f"Impossible d'analyser layout.csv : {exc}")

    # 2. Analyse optionnelle du log LaTeX (Overfull \hbox > 10pt)
    if log_path and os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as lf:
                log_txt = lf.read()
            overfull_h = [
                float(m.group(1))
                for m in re.finditer(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\)", log_txt)
                if float(m.group(1)) >= 10.0
            ]
            if overfull_h:
                warnings.append(
                    f"{len(overfull_h)} débordement(s) horizontal(aux) LaTeX (max {max(overfull_h):.1f} pt)."
                )
        except Exception:
            pass

    # 3. Vérification optique des 4 mires + QR code sur un échantillon de pages
    if total_pages <= max_sample_pages:
        sample_indices = list(range(total_pages))
    else:
        sample_indices = sorted({
            0,
            1,
            total_pages // 2,
            total_pages - 2,
            total_pages - 1,
        })

    engine = OMREngine(layout_csv or "", paper_format=paper_format)

    pages_checked = 0
    try:
        for p_idx in sample_indices:
            pix = doc[p_idx].get_pixmap(dpi=300)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.h, pix.w, pix.n))
            if pix.n == 4:
                bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
            elif pix.n == 3:
                bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            else:
                bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)

            pages_checked += 1
            markers = engine.find_fiducial_markers(bgr)
            if markers is None:
                errors.append(f"Page {p_idx + 1} : les 4 mires de calage n'ont pas toutes été détectées.")
                continue

            unwarped = engine.unwarp_page(bgr, markers)
            qr_data = engine.decode_qr(unwarped)
            if not qr_data:
                errors.append(f"Page {p_idx + 1} : QR code d'en-tête illisible ou absent.")
    finally:
        doc.close()

    ok = len(errors) == 0
    if ok and not warnings:
        summary = f"✅ Prêt à imprimer ({total_pages} page(s), {pages_checked} vérifiée(s) : 4 mires + QR OK)."
    elif ok:
        summary = f"⚠️ PDF utilisable avec {len(warnings)} avertissement(s) ({pages_checked}/{total_pages} pages vérifiées)."
    else:
        summary = f"❌ {len(errors)} erreur(s) bloquante(s) détectée(s) avant impression."

    return {
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "total_pages": total_pages,
        "pages_checked": pages_checked,
        "summary": summary,
    }
