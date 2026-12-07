# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connecteur unique « OpenAI-compatible » (``POST {base_url}/chat/completions``) via ``httpx``.

Aucun SDK propriétaire : un même client sert Ollama, LM Studio, Albert (Etalab), Mistral,
OpenAI ou tout serveur compatible saisi librement. Chaque profil porte une **étiquette RGPD** :

========== ====================================== =========================================
Niveau     Profils                                Règle pour les données d'élèves
========== ====================================== =========================================
🟢 local   ``ollama``, ``lmstudio``               autorisées (rien ne quitte la machine)
🟡 public  ``albert``                             consentement explicite requis
🟠 UE      ``mistral``                            interdites sans pseudonymisation
🔴 horsUE  ``openai``, ``custom``                 interdites ; activation après avertissement
========== ====================================== =========================================

Le moteur choisi (non secret) est stocké dans ``<config_dir>/llm.json`` ; les clés d'API sont
gérées exclusivement par :mod:`core.secrets` et ne figurent jamais dans les messages d'erreur.
``claude`` et ``agy`` (CLI) restent des options avancées gérées par :mod:`core.ai_cli`.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from core import secrets as secrets_mod

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "PROFILES",
    "TIER_EU",
    "TIER_LOCAL",
    "TIER_OFFSHORE",
    "TIER_PUBLIC_FR",
    "active_profile_id",
    "engine_client",
    "grant_student_data_consent",
    "has_student_data_consent",
    "is_compat_engine",
    "revoke_student_data_consent",
    "student_data_guard",
    "LLMAuthError",
    "LLMBlockedError",
    "LLMConfigError",
    "LLMConnectionError",
    "LLMError",
    "LLMHTTPError",
    "LLMRateLimitError",
    "LLMResponseError",
    "LLMSettings",
    "LLMTimeoutError",
    "OpenAICompatClient",
    "Profile",
    "ai_available",
    "check_student_data_allowed",
    "client_from_settings",
    "get_profile",
    "image_part",
    "load_settings",
    "normalize_base_url",
    "profile_api_key",
    "save_settings",
]

DEFAULT_TIMEOUT_S = 60.0
SETTINGS_FILENAME = "llm.json"
_MAX_ERROR_SNIPPET = 200

TIER_LOCAL = "local"
TIER_PUBLIC_FR = "public-fr"
TIER_EU = "eu"
TIER_OFFSHORE = "hors-ue"

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


# --------------------------------------------------------------------------- erreurs typées


class LLMError(RuntimeError):
    """Erreur générique du connecteur (jamais de clé dans le message)."""


class LLMConfigError(LLMError):
    """Profil inconnu, URL invalide, clé manquante…"""


class LLMBlockedError(LLMError):
    """Envoi refusé par une règle RGPD (profil hors UE, pseudonymisation absente…)."""


class LLMConnectionError(LLMError):
    """Serveur injoignable (DNS, refus de connexion, TLS…)."""


class LLMTimeoutError(LLMConnectionError):
    """Délai dépassé."""


class LLMHTTPError(LLMError):
    """Réponse HTTP non 2xx."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMAuthError(LLMHTTPError):
    """401 / 403 : clé absente, invalide ou sans droit."""


class LLMRateLimitError(LLMHTTPError):
    """429 : quota dépassé."""


class LLMResponseError(LLMError):
    """Réponse 2xx mais inexploitable (JSON invalide, ``choices`` vide…)."""


# --------------------------------------------------------------------------- profils


@dataclass(frozen=True)
class Profile:
    """Profil de fournisseur OpenAI-compatible avec son étiquette RGPD."""

    id: str
    name: str
    base_url: str
    tier: str
    badge: str
    tier_label: str
    requires_key: bool
    editable_url: bool
    student_data: str  # "autorisees" | "consentement" | "pseudonymisation" | "interdites"
    warning: str
    blocking: bool = False
    default_model: str = ""

    @property
    def local(self) -> bool:
        return self.tier == TIER_LOCAL

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["local"] = self.local
        return data


PROFILES: dict[str, Profile] = {
    p.id: p
    for p in (
        Profile(
            id="ollama",
            name="Ollama",
            base_url="http://localhost:11434/v1",
            tier=TIER_LOCAL,
            badge="🟢",
            tier_label="Local",
            requires_key=False,
            editable_url=False,
            student_data="autorisees",
            warning="Exécution 100 % locale : aucune donnée ne quitte votre machine.",
        ),
        Profile(
            id="lmstudio",
            name="LM Studio",
            base_url="http://localhost:1234/v1",
            tier=TIER_LOCAL,
            badge="🟢",
            tier_label="Local",
            requires_key=False,
            editable_url=False,
            student_data="autorisees",
            warning="Exécution 100 % locale : aucune donnée ne quitte votre machine.",
        ),
        Profile(
            id="albert",
            name="Albert (Etalab)",
            base_url="https://albert.api.etalab.gouv.fr/v1",
            tier=TIER_PUBLIC_FR,
            badge="🟡",
            tier_label="Hébergement public FR",
            requires_key=True,
            editable_url=False,
            student_data="consentement",
            warning=(
                "Hébergement public français (DINUM). Confirmation RGPD demandée avant tout envoi "
                "de données d'élèves."
            ),
        ),
        Profile(
            id="mistral",
            name="Mistral AI",
            base_url="https://api.mistral.ai/v1",
            tier=TIER_EU,
            badge="🟠",
            tier_label="Cloud UE",
            requires_key=True,
            editable_url=False,
            student_data="pseudonymisation",
            warning="Cloud UE : données d'élèves interdites sans pseudonymisation préalable.",
        ),
        Profile(
            id="openai",
            name="OpenAI",
            base_url="https://api.openai.com/v1",
            tier=TIER_OFFSHORE,
            badge="🔴",
            tier_label="Hors UE",
            requires_key=True,
            editable_url=True,
            student_data="interdites",
            warning=(
                "Hors UE : transfert hors Union européenne. Aucune donnée d'élève ne doit être envoyée ; "
                "réservé à la génération de contenus pédagogiques anonymes."
            ),
            blocking=True,
        ),
        Profile(
            id="custom",
            name="Serveur personnalisé",
            base_url="",
            tier=TIER_OFFSHORE,
            badge="🔴",
            tier_label="Hors UE (non vérifié)",
            requires_key=False,
            editable_url=True,
            student_data="interdites",
            warning=(
                "Serveur saisi librement : localisation non vérifiable, traité comme hors UE. "
                "Aucune donnée d'élève ne doit être envoyée."
            ),
            blocking=True,
        ),
    )
}


def get_profile(profile_id: str) -> Profile:
    clean = (profile_id or "").strip().lower()
    try:
        return PROFILES[clean]
    except KeyError:
        raise LLMConfigError(f"Profil IA inconnu : {profile_id!r}") from None


def normalize_base_url(url: str) -> str:
    """Valide et normalise une URL de base (``http(s)://hôte[:port]/chemin`` sans ``/`` final).

    HTTP en clair n'est accepté que vers la machine locale (la clé ne doit pas transiter en clair).
    """
    raw = (url or "").strip().rstrip("/")
    if not raw:
        raise LLMConfigError("URL de base vide.")
    if len(raw) > 500:
        raise LLMConfigError("URL de base trop longue.")
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise LLMConfigError("URL de base invalide : schéma http(s) et hôte requis.")
    if parts.username or parts.password:
        raise LLMConfigError("Les identifiants ne doivent pas figurer dans l'URL.")
    if parts.query or parts.fragment:
        raise LLMConfigError("L'URL de base ne doit contenir ni paramètres ni fragment.")
    if parts.scheme == "http" and parts.hostname.lower() not in _LOCAL_HOSTS:
        raise LLMConfigError("HTTP non chiffré refusé hors machine locale : utilisez https://.")
    if raw.endswith("/chat/completions"):
        raw = raw[: -len("/chat/completions")]
    return raw


def check_student_data_allowed(
    profile: Profile | str,
    *,
    pseudonymized: bool = False,
    consent: bool = False,
) -> None:
    """Lève :class:`LLMBlockedError` si l'envoi de données d'élèves est interdit pour ce profil."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    rule = prof.student_data
    if rule == "autorisees":
        return
    if rule == "consentement":
        if not consent:
            raise LLMBlockedError(
                f"{prof.name} ({prof.tier_label}) : confirmation RGPD requise avant l'envoi de données d'élèves."
            )
        return
    if rule == "pseudonymisation":
        if not pseudonymized:
            raise LLMBlockedError(
                f"{prof.name} ({prof.tier_label}) : données d'élèves interdites sans pseudonymisation."
            )
        if not consent:
            raise LLMBlockedError(
                f"{prof.name} ({prof.tier_label}) : confirmation RGPD requise avant l'envoi."
            )
        return
    raise LLMBlockedError(f"{prof.name} ({prof.tier_label}) : envoi de données d'élèves interdit.")


# Consentements RGPD « mémorisés pour la durée du processus » (un par profil de fournisseur).
# L'interface web transmet en plus un consentement explicite à chaque requête.
_session_consents: set[str] = set()
_consent_lock = threading.Lock()


def grant_student_data_consent(profile: Profile | str) -> None:
    """Mémorise (pour la durée du processus) le consentement RGPD explicite donné pour ce profil."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    with _consent_lock:
        _session_consents.add(prof.id)


def revoke_student_data_consent(profile: Profile | str | None = None) -> None:
    """Retire le consentement mémorisé d'un profil (ou de tous si ``profile`` vaut ``None``)."""
    with _consent_lock:
        if profile is None:
            _session_consents.clear()
        else:
            prof = profile if isinstance(profile, Profile) else get_profile(profile)
            _session_consents.discard(prof.id)


def has_student_data_consent(profile: Profile | str) -> bool:
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    with _consent_lock:
        return prof.id in _session_consents


def student_data_guard(profile: Profile | str, *, consent: bool = False, pseudonymized: bool = False) -> Profile:
    """Garde-fou RGPD à appeler **avant** tout envoi réseau de données d'élèves.

    Le consentement est accepté s'il est passé explicitement (requête web) ou mémorisé pour la
    session (:func:`grant_student_data_consent`). Lève :class:`LLMBlockedError` sinon.
    """
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    check_student_data_allowed(
        prof,
        pseudonymized=pseudonymized,
        consent=bool(consent) or has_student_data_consent(prof),
    )
    return prof


# --------------------------------------------------------------------------- réglages persistés


@dataclass
class LLMSettings:
    """Moteur IA choisi (non secret). ``provider`` vide = IA désactivée."""

    provider: str = ""
    base_url: str = ""
    model: str = ""
    vision_model: str = ""
    offshore_acknowledged: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def profile(self) -> Profile | None:
        return PROFILES.get(self.provider) if self.provider else None

    def effective_base_url(self) -> str:
        prof = self.profile
        if prof is None:
            return ""
        if prof.editable_url and self.base_url:
            return self.base_url
        return prof.base_url

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "base_url": self.effective_base_url(),
            "model": self.model,
            "vision_model": self.vision_model,
            "offshore_acknowledged": self.offshore_acknowledged,
        }


def _settings_path(config_dir: str | os.PathLike[str] | None) -> Path:
    if config_dir is not None:
        return Path(config_dir) / SETTINGS_FILENAME
    from core.paths import resolve_paths

    return resolve_paths().config_dir / SETTINGS_FILENAME


def load_settings(config_dir: str | os.PathLike[str] | None = None) -> LLMSettings:
    """Réglages du moteur IA ; valeurs par défaut (IA désactivée) si absents ou illisibles."""
    path = _settings_path(config_dir)
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except FileNotFoundError:
        return LLMSettings()
    except (OSError, ValueError) as exc:
        logger.warning("Réglages IA ignorés (%s illisible : %s).", path.name, type(exc).__name__)
        return LLMSettings()
    if not isinstance(payload, dict):
        return LLMSettings()
    provider = str(payload.get("provider") or "").strip().lower()
    if provider and provider not in PROFILES:
        provider = ""
    return LLMSettings(
        provider=provider,
        base_url=str(payload.get("base_url") or "").strip(),
        model=str(payload.get("model") or "").strip(),
        vision_model=str(payload.get("vision_model") or "").strip(),
        offshore_acknowledged=bool(payload.get("offshore_acknowledged")),
    )


def save_settings(settings: LLMSettings, config_dir: str | os.PathLike[str] | None = None) -> Path:
    """Valide et enregistre les réglages (écriture atomique, fichier 0600)."""
    if settings.provider:
        prof = get_profile(settings.provider)
        settings.provider = prof.id
        if prof.editable_url:
            settings.base_url = normalize_base_url(settings.base_url or prof.base_url)
        else:
            settings.base_url = ""
        if prof.blocking and not settings.offshore_acknowledged:
            raise LLMBlockedError(
                f"{prof.name} ({prof.tier_label}) : l'avertissement RGPD doit être explicitement accepté."
            )
        if not prof.blocking:
            settings.offshore_acknowledged = False
    else:
        settings.base_url, settings.offshore_acknowledged = "", False
    settings.model = (settings.model or "").strip()[:200]
    settings.vision_model = (settings.vision_model or "").strip()[:200]

    path = _settings_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = {
        "provider": settings.provider,
        "base_url": settings.base_url,
        "model": settings.model,
        "vision_model": settings.vision_model,
        "offshore_acknowledged": settings.offshore_acknowledged,
    }
    fd, tmp = tempfile.mkstemp(prefix=".llm-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def profile_api_key(profile: Profile | str, config_dir: str | os.PathLike[str] | None = None) -> str | None:
    """Clé du profil via :mod:`core.secrets` (repli historique ``ALBERT_API_KEY`` pour Albert)."""
    prof = profile if isinstance(profile, Profile) else get_profile(profile)
    key = secrets_mod.get_secret(prof.id, config_dir=config_dir)
    if not key and prof.id == "albert":
        try:
            from core import config

            key = config.albert_api_key() or None
        except Exception:
            key = None
    return key


def ai_available(
    settings: LLMSettings | None = None,
    config_dir: str | os.PathLike[str] | None = None,
) -> bool:
    """Vrai si un moteur OpenAI-compatible est configuré et utilisable (sans appel réseau).

    Renvoie ``False`` (sans lever) si aucun moteur n'est choisi, si la clé requise manque, si
    l'avertissement hors UE n'a pas été accepté ou si le stockage des secrets est illisible.
    """
    try:
        cfg = settings if settings is not None else load_settings(config_dir)
        prof = cfg.profile
        if prof is None:
            return False
        if prof.blocking and not cfg.offshore_acknowledged:
            return False
        if not cfg.effective_base_url():
            return False
        if prof.requires_key and not profile_api_key(prof, config_dir):
            return False
        return True
    except Exception as exc:  # ne jamais casser l'appelant : dégradation gracieuse sans IA
        logger.debug("ai_available() → False (%s)", type(exc).__name__)
        return False


# --------------------------------------------------------------------------- images


def _guess_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "image/png"


def image_part(image: bytes | str | os.PathLike[str], mime: str | None = None, detail: str | None = None) -> dict:
    """Bloc ``image_url`` (data-URL base64) pour un message vision."""
    if isinstance(image, bytes | bytearray):
        data = bytes(image)
    else:
        data = Path(image).read_bytes()
    if not data:
        raise LLMConfigError("Image vide.")
    kind = mime or _guess_image_mime(data)
    if not kind.startswith("image/"):
        raise LLMConfigError(f"Type d'image invalide : {kind!r}")
    url = f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"
    payload: dict[str, Any] = {"url": url}
    if detail:
        payload["detail"] = detail
    return {"type": "image_url", "image_url": payload}


# --------------------------------------------------------------------------- client


def _extract_text(body: Any) -> str:
    if not isinstance(body, dict):
        raise LLMResponseError("Réponse JSON inattendue (objet attendu).")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LLMResponseError("Réponse sans « choices ».")
    message = choices[0].get("message") or {}
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and item.get("type") in {"text", "output_text"}
        ]
        return "".join(parts).strip()
    raise LLMResponseError("Réponse sans contenu textuel.")


class OpenAICompatClient:
    """Client minimal ``/chat/completions`` et ``/models`` (synchrone, ``httpx``)."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        model: str = "",
        vision_model: str = "",
        timeout: float = DEFAULT_TIMEOUT_S,
        profile: Profile | str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.model = (model or "").strip()
        self.vision_model = (vision_model or "").strip()
        self.timeout = float(timeout)
        if self.timeout <= 0:
            raise LLMConfigError("Le délai d'attente doit être positif.")
        if isinstance(profile, str):
            profile = get_profile(profile)
        self.profile: Profile | None = profile
        self._api_key = api_key or None
        self._transport = transport

    # Ne jamais exposer la clé via repr() / journaux.
    def __repr__(self) -> str:
        key = secrets_mod.mask_secret(self._api_key) or "aucune"
        return f"OpenAICompatClient(base_url={self.base_url!r}, model={self.model!r}, cle={key})"

    @property
    def label(self) -> str:
        return self.profile.name if self.profile else self.base_url

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "qcm-studio"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _scrub(self, text: str) -> str:
        if self._api_key and self._api_key in text:
            text = text.replace(self._api_key, secrets_mod.mask_secret(self._api_key) or "••••")
        return text

    def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport, follow_redirects=False) as http:
                resp = http.request(method, url, headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"{self.label} : délai dépassé ({self.timeout:g} s).") from exc
        except httpx.HTTPError as exc:
            raise LLMConnectionError(f"{self.label} injoignable ({type(exc).__name__}).") from exc

        if resp.status_code >= 400:
            raise self._http_error(resp)
        try:
            return resp.json()
        except ValueError:
            raise LLMResponseError(f"{self.label} : réponse JSON invalide.") from None

    def _http_error(self, resp: httpx.Response) -> LLMHTTPError:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or "")
            elif isinstance(err, str):
                detail = err
            elif isinstance(body, dict):
                detail = str(body.get("detail") or body.get("message") or "")
        except ValueError:
            detail = ""
        detail = self._scrub(" ".join(detail.split()))[:_MAX_ERROR_SNIPPET]
        code = resp.status_code
        msg = f"{self.label} : HTTP {code}" + (f" — {detail}" if detail else "")
        if code in (401, 403):
            return LLMAuthError(msg + " (clé absente ou invalide).", code)
        if code == 429:
            return LLMRateLimitError(msg + " (quota dépassé).", code)
        return LLMHTTPError(msg, code)

    # ------------------------------------------------------------------ API

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        student_data: bool = False,
        pseudonymized: bool = False,
        consent: bool = False,
        **extra: Any,
    ) -> str:
        """Envoie ``messages`` et renvoie le texte de la première réponse.

        ``student_data=True`` déclenche la vérification RGPD du profil
        (:func:`check_student_data_allowed`) **avant** tout envoi réseau.
        """
        if student_data:
            if self.profile is None:
                raise LLMBlockedError("Profil RGPD inconnu : envoi de données d'élèves refusé.")
            check_student_data_allowed(self.profile, pseudonymized=pseudonymized, consent=consent)
        chosen = (model or self.model or "").strip()
        if not chosen:
            raise LLMConfigError("Aucun modèle indiqué.")
        if not messages:
            raise LLMConfigError("Aucun message à envoyer.")
        payload: dict[str, Any] = {"model": chosen, "messages": messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        payload.update(extra)
        return _extract_text(self._request("POST", "/chat/completions", payload))

    def complete(self, prompt: str, *, system: str | None = None, **kwargs: Any) -> str:
        """Raccourci texte : ``system`` facultatif + un message utilisateur."""
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages, **kwargs)

    def vision(
        self,
        prompt: str,
        images: list[bytes | str | os.PathLike[str]],
        *,
        system: str | None = None,
        mime: str | None = None,
        **kwargs: Any,
    ) -> str:
        """Requête vision : texte + images encodées en data-URL base64."""
        if not images:
            raise LLMConfigError("Aucune image fournie.")
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        content.extend(image_part(img, mime=mime) for img in images)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        if "model" not in kwargs and self.vision_model:
            kwargs["model"] = self.vision_model
        return self.chat(messages, **kwargs)

    def list_models(self) -> list[str]:
        """Identifiants des modèles exposés par ``GET {base_url}/models``."""
        body = self._request("GET", "/models")
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise LLMResponseError(f"{self.label} : liste de modèles illisible.")
        return [str(m["id"]) for m in data if isinstance(m, dict) and m.get("id")]

    def resolve_model(self, override: str | None = None) -> str:
        """Modèle effectif : ``override``, sinon celui du profil, sinon le premier exposé par
        ``/models`` (pratique pour LM Studio / Ollama où un seul modèle est chargé)."""
        chosen = (override or self.model or "").strip()
        if chosen:
            return chosen
        models = self.list_models()
        if not models:
            raise LLMConfigError(f"{self.label} : aucun modèle disponible.")
        self.model = models[0]
        return self.model

    def ping(self) -> dict[str, Any]:
        """Test de connexion (``/models``) sans envoyer de contenu ; ne lève jamais."""
        start = time.monotonic()
        try:
            models = self.list_models()
        except LLMError as exc:
            return {
                "ok": False,
                "latency_ms": round((time.monotonic() - start) * 1000),
                "models": [],
                "error": type(exc).__name__,
                "message": self._scrub(str(exc)),
            }
        return {
            "ok": True,
            "latency_ms": round((time.monotonic() - start) * 1000),
            "models": models[:20],
            "error": "",
            "message": f"{self.label} joignable ({len(models)} modèle(s)).",
        }


def client_from_settings(
    settings: LLMSettings | None = None,
    *,
    config_dir: str | os.PathLike[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> OpenAICompatClient:
    """Client prêt à l'emploi pour le moteur configuré (lève :class:`LLMConfigError` sinon)."""
    cfg = settings if settings is not None else load_settings(config_dir)
    prof = cfg.profile
    if prof is None:
        raise LLMConfigError("Aucun moteur IA configuré.")
    if prof.blocking and not cfg.offshore_acknowledged:
        raise LLMBlockedError(f"{prof.name} : avertissement RGPD hors UE non accepté.")
    key = profile_api_key(prof, config_dir)
    if prof.requires_key and not key:
        raise LLMConfigError(f"{prof.name} : clé d'API absente.")
    return OpenAICompatClient(
        cfg.effective_base_url(),
        api_key=key,
        model=cfg.model or prof.default_model,
        vision_model=cfg.vision_model,
        timeout=timeout,
        profile=prof,
        transport=transport,
    )


# --------------------------------------------------------------------------- routage des moteurs

# Moteurs historiques disposant d'un chemin natif conservé lorsqu'ils ne sont pas le profil actif
# (Ollama : API /api/chat locale ; Albert : core.albert_client). Les autres profils exigent d'être
# le moteur actif choisi dans Paramètres.
LEGACY_ENGINES = frozenset({"ollama", "albert"})


def is_compat_engine(engine: Any) -> bool:
    """Vrai si ``engine`` désigne un profil OpenAI-compatible (``ollama``, ``lmstudio``, ``albert``…)."""
    return isinstance(engine, str) and engine.strip().lower() in PROFILES


def active_profile_id(config_dir: str | os.PathLike[str] | None = None) -> str:
    """Identifiant du profil actif **utilisable** (``""`` si aucun, sans lever)."""
    try:
        settings = load_settings(config_dir)
        return settings.provider if ai_available(settings, config_dir) else ""
    except Exception:  # dégradation gracieuse : jamais d'erreur côté appelant
        return ""


def engine_client(
    engine: str,
    *,
    config_dir: str | os.PathLike[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> OpenAICompatClient | None:
    """Client unifié pour le moteur demandé, ou ``None`` s'il faut garder le chemin historique.

    * ``engine`` = profil actif de ``llm.json`` → client configuré (URL, clé, modèle) ;
    * ``ollama`` / ``albert`` non actifs → ``None`` (chemins natifs historiques conservés) ;
    * autre profil non actif (``lmstudio``, ``mistral``, ``openai``, ``custom``) → :class:`LLMConfigError` ;
    * moteur non OpenAI-compatible (``auto``, ``claude``, ``agy``…) → ``None``.
    """
    if not is_compat_engine(engine):
        return None
    prof = get_profile(engine)
    settings = load_settings(config_dir)
    if settings.provider == prof.id:
        return client_from_settings(settings, config_dir=config_dir, timeout=timeout, transport=transport)
    if prof.id in LEGACY_ENGINES:
        return None
    raise LLMConfigError(
        f"{prof.name} n'est pas le moteur IA actif : sélectionnez-le et enregistrez-le dans Paramètres."
    )
