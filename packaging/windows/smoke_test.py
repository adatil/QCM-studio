# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test fumée du pack portable Windows (exécuté par GitHub Actions sur windows-latest)."""

from __future__ import annotations

import shutil
from pathlib import Path

from core.compiler import find_pdflatex
from core.generation import generate_evaluation
from core.paths import portable_root, resolve_paths
from web.app import create_app


def main() -> None:
    pr = portable_root()
    assert pr is not None, "Mode PORTABLE non détecté"
    paths = resolve_paths()
    assert paths.workspace == (pr / "workspace").resolve(), f"Workspace inattendu : {paths.workspace}"

    pdflatex = find_pdflatex()
    assert pdflatex and "tinytex" in pdflatex.lower(), f"TinyTeX non détecté : {pdflatex}"
    print("pdflatex OK:", pdflatex)

    paths.banque.mkdir(parents=True, exist_ok=True)
    paths.data.mkdir(parents=True, exist_ok=True)
    shutil.copytree(paths.app / "demo" / "banque", paths.banque, dirs_exist_ok=True)
    shutil.copytree(paths.app / "demo" / "data", paths.data, dirs_exist_ok=True)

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
    print("PDF generation OK:", [str(p.name) for p in pdfs])

    app = create_app(base_dir=paths.workspace, session_token="smoke-token")
    assert app is not None
    print("Web app creation OK")


if __name__ == "__main__":
    main()
