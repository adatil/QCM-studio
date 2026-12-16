# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests unitaires du repli OMR pour mires légèrement rognées au bord du scanner."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from core.omr_engine import DPI, OMREngine


def _make_engine(tmp_path: Path, paper_format: str = "A5") -> OMREngine:
    layout = tmp_path / "layout.csv"
    layout.write_text("copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n", encoding="utf-8")
    return OMREngine(str(layout), paper_format=paper_format)


def _draw_page_with_markers(engine: OMREngine, *, clip_bottom_px: int = 0, remove_bottom: bool = False) -> np.ndarray:
    w, h = engine.page_w_px, engine.page_h_px
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    m = int(round(engine.marker_margin_mm / 25.4 * DPI))
    r = int(round(engine.marker_radius_mm / 25.4 * DPI))
    pts = [(m, m), (w - m, m), (w - m, h - m), (m, h - m)]
    for idx, (cx, cy) in enumerate(pts):
        if remove_bottom and idx in (2, 3):
            continue
        cv2.circle(img, (cx, cy), r, (0, 0, 0), -1)
    if clip_bottom_px > 0:
        img = img[: h - clip_bottom_px, :, :].copy()
    return img


def test_find_fiducial_markers_recovers_two_clipped_bottom_markers(tmp_path: Path) -> None:
    """Deux mires rognées en demi-cercles au bord bas restent détectées."""
    engine = _make_engine(tmp_path, paper_format="A5")
    m = int(round(engine.marker_margin_mm / 25.4 * DPI))
    # Coupe la page pile au centre des 2 mires du bas (il ne reste que des demi-cercles)
    img = _draw_page_with_markers(engine, clip_bottom_px=m)
    markers = engine.find_fiducial_markers(img)
    assert markers is not None
    assert markers.shape == (4, 2)


def test_find_fiducial_markers_reconstructs_from_two_intact_top_markers(tmp_path: Path) -> None:
    """Même si les 2 mires du bas sont totalement absentes, les 2 mires intactes du haut suffisent."""
    engine = _make_engine(tmp_path, paper_format="A5")
    img = _draw_page_with_markers(engine, remove_bottom=True)
    markers = engine.find_fiducial_markers(img)
    assert markers is not None
    assert markers.shape == (4, 2)
    m = engine.marker_margin_mm / 25.4 * DPI
    assert abs(markers[2][0] - (engine.page_w_px - m)) < 5
    assert abs(markers[2][1] - (engine.page_h_px - m)) < 5


def test_find_fiducial_markers_reconstructs_from_diagonal_markers(tmp_path: Path) -> None:
    """Même avec 2 mires en diagonale mangées, les 2 autres suffisent à reconstruire le cadre."""
    engine = _make_engine(tmp_path, paper_format="A5")
    w, h = engine.page_w_px, engine.page_h_px
    m = int(round(engine.marker_margin_mm / 25.4 * DPI))
    r = int(round(engine.marker_radius_mm / 25.4 * DPI))
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    # Ne garder que TL et BR (diagonale)
    cv2.circle(img, (m, m), r, (0, 0, 0), -1)
    cv2.circle(img, (w - m, h - m), r, (0, 0, 0), -1)

    markers = engine.find_fiducial_markers(img)
    assert markers is not None
    assert markers.shape == (4, 2)
    assert abs(markers[1][0] - (w - m)) < 5
    assert abs(markers[1][1] - m) < 5
    assert abs(markers[3][0] - m) < 5
    assert abs(markers[3][1] - (h - m)) < 5


def test_find_fiducial_markers_recovers_pale_photocopy_and_one_clipped(tmp_path: Path) -> None:
    """Photocopie pâle (gris ~192) avec 2 mires bas absentes et 1 mire haut rognée au bord."""
    engine = _make_engine(tmp_path, paper_format="A5")
    w, h = engine.page_w_px, engine.page_h_px
    m = int(round(engine.marker_margin_mm / 25.4 * DPI))
    r = int(round(engine.marker_radius_mm / 25.4 * DPI))
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    # Gris pâle (192) : Otsu ~223 mais aussi testé si fond légèrement grisé
    cv2.circle(img, (m, m), r, (192, 192, 192), -1)
    cv2.circle(img, (w - m, m), r, (192, 192, 192), -1)
    # Rogner le haut de la page pour couper les deux mires du haut en demi-cercles
    img = img[m:, :, :].copy()

    markers = engine.find_fiducial_markers(img)
    assert markers is not None
    assert markers.shape == (4, 2)


def test_detect_and_orient_recovers_via_qr_when_all_markers_eaten(tmp_path: Path, monkeypatch) -> None:
    """Si toutes les mires sont mangées mais que le QR est lisible, la page est identifiée sans devenir orpheline."""
    engine = _make_engine(tmp_path, paper_format="A5")
    img = np.full((engine.page_h_px, engine.page_w_px, 3), 255, dtype=np.uint8)
    expected_meta = {"c": 3, "p": 1, "id": "E003"}
    monkeypatch.setattr(engine, "decode_qr", lambda _im, header_only=True: expected_meta if header_only else None)

    unwarped, meta, has_markers = engine._detect_and_orient_page(img, 0)
    assert has_markers is True
    assert meta == expected_meta
    assert unwarped.shape[:2] == (engine.page_h_px, engine.page_w_px)


def test_apply_orphan_page_handles_rotated_has_markers(tmp_path: Path) -> None:
    """apply_orphan_page redimensionne proprement une orpheline has_markers tournée à 90°/270°."""
    engine = _make_engine(tmp_path, paper_format="A5")
    # Image aux dimensions inversées (paysage) comme après une rotation manuelle de 90°
    landscape = np.full((engine.page_w_px, engine.page_h_px, 3), 255, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", landscape)
    assert ok
    scan_results: dict = {}
    entry = {"image_jpg": enc, "has_markers": True}

    out = engine.apply_orphan_page(scan_results, entry, copy_id=1, page_num=1)
    assert 1 in out["pages_unwarped"]
    decoded = cv2.imdecode(out["pages_unwarped"][1], cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[:2] == (engine.page_h_px, engine.page_w_px)


def test_apply_orphan_page_resolves_relative_and_global_page_numbers(tmp_path: Path) -> None:
    """apply_orphan_page résout un n° de page relatif (ex. 1) vers la page globale du layout (ex. 14)."""
    layout = tmp_path / "layout.csv"
    layout.write_text(
        "copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n"
        "14;14;NAMEFIELD;0;2;0;5000000;30000000\n"
        "14;14;NAMEFIELD;1;2;0;15000000;31000000\n"
        "14;14;q1;0;2;0;3500000;25000000\n"
        "14;14;q1;1;2;0;15000000;23500000\n"
        "14;14;q2;0;2;0;3500000;20000000\n"
        "14;14;q2;1;2;0;15000000;18500000\n"
        "15;40;NAMEFIELD;0;2;0;5000000;30000000\n"
        "15;40;NAMEFIELD;1;2;0;15000000;31000000\n"
        "15;40;q1;0;2;0;3500000;25000000\n"
        "15;40;q1;1;2;0;15000000;23500000\n"
        "15;41;q2;0;2;0;3500000;30000000\n"
        "15;41;q2;1;2;0;15000000;28500000\n",
        encoding="utf-8",
    )
    engine = OMREngine(str(layout), paper_format="A5")

    assert engine.resolve_layout_page(14, 1) == 14
    assert engine.resolve_layout_page(14, 14) == 14
    assert engine.resolve_layout_page("14", 1) == 14
    assert engine.resolve_layout_page(15, 1) == 40
    assert engine.resolve_layout_page(15, 2) == 41
    assert engine.resolve_layout_page(15, 41) == 41

    img = np.full((engine.page_h_px, engine.page_w_px, 3), 255, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    scan_results: dict = {}
    entry = {"image_jpg": enc, "has_markers": True}

    out = engine.apply_orphan_page(scan_results, entry, copy_id=14, page_num=1)
    assert 14 in out["pages_unwarped"]
    assert 1 not in out["pages_unwarped"]
    assert len(out["short_answers"]) == 2
    assert all(sa["page"] == 14 and sa["bbox"] and sa["crop_png"] is not None for sa in out["short_answers"])
    assert out["name_crop"] is not None
