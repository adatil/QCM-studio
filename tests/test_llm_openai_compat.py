# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du connecteur OpenAI-compatible (httpx.MockTransport : aucun appel réseau réel)."""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest

from core import llm_openai_compat as llm
from core import secrets

API_KEY = "sk-test-connector-9876abcd"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _completion(text: str) -> dict:
    return {"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}]}


class Recorder:
    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    @property
    def last_json(self) -> dict:
        return json.loads(self.requests[-1].content)


def _client(handler, **kwargs) -> tuple[llm.OpenAICompatClient, Recorder]:
    rec = Recorder(handler)
    kwargs.setdefault("api_key", API_KEY)
    kwargs.setdefault("model", "modele-test")
    client = llm.OpenAICompatClient(
        kwargs.pop("base_url", "https://api.mistral.ai/v1"), transport=httpx.MockTransport(rec), **kwargs
    )
    return client, rec


# --------------------------------------------------------------------------- texte & vision


def test_text_completion() -> None:
    client, rec = _client(lambda req: httpx.Response(200, json=_completion("  Bonjour  ")), profile="mistral")
    out = client.complete("Salut", system="Tu es un assistant.", temperature=0.2, max_tokens=50)
    assert out == "Bonjour"
    req = rec.requests[0]
    assert req.method == "POST"
    assert str(req.url) == "https://api.mistral.ai/v1/chat/completions"
    assert req.headers["Authorization"] == f"Bearer {API_KEY}"
    body = rec.last_json
    assert body["model"] == "modele-test"
    assert body["temperature"] == 0.2 and body["max_tokens"] == 50 and body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "Tu es un assistant."},
        {"role": "user", "content": "Salut"},
    ]


def test_no_authorization_header_without_key() -> None:
    client, rec = _client(
        lambda req: httpx.Response(200, json=_completion("ok")),
        base_url="http://localhost:11434/v1",
        api_key=None,
        profile="ollama",
    )
    assert client.complete("x") == "ok"
    assert "Authorization" not in rec.requests[0].headers


def test_content_as_list_of_parts() -> None:
    payload = {"choices": [{"message": {"content": [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]}}]}
    client, _ = _client(lambda req: httpx.Response(200, json=payload))
    assert client.complete("x") == "AB"


def test_vision_sends_base64_data_url(tmp_path: Path) -> None:
    img_file = tmp_path / "copie.jpg"
    img_file.write_bytes(b"\xff\xd8\xff" + b"\x01" * 10)
    client, rec = _client(lambda req: httpx.Response(200, json=_completion("Dupont")), profile="ollama")
    assert client.vision("Lis le nom.", [PNG, img_file]) == "Dupont"
    content = rec.last_json["messages"][-1]["content"]
    assert content[0] == {"type": "text", "text": "Lis le nom."}
    png_url = content[1]["image_url"]["url"]
    assert content[1]["type"] == "image_url"
    assert png_url.startswith("data:image/png;base64,")
    assert base64.b64decode(png_url.split(",", 1)[1]) == PNG
    assert content[2]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_vision_requires_image() -> None:
    client, _ = _client(lambda req: httpx.Response(200, json=_completion("x")))
    with pytest.raises(llm.LLMConfigError):
        client.vision("x", [])


def test_model_required() -> None:
    client, rec = _client(lambda req: httpx.Response(200, json=_completion("x")), model="")
    with pytest.raises(llm.LLMConfigError):
        client.complete("x")
    assert rec.requests == []


# --------------------------------------------------------------------------- erreurs typées


def test_timeout_is_typed() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("trop lent", request=req)

    client, _ = _client(handler, timeout=0.5)
    with pytest.raises(llm.LLMTimeoutError) as exc_info:
        client.complete("x")
    assert isinstance(exc_info.value, llm.LLMConnectionError)
    assert "0.5" in str(exc_info.value)


def test_connection_error_is_typed() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refus", request=req)

    client, _ = _client(handler)
    with pytest.raises(llm.LLMConnectionError):
        client.complete("x")


@pytest.mark.parametrize(
    ("status", "exc_type"),
    [(401, llm.LLMAuthError), (403, llm.LLMAuthError), (429, llm.LLMRateLimitError), (500, llm.LLMHTTPError)],
)
def test_http_errors_are_typed_and_scrubbed(status: int, exc_type: type) -> None:
    # Un serveur mal élevé qui renverrait la clé dans son message d'erreur.
    body = {"error": {"message": f"Invalid key {API_KEY}"}}
    client, _ = _client(lambda req: httpx.Response(status, json=body))
    with pytest.raises(exc_type) as exc_info:
        client.complete("x")
    assert exc_info.value.status_code == status
    assert API_KEY not in str(exc_info.value)
    assert "abcd" in str(exc_info.value)  # forme masquée ••••abcd


def test_invalid_json_and_empty_choices() -> None:
    client, _ = _client(lambda req: httpx.Response(200, content=b"<html>"))
    with pytest.raises(llm.LLMResponseError):
        client.complete("x")
    client, _ = _client(lambda req: httpx.Response(200, json={"choices": []}))
    with pytest.raises(llm.LLMResponseError):
        client.complete("x")


def test_repr_never_contains_key() -> None:
    client, _ = _client(lambda req: httpx.Response(200, json={}))
    assert API_KEY not in repr(client)
    assert "••••abcd" in repr(client)


def test_list_models_and_ping() -> None:
    client, rec = _client(lambda req: httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]}))
    assert client.list_models() == ["m1", "m2"]
    assert rec.requests[0].method == "GET"
    assert str(rec.requests[0].url).endswith("/v1/models")
    ping = client.ping()
    assert ping["ok"] is True and ping["models"] == ["m1", "m2"]

    bad, _ = _client(lambda req: httpx.Response(401, json={"error": "nope"}))
    result = bad.ping()
    assert result["ok"] is False and result["error"] == "LLMAuthError"


# --------------------------------------------------------------------------- URL


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.example.org/v1/", "https://api.example.org/v1"),
        ("https://api.example.org/v1/chat/completions", "https://api.example.org/v1"),
        ("http://localhost:1234/v1", "http://localhost:1234/v1"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1"),
    ],
)
def test_normalize_base_url(raw: str, expected: str) -> None:
    assert llm.normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "bad",
    ["", "ftp://x/v1", "http://api.example.org/v1", "https://user:pw@x.org/v1", "https://x.org/v1?a=1", "javascript:alert(1)"],
)
def test_normalize_base_url_rejects(bad: str) -> None:
    with pytest.raises(llm.LLMConfigError):
        llm.normalize_base_url(bad)


# --------------------------------------------------------------------------- profils RGPD


def test_profiles_and_rgpd_labels() -> None:
    expected = {
        "ollama": ("http://localhost:11434/v1", llm.TIER_LOCAL, "🟢"),
        "lmstudio": ("http://localhost:1234/v1", llm.TIER_LOCAL, "🟢"),
        "albert": ("https://albert.api.etalab.gouv.fr/v1", llm.TIER_PUBLIC_FR, "🟡"),
        "mistral": ("https://api.mistral.ai/v1", llm.TIER_EU, "🟠"),
    }
    for pid, (url, tier, badge) in expected.items():
        prof = llm.get_profile(pid)
        assert (prof.base_url, prof.tier, prof.badge) == (url, tier, badge)
        assert not prof.blocking
    for pid in ("openai", "custom"):
        prof = llm.get_profile(pid)
        assert prof.tier == llm.TIER_OFFSHORE and prof.badge == "🔴"
        assert prof.blocking and prof.editable_url
    assert llm.get_profile("albert").tier_label == "Hébergement public FR"
    assert "pseudonymisation" in llm.get_profile("mistral").warning
    with pytest.raises(llm.LLMConfigError):
        llm.get_profile("inconnu")


def test_student_data_rules() -> None:
    llm.check_student_data_allowed("ollama")
    with pytest.raises(llm.LLMBlockedError):
        llm.check_student_data_allowed("albert")
    llm.check_student_data_allowed("albert", consent=True)
    with pytest.raises(llm.LLMBlockedError):
        llm.check_student_data_allowed("mistral", consent=True)
    llm.check_student_data_allowed("mistral", consent=True, pseudonymized=True)
    for pid in ("openai", "custom"):
        with pytest.raises(llm.LLMBlockedError):
            llm.check_student_data_allowed(pid, consent=True, pseudonymized=True)


def test_student_data_blocked_before_any_network_call() -> None:
    client, rec = _client(lambda req: httpx.Response(200, json=_completion("x")), profile="openai")
    with pytest.raises(llm.LLMBlockedError):
        client.complete("Copie de Dupont Marie", student_data=True, consent=True)
    assert rec.requests == []
    # Contenu pédagogique anonyme : autorisé.
    assert client.complete("Génère un QCM sur Pythagore") == "x"


# --------------------------------------------------------------------------- réglages & ai_available


def test_ai_available_false_by_default(tmp_path: Path) -> None:
    assert llm.ai_available(config_dir=tmp_path) is False
    assert llm.load_settings(tmp_path).provider == ""


def test_ai_available_local_profile_without_key(tmp_path: Path) -> None:
    llm.save_settings(llm.LLMSettings(provider="ollama", model="qwen2.5"), tmp_path)
    assert llm.ai_available(config_dir=tmp_path) is True
    client = llm.client_from_settings(config_dir=tmp_path)
    assert client.base_url == "http://localhost:11434/v1" and client.model == "qwen2.5"


def test_ai_available_requires_key_for_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import config

    monkeypatch.setattr(config, "albert_api_key", lambda: "")
    llm.save_settings(llm.LLMSettings(provider="mistral"), tmp_path)
    assert llm.ai_available(config_dir=tmp_path) is False
    with pytest.raises(llm.LLMConfigError):
        llm.client_from_settings(config_dir=tmp_path)
    secrets.set_secret("mistral", "mk-available-key-1111", config_dir=tmp_path)
    assert llm.ai_available(config_dir=tmp_path) is True


def test_albert_legacy_env_key_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import config

    monkeypatch.setattr(config, "albert_api_key", lambda: "alb-legacy-env-2222")
    assert llm.profile_api_key("albert", tmp_path) == "alb-legacy-env-2222"
    secrets.set_secret("albert", "alb-from-secrets-3333", config_dir=tmp_path)
    assert llm.profile_api_key("albert", tmp_path) == "alb-from-secrets-3333"


def test_offshore_requires_acknowledgement(tmp_path: Path) -> None:
    with pytest.raises(llm.LLMBlockedError):
        llm.save_settings(llm.LLMSettings(provider="openai"), tmp_path)
    assert not (tmp_path / "llm.json").exists()
    llm.save_settings(
        llm.LLMSettings(provider="custom", base_url="https://llm.exemple.org/v1/", offshore_acknowledged=True),
        tmp_path,
    )
    loaded = llm.load_settings(tmp_path)
    assert loaded.base_url == "https://llm.exemple.org/v1"
    assert loaded.offshore_acknowledged is True
    assert llm.ai_available(config_dir=tmp_path) is True  # custom : clé facultative


def test_non_editable_profile_ignores_base_url(tmp_path: Path) -> None:
    llm.save_settings(llm.LLMSettings(provider="ollama", base_url="https://evil.example/v1"), tmp_path)
    assert llm.load_settings(tmp_path).effective_base_url() == "http://localhost:11434/v1"


def test_ai_available_never_raises_on_corrupt_files(tmp_path: Path) -> None:
    (tmp_path / "llm.json").write_text("{pas du json", encoding="utf-8")
    assert llm.ai_available(config_dir=tmp_path) is False
    (tmp_path / "llm.json").write_text(json.dumps({"provider": "mistral"}), encoding="utf-8")
    secrets_path = tmp_path / "secrets.env"
    secrets_path.write_text("MISTRAL_API_KEY=x\n", encoding="utf-8")
    secrets_path.chmod(0o644)
    assert llm.ai_available(config_dir=tmp_path) is False  # permissions trop larges → pas d'IA, pas de crash


def test_settings_file_contains_no_secret(tmp_path: Path) -> None:
    secrets.set_secret("mistral", "mk-not-in-settings-4444", config_dir=tmp_path)
    llm.save_settings(llm.LLMSettings(provider="mistral", model="mistral-small-latest"), tmp_path)
    assert "mk-not-in-settings-4444" not in (tmp_path / "llm.json").read_text(encoding="utf-8")


def test_vision_model_per_task_and_fallback(tmp_path: Path) -> None:
    seen_models: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_models.append(body["model"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    transport = httpx.MockTransport(handler)
    llm.save_settings(
        llm.LLMSettings(provider="ollama", model="qwen2.5:14b", vision_model="llama3.2-vision"),
        tmp_path,
    )
    loaded = llm.load_settings(tmp_path)
    assert loaded.model == "qwen2.5:14b"
    assert loaded.vision_model == "llama3.2-vision"

    client = llm.client_from_settings(loaded, config_dir=tmp_path, transport=transport)
    assert client.complete("Bonjour") == "ok"
    assert client.vision("Lis", [b"\x89PNG\r\n\x1a\n"]) == "ok"
    assert seen_models == ["qwen2.5:14b", "llama3.2-vision"]

    # Sans vision_model, repli sur le modèle texte
    seen_models.clear()
    client2 = llm.OpenAICompatClient("http://localhost:11434/v1", model="qwen2.5:14b", transport=transport)
    assert client2.vision("Lis", [b"\x89PNG\r\n\x1a\n"]) == "ok"
    assert seen_models == ["qwen2.5:14b"]

