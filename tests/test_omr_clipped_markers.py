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
