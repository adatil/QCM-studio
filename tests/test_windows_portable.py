# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests unitaires de la compatibilité Windows & mode PORTABLE (Phase 6b)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest

from core.compiler import build_latex_env, find_pdflatex, link_or_copy_dir
from core.paths import PORTABLE_MARKER, portable_root, resolve_paths


def test_portable_mode_resolves_workspace_config_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un fichier PORTABLE au parent de app/ active le mode portable complet."""
    for var in ("QCM_STUDIO_HOME", "AMC_WORKSPACE", "AMC_STUDIO_HOME"):
        monkeypatch.delenv(var, raising=False)

    root = tmp_path / "QCM-Studio"
    app_dir = root / "app"
    app_dir.mkdir(parents=True)
    (root / PORTABLE_MARKER).write_text("portable\n", encoding="utf-8")

    assert portable_root(app_dir) == root.resolve()
    paths = resolve_paths(app=app_dir)
    assert paths.workspace == (root / "workspace").resolve()
    assert paths.config_dir == (root / "config").resolve()
    assert paths.cache_dir == (root / "cache").resolve()
    assert paths.legacy is False


def test_find_pdflatex_prefers_embedded_tinytex_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TinyTeX embarqué est prioritaire par défaut, sauf si prefer_system=True."""
    root = tmp_path / "QCM-Studio"
    app_dir = root / "app"
    app_dir.mkdir(parents=True)
    fake_tiny = root / "tinytex" / "bin" / "windows" / "pdflatex.exe"
    fake_tiny.parent.mkdir(parents=True)
    fake_tiny.write_text("", encoding="utf-8")

    monkeypatch.setattr("core.compiler._latex_user_prefs", lambda: (False, ""))
    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/pdflatex" if cmd == "pdflatex" else None)

    assert find_pdflatex(app_dir=app_dir) == str(fake_tiny)
    assert find_pdflatex(prefer_system=True, app_dir=app_dir) == "/usr/bin/pdflatex"


def test_find_pdflatex_respects_config_prefer_system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """prefer_system_latex=true dans config.json donne la priorité au pdflatex système."""
    root = tmp_path / "QCM-Studio"
    app_dir = root / "app"
    app_dir.mkdir(parents=True)
    (root / PORTABLE_MARKER).write_text("", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "config.json").write_text(
        json.dumps({"prefer_system_latex": True}), encoding="utf-8"
    )
    fake_tiny = root / "tinytex" / "bin" / "windows" / "pdflatex.exe"
    fake_tiny.parent.mkdir(parents=True)
    fake_tiny.write_text("", encoding="utf-8")

    monkeypatch.setattr("core.paths.code_root", lambda: app_dir)
    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/pdflatex" if cmd == "pdflatex" else None)

    assert find_pdflatex(app_dir=app_dir) == "/usr/bin/pdflatex"


def test_build_latex_env_uses_os_pathsep_and_prepends_bin(tmp_path: Path) -> None:
    """build_latex_env préfixe PATH et joint TEXINPUTS avec os.pathsep."""
    fake_exe = tmp_path / "tinytex" / "bin" / "pdflatex"
    env = build_latex_env(
        base_env={"PATH": "/usr/bin"},
        texinputs=[tmp_path / "core", tmp_path / "src"],
        pdflatex_exe=str(fake_exe),
    )
    assert env["PATH"].startswith(str(fake_exe.parent) + os.pathsep)
    assert env["TEXINPUTS"].endswith(os.pathsep)
    assert os.pathsep in env["TEXINPUTS"]


def test_link_or_copy_dir_falls_back_when_symlink_denied(tmp_path: Path) -> None:
    """Si os.symlink échoue (Windows sans droits admin), link_or_copy_dir copie le dossier."""
    src = tmp_path / "src_dir"
    src.mkdir()
    (src / "preamble.tex").write_text("% ok\n", encoding="utf-8")
    dst = tmp_path / "dst_dir"

    with mock.patch("os.symlink", side_effect=OSError("WinError 1314")):
        link_or_copy_dir(src, dst)

    assert dst.is_dir()
    assert not dst.is_symlink()
    assert (dst / "preamble.tex").read_text(encoding="utf-8") == "% ok\n"


def test_windows_packaging_assets_exist() -> None:
    """Les fichiers du pack portable Windows et du workflow CI sont présents et non vides."""
    repo = Path(__file__).resolve().parent.parent
    pkgs = repo / "packaging" / "windows" / "tinytex-packages.txt"
    bat = repo / "packaging" / "windows" / "QCM-Studio.bat"
    wf = repo / ".github" / "workflows" / "build-windows-portable.yml"
    doc = repo / "INSTALL_WINDOWS.md"

    for p in (pkgs, bat, wf, doc):
        assert p.is_file(), f"Fichier manquant : {p}"
        assert p.stat().st_size > 50

    pkg_lines = [
        line.strip()
        for line in pkgs.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "babel-french" in pkg_lines
    assert "pgf" in pkg_lines
    assert "qrcode" in pkg_lines
    assert "csvsimple" in pkg_lines
    assert "PYTHONNOUSERSITE=1" in bat.read_text(encoding="utf-8")


def test_link_project_dirs_minimal_copy_without_symlink(tmp_path: Path) -> None:
    """Sans symlink (Windows sans droits admin), seuls qcm_engine.sty et preamble.tex sont copiés."""
    from core.generation import link_project_dirs

    app = tmp_path / "app"
    (app / "core").mkdir(parents=True)
    (app / "core" / "qcm_engine.sty").write_text("% sty\n", encoding="utf-8")
    (app / "core" / "unrelated.py").write_text("# skip\n", encoding="utf-8")
    (app / "src" / "questions" / "1ere").mkdir(parents=True)
    (app / "src" / "preamble.tex").write_text("% pre\n", encoding="utf-8")
    (app / "src" / "questions" / "1ere" / "big.tex").write_text("% skip\n", encoding="utf-8")

    build = tmp_path / "build"
    build.mkdir()
    with mock.patch("os.symlink", side_effect=OSError("WinError 1314")):
        link_project_dirs(app, build)

    assert (build / "core" / "qcm_engine.sty").is_file()
    assert not (build / "core" / "unrelated.py").exists()
    assert (build / "src" / "preamble.tex").is_file()
    assert not (build / "src" / "questions").exists()


def test_generate_evaluation_preserves_subject_layout_when_corrige_overwrites_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """corrige.tex ne doit jamais écraser le layout.csv valide produit par main.tex."""
    from core.generation import generate_evaluation

    base = tmp_path / "ws"
    (base / "banque" / "2nde" / "snt").mkdir(parents=True)
    (base / "banque" / "2nde" / "snt" / "snt-web.tex").write_text(
        r"""\element{snt-web}{
  \begin{question}{q1}
    Test ?
    \begin{choices}
      \correctchoice{Oui}
      \wrongchoice{Non}
    \end{choices}
  \end{question}}
""",
        encoding="utf-8",
    )
    (base / "data").mkdir(parents=True)
    csv_p = base / "data" / "classe.csv"
    csv_p.write_text("id,nom,prenom\n1,DUPONT,Alice\n", encoding="utf-8")

    valid_layout = (
        "copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n"
        "1;1;q1;1;0;1;1000000;2000000\n"
        "1;1;q1;2;0;0;1000000;1800000\n"
    )
    zero_layout = (
        "copy;page;qid;rid;is_multi;correct;x_sp;y_sp\n"
        "1;1;q1;1;0;1;0;0\n"
        "1;1;q1;2;0;0;0;0\n"
    )

    def fake_run(cmd, cwd, timeout=None, env=None):
        cwd_p = Path(cwd)
        tex = cmd[-1]
        if tex == "main.tex":
            (cwd_p / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            (cwd_p / "layout.csv").write_text(valid_layout, encoding="utf-8")
        elif tex == "corrige.tex":
            (cwd_p / "corrige.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
            # Simule l'écrasement par la passe unique de corrige.tex !
            (cwd_p / "layout.csv").write_text(zero_layout, encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr("core.generation.run_latex_compilation", fake_run)

    res = generate_evaluation(
        base,
        classe="classe",
        level="2nde",
        subject="snt",
        selected_data=[("snt-web", ["q1"])],
        students_csv=csv_p,
        eval_name="test-layout",
        workspace=base,
    )
    assert res["ok"] is True
    archived_layouts = list((base / "evaluations").rglob("layout.csv"))
    assert len(archived_layouts) == 1
    content = archived_layouts[0].read_text(encoding="utf-8")
    assert "1000000;2000000" in content
    assert ";0;0\n" not in content
