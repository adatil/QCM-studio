# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du lot 6a.1 : core/paths.py (résolution code / espace de travail) et build hors du code.

Tous les tests travaillent dans ``tmp_path`` (HOME, XDG, application factice) ; le test de build
utilise le Makefile réel mais une banque factice et vérifie que rien n'est écrit dans ``app/``.
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths
from core.latex_engine import write_questions_imports

ENV_VARS = (paths.HOME_ENV_VAR, *paths.WORKSPACE_ENV_VARS)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """HOME et XDG isolés dans tmp_path, sans variable d'espace de travail."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(fake_home / ".cache"))
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return fake_home


@pytest.fixture
def app(tmp_path: Path) -> Path:
    """Racine applicative factice (sans data/ : pas de mode historique par défaut)."""
    root = tmp_path / "app"
    (root / "src" / "questions").mkdir(parents=True)
    return root


def _write_studio_config(home: Path, payload: object) -> Path:
    cfg = home / ".config" / paths.APP_NAME / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps(payload) if not isinstance(payload, str) else payload, encoding="utf-8")
    return cfg


# --------------------------------------------------------------------------- ordre de résolution


def test_default_workspace_is_home_qcm_studio(home: Path, app: Path) -> None:
    sp = paths.resolve_paths(app)
    assert sp.app == app.resolve()
    assert sp.workspace == (home / "QCM-Studio").resolve()
    assert sp.legacy is False
    assert sp.banque == sp.workspace / "banque"
    assert sp.config_dir == home / ".config" / "qcm-studio"
    assert sp.cache_dir == home / ".cache" / "qcm-studio"
    # Résoudre ne crée rien
    assert not sp.workspace.exists()


def test_legacy_mode_when_app_data_exists(home: Path, app: Path) -> None:
    (app / "data").mkdir()
    sp = paths.resolve_paths(app)
    assert sp.legacy is True
    assert sp.workspace == app.resolve()
    assert sp.banque == app.resolve() / "src" / "questions"
    assert sp.data == app.resolve() / "data"
    assert sp.evaluations == app.resolve() / "evaluations"


def test_config_json_beats_legacy(home: Path, app: Path, tmp_path: Path) -> None:
    (app / "data").mkdir()
    target = tmp_path / "ws-config"
    _write_studio_config(home, {"workspace": str(target)})
    sp = paths.resolve_paths(app)
    assert sp.workspace == target.resolve()
    assert sp.legacy is False
    assert sp.banque == target.resolve() / "banque"


def test_config_json_expands_user(home: Path, app: Path) -> None:
    _write_studio_config(home, {"workspace": "~/Mes-QCM"})
    assert paths.resolve_paths(app).workspace == (home / "Mes-QCM").resolve()


@pytest.mark.parametrize("payload", ["{ invalide", ["liste"], {"workspace": ""}, {"autre": 1}])
def test_invalid_or_incomplete_config_json_is_ignored(home: Path, app: Path, payload: object) -> None:
    _write_studio_config(home, payload)
    assert paths.resolve_paths(app).workspace == (home / "QCM-Studio").resolve()


def test_env_beats_config_and_legacy(
    home: Path, app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (app / "data").mkdir()
    _write_studio_config(home, {"workspace": str(tmp_path / "ws-config")})
    monkeypatch.setenv("QCM_STUDIO_HOME", str(tmp_path / "ws-env"))
    monkeypatch.setenv("AMC_WORKSPACE", str(tmp_path / "ws-alias"))
    sp = paths.resolve_paths(app)
    assert sp.workspace == (tmp_path / "ws-env").resolve()
    assert sp.legacy is False


def test_legacy_env_aliases(home: Path, app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AMC_STUDIO_HOME", str(tmp_path / "ws-alias"))
    assert paths.resolve_paths(app).workspace == (tmp_path / "ws-alias").resolve()


def test_env_pointing_to_app_is_legacy(home: Path, app: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QCM_STUDIO_HOME", str(app))
    sp = paths.resolve_paths(app)
    assert sp.legacy is True
    assert sp.banque == app.resolve() / "src" / "questions"


# --------------------------------------------------------------------------- source unique (Piste A)


def test_legacy_bank_falls_back_to_demo_when_src_questions_absent(home: Path, tmp_path: Path) -> None:
    # Dépôt applicatif sans src/questions (la banque réelle vit dans l'espace de travail).
    app = tmp_path / "app-sans-banque"
    (app / "data").mkdir(parents=True)
    (app / "demo" / "banque").mkdir(parents=True)
    sp = paths.resolve_paths(app)
    assert sp.legacy is True
    assert sp.banque == app.resolve() / "demo" / "banque"


def test_no_legacy_warning_without_other_workspace(
    home: Path, app: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (app / "data").mkdir()
    with caplog.at_level("WARNING", logger="core.paths"):
        sp = paths.resolve_paths(app)
    assert sp.legacy is True
    assert paths.legacy_mode_warning(sp, log=False) is None
    assert "Mode historique" not in caplog.text


def test_legacy_warning_when_home_qcm_studio_exists(
    home: Path, app: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (app / "data").mkdir()
    (home / "QCM-Studio" / "banque").mkdir(parents=True)
    paths._LEGACY_WARNED.clear()
    with caplog.at_level("WARNING", logger="core.paths"):
        sp = paths.resolve_paths(app)
        paths.resolve_paths(app)  # journalisé une seule fois
    assert sp.legacy is True
    assert caplog.text.count("Mode historique actif") == 1
    assert str((home / "QCM-Studio").resolve()) in caplog.text
    message = paths.legacy_mode_warning(sp, log=False)
    assert message is not None and paths.HOME_ENV_VAR in message


def test_legacy_warning_when_config_workspace_exists_but_env_forces_app(
    home: Path, app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured = tmp_path / "ws-config"
    (configured / "banque").mkdir(parents=True)
    _write_studio_config(home, {"workspace": str(configured)})
    monkeypatch.setenv("QCM_STUDIO_HOME", str(app))
    sp = paths.resolve_paths(app)
    assert sp.legacy is True
    message = paths.legacy_mode_warning(sp, log=False)
    assert message is not None and str(configured.resolve()) in message


def test_no_warning_outside_legacy_mode(home: Path, app: Path, tmp_path: Path) -> None:
    (home / "QCM-Studio").mkdir()
    _write_studio_config(home, {"workspace": str(tmp_path / "ws")})
    assert paths.legacy_mode_warning(paths.resolve_paths(app), log=False) is None


def test_web_startup_warns_when_base_dir_is_repo(
    home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from web.app import warn_legacy_mode

    (home / "QCM-Studio").mkdir()
    # base_dir explicite hors du dépôt (tests, espace séparé) : silence.
    assert warn_legacy_mode(tmp_path) is None
    with caplog.at_level("WARNING", logger="web.app"):
        message = warn_legacy_mode(paths.code_root())
    assert message is not None
    assert "Démarrage de QCM Studio" in caplog.text
    assert str((home / "QCM-Studio").resolve()) in caplog.text


def test_workspace_root_follows_resolution(home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("QCM_STUDIO_HOME", str(tmp_path / "ws"))
    assert paths.workspace_root() == (tmp_path / "ws").resolve()
    assert paths.data_dir() == (tmp_path / "ws").resolve() / "data"


# --------------------------------------------------------------------------- dossiers dérivés


def test_derived_properties_and_build_dir(home: Path, app: Path) -> None:
    sp = paths.resolve_paths(app)
    ws = sp.workspace
    assert (sp.data, sp.evaluations, sp.exports, sp.scans, sp.logs) == (
        ws / "data",
        ws / "evaluations",
        ws / "exports",
        ws / "scans",
        ws / "logs",
    )
    build = sp.build_dir("catalogue")
    assert build == sp.cache_dir / "build" / "catalogue"
    assert build.is_dir()
    assert sp.build_dir("catalogue") == build  # idempotent


@pytest.mark.parametrize("job", ["", ".", "..", "../x", "a/b", "/abs"])
def test_build_dir_rejects_unsafe_job(home: Path, app: Path, job: str) -> None:
    with pytest.raises(ValueError):
        paths.resolve_paths(app).build_dir(job)


def test_studio_paths_is_frozen(home: Path, app: Path) -> None:
    sp = paths.resolve_paths(app)
    with pytest.raises(AttributeError):
        sp.workspace = Path("/tmp")  # type: ignore[misc]


def test_xdg_fallback_without_platformdirs(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "platformdirs", None)  # import -> ImportError
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("XDG_CACHE_HOME", "relatif/ignore")  # valeur relative ignorée (spéc. XDG)
    assert paths.user_config_dir() == home / ".config" / "qcm-studio"
    assert paths.user_cache_dir() == home / ".cache" / "qcm-studio"


def test_app_file_falls_back_to_code(tmp_path: Path) -> None:
    assert paths.app_file(tmp_path, "core", "qcm_engine.sty") == paths.code_root() / "core" / "qcm_engine.sty"
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "qcm_engine.sty").write_text("%", encoding="utf-8")
    assert paths.app_file(tmp_path, "core", "qcm_engine.sty") == tmp_path.resolve() / "core" / "qcm_engine.sty"


def test_make_command_targets_build_dir(home: Path, app: Path, tmp_path: Path) -> None:
    sp = paths.resolve_paths(app)
    cmd = paths.make_command(sp, "catalogue", tmp_path / "b", "LEVEL=x", banque=tmp_path / "bq")
    assert cmd[:7] == ["make", "--no-print-directory", "-C", str(tmp_path / "b"), "-f", str(sp.app / "Makefile"), "catalogue"]
    assert f"APP_DIR={sp.app}/" in cmd
    assert f"DATA_DIR={sp.data}" in cmd
    assert f"BANQUE_DIR={tmp_path / 'bq'}" in cmd
    assert cmd[-1] == "LEVEL=x"
    assert not any(c.startswith("BANQUE_DIR=") for c in paths.make_command(sp, "prepare", tmp_path))


def test_questions_imports_use_absolute_paths(tmp_path: Path) -> None:
    bank = tmp_path / "banque"
    (bank / "2nde" / "demo").mkdir(parents=True)
    for name in ("b.tex", "a.tex", "notes.txt"):
        (bank / "2nde" / "demo" / name).write_text("%", encoding="utf-8")
    out = tmp_path / "build"
    out.mkdir()
    written = write_questions_imports(bank, "2nde", "demo", out)
    lines = Path(written).read_text(encoding="utf-8").splitlines()[1:]
    assert lines == [
        f"\\input{{{(bank / '2nde' / 'demo' / 'a.tex').as_posix()}}}",
        f"\\input{{{(bank / '2nde' / 'demo' / 'b.tex').as_posix()}}}",
    ]
    assert write_questions_imports(bank, "2nde", "absente", out) is None


# --------------------------------------------------------------------------- build hors du code

# Données protégées : jamais parcourues (seuls les noms de premier niveau sont comparés).
_PROTECTED = {"data", "evaluations", "projets", "scans", "logs", "scratch", "exports", ".env", "config.json"}
_PROTECTED_GLOBS = ("students*.csv", "*.pdf", "*.pkl")
_SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules"}
_WATCHED_SUBDIRS = ("core", "src", "scripts", "utils", "gui", "web")


def _is_protected(name: str) -> bool:
    return name in _PROTECTED or any(fnmatch.fnmatch(name, pat) for pat in _PROTECTED_GLOBS)


def _snapshot_app(app: Path) -> dict[str, tuple[int, int] | None]:
    """Noms de premier niveau + (mtime, taille) des fichiers non protégés de l'application."""
    snap: dict[str, tuple[int, int] | None] = {}
    for entry in os.scandir(app):
        if entry.name in _SKIP_DIRS:
            continue
        if _is_protected(entry.name) or not entry.is_file(follow_symlinks=False):
            snap[entry.name] = None  # présence seule
        else:
            st = entry.stat(follow_symlinks=False)
            snap[entry.name] = (st.st_mtime_ns, st.st_size)
    for sub in _WATCHED_SUBDIRS:
        for root, dirs, files in os.walk(app / sub):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fname in files:
                full = Path(root) / fname
                st = full.lstat()
                snap[str(full.relative_to(app))] = (st.st_mtime_ns, st.st_size)
    return snap


def _latex_available() -> bool:
    if not (shutil.which("make") and shutil.which("pdflatex") and shutil.which("kpsewhich")):
        return False
    res = subprocess.run(["kpsewhich", "automultiplechoice.sty"], capture_output=True, text=True)
    return res.returncode == 0 and bool(res.stdout.strip())


@pytest.mark.skipif(not _latex_available(), reason="make / pdflatex / automultiplechoice indisponibles")
def test_out_of_tree_catalogue_build_leaves_app_untouched(home: Path, tmp_path: Path) -> None:
    app = paths.code_root()
    sp = paths.StudioPaths(
        app=app,
        workspace=tmp_path / "ws",
        config_dir=home / ".config" / "qcm-studio",
        cache_dir=home / ".cache" / "qcm-studio",
        legacy=False,
    )
    bank = tmp_path / "banque"
    theme_dir = bank / "test" / "demo"
    theme_dir.mkdir(parents=True)
    (theme_dir / "demo.tex").write_text(
        "\\element{demo}{\n"
        "  \\begin{question}{demo-paths-01}\n"
        "    Combien font $2+2$ ?\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{4}\n"
        "      \\wrongchoice{5}\n"
        "    \\end{choices}\n"
        "  \\end{question}\n"
        "}\n",
        encoding="utf-8",
    )
    build = sp.build_dir("catalogue")
    write_questions_imports(bank, "test", "demo", build)
    (build / "catalogue_insertions.tex").write_text("\\insertgroup{demo}\n", encoding="utf-8")

    before = _snapshot_app(app)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = paths.make_command(
        sp, "catalogue", build, "LEVEL=test", "SUBJECT=demo", "THEMES=demo/1", "SKIP_IMPORTS=1", banque=bank
    )
    res = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    after = _snapshot_app(app)

    assert res.returncode == 0, res.stdout[-3000:] + res.stderr[-2000:]
    assert (build / "catalogue_demo.pdf").is_file()
    assert (build / "catalogue.log").is_file()
    created = sorted(set(after) - set(before))
    modified = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    assert not created, f"Fichiers créés dans l'application : {created}"
    assert not modified, f"Fichiers modifiés dans l'application : {modified}"


def test_conception_and_snippet_dir_use_banque_when_separated(tmp_path: Path) -> None:
    from core.latex_engine import _snippet_dir
    from web.services import conception_service as cs

    ws = tmp_path / "QCM-Studio"
    theme_dir = ws / "banque" / "2nde" / "snt"
    (theme_dir / "snippets").mkdir(parents=True)
    (theme_dir / "snt-web.tex").write_text(
        "\\element{snt-web}{\n"
        "  \\begin{question}{snt-web-01}\n"
        "    Question test ?\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{Oui}\n"
        "      \\wrongchoice{Non}\n"
        "    \\end{choices}\n"
        "  \\end{question}\n"
        "}\n",
        encoding="utf-8",
    )

    assert cs.list_levels(ws) == ["2nde"]
    assert cs.list_subjects(ws, "2nde") == ["snt"]
    qs = cs.list_questions(ws, "2nde", "snt", "snt-web")
    assert [q["id"] for q in qs] == ["snt-web-01"]
    assert _snippet_dir("2nde", "snt", ws / "banque") == (theme_dir / "snippets").as_posix()


def test_banque_dir_override_via_config_and_env(home: Path, app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    (ws / "banque").mkdir(parents=True)
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(ws))

    cloud_bank = tmp_path / "Nextcloud" / "QCM-Banque"
    cloud_bank.mkdir(parents=True)
    cfg = home / ".config" / "qcm-studio" / "config.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(json.dumps({"paths": {"banque_dir": str(cloud_bank)}}), encoding="utf-8")

    sp = paths.resolve_paths(app)
    assert sp.banque == cloud_bank.resolve()
    assert paths.bank_root(ws) == cloud_bank.resolve()

    env_bank = tmp_path / "EnvBank"
    env_bank.mkdir()
    monkeypatch.setenv(paths.BANQUE_ENV_VAR, str(env_bank))
    assert paths.resolve_paths(app).banque == env_bank.resolve()
    assert paths.bank_root(ws) == env_bank.resolve()


