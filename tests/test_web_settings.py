"""Tests de l'écran Paramètres, diagnostic environnement, tests de connexion et polices locales."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi.testclient import TestClient

from web.app import create_app
from web.services import settings_service


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings_service.config, "albert_api_key", lambda: "sk-fake-secret-never-leak")
    token = "test-settings-token"
    app = create_app(
        base_dir=tmp_path,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
        config_dir=tmp_path / "cfg",
    )
    client = TestClient(app)
    headers = {"X-AMC-Token": token}
    return {"client": client, "headers": headers, "app": app, "cfg": tmp_path / "cfg"}


def test_settings_requires_token(env) -> None:
    client = env["client"]
    assert client.get("/parametres").status_code == 403
    assert client.get("/api/parametres/diagnostic").status_code == 403
    assert client.post("/api/parametres/tester/ollama").status_code == 403


def test_settings_page_strict_csp_and_no_secrets(env) -> None:
    resp = env["client"].get("/parametres", headers=env["headers"])
    assert resp.status_code == 200
    html = resp.text
    # Zéro CDN, zéro style/script inline, zéro fuite de secret
    assert "http://" not in html or "localhost" in html or "127.0.0.1" in html
    assert "sk-fake-secret-never-leak" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert "rail__svg" in html


def test_diagnostic_endpoint_returns_tools_libs_and_no_secret(env) -> None:
    resp = env["client"].get("/api/parametres/diagnostic", headers=env["headers"])
    assert resp.status_code == 200
    assert "sk-fake-secret-never-leak" not in resp.text
    body = resp.json()
    assert "diagnostic" in body and "connections" in body
    tool_ids = {t["id"] for t in body["diagnostic"]["system_tools"]}
    assert "pdflatex" in tool_ids
    lib_ids = {lib["id"] for lib in body["diagnostic"]["python_libs"]}
    assert "pymupdf" in lib_ids


def test_connection_test_ollama_mocked(env, monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_payload = json.dumps({"models": [{"name": "glm-ocr:latest"}, {"name": "qwen2.5vl:3b"}]}).encode()
    monkeypatch.setattr(settings_service.urllib.request, "urlopen", lambda req, timeout=4.0: _FakeResp(fake_payload))

    resp = env["client"].post("/api/parametres/tester/ollama", headers=env["headers"])
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert "glm-ocr:latest" in data["models"]


def test_connection_test_albert_blocked_when_remote_locked(env) -> None:
    client, headers = env["client"], env["headers"]
    r_cut = client.post("/api/confidentialite/couper-distant", headers=headers)
    assert r_cut.status_code == 200

    resp = client.post("/api/parametres/tester/albert", headers=headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["blocked"] is True
    assert "sk-fake-secret-never-leak" not in resp.text


def test_connection_test_unknown_provider_rejected(env) -> None:
    resp = env["client"].post("/api/parametres/tester/inconnu", headers=env["headers"])
    assert resp.status_code == 400


def test_vendored_fonts_are_served_locally(env) -> None:
    for font in ("inter-latin.woff2", "jetbrains-mono-latin.woff2"):
        r = env["client"].get(f"/static/fonts/{font}", headers=env["headers"])
        assert r.status_code == 200
        assert len(r.content) > 10_000


# --------------------------------------------------------------------------- lot 6a.2 : connecteur OpenAI-compatible

USER_KEY = "mk-web-user-secret-7a7a9b9b"


def _profile(body: dict, pid: str) -> dict:
    return next(p for p in body["profiles"] if p["id"] == pid)


def test_llm_endpoints_require_token(env) -> None:
    client = env["client"]
    assert client.get("/api/parametres/ia").status_code == 403
    assert client.put("/api/parametres/ia/cle/mistral", json={"value": USER_KEY}).status_code == 403
    assert client.delete("/api/parametres/ia/cle/mistral").status_code == 403
    assert client.post("/api/parametres/ia/profil", json={"provider": "ollama"}).status_code == 403


def test_llm_overview_default_no_ai(env) -> None:
    resp = env["client"].get("/api/parametres/ia", headers=env["headers"])
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["ai_available"] is False
    assert body["active"]["provider"] == ""
    ids = [p["id"] for p in body["profiles"]]
    assert ids == ["ollama", "lmstudio", "albert", "mistral", "openai", "custom"]
    badges = {p["id"]: p["badge"] for p in body["profiles"]}
    assert badges == {
        "ollama": "🟢",
        "lmstudio": "🟢",
        "albert": "🟡",
        "mistral": "🟠",
        "openai": "🔴",
        "custom": "🔴",
    }
    # La clé Albert historique (.env) est détectée mais seulement sous forme masquée.
    albert = _profile(body, "albert")
    assert albert["has_key"] is True and albert["key_masked"] == "••••leak"
    assert "sk-fake-secret-never-leak" not in resp.text


def test_store_and_delete_key_only_masked(env) -> None:
    client, headers, cfg = env["client"], env["headers"], env["cfg"]
    resp = client.put("/api/parametres/ia/cle/mistral", json={"value": USER_KEY}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["key_masked"] == "••••9b9b"
    assert USER_KEY not in resp.text
    assert (cfg / "secrets.env").is_file()

    overview = client.get("/api/parametres/ia", headers=headers)
    assert USER_KEY not in overview.text
    mistral = _profile(overview.json(), "mistral")
    assert mistral["has_key"] is True and mistral["key_masked"] == "••••9b9b"

    page = client.get("/parametres", headers=headers)
    assert page.status_code == 200
    assert USER_KEY not in page.text
    assert "••••9b9b" in page.text

    resp = client.delete("/api/parametres/ia/cle/mistral", headers=headers)
    assert resp.status_code == 200 and resp.json()["removed"] is True
    overview = client.get("/api/parametres/ia", headers=headers)
    assert _profile(overview.json(), "mistral")["has_key"] is False


def test_store_key_rejects_invalid_without_echo(env) -> None:
    client, headers = env["client"], env["headers"]
    bad = "line1-secret\nline2-secret"
    resp = client.put("/api/parametres/ia/cle/mistral", json={"value": bad}, headers=headers)
    assert resp.status_code == 400
    assert "line1-secret" not in resp.text
    resp = client.put("/api/parametres/ia/cle/inconnu", json={"value": USER_KEY}, headers=headers)
    assert resp.status_code == 400


def test_offshore_profile_requires_acknowledgement(env) -> None:
    client, headers = env["client"], env["headers"]
    resp = client.post("/api/parametres/ia/profil", json={"provider": "openai"}, headers=headers)
    assert resp.status_code == 400
    assert "avertissement" in resp.json()["detail"].lower()

    payload = {"provider": "custom", "base_url": "https://llm.exemple.org/v1", "acknowledge_offshore": True}
    resp = client.post("/api/parametres/ia/profil", json=payload, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["active"]["provider"] == "custom"

    payload["base_url"] = "http://llm.exemple.org/v1"  # HTTP en clair hors localhost refusé
    resp = client.post("/api/parametres/ia/profil", json=payload, headers=headers)
    assert resp.status_code == 400


def test_activate_local_profile_and_disable(env) -> None:
    client, headers = env["client"], env["headers"]
    payload = {"provider": "ollama", "model": "qwen2.5"}
    resp = client.post("/api/parametres/ia/profil", json=payload, headers=headers)
    assert resp.status_code == 200 and resp.json()["ai_available"] is True
    page = client.get("/parametres", headers=headers)
    assert "IA active : ollama" in page.text
    resp = client.post("/api/parametres/ia/profil", json={"provider": ""}, headers=headers)
    assert resp.status_code == 200 and resp.json()["ai_available"] is False


def test_settings_page_shows_rgpd_badges_with_strict_csp(env) -> None:
    html = env["client"].get("/parametres", headers=env["headers"]).text
    for label in ("🟢 Local", "🟡 Hébergement public FR", "🟠 Cloud UE", "🔴 Hors UE"):
        assert label in html
    assert "tier-pill--eu" in html and "rgpd-warning--hors-ue" in html
    assert 'x-data="llmProfile"' in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)  # aucun gestionnaire inline


def test_connection_test_openai_compat_mocked(env) -> None:
    client, headers, app = env["client"], env["headers"], env["app"]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "mistral-small-latest"}]})

    app.state.llm_transport = httpx.MockTransport(handler)
    # Sans clé : aucun appel réseau.
    resp = client.post("/api/parametres/tester/mistral", headers=headers)
    assert resp.status_code == 200 and resp.json()["ok"] is False
    assert seen == []

    client.put("/api/parametres/ia/cle/mistral", json={"value": USER_KEY}, headers=headers)
    resp = client.post("/api/parametres/tester/mistral", headers=headers)
    data = resp.json()
    assert data["ok"] is True and data["models"] == ["mistral-small-latest"]
    assert USER_KEY not in resp.text
    assert str(seen[0].url) == "https://api.mistral.ai/v1/models"
    assert seen[0].headers["Authorization"] == f"Bearer {USER_KEY}"
    # L'appel distant est journalisé dans le tableau de bord de confidentialité.
    journal = client.get("/api/confidentialite/etat", headers=headers).json()["journal"]
    assert any(entry["fournisseur"] == "mistral" for entry in journal)


def test_connection_test_remote_profiles_blocked_when_locked(env) -> None:
    client, headers, app = env["client"], env["headers"], env["app"]
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": []})

    app.state.llm_transport = httpx.MockTransport(handler)
    client.put("/api/parametres/ia/cle/mistral", json={"value": USER_KEY}, headers=headers)
    client.post("/api/confidentialite/couper-distant", headers=headers)
    for provider in ("mistral", "openai", "custom"):
        data = client.post(f"/api/parametres/tester/{provider}", headers=headers).json()
        assert data["blocked"] is True and data["ok"] is False
    # Un profil local reste testable.
    data = client.post("/api/parametres/tester/lmstudio", headers=headers).json()
    assert data["blocked"] is False and data["ok"] is True
    assert [str(c.url) for c in calls] == ["http://localhost:1234/v1/models"]


# --------------------------------------------------------------------------- dossiers & intégrations, apparence

ELEA_URL = "https://elea.ac-exemple.fr/course/view.php?id=42"


@pytest.fixture
def cfg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Application isolée : config.json utilisateur et HOME temporaires (aucun fichier réel lu)."""
    from core import config

    for var in [*config.ENV_OVERRIDES, "AMC_CONFIG", "AMC_DOTENV"]:
        monkeypatch.delenv(var, raising=False)
    user_cfg = tmp_path / "xdg" / "qcm-studio" / "config.json"
    monkeypatch.setenv("AMC_CONFIG", str(user_cfg))
    monkeypatch.setenv("AMC_DOTENV", str(tmp_path / "absent.env"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    config.reload_config()
    workspace = tmp_path / "ws"
    (workspace / "banque" / "2nde").mkdir(parents=True)
    token = "test-config-token"
    app = create_app(
        base_dir=workspace,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
        config_dir=tmp_path / "cfg",
    )
    yield {
        "client": TestClient(app),
        "headers": {"X-AMC-Token": token},
        "user_cfg": user_cfg,
        "workspace": workspace,
        "home": home,
        "tmp": tmp_path,
    }
    monkeypatch.delenv("AMC_CONFIG", raising=False)
    config.reload_config()


def test_configuration_endpoints_require_token(cfg_env) -> None:
    client = cfg_env["client"]
    assert client.get("/api/parametres/configuration").status_code == 403
    assert client.post("/api/parametres/configuration", json={"theme": "dark"}).status_code == 403
    assert not cfg_env["user_cfg"].exists()


def test_configuration_get_defaults_and_suggestion(cfg_env) -> None:
    client, headers, ws = cfg_env["client"], cfg_env["headers"], cfg_env["workspace"]
    resp = client.get("/api/parametres/configuration", headers=headers)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["workspace"] == str(ws)
    assert body["courses_dir"] == "" and body["elea_url"] == "" and body["official_bo_pdf"] == ""
    assert body["theme"] == "light" and body["density"] == "comfortable" and body["first_run_done"] is False
    assert body["courses_dir_suggestion"] == str(ws / "cours")

    documents = cfg_env["home"] / "Documents" / "Cours"
    documents.mkdir(parents=True)
    body = client.get("/api/parametres/configuration", headers=headers).json()
    assert body["courses_dir_suggestion"] == str(documents)


def test_configuration_post_saves_whitelisted_values(cfg_env) -> None:
    client, headers, user_cfg = cfg_env["client"], cfg_env["headers"], cfg_env["user_cfg"]
    courses = cfg_env["tmp"] / "mes-cours"
    courses.mkdir()
    payload = {"courses_dir": str(courses), "official_bo_pdf": "", "elea_url": ELEA_URL}
    resp = client.post("/api/parametres/configuration", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["courses_dir"] == str(courses) and body["courses_dir_effective"] == str(courses)
    assert body["elea_url"] == ELEA_URL and body["warnings"] == []

    assert stat.S_IMODE(os.stat(user_cfg).st_mode) == 0o600
    saved = json.loads(user_cfg.read_text(encoding="utf-8"))
    assert saved == {
        "integrations": {"elea_url": ELEA_URL},
        "paths": {"courses_dir": str(courses), "official_bo_pdf": ""},
    }
    # Champ hors schéma (workspace) : jamais écrit
    resp = client.post(
        "/api/parametres/configuration", json={"workspace": "/tmp/ailleurs", "theme": "dark"}, headers=headers
    )
    assert resp.status_code == 200
    assert "workspace" not in json.loads(user_cfg.read_text(encoding="utf-8"))

    # Dossier inexistant : accepté avec avertissement
    resp = client.post("/api/parametres/configuration", json={"courses_dir": "~/plus-tard"}, headers=headers)
    assert resp.status_code == 200 and resp.json()["warnings"]


@pytest.mark.parametrize(
    "payload",
    [
        {"elea_url": "https://elea.ac-exemple.fr/autre/page"},
        {"elea_url": "ftp://elea.ac-exemple.fr/course/view.php?id=1"},
        {"theme": "fuchsia"},
        {"density": "xxl"},
        {"official_bo_pdf": "/tmp/bo.docx"},
        {"courses_dir": "a\nb"},
        {},
    ],
)
def test_configuration_post_rejects_invalid_values(cfg_env, payload: dict) -> None:
    resp = cfg_env["client"].post("/api/parametres/configuration", json=payload, headers=cfg_env["headers"])
    assert resp.status_code == 400
    assert not cfg_env["user_cfg"].exists()


def test_appearance_applied_server_side_and_first_run_banner(cfg_env) -> None:
    client, headers = cfg_env["client"], cfg_env["headers"]
    html = client.get("/parametres", headers=headers).text
    assert 'data-theme="light"' in html and 'data-density="confort"' in html
    assert 'data-ui-server="1"' in html
    assert "Bienvenue dans QCM Studio" in html and 'x-data="firstRunBanner"' in html
    assert "Dossiers &amp; intégrations" in html and 'x-data="userConfig"' in html
    assert str(cfg_env["workspace"]) in html

    for payload in ({"theme": "dark"}, {"density": "confort"}, {"density": "compact"}, {"first_run_done": True}):
        assert client.post("/api/parametres/configuration", json=payload, headers=headers).status_code == 200
    html = client.get("/parametres", headers=headers).text
    assert 'data-theme="dark"' in html and 'data-density="compact"' in html
    assert "Bienvenue dans QCM Studio" not in html
    body = client.get("/api/parametres/configuration", headers=headers).json()
    assert body["density"] == "compact" and body["first_run_done"] is True


def test_settings_page_with_config_card_keeps_strict_csp(cfg_env) -> None:
    html = cfg_env["client"].get("/parametres", headers=cfg_env["headers"]).text
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)


def test_diagnostic_detects_bank_in_separate_workspace(cfg_env) -> None:
    body = cfg_env["client"].get("/api/parametres/diagnostic", headers=cfg_env["headers"]).json()
    assert body["diagnostic"]["bank_present"] is True


def test_configuration_banque_dir_save_and_validation(cfg_env, tmp_path: Path) -> None:
    client, headers = cfg_env["client"], cfg_env["headers"]
    cloud = tmp_path / "Nuage" / "Banque"
    cloud.mkdir(parents=True)

    resp = client.post(
        "/api/parametres/configuration",
        json={"banque_dir": str(cloud)},
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["banque_dir"] == str(cloud)
    assert data["warnings"] == []

    # Un fichier à la place d'un dossier est rejeté
    f = tmp_path / "not_a_dir.txt"
    f.write_text("x", encoding="utf-8")
    bad = client.post("/api/parametres/configuration", json={"banque_dir": str(f)}, headers=headers)
    assert bad.status_code == 400

