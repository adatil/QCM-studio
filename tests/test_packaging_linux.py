# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lot 6a.3 — paquet Linux : install.sh, lanceur, .desktop, icône et uninstall.sh.

Tous les tests travaillent dans un ``HOME`` temporaire et un faux dépôt : aucune donnée réelle
(``data/``, ``evaluations/``…) n'est lue ni modifiée.
"""

from __future__ import annotations

import configparser
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "packaging" / "linux"
SCRIPTS = ("install.sh", "uninstall.sh", "qcm-studio-launcher.sh")
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash requis")


def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_DATA", "XDG_CACHE", "QCM_STUDIO_HOME"))}
    env.update(HOME=str(home), LANG="C.UTF-8", QCM_STUDIO_NO_NOTIFY="1")
    env.update(extra)
    return env


def _run(script: Path, *args: str, env: dict[str, str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(script), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# --------------------------------------------------------------------------- présence & syntaxe


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_present_executable_with_strict_mode(name: str) -> None:
    path = PKG / name
    assert path.is_file()
    mode = path.stat().st_mode
    assert mode & stat.S_IXUSR, f"{name} doit être exécutable (chmod +x)"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "SPDX-License-Identifier: AGPL-3.0-or-later" in text
    assert "set -euo pipefail" in text


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_bash_syntax(name: str) -> None:
    result = subprocess.run([BASH, "-n", str(PKG / name)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_install_script_security_rules() -> None:
    text = (PKG / "install.sh").read_text(encoding="utf-8")
    assert "EUID" in text
    assert "sha256sum -c" in text
    # Jamais de téléchargement exécuté à l'aveugle
    assert not re.search(r"\|\s*(sudo\s+)?(ba)?sh\b", text)
    assert "--skip-apt" in text and "--dev" in text
    # Données personnelles exclues de la copie
    for excluded in ("./data", "./evaluations", "./.env", "./config.json", "./scans", "./logs", "./.venv", "./.git"):
        assert excluded in text


def test_launcher_binds_localhost_only() -> None:
    text = (PKG / "qcm-studio-launcher.sh").read_text(encoding="utf-8")
    assert ".qcm_studio.lock" in text
    assert "flock" in text
    assert "0.0.0.0" not in text
    assert "xdg-open" in text
    # Interface Tkinter retirée : plus aucun lancement de amc_control_panel.py
    assert "amc_control_panel.py" not in text
    assert 'MODE="tk"' not in text


# --------------------------------------------------------------------------- .desktop & SVG


def _parse_desktop(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.optionxform = str  # clés sensibles à la casse
    parser.read_string(text)
    return parser


def test_desktop_template_valid() -> None:
    parser = _parse_desktop((PKG / "qcm-studio.desktop.in").read_text(encoding="utf-8"))
    entry = parser["Desktop Entry"]
    assert entry["Type"] == "Application"
    assert entry["Name"] == "QCM Studio"
    assert entry["Exec"] == "@EXEC@"
    assert entry["Icon"] == "@ICON@"
    assert entry["Terminal"] == "false"
    categories = [c for c in entry["Categories"].split(";") if c]
    assert categories[:1] == ["Education"]
    assert {"Science", "Math"} <= set(categories)
    assert entry["Categories"].endswith(";")
    # Plus d'action « Interface classique (Tkinter) »
    assert "Actions" not in entry
    assert not [s for s in parser.sections() if s.startswith("Desktop Action")]


def test_svg_icon_valid() -> None:
    tree = ET.parse(PKG / "qcm-studio.svg")
    svg = tree.getroot()
    assert svg.tag == "{http://www.w3.org/2000/svg}svg"
    assert svg.get("viewBox") == "0 0 128 128"
    # Icône vectorielle pure : aucune image matricielle ni ressource externe
    assert not list(svg.iter("{http://www.w3.org/2000/svg}image"))
    assert "xlink:href" not in (PKG / "qcm-studio.svg").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- install.sh (faux dépôt)


def _fake_repo(base: Path) -> Path:
    repo = base / "repo"
    (repo / "packaging" / "linux").mkdir(parents=True)
    for name in (*SCRIPTS, "qcm-studio.desktop.in", "qcm-studio.svg"):
        shutil.copy2(PKG / name, repo / "packaging" / "linux" / name)
    files = {
        "core/paths.py": "# code\n",
        "web/app.py": "# code\n",
        "requirements.txt": "\n",
        "main.template.tex": "% gabarit\n",
        "catalogue_template.tex": "% gabarit\n",
        "src/preamble.tex": "% préambule\n",
        "demo/banque/2nde/maths/demo.tex": "% démo\n",
        # Données personnelles factices : ne doivent JAMAIS être copiées
        "data/classe.csv": "nom\n",
        "evaluations/eval/notes.csv": "x\n",
        "scans/copie.png": "x",
        "logs/app.log": "x",
        ".env": "SECRET=1\n",
        "config.json": "{}\n",
        "students.csv": "nom\n",
        "subject_classe.pdf": "%PDF",
        "main.tex": "% généré\n",
        "core/__pycache__/paths.cpython-314.pyc": "x",
    }
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return repo


def _os_release(base: Path) -> Path:
    path = base / "os-release"
    path.write_text('ID=ubuntu\nVERSION_ID="24.04"\n', encoding="utf-8")
    return path


def test_install_copy_mode_in_temporary_home(tmp_path: Path) -> None:
    repo = _fake_repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = _env(home, QCM_STUDIO_OS_RELEASE=str(_os_release(tmp_path)))

    result = _run(repo / "packaging/linux/install.sh", "--skip-apt", "--skip-uv", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Résumé" in result.stdout

    app = home / ".local/share/qcm-studio/app"
    assert (app / "core/paths.py").is_file()
    assert (app / "main.template.tex").is_file()
    assert (app / "packaging/linux/qcm-studio-launcher.sh").is_file()
    for leaked in ("data", "evaluations", "scans", "logs", ".env", "config.json", "students.csv",
                   "subject_classe.pdf", "main.tex", "core/__pycache__", "demo"):
        assert not (app / leaked).exists(), f"{leaked} ne doit pas être copié"

    ws = home / "QCM-Studio"
    for sub in ("banque", "evaluations", "data", "exports", "scans", "logs"):
        assert (ws / sub).is_dir()
    assert stat.S_IMODE((ws / "data").stat().st_mode) == 0o700
    assert stat.S_IMODE((ws / "scans").stat().st_mode) == 0o700
    assert (ws / "banque/2nde/maths/demo.tex").is_file()

    desktop = home / ".local/share/applications/qcm-studio.desktop"
    parser = _parse_desktop(desktop.read_text(encoding="utf-8"))
    launcher = app / "packaging/linux/qcm-studio-launcher.sh"
    assert parser["Desktop Entry"]["Exec"] == f'"{launcher}"'
    assert parser["Desktop Entry"]["Icon"] == "qcm-studio"
    assert (home / ".local/share/icons/hicolor/scalable/apps/qcm-studio.svg").is_file()
    assert (home / ".local/bin/qcm-studio").resolve() == launcher.resolve()

    validator = shutil.which("desktop-file-validate")
    if validator:
        check = subprocess.run([validator, str(desktop)], capture_output=True, text=True)
        assert check.returncode == 0, check.stdout + check.stderr

    # Réinstallation : idempotente, la banque existante n'est pas écrasée
    (ws / "banque/2nde/maths/demo.tex").write_text("% modifié\n", encoding="utf-8")
    again = _run(repo / "packaging/linux/install.sh", "--skip-apt", "--skip-uv", env=env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert (ws / "banque/2nde/maths/demo.tex").read_text(encoding="utf-8") == "% modifié\n"


def test_install_respects_qcm_studio_home_and_dev_mode(tmp_path: Path) -> None:
    repo = _fake_repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "espace de travail"
    env = _env(home, QCM_STUDIO_HOME=str(workspace), QCM_STUDIO_OS_RELEASE=str(_os_release(tmp_path)))

    result = _run(repo / "packaging/linux/install.sh", "--dev", "--skip-apt", "--skip-uv", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    app = home / ".local/share/qcm-studio/app"
    assert app.is_symlink() and app.resolve() == repo.resolve()
    assert (workspace / "data").is_dir()
    assert not (home / "QCM-Studio").exists()
    exec_line = _parse_desktop(
        (home / ".local/share/applications/qcm-studio.desktop").read_text(encoding="utf-8")
    )["Desktop Entry"]["Exec"]
    assert exec_line.startswith(f'env "QCM_STUDIO_HOME={workspace}" ')


def test_install_writes_user_config_0600_and_never_overwrites(tmp_path: Path) -> None:
    repo = _fake_repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    xdg_config = tmp_path / "xdg-config"
    workspace = tmp_path / 'espace "QCM"'
    env = _env(
        home,
        XDG_CONFIG_HOME=str(xdg_config),
        QCM_STUDIO_HOME=str(workspace),
        QCM_STUDIO_OS_RELEASE=str(_os_release(tmp_path)),
    )

    result = _run(repo / "packaging/linux/install.sh", "--skip-apt", "--skip-uv", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    cfg_dir = xdg_config / "qcm-studio"
    cfg_file = cfg_dir / "config.json"
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"workspace": str(workspace.resolve())}
    assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg_dir.stat().st_mode) == 0o700

    # Fichier existant (réglages de l'utilisateur) : jamais écrasé
    cfg_file.write_text('{"workspace": "/ailleurs", "ui": {"theme": "dark"}}\n', encoding="utf-8")
    again = _run(repo / "packaging/linux/install.sh", "--skip-apt", "--skip-uv", env=env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"workspace": "/ailleurs", "ui": {"theme": "dark"}}
    assert "configuration existante conservée" in again.stdout


def test_install_dev_legacy_mode_writes_no_user_config(tmp_path: Path) -> None:
    repo = _fake_repo(tmp_path)  # contient data/ : mode historique
    home = tmp_path / "home"
    home.mkdir()
    xdg_config = tmp_path / "xdg-config"
    env = _env(home, XDG_CONFIG_HOME=str(xdg_config), QCM_STUDIO_OS_RELEASE=str(_os_release(tmp_path)))
    result = _run(repo / "packaging/linux/install.sh", "--dev", "--skip-apt", "--skip-uv", env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (xdg_config / "qcm-studio" / "config.json").exists()


# --------------------------------------------------------------------------- lanceur


def _fake_app(tmp_path: Path) -> Path:
    app = tmp_path / "app"
    (app / ".venv/bin").mkdir(parents=True)
    python = app / ".venv/bin/python"
    python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$(dirname "$0")/../../args.txt"\n', encoding="utf-8")
    python.chmod(0o755)
    return app


def test_launcher_web_mode_and_tk_removed(tmp_path: Path) -> None:
    app = _fake_app(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    env = _env(home, QCM_STUDIO_APP=str(app))

    # --tk : refus explicite (interface Tkinter retirée), aucun Python lancé, aucun verrou pris
    tk = _run(PKG / "qcm-studio-launcher.sh", "--tk", env=env)
    assert tk.returncode == 2
    assert "Tkinter a été retirée" in tk.stderr
    assert not (app / "args.txt").exists()
    assert not (home / ".cache/qcm-studio/.qcm_studio.lock").exists()

    web = _run(PKG / "qcm-studio-launcher.sh", "--no-browser", "--port", "8765", env=env)
    assert web.returncode == 0, web.stderr
    assert (app / "args.txt").read_text(encoding="utf-8").split() == ["-u", "-m", "web", "--no-browser", "--port", "8765"]
    assert (home / ".cache/qcm-studio/.qcm_studio.lock").exists()


def test_launcher_refuses_double_launch(tmp_path: Path) -> None:
    if shutil.which("flock") is None:
        pytest.skip("flock indisponible")
    app = _fake_app(tmp_path)
    home = tmp_path / "home"
    lock = home / ".cache/qcm-studio/.qcm_studio.lock"
    lock.parent.mkdir(parents=True)
    with open(lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = _run(PKG / "qcm-studio-launcher.sh", "--no-browser", env=_env(home, QCM_STUDIO_APP=str(app)))
    assert result.returncode == 1
    assert "déjà en cours" in result.stderr
    assert not (app / "args.txt").exists()


def test_launcher_import_runs_migration_before_lock(tmp_path: Path) -> None:
    app = _fake_app(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    old = tmp_path / "ancien depot"
    old.mkdir()
    env = _env(home, QCM_STUDIO_APP=str(app))

    result = _run(PKG / "qcm-studio-launcher.sh", "--import", str(old), "--dry-run", "--merge", env=env)
    assert result.returncode == 0, result.stderr
    args = (app / "args.txt").read_text(encoding="utf-8").splitlines()
    assert args == ["-m", "core.migrate", str(old), "--dry-run", "--merge"]
    # Avant le verrou : aucun fichier de verrou créé
    assert not (home / ".cache/qcm-studio/.qcm_studio.lock").exists()

    assert _run(PKG / "qcm-studio-launcher.sh", "--import", env=env).returncode == 2
    assert _run(PKG / "qcm-studio-launcher.sh", "--dry-run", "--no-browser", env=env).returncode == 2


def test_launcher_rejects_invalid_port(tmp_path: Path) -> None:
    app = _fake_app(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    result = _run(PKG / "qcm-studio-launcher.sh", "--port", "99999", env=_env(home, QCM_STUDIO_APP=str(app)))
    assert result.returncode == 2


# --------------------------------------------------------------------------- uninstall.sh


def _populate_install(home: Path) -> dict[str, Path]:
    share = home / ".local/share"
    paths = {
        "app": share / "qcm-studio/app/core/paths.py",
        "venv": share / "qcm-studio/app/.venv/bin/python",
        "desktop": share / "applications/qcm-studio.desktop",
        "icon": share / "icons/hicolor/scalable/apps/qcm-studio.svg",
        "cache": home / ".cache/qcm-studio/build/job/main.tex",
        "other_desktop": share / "applications/autre.desktop",
        "workspace": home / "QCM-Studio/data/classe.csv",
        "workspace_eval": home / "QCM-Studio/evaluations/eval/notes.csv",
        "config": home / ".config/qcm-studio/config.json",
    }
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    link = home / ".local/bin/qcm-studio"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(share / "qcm-studio/app/packaging/linux/qcm-studio-launcher.sh")
    paths["link"] = link
    return paths


def test_uninstall_removes_app_but_never_workspace(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = _populate_install(home)
    env = _env(home, XDG_CONFIG_HOME=str(home / ".config"))

    result = _run(PKG / "uninstall.sh", env=env)
    assert result.returncode == 0, result.stderr

    assert not (home / ".local/share/qcm-studio").exists()
    assert not (home / ".cache/qcm-studio").exists()
    assert not paths["desktop"].exists()
    assert not paths["icon"].exists()
    assert not paths["link"].is_symlink()
    # Conservés
    assert paths["workspace"].read_text(encoding="utf-8") == "x"
    assert paths["workspace_eval"].is_file()
    assert paths["other_desktop"].is_file()
    assert paths["config"].is_file()
    assert str(home / "QCM-Studio") in result.stdout
    assert "CONSERVÉES" in result.stdout

    # Relancer sur une installation déjà supprimée ne doit pas échouer
    assert _run(PKG / "uninstall.sh", env=env).returncode == 0


def test_uninstall_keeps_custom_workspace_and_dev_repo(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "depot"
    (repo / "core").mkdir(parents=True)
    (repo / "core/paths.py").write_text("x", encoding="utf-8")
    install_root = home / ".local/share/qcm-studio"
    install_root.mkdir(parents=True)
    (install_root / "app").symlink_to(repo)  # installation --dev

    workspace = tmp_path / "ws"
    (workspace / "scans").mkdir(parents=True)
    (workspace / "scans/copie.png").write_text("x", encoding="utf-8")

    result = _run(PKG / "uninstall.sh", "--yes", env=_env(home, QCM_STUDIO_HOME=str(workspace)))
    assert result.returncode == 0, result.stderr
    assert not install_root.exists()
    assert (repo / "core/paths.py").is_file(), "le dépôt (--dev) ne doit jamais être supprimé"
    assert (workspace / "scans/copie.png").is_file()
    assert str(workspace) in result.stdout


def test_uninstall_refuses_paths_inside_workspace(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = home / "QCM-Studio"
    # XDG_DATA_HOME / XDG_CACHE_HOME pathologiques pointant DANS l'espace de travail
    data_home = workspace / "share"
    (data_home / "qcm-studio/app").mkdir(parents=True)
    (workspace / "data").mkdir(parents=True)
    (workspace / "data/classe.csv").write_text("x", encoding="utf-8")

    env = _env(home, XDG_DATA_HOME=str(data_home), XDG_CACHE_HOME=str(workspace))
    result = _run(PKG / "uninstall.sh", "--yes", env=env)
    assert result.returncode == 0, result.stderr
    assert (data_home / "qcm-studio/app").is_dir()
    assert (workspace / "data/classe.csv").is_file()
    assert "ignoré" in result.stderr
