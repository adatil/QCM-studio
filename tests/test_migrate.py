# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration ``qcm-studio --import`` (core/migrate.py) : tout se passe dans ``tmp_path``."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config, migrate


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for env_var in [*config.ENV_OVERRIDES, "AMC_CONFIG", "AMC_DOTENV", "QCM_STUDIO_HOME", "AMC_WORKSPACE", "AMC_STUDIO_HOME"]:
        monkeypatch.delenv(env_var, raising=False)
    user_cfg = tmp_path / "xdg" / "qcm-studio" / "config.json"
    monkeypatch.setenv("AMC_CONFIG", str(user_cfg))
    monkeypatch.setenv("AMC_DOTENV", str(tmp_path / "absent.env"))
    config.reload_config()
    yield user_cfg
    monkeypatch.delenv("AMC_CONFIG", raising=False)
    config.reload_config()


def _old_repo(base: Path) -> Path:
    old = base / "ancien"
    files = {
        "src/questions/2nde/maths/fonctions.tex": "% banque\n",
        "data/2nde1.csv": "nom;prenom\n",
        "data/elea_chrome_profile/Default/Cookies": "secret",
        "data/elea_session_cookies.json": "{}",
        "evaluations/ds1/notes.csv": "x\n",
        "scans/copie1.png": "png",
        "logs/app.log": "log",
        ".env": "ALBERT_API_KEY=sk-ne-jamais-copier\n",
        ".git/HEAD": "ref\n",
        "src/questions/__pycache__/x.pyc": "x",
        "core/code.py": "# code non migré\n",
    }
    for rel, content in files.items():
        path = old / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (old / "config.json").write_text(
        json.dumps(
            {
                "workspace": str(old),
                "paths": {"courses_dir": "cours", "logs_dir": "/ancien/logs"},
                "ai": {"ollama_ocr_model": "deepseek-ocr", "api_key": "sk-secret"},
                "integrations": {"elea_url": "https://elea.ac-exemple.fr/course/view.php?id=42"},
                "ui": {"theme": "dark"},
                "inconnu": {"x": 1},
            }
        ),
        encoding="utf-8",
    )
    return old


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_import_copies_expected_dirs_and_never_touches_source(tmp_path: Path, _isolated: Path) -> None:
    old = _old_repo(tmp_path)
    before = _snapshot(old)
    target = tmp_path / "QCM-Studio"

    out = io.StringIO()
    plan = migrate.run_migration(old, target, out=out)

    assert _snapshot(old) == before, "la source ne doit jamais être modifiée"
    assert (target / "banque/2nde/maths/fonctions.tex").read_text(encoding="utf-8") == "% banque\n"
    assert (target / "data/2nde1.csv").is_file()
    assert (target / "evaluations/ds1/notes.csv").is_file()
    assert (target / "scans/copie1.png").is_file()
    # Exclusions
    for leaked in ("data/elea_chrome_profile", "data/elea_session_cookies.json", ".env", "logs/app.log",
                   "banque/__pycache__", ".git", "core"):
        assert not (target / leaked).exists(), leaked
    assert "sk-ne-jamais-copier" not in out.getvalue()
    # Permissions
    for name in ("data", "scans", "evaluations", "logs"):
        assert stat.S_IMODE((target / name).stat().st_mode) == 0o700, name
    assert stat.S_IMODE((target / "evaluations/ds1").stat().st_mode) == 0o700
    assert len(plan.copies) == 4 and not plan.conflicts


def test_import_merges_only_known_config_keys(tmp_path: Path, _isolated: Path) -> None:
    old = _old_repo(tmp_path)
    migrate.run_migration(old, tmp_path / "ws", out=io.StringIO())

    saved = json.loads(_isolated.read_text(encoding="utf-8"))
    assert "workspace" not in saved, "workspace ne doit jamais pointer vers l'ancien dépôt"
    assert saved["paths"] == {"courses_dir": str(old / "cours")}  # relatif -> absolu, logs_dir ignoré
    assert saved["ai"] == {"ollama_ocr_model": "deepseek-ocr"}  # clé inconnue (api_key) ignorée
    assert saved["integrations"]["elea_url"].endswith("id=42")
    assert "ui" not in saved and "inconnu" not in saved
    assert stat.S_IMODE(_isolated.stat().st_mode) == 0o600
    assert config.ollama_ocr_model() == "deepseek-ocr"


def test_dry_run_writes_nothing(tmp_path: Path, _isolated: Path) -> None:
    old = _old_repo(tmp_path)
    target = tmp_path / "ws"
    out = io.StringIO()
    plan = migrate.run_migration(old, target, dry_run=True, out=out)
    assert not target.exists()
    assert not _isolated.exists()
    text = out.getvalue()
    assert "rien n'a été écrit" in text
    assert "data/2nde1.csv" in text
    assert "elea_chrome_profile" not in text
    assert len(plan.copies) == 4


def test_non_empty_target_requires_merge_and_never_overwrites(tmp_path: Path, _isolated: Path) -> None:
    old = _old_repo(tmp_path)
    target = tmp_path / "ws"
    (target / "data").mkdir(parents=True)
    (target / "data/2nde1.csv").write_text("version locale\n", encoding="utf-8")
    (target / "banque").mkdir()  # dossier vide : ne rend pas la cible « non vide »

    with pytest.raises(migrate.MigrationError, match="--merge"):
        migrate.run_migration(old, target, out=io.StringIO())
    assert not (target / "scans").exists()

    plan = migrate.run_migration(old, target, merge=True, out=io.StringIO())
    assert (target / "data/2nde1.csv").read_text(encoding="utf-8") == "version locale\n"
    assert target / "data/2nde1.csv" in plan.conflicts
    assert (target / "scans/copie1.png").is_file()


def test_refuses_overlapping_source_and_target(tmp_path: Path) -> None:
    old = _old_repo(tmp_path)
    with pytest.raises(migrate.MigrationError):
        migrate.build_plan(old, old)
    with pytest.raises(migrate.MigrationError):
        migrate.build_plan(old, old / "ws")
    with pytest.raises(migrate.MigrationError):
        migrate.build_plan(old / "src", tmp_path)


def test_refuses_non_qcm_folder_and_missing_source(tmp_path: Path) -> None:
    (tmp_path / "vide").mkdir()
    with pytest.raises(migrate.MigrationError):
        migrate.build_plan(tmp_path / "vide", tmp_path / "ws")
    with pytest.raises(migrate.MigrationError):
        migrate.build_plan(tmp_path / "absent", tmp_path / "ws")


def test_symlinks_are_not_followed(tmp_path: Path) -> None:
    old = _old_repo(tmp_path)
    secret = tmp_path / "hors-depot.txt"
    secret.write_text("hors", encoding="utf-8")
    os.symlink(secret, old / "data" / "lien.txt")
    plan = migrate.build_plan(old, tmp_path / "ws")
    assert all(src.name != "lien.txt" for src, _dst in plan.copies)


def test_main_cli_return_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old = _old_repo(tmp_path)
    assert migrate.main([str(old), "--target", str(tmp_path / "ws"), "--dry-run"]) == 0
    assert not (tmp_path / "ws").exists()
    assert migrate.main([str(tmp_path / "absent"), "--target", str(tmp_path / "ws")]) == 1
    assert "Migration impossible" in capsys.readouterr().err
