#!/usr/bin/env python3
"""Tests unitaires P2 : configuration externalisée (core/config.py) et logging structuré (core/logging_config.py)."""

import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import ai_cli, config, logging_config
from core.short_answer_grader import resolve_ai_model


@pytest.fixture(autouse=True)
def _isolated_config_and_logging(monkeypatch, tmp_path):
    """Isole chaque test des variables d'environnement locales et du config.json éventuel."""
    for env_var in list(config.ENV_OVERRIDES.keys()) + ["AMC_CONFIG", "AMC_LOG_LEVEL"]:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("AMC_CONFIG", str(tmp_path / "nonexistent_config.json"))
    config.reload_config()

    yield

    # Nettoyage des handlers AMC Studio ajoutés pendant le test
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, logging_config._HANDLER_MARKER, False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
    config.reload_config()


# ---------------------------------------------------------------------------
# 1. Valeurs par défaut & intégrité de config.example.json / .gitignore
# ---------------------------------------------------------------------------
def test_config_defaults_without_file():
    assert config.loaded_from() is None
    assert config.ollama_host() == "http://localhost:11434"
    assert config.ollama_ocr_model() == "glm-ocr"
    assert config.ollama_vision_model() == "qwen2.5vl:3b"
    assert config.agy_vision_model() == "gemini-3.8-flash-high"
    assert config.agy_generation_model() == "claude-sonnet-5-5-medium"
    assert config.agy_model("claude_opus") == "claude-opus-5-5-medium"
    assert config.agy_model("gemini_carbon") == "gemini-4-carbon-medium"
    assert config.official_bo_pdf() == ""
    # Plus de chemin personnel en dur : défaut = <espace de travail>/cours
    assert os.path.isabs(config.courses_dir())
    assert "Twake" not in config.courses_dir()
    workspace = os.fspath(config.resolve_paths().workspace)
    assert config.courses_dir() == os.path.join(workspace, "cours")
    assert config.path("paths", "logs_dir") == os.path.normpath(os.path.join(workspace, "logs"))


def test_config_example_json_is_valid_and_matches_defaults():
    example_path = os.path.join(config.PROJECT_ROOT, "config.example.json")
    assert os.path.exists(example_path)
    with open(example_path, encoding="utf-8") as f:
        data = json.load(f)
    assert isinstance(data, dict)
    for section, defaults in config.DEFAULTS.items():
        assert section in data
        for key in defaults:
            assert key in data[section]


def test_gitignore_ignores_config_json_and_logs():
    gitignore_path = os.path.join(config.PROJECT_ROOT, ".gitignore")
    with open(gitignore_path, encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]
    assert any(line in ("/config.json", "config.json") for line in lines)
    assert "logs/" in lines
    assert "config.example.json" not in lines
    assert "/config.example.json" not in lines


# ---------------------------------------------------------------------------
# 2. Chargement depuis config.json (deep merge + gestion d'erreurs)
# ---------------------------------------------------------------------------
def test_config_loads_and_deep_merges_json(monkeypatch, tmp_path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "_comment": "ignored",
                "paths": {
                    "courses_dir": str(tmp_path / "mes_cours"),
                    "official_bo_pdf": str(tmp_path / "bo.pdf"),
                },
                "ai": {
                    "ollama_ocr_model": "deepseek-ocr",
                    "agy_models": {
                        "claude_opus": "claude-opus-custom",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AMC_CONFIG", str(cfg_file))
    config.reload_config()

    assert config.loaded_from() == str(cfg_file)
    assert "_comment" not in config.get_config()
    assert config.courses_dir() == str(tmp_path / "mes_cours")
    assert config.official_bo_pdf() == str(tmp_path / "bo.pdf")
    assert config.ollama_ocr_model() == "deepseek-ocr"
    # Deep merge : les clés non surchargées conservent leur valeur par défaut
    assert config.ollama_vision_model() == "qwen2.5vl:3b"
    assert config.agy_model("claude_opus") == "claude-opus-custom"
    assert config.agy_model("gemini_flash") == "gemini-3.8-flash-high"


def test_config_invalid_json_falls_back_to_defaults(monkeypatch, tmp_path, caplog):
    bad_file = tmp_path / "bad_config.json"
    bad_file.write_text("{invalid json", encoding="utf-8")
    monkeypatch.setenv("AMC_CONFIG", str(bad_file))

    with caplog.at_level(logging.ERROR, logger="core.config"):
        config.reload_config()

    assert config.loaded_from() is None
    assert config.ollama_ocr_model() == "glm-ocr"
    assert any("ignorée" in rec.message for rec in caplog.records)


def test_config_non_dict_json_falls_back_to_defaults(monkeypatch, tmp_path, caplog):
    list_file = tmp_path / "list_config.json"
    list_file.write_text('["not", "a", "dict"]', encoding="utf-8")
    monkeypatch.setenv("AMC_CONFIG", str(list_file))

    with caplog.at_level(logging.ERROR, logger="core.config"):
        config.reload_config()

    assert config.loaded_from() is None
    assert config.ollama_host() == "http://localhost:11434"


# ---------------------------------------------------------------------------
# 3. Surcharge par variables d'environnement (priorité maximale)
# ---------------------------------------------------------------------------
def test_env_overrides_take_precedence_over_json(monkeypatch, tmp_path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "paths": {"claude_cli": "/from/json/claude"},
                "ai": {
                    "ollama_host": "http://json-host:11434",
                    "ollama_ocr_model": "json-ocr",
                    "agy_vision_model": "json-vision",
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AMC_CONFIG", str(cfg_file))
    monkeypatch.setenv("OLLAMA_HOST", "http://env-host:11434")
    monkeypatch.setenv("AMC_OLLAMA_OCR_MODEL", "env-ocr")
    monkeypatch.setenv("AMC_OLLAMA_VISION_MODEL", "env-vlm")
    monkeypatch.setenv("AMC_AGY_VISION_MODEL", "env-vision")
    monkeypatch.setenv("AMC_AGY_GENERATION_MODEL", "env-gen")
    monkeypatch.setenv("AMC_CLAUDE_CLI", "/from/env/claude")
    monkeypatch.setenv("AMC_AGY_CLI", "/from/env/agy")
    config.reload_config()

    assert config.ollama_host() == "http://env-host:11434"
    assert config.ollama_ocr_model() == "env-ocr"
    assert config.ollama_vision_model() == "env-vlm"
    assert config.agy_vision_model() == "env-vision"
    assert config.agy_generation_model() == "env-gen"
    assert ai_cli.get_claude_cli_path() == "/from/env/claude"
    assert ai_cli.get_agy_cli_path() == "/from/env/agy"
    assert resolve_ai_model("ollama") == "env-vlm"
    assert resolve_ai_model("auto") == "env-vision"
    assert resolve_ai_model("auto", "explicit-model") == "explicit-model"


# ---------------------------------------------------------------------------
# 3 bis. Configuration utilisateur : save_user_config, mode historique, cours dynamiques
# ---------------------------------------------------------------------------
def _fake_studio(tmp_path, *, legacy):
    from core.paths import StudioPaths

    app = tmp_path / "depot"
    app.mkdir(exist_ok=True)
    return StudioPaths(
        app=app,
        workspace=app if legacy else tmp_path / "ws",
        config_dir=tmp_path / "xdg" / "qcm-studio",
        cache_dir=tmp_path / "cache",
        legacy=legacy,
    )


def test_defaults_include_integrations_and_ui():
    assert config.DEFAULTS["integrations"] == {
        "elea_url": "",
        "webdav_url": "",
        "webdav_username": "",
        "webdav_levels": "",
        "webdav_subjects": "",
    }
    assert config.DEFAULTS["ui"] == {"theme": "light", "density": "comfortable", "first_run_done": False}
    assert config.elea_url() == ""
    assert config.ui_preferences() == {"theme": "light", "density": "comfortable", "first_run_done": False}


def test_config_example_mentions_keyring_not_dotenv_for_api_keys():
    with open(os.path.join(config.PROJECT_ROOT, "config.example.json"), encoding="utf-8") as f:
        data = json.load(f)
    assert "trousseau" in data["_comment"] and "/parametres" in data["_comment"]
    assert "doit rester dans .env" not in data["_comment"]
    assert data["integrations"] == {
        "elea_url": "",
        "webdav_url": "",
        "webdav_username": "",
        "webdav_levels": "",
        "webdav_subjects": "",
    }
    assert data["ui"] == {"theme": "light", "density": "comfortable", "first_run_done": False}


def test_save_user_config_whitelist_permissions_and_reload(monkeypatch, tmp_path):
    studio = _fake_studio(tmp_path, legacy=False)
    monkeypatch.setattr(config, "resolve_paths", lambda: studio)
    monkeypatch.delenv("AMC_CONFIG", raising=False)
    config.reload_config()

    saved = config.save_user_config(
        {
            "paths": {"courses_dir": str(tmp_path / "cours"), "claude_cli": "/bin/evil"},
            "ui": {"theme": "dark"},
            "ai": {"ollama_host": "http://ailleurs:1"},
            "ui.first_run_done": True,
        }
    )
    target = studio.config_dir / "config.json"
    assert saved == {"paths.courses_dir": str(tmp_path / "cours"), "ui.theme": "dark", "ui.first_run_done": True}
    assert os.stat(target).st_mode & 0o777 == 0o600
    assert os.stat(studio.config_dir).st_mode & 0o777 == 0o700
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data == {"paths": {"courses_dir": str(tmp_path / "cours")}, "ui": {"first_run_done": True, "theme": "dark"}}
    # Rechargé immédiatement, clés hors liste blanche ignorées
    assert config.courses_dir() == str(tmp_path / "cours")
    assert config.ui_preferences()["theme"] == "dark"
    assert config.ollama_host() == "http://localhost:11434"
    assert not [p for p in os.listdir(studio.config_dir) if p.endswith(".tmp")]

    # Fusion : les autres clés (dont workspace écrit par install.sh) sont conservées
    data["workspace"] = str(tmp_path / "ws")
    target.write_text(json.dumps(data), encoding="utf-8")
    config.save_user_config({"integrations": {"elea_url": "https://elea.exemple.fr/course/view.php?id=1"}})
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["workspace"] == str(tmp_path / "ws")
    assert data["ui"]["theme"] == "dark"
    assert config.elea_url().endswith("id=1")


def test_save_user_config_honours_amc_config_and_rejects_invalid(monkeypatch, tmp_path):
    cfg_file = tmp_path / "perso.json"
    monkeypatch.setenv("AMC_CONFIG", str(cfg_file))
    config.save_user_config({"ui.density": "compact"})
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == {"ui": {"density": "compact"}}
    assert os.stat(cfg_file).st_mode & 0o777 == 0o600

    with pytest.raises(ValueError):
        config.save_user_config({"ui": {"theme": "fuchsia"}})
    with pytest.raises(ValueError):
        config.save_user_config({"ui": {"first_run_done": "oui"}})
    with pytest.raises(ValueError):
        config.save_user_config({"paths": {"courses_dir": "a\nb"}})

    cfg_file.write_text("{corrompu", encoding="utf-8")
    with pytest.raises(ValueError):
        config.save_user_config({"ui.theme": "dark"})
    assert cfg_file.read_text(encoding="utf-8") == "{corrompu"  # jamais écrasé


def test_legacy_mode_applies_ui_keys_and_warns_about_ignored_keys(monkeypatch, tmp_path, caplog):
    studio = _fake_studio(tmp_path, legacy=True)
    monkeypatch.setattr(config, "resolve_paths", lambda: studio)
    monkeypatch.delenv("AMC_CONFIG", raising=False)
    project_cfg = studio.app / "config.json"
    project_cfg.write_text(json.dumps({"ai": {"ollama_ocr_model": "projet-ocr"}}), encoding="utf-8")
    monkeypatch.setattr(config, "DEFAULT_CONFIG_FILE", str(project_cfg))
    monkeypatch.setattr(config, "DEFAULT_DOTENV_FILE", str(tmp_path / "absent.env"))
    studio.config_dir.mkdir(parents=True)
    (studio.config_dir / "config.json").write_text(
        json.dumps(
            {
                "workspace": str(studio.app),
                "ui": {"theme": "dark"},
                "ai": {"ollama_ocr_model": "ignoree"},
            }
        ),
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="core.config"):
        config.reload_config()

    assert config.loaded_from() == str(project_cfg)
    assert config.ollama_ocr_model() == "projet-ocr"  # clé hors liste blanche : ignorée
    assert config.ui_preferences()["theme"] == "dark"  # préférence UI : appliquée
    messages = " ".join(rec.getMessage() for rec in caplog.records)
    assert "Mode historique" in messages and "ai.ollama_ocr_model" in messages

    # save_user_config n'écrit jamais dans le config.json du dépôt
    before = project_cfg.read_text(encoding="utf-8")
    config.save_user_config({"ui.theme": "light"})
    assert project_cfg.read_text(encoding="utf-8") == before
    assert config.ui_preferences()["theme"] == "light"


def test_ai_service_courses_dir_is_dynamic(monkeypatch, tmp_path):
    from core import ai_service

    first, second = tmp_path / "cours1", tmp_path / "cours2"
    (second / "NSI-2025").mkdir(parents=True)
    (second / "NSI-2025" / "cours_listes.tex").write_text("% cours", encoding="utf-8")
    monkeypatch.setenv("AMC_CONFIG", str(tmp_path / "dyn.json"))
    config.save_user_config({"paths": {"courses_dir": str(first)}})
    assert ai_service.get_courses_dir() == str(first)
    assert ai_service.find_twake_courses(subject="nsi") == []

    config.save_user_config({"paths": {"courses_dir": str(second)}})
    assert ai_service.get_courses_dir() == str(second)
    found = ai_service.find_twake_courses(subject="nsi", topic="listes")
    assert [path for _label, path, _score in found] == [str(second / "NSI-2025" / "cours_listes.tex")]
    assert hasattr(ai_service, "TWAKE_BASE_PATH")  # alias de compatibilité conservé


# ---------------------------------------------------------------------------
# 4. Journalisation structurée (core/logging_config.py)
# ---------------------------------------------------------------------------
def test_setup_logging_creates_rotating_file_and_logs(tmp_path):
    log_dir = tmp_path / "my_logs"
    root = logging_config.setup_logging(log_dir=str(log_dir), level=logging.INFO, force=True)

    amc_handlers = [h for h in root.handlers if getattr(h, logging_config._HANDLER_MARKER, False)]
    assert len(amc_handlers) == 2
    assert any(isinstance(h, RotatingFileHandler) for h in amc_handlers)
    assert any(type(h) is logging.StreamHandler for h in amc_handlers)

    test_logger = logging_config.get_logger("amc.test.p2")
    test_logger.info("Message de test structuré P2")
    for h in amc_handlers:
        h.flush()

    log_file = log_dir / logging_config.DEFAULT_LOG_FILENAME
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "[INFO] amc.test.p2: Message de test structuré P2" in content


def test_setup_logging_is_idempotent(tmp_path):
    log_dir = tmp_path / "logs_idempotent"
    logging_config.setup_logging(log_dir=str(log_dir), force=True)
    root = logging_config.setup_logging(log_dir=str(log_dir), force=False)

    amc_handlers = [h for h in root.handlers if getattr(h, logging_config._HANDLER_MARKER, False)]
    assert len(amc_handlers) == 2


def test_setup_logging_uses_config_logs_dir_and_env_level(monkeypatch, tmp_path):
    custom_logs = tmp_path / "env_logs"
    monkeypatch.setenv("AMC_LOGS_DIR", str(custom_logs))
    monkeypatch.setenv("AMC_LOG_LEVEL", "DEBUG")
    config.reload_config()

    root = logging_config.setup_logging(force=True)
    assert root.level == logging.DEBUG
    assert logging_config.get_log_file_path() == str(custom_logs / logging_config.DEFAULT_LOG_FILENAME)

    logging_config.get_logger("amc.test.debug").debug("Trace debug active")
    for h in root.handlers:
        if getattr(h, logging_config._HANDLER_MARKER, False):
            h.flush()

    log_file = custom_logs / logging_config.DEFAULT_LOG_FILENAME
    assert log_file.exists()
    assert "Trace debug active" in log_file.read_text(encoding="utf-8")
