# SPDX-License-Identifier: AGPL-3.0-or-later
"""Branchement des appels IA sur le connecteur unifié ``core.llm_openai_compat``.

Aucun appel réseau réel : ``llm.engine_client`` est enveloppé pour injecter un
``httpx.MockTransport`` ; les chemins historiques (Albert ``urllib``, CLI) sont simulés.
La configuration (``llm.json``, ``secrets.env``) vit dans le ``XDG_CONFIG_HOME`` temporaire
fourni par ``conftest.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import numpy as np
import pytest

from core import ai_cli, ai_service
from core import llm_openai_compat as llm
from core import secrets as secrets_mod
from core import short_answer_grader as sag
from core.name_recognizer import ocr_batch_vision_names

STUDENTS = [
    {"id": "1", "nom": "DUPONT", "prenom": "Alice"},
    {"id": "2", "nom": "MARTIN", "prenom": "Bob"},
]
Q_META = {"expected_latex": r"\frac{3}{4}", "constraints": {}}


def _completion(text: str) -> dict:
    return {"id": "x", "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}]}


class Recorder:
    """Transport simulé : enregistre chaque requête et répond via ``handler``."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.handler = lambda request: httpx.Response(200, json=_completion("ok"))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    @property
    def chat_payloads(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.url.path.endswith("/chat/completions")]


@pytest.fixture(autouse=True)
def _reset_consents():
    llm.revoke_student_data_consent()
    yield
    llm.revoke_student_data_consent()


@pytest.fixture
def mock_llm(monkeypatch) -> Recorder:
    """Toute création de client via ``llm.engine_client`` utilise le transport simulé."""
    rec = Recorder()
    original = llm.engine_client

    def patched(engine, **kwargs):
        kwargs["transport"] = httpx.MockTransport(rec)
        return original(engine, **kwargs)

    monkeypatch.setattr(llm, "engine_client", patched)
    return rec


def _activate(provider: str, model: str = "", key: str | None = None, acknowledged: bool = False) -> None:
    if key:
        secrets_mod.set_secret(provider, key)
    llm.save_settings(llm.LLMSettings(provider=provider, model=model, offshore_acknowledged=acknowledged))
    assert llm.active_profile_id() == provider


def _crop() -> np.ndarray:
    return np.full((60, 140, 3), 255, dtype=np.uint8)


def _no_legacy_albert(*_a, **_k):
    raise AssertionError("albert_client (urllib) ne doit pas être appelé")


# --------------------------------------------------------------------------- mode sans IA


def test_no_ai_configured_degrades_gracefully(mock_llm) -> None:
    assert llm.ai_available() is False
    assert llm.active_profile_id() == ""
    # Moteurs historiques : chemin natif conservé ; CLI : hors connecteur
    for engine in ("ollama", "albert", "auto", "claude", "agy", "manual", ""):
        assert llm.engine_client(engine) is None
    # Profils non historiques non configurés : erreur explicite (pas d'envoi)
    with pytest.raises(llm.LLMConfigError, match="Paramètres"):
        llm.engine_client("lmstudio")
    assert mock_llm.requests == []


# --------------------------------------------------------------------------- génération texte


def test_text_generation_via_active_lmstudio(mock_llm) -> None:
    _activate("lmstudio", model="qwen-local")
    mock_llm.handler = lambda req: httpx.Response(
        200, json=_completion("```latex\n\\element{t}{\n  \\begin{question}{t-01}\n  \\end{question}}\n```")
    )
    statuses: list[str] = []
    text, label = ai_service.run_unified_ai_generation(
        "Prompt pédagogique", engine="lmstudio", timeout_seconds=30, on_status_callback=statuses.append
    )
    assert text.startswith("\\element{t}{") and "```" not in text
    assert "LM Studio" in label and "qwen-local" in label
    assert statuses and statuses[0].startswith("🟢")
    req = mock_llm.requests[0]
    assert str(req.url) == "http://localhost:1234/v1/chat/completions"
    assert "authorization" not in req.headers  # profil local : aucune clé
    payload = mock_llm.chat_payloads[0]
    assert payload["model"] == "qwen-local"
    assert payload["messages"][-1] == {"role": "user", "content": "Prompt pédagogique"}


def test_text_generation_lmstudio_picks_loaded_model(mock_llm) -> None:
    _activate("lmstudio", model="")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "mistral-7b-instruct"}]})
        return httpx.Response(200, json=_completion("\\element{t}{}"))

    mock_llm.handler = handler
    _text, label = ai_service.run_unified_ai_generation("P", engine="lmstudio")
    assert "mistral-7b-instruct" in label
    assert mock_llm.chat_payloads[0]["model"] == "mistral-7b-instruct"


def test_text_generation_via_active_mistral_sends_bearer(mock_llm) -> None:
    _activate("mistral", model="mistral-small-latest", key="sk-mistral-test-1234")
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion("\\element{t}{}"))
    statuses: list[str] = []
    _text, label = ai_service.run_unified_ai_generation("P", engine="mistral", on_status_callback=statuses.append)
    req = mock_llm.requests[0]
    assert str(req.url) == "https://api.mistral.ai/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer sk-mistral-test-1234"
    assert "Mistral" in label and statuses[0].startswith("🟠")


def test_text_generation_via_active_albert_uses_connector(mock_llm, monkeypatch) -> None:
    _activate("albert", model="albert-large", key="sk-albert-test-5678")
    monkeypatch.setattr(ai_service.albert_client, "chat_completion", _no_legacy_albert)
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion("\\element{t}{}"))
    _text, label = ai_service.run_unified_ai_generation("P", engine="albert", agy_model="openweight-code")
    assert str(mock_llm.requests[0].url) == "https://albert.api.etalab.gouv.fr/v1/chat/completions"
    # Modèle explicite prioritaire sur celui du profil
    assert mock_llm.chat_payloads[0]["model"] == "openweight-code"
    assert "Albert" in label


def test_text_generation_albert_not_active_keeps_legacy_client(mock_llm, monkeypatch) -> None:
    calls: list[dict] = []

    def fake_chat(prompt, **kwargs):
        calls.append(kwargs)
        return "\\element{t}{}", "Albert API (openweight-code)"

    monkeypatch.setattr(ai_service.albert_client, "chat_completion", fake_chat)
    out = ai_service.run_unified_ai_generation("P", engine="albert", agy_model="openweight-code")
    assert out == ("\\element{t}{}", "Albert API (openweight-code)")
    assert calls and calls[0]["model"] == "openweight-code"
    assert mock_llm.requests == []


def test_text_generation_requested_profile_must_be_active(mock_llm) -> None:
    _activate("lmstudio", model="qwen-local")
    with pytest.raises(llm.LLMConfigError, match="moteur IA actif"):
        ai_service.run_unified_ai_generation("P", engine="mistral")
    assert mock_llm.requests == []


@pytest.mark.parametrize("engine", ["claude", "agy", "auto"])
def test_cli_engines_unchanged_even_with_active_profile(mock_llm, monkeypatch, engine) -> None:
    _activate("lmstudio", model="qwen-local")
    seen: list[dict] = []

    def fake_fallback(prompt, **kwargs):
        seen.append(kwargs)
        return "\\element{t}{}", "CLI"

    monkeypatch.setattr(ai_cli, "run_with_fallback", fake_fallback)
    assert ai_service.run_unified_ai_generation("P", engine=engine) == ("\\element{t}{}", "CLI")
    assert seen[0]["engine"] == engine and seen[0]["strip_fences"] is True
    assert mock_llm.requests == []


# --------------------------------------------------------------------------- vision (données d'élèves)


def test_short_answer_vision_via_active_lmstudio(mock_llm) -> None:
    _activate("lmstudio", model="vision-local")
    answer = json.dumps([{"cell": "C01", "latex": "3/4", "verdict": "CORRECT", "confidence": 97, "reason": "OK"}])
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion(answer))
    res = sag.grade_question_with_ai("q1", Q_META, [(1, _crop())], engine="lmstudio")
    assert res[1]["status"] == "AUTO_CORRECT" and res[1]["is_correct"] is True
    payload = mock_llm.chat_payloads[0]
    assert payload["model"] == "vision-local" and payload["temperature"] == 0.0
    parts = payload["messages"][-1]["content"]
    assert parts[0]["type"] == "text" and "ÉNONCÉ" in parts[0]["text"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_short_answer_vision_via_active_albert_with_consent(mock_llm, monkeypatch) -> None:
    _activate("albert", model="albert-large", key="sk-albert-test-5678")
    monkeypatch.setattr(sag.albert_client, "chat_completion", _no_legacy_albert)
    answer = json.dumps([{"cell": "C01", "latex": "3/4", "verdict": "CORRECT", "confidence": 90, "reason": "OK"}])
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion(answer))
    res = sag.grade_question_with_ai("q1", Q_META, [(1, _crop())], engine="albert", rgpd_consent=True)
    assert res[1]["status"] == "AUTO_CORRECT"
    req = mock_llm.requests[0]
    assert req.url.host == "albert.api.etalab.gouv.fr"
    assert req.headers["authorization"] == "Bearer sk-albert-test-5678"
    # Modèle vision configuré (ai.albert_vision_model) prioritaire sur le modèle texte du profil
    assert mock_llm.chat_payloads[0]["model"] == sag.config.albert_vision_model()


def test_short_answer_ocr_crops_via_active_albert(mock_llm, monkeypatch) -> None:
    _activate("albert", model="albert-large", key="sk-albert-test-5678")
    monkeypatch.setattr(sag.albert_client, "chat_completion", _no_legacy_albert)
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion("\\frac{3}{4}"))
    res = sag.grade_question_with_ai(
        "q1", Q_META, [(1, _crop())], engine="albert", agy_model="openweight-ocr", rgpd_consent=True
    )
    assert res[1]["status"] == "AUTO_CORRECT"
    assert mock_llm.chat_payloads[0]["model"] == "openweight-ocr"


def test_albert_session_consent_is_accepted(mock_llm) -> None:
    _activate("albert", model="albert-large", key="sk-albert-test-5678")
    answer = json.dumps([{"cell": "C01", "latex": "3/4", "verdict": "CORRECT", "confidence": 90, "reason": "OK"}])
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion(answer))
    llm.grant_student_data_consent("albert")  # accord mémorisé pour la durée du processus
    res = sag.grade_question_with_ai("q1", Q_META, [(1, _crop())], engine="albert")
    assert res[1]["status"] == "AUTO_CORRECT"


def test_session_consent_is_scoped_per_provider() -> None:
    """Un accord RGPD mémorisé pour Albert ne vaut pas pour un autre fournisseur."""
    llm.grant_student_data_consent("albert")
    assert llm.has_student_data_consent("albert")
    assert not llm.has_student_data_consent("mistral")
    llm.revoke_student_data_consent("albert")
    assert not llm.has_student_data_consent("albert")


def test_name_recognition_via_active_lmstudio(mock_llm) -> None:
    _activate("lmstudio", model="vision-local")
    answer = json.dumps([{"cell": "C01", "ocr_text": "DUPONT Alice", "student_id": "1", "confidence": 96}])
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion(answer))
    res = ocr_batch_vision_names([("copy1", _crop())], STUDENTS, engine="lmstudio", raise_on_error=True)
    assert res["copy1"]["student_id"] == "1"
    assert res["copy1"]["confidence"] == 96.0
    text_part = mock_llm.chat_payloads[0]["messages"][-1]["content"][0]["text"]
    assert "DUPONT Alice" in text_part  # liste fermée envoyée… uniquement à un moteur local 🟢


# --------------------------------------------------------------------------- garde-fou RGPD


def test_albert_names_blocked_without_consent_zero_network(mock_llm) -> None:
    _activate("albert", model="albert-large", key="sk-albert-test-5678")
    with pytest.raises(llm.LLMBlockedError):
        ocr_batch_vision_names([("c1", _crop())], STUDENTS, engine="albert", raise_on_error=True)
    assert ocr_batch_vision_names([("c1", _crop())], STUDENTS, engine="albert") == {}
    assert mock_llm.requests == []


@pytest.mark.parametrize(
    ("provider", "key", "ack"),
    [("mistral", "sk-mistral-test-1234", False), ("openai", "sk-openai-test-1234", True)],
)
def test_eu_and_offshore_profiles_blocked_for_names_and_allowed_for_isolated_short(
    mock_llm, provider, key, ack
) -> None:
    _activate(provider, model="modele-x", key=key, acknowledged=ack)
    scan = {1: {"short_answers": [{"qid": "q1", "status": "PENDING", "crop_png": _crop()}]}}
    # Noms d'élèves : toujours refusés même avec consentement
    with pytest.raises(llm.LLMBlockedError):
        ocr_batch_vision_names(
            [("c1", _crop())], STUDENTS, engine=provider, raise_on_error=True, rgpd_consent=True
        )
    assert mock_llm.requests == []

    # Réponses courtes isolées (sans nom ni autre mention) : autorisées directement
    mock_llm.handler = lambda req: httpx.Response(
        200, json=_completion('[{"id": 1, "latex": "4", "is_correct": true, "confidence": 0.9}]')
    )
    errors = sag.grade_evaluation_short_answers(scan, {"q1": Q_META}, engine=provider)
    assert errors == []
    assert len(mock_llm.requests) == 1


def test_cli_vision_engines_unchanged(mock_llm, monkeypatch, tmp_path) -> None:
    _activate("lmstudio", model="vision-local")
    seen: list[dict] = []

    def fake_fallback(prompt, **kwargs):
        seen.append(kwargs)
        return "[]", "Antigravity agy"

    monkeypatch.setattr(ai_cli, "run_with_fallback", fake_fallback)
    out = sag._run_vision_cli("prompt", str(tmp_path), engine="agy", agy_model="gemini-3.8-flash-high")
    assert out == ("[]", "Antigravity agy")
    assert seen[0]["engine"] == "agy" and seen[0]["read_dirs"] == (str(tmp_path),)
    assert mock_llm.requests == []


# --------------------------------------------------------------------------- services web


def test_correction_engine_checks() -> None:
    from web.routers.privacy import PrivacyState
    from web.services import correction_service as svc

    state = PrivacyState()
    for engine in ("mistral", "openai", "custom"):
        # Non configurés dans Paramètres → 400 pour les réponses courtes ; 403 RGPD pour les noms
        with pytest.raises(svc.CorrectionError, match="Paramètres"):
            svc.check_ai_engine_allowed(state, engine)
        with pytest.raises(svc.CorrectionForbiddenError, match="RGPD"):
            svc.check_name_engine_allowed(state, engine)
    # LM Studio non configuré : erreur de configuration (400), pas un refus RGPD
    with pytest.raises(svc.CorrectionError, match="Paramètres") as exc_info:
        svc.check_ai_engine_allowed(state, "lmstudio")
    assert not isinstance(exc_info.value, svc.CorrectionForbiddenError)
    assert svc.active_profile_engine() is None

    _activate("lmstudio", model="vision-local")
    state.lock_local_only()  # 🟢 local : reste autorisé en mode « local uniquement »
    assert svc.check_ai_engine_allowed(state, "lmstudio") == "lmstudio"
    assert svc.check_name_engine_allowed(state, "lmstudio") == "lmstudio"
    profile = svc.active_profile_engine()
    assert profile["id"] == "lmstudio" and profile["badge"] == "🟢" and profile["student_data_ok"] is True


def test_conception_generation_job_via_active_lmstudio(mock_llm, tmp_path) -> None:
    from web.routers.privacy import PrivacyState
    from web.services import conception_service as svc
    from web.services import question_ai_service as ai_svc

    base = tmp_path / "projet"
    (base / "src" / "questions" / "1ere" / "nsi").mkdir(parents=True)
    output = (
        "\\element{nsi-listes}{\n  \\begin{question}{nsi-listes-01}\n    Que vaut \\texttt{len([4, 5])} ?\n"
        "    \\begin{choices}\n      \\correctchoice{2}\n      \\wrongchoice{1}\n    \\end{choices}\n"
        "  \\end{question}}"
    )
    mock_llm.handler = lambda req: httpx.Response(200, json=_completion(output))
    request = {"topic": "listes", "level": "1ere", "subject": "nsi", "theme": "nsi-listes", "count": 1}

    state = PrivacyState()
    with pytest.raises(svc.ConceptionError, match="Paramètres"):
        ai_svc.check_ai_request(base, state, engine="lmstudio", **request)

    _activate("lmstudio", model="qwen-local")
    assert svc.active_llm_profile()["id"] == "lmstudio"
    state.lock_local_only()  # moteur local : autorisé malgré le verrou

    class Reporter:
        def update(self, *_a, **_k):
            pass

        def log(self, *_a, **_k):
            pass

        def cancelled(self):
            return False

    result = ai_svc.generate_ai_questions_job(
        Reporter(), base, state, engine="lmstudio", validate=False, **request
    )
    assert result["cards"] and result["cards"][0]["valid"] is True
    assert "LM Studio" in result["engine"]
    assert state.journal() == []  # aucun appel distant journalisé
    assert str(mock_llm.requests[0].url) == "http://localhost:1234/v1/chat/completions"
