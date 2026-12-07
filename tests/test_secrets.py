# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests de core/secrets.py : trousseau simulé, repli secrets.env 0600, permissions, masquage."""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from core import secrets

posix_only = pytest.mark.skipif(os.name != "posix", reason="permissions POSIX")


class FakeKeyring:
    """Module keyring simulé (dict en mémoire)."""

    def __init__(self, fail_set: bool = False) -> None:
        self.store: dict[tuple[str, str], str] = {}
        self.fail_set = fail_set

    def get_password(self, service: str, name: str) -> str | None:
        return self.store.get((service, name))

    def set_password(self, service: str, name: str, value: str) -> None:
        if self.fail_set:
            raise RuntimeError("trousseau verrouillé")
        self.store[(service, name)] = value

    def delete_password(self, service: str, name: str) -> None:
        self.store.pop((service, name), None)


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    return tmp_path / "config"


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> FakeKeyring:
    kr = FakeKeyring()
    monkeypatch.setenv(secrets.BACKEND_ENV_VAR, "auto")
    monkeypatch.setattr(secrets, "_load_keyring", lambda: kr)
    return kr


# --------------------------------------------------------------------------- masquage


def test_mask_secret_shows_only_last_four() -> None:
    assert secrets.mask_secret("sk-0123456789abcd") == "••••abcd"
    assert secrets.mask_secret("  sk-0123456789abcd  ") == "••••abcd"


def test_mask_secret_short_and_empty() -> None:
    assert secrets.mask_secret("") == ""
    assert secrets.mask_secret(None) == ""
    assert secrets.mask_secret("abc") == "••••"
    assert "abc" not in secrets.mask_secret("abcdefgh")


# --------------------------------------------------------------------------- keyring simulé


def test_keyring_roundtrip(fake_keyring: FakeKeyring, cfg: Path) -> None:
    assert secrets.active_backend() == secrets.BACKEND_KEYRING
    assert secrets.set_secret("mistral", "mk-secret-value-1234", config_dir=cfg) == secrets.BACKEND_KEYRING
    assert fake_keyring.store[(secrets.SERVICE_NAME, "mistral")] == "mk-secret-value-1234"
    assert secrets.get_secret("mistral", config_dir=cfg) == "mk-secret-value-1234"
    # Rien n'est écrit sur disque quand le trousseau fonctionne.
    assert not secrets.secrets_file(cfg).exists()
    assert secrets.delete_secret("mistral", config_dir=cfg) is True
    assert secrets.get_secret("mistral", config_dir=cfg) is None
    assert secrets.delete_secret("mistral", config_dir=cfg) is False


@posix_only
def test_keyring_failure_falls_back_to_file(monkeypatch: pytest.MonkeyPatch, cfg: Path) -> None:
    kr = FakeKeyring(fail_set=True)
    monkeypatch.setenv(secrets.BACKEND_ENV_VAR, "auto")
    monkeypatch.setattr(secrets, "_load_keyring", lambda: kr)
    assert secrets.set_secret("albert", "alb-secret-0000wxyz", config_dir=cfg) == secrets.BACKEND_FILE
    assert secrets.get_secret("albert", config_dir=cfg) == "alb-secret-0000wxyz"
    assert stat.S_IMODE(secrets.secrets_file(cfg).stat().st_mode) == 0o600


def test_backend_env_forces_file(monkeypatch: pytest.MonkeyPatch, cfg: Path) -> None:
    kr = FakeKeyring()
    monkeypatch.setattr(secrets, "_load_keyring", lambda: kr)
    monkeypatch.setenv(secrets.BACKEND_ENV_VAR, "file")
    assert secrets.active_backend() == secrets.BACKEND_FILE
    secrets.set_secret("openai", "sk-forced-file-backend", config_dir=cfg)
    assert kr.store == {}


def test_missing_keyring_module_is_graceful(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)  # import keyring → ImportError
    assert secrets._load_keyring() is None


def test_fail_backend_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailBackend:
        priority = 0

    FailBackend.__module__ = "keyring.backends.fail"

    class FakeModule:
        @staticmethod
        def get_keyring():
            return FailBackend()

    monkeypatch.setitem(sys.modules, "keyring", FakeModule)
    assert secrets._load_keyring() is None


# --------------------------------------------------------------------------- repli fichier


@posix_only
def test_file_fallback_created_0600(cfg: Path) -> None:
    assert secrets.active_backend() == secrets.BACKEND_FILE  # conftest : backend fichier
    secrets.set_secret("mistral", "mk-file-secret-5678", config_dir=cfg)
    path = secrets.secrets_file(cfg)
    assert path == cfg / "secrets.env"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "MISTRAL_API_KEY=mk-file-secret-5678" in path.read_text(encoding="utf-8")
    assert secrets.get_secret("mistral", config_dir=cfg) == "mk-file-secret-5678"
    # Plusieurs fournisseurs cohabitent ; la suppression n'affecte que le bon.
    secrets.set_secret("albert", "alb-file-secret-9999", config_dir=cfg)
    assert secrets.delete_secret("mistral", config_dir=cfg) is True
    assert secrets.get_secret("mistral", config_dir=cfg) is None
    assert secrets.get_secret("albert", config_dir=cfg) == "alb-file-secret-9999"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(cfg.glob(".secrets-*"))  # aucun fichier temporaire résiduel


def test_get_secret_absent_returns_none(cfg: Path) -> None:
    assert secrets.get_secret("ollama", config_dir=cfg) is None


def test_default_config_dir_uses_resolve_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert secrets.secrets_file() == tmp_path / "xdg" / "qcm-studio" / "secrets.env"


@posix_only
def test_world_readable_file_is_rejected(cfg: Path) -> None:
    secrets.set_secret("openai", "sk-perm-test-abcd", config_dir=cfg)
    path = secrets.secrets_file(cfg)
    os.chmod(path, 0o644)
    with pytest.raises(secrets.InsecureSecretsFileError) as exc_info:
        secrets.get_secret("openai", config_dir=cfg)
    assert "sk-perm-test-abcd" not in str(exc_info.value)
    assert "0644" in str(exc_info.value)
    # L'écriture est également refusée (elle impose une relecture du fichier).
    with pytest.raises(secrets.InsecureSecretsFileError):
        secrets.set_secret("openai", "sk-other-value-0000", config_dir=cfg)


@posix_only
def test_group_readable_file_is_rejected(cfg: Path) -> None:
    cfg.mkdir(parents=True)
    path = secrets.secrets_file(cfg)
    path.write_text("ALBERT_API_KEY=x\n", encoding="utf-8")
    os.chmod(path, 0o640)
    with pytest.raises(secrets.InsecureSecretsFileError):
        secrets.get_secret("albert", config_dir=cfg)


@posix_only
def test_symlink_is_rejected(cfg: Path, tmp_path: Path) -> None:
    cfg.mkdir(parents=True)
    target = tmp_path / "ailleurs.env"
    target.write_text("ALBERT_API_KEY=x\n", encoding="utf-8")
    os.chmod(target, 0o600)
    secrets.secrets_file(cfg).symlink_to(target)
    with pytest.raises(secrets.InsecureSecretsFileError):
        secrets.get_secret("albert", config_dir=cfg)


@posix_only
def test_file_parsing_tolerates_comments_and_quotes(cfg: Path) -> None:
    cfg.mkdir(parents=True)
    path = secrets.secrets_file(cfg)
    path.write_text('# commentaire\n\nexport MISTRAL_API_KEY="mk-quoted-1234"\n', encoding="utf-8")
    os.chmod(path, 0o600)
    assert secrets.get_secret("mistral", config_dir=cfg) == "mk-quoted-1234"


# --------------------------------------------------------------------------- validation & logs


@pytest.mark.parametrize("bad", ["", "   ", "a\nb", "a\rb"])
def test_invalid_values_rejected(cfg: Path, bad: str) -> None:
    with pytest.raises(secrets.SecretsError):
        secrets.set_secret("openai", bad, config_dir=cfg)


@pytest.mark.parametrize("bad", ["", "../etc", "Mistral AI", "a" * 60, "x/y"])
def test_invalid_provider_rejected(cfg: Path, bad: str) -> None:
    with pytest.raises(secrets.SecretsError):
        secrets.get_secret(bad, config_dir=cfg)


def test_secret_never_logged(cfg: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG, logger="core.secrets"):
        secrets.set_secret("albert", "alb-never-in-logs-4242", config_dir=cfg)
        secrets.get_secret("albert", config_dir=cfg)
        secrets.delete_secret("albert", config_dir=cfg)
    assert "alb-never-in-logs-4242" not in caplog.text
