# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test fumée du pack portable Windows (exécuté par GitHub Actions sur windows-latest)."""

from __future__ import annotations

import shutil

from fastapi.testclient import TestClient

from core.compiler import find_pdflatex
from core.generation import generate_evaluation
from core.paths import portable_root, resolve_paths
from core.studio_db import StudioDB
from web.app import create_app


def _check_vision_deps() -> None:
    """Vérifie que cv2 (headless), pymupdf, pyzbar et rapidocr_onnxruntime chargent sans DLL manquante."""
    import cv2  # noqa: F401
    import pymupdf  # noqa: F401
    from pyzbar import pyzbar  # noqa: F401
    from rapidocr_onnxruntime import RapidOCR  # noqa: F401

    ocr = RapidOCR()
    assert ocr is not None
    print("Vision/PDF deps OK (cv2, pymupdf, pyzbar, rapidocr)")


def main() -> None:
    pr = portable_root()
    assert pr is not None, "Mode PORTABLE non détecté"
    paths = resolve_paths()
    assert paths.workspace == (pr / "workspace").resolve(), f"Workspace inattendu : {paths.workspace}"

    _check_vision_deps()

    pdflatex = find_pdflatex()
    assert pdflatex and "tinytex" in pdflatex.lower(), f"TinyTeX non détecté : {pdflatex}"
    print("pdflatex OK:", pdflatex)

    paths.banque.mkdir(parents=True, exist_ok=True)
    paths.data.mkdir(parents=True, exist_ok=True)
    shutil.copytree(paths.app / "demo" / "banque", paths.banque, dirs_exist_ok=True)
    shutil.copytree(paths.app / "demo" / "data", paths.data, dirs_exist_ok=True)

    db = StudioDB(paths.workspace / "studio.db")
    db.initialize()
    db.refresh_bank(paths.banque)
    facets = db.bank_facets()
    assert facets.get("subjects"), f"Aucune discipline indexée dans studio.db : {facets}"
    print("StudioDB OK:", db.bank_stats())

    res = generate_evaluation(
        paths.workspace,
        classe="classe-demo",
        level="2nde",
        subject="snt",
        selected_data=[("snt-web", ["demo-snt-http", "demo-snt-url"])],
        students_csv=paths.data / "classe-demo.csv",
        eval_name="smoke-win",
        workspace=paths.workspace,
    )
    assert res.get("ok"), f"Échec génération PDF : {res}"
    assert res.get("subject_pdf") is True, f"subject_pdf manquant : {res}"
    assert res.get("corrige_pdf") is True, f"corrige_pdf manquant : {res}"
    pdfs = sorted(paths.evaluations.rglob("*.pdf"))
    assert len(pdfs) >= 2, f"PDFs archivés manquants : {pdfs}"

    import pymupdf

    with pymupdf.open(pdfs[0]) as doc:
        pix = doc[0].get_pixmap(dpi=100)
        assert pix.width > 0 and pix.height > 0
    print("PDF generation & pymupdf render OK:", [str(p.name) for p in pdfs])

    token = "smoke-token"
    app = create_app(base_dir=paths.workspace, session_token=token)
    assert app is not None
    with TestClient(app, base_url="http://127.0.0.1") as client:
        r_auth = client.get(f"/auth?token={token}", follow_redirects=False)
        assert r_auth.status_code in (302, 303), f"Auth échouée : {r_auth.status_code}"
        for route in ("/conception", "/banque"):
            r = client.get(route)
            assert r.status_code == 200, f"Route {route} KO : {r.status_code}"
    print("Web app & routes OK")


if __name__ == "__main__":
    main()
