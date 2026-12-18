# SPDX-License-Identifier: AGPL-3.0-or-later
"""Service Paramètres : diagnostic environnement, connexions IA/RGPD et tests de connectivité."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core import config
from core import llm_openai_compat as llm
from core import secrets as secrets_mod
from core.paths import bank_root, resolve_paths
from web.routers import privacy as privacy_mod
from web.routers.privacy import PrivacyState, RemoteCallBlockedError

# ``ollama`` garde son test natif (/api/tags) ; les autres profils passent par le connecteur
# OpenAI-compatible (GET {base_url}/models, sans aucun contenu envoyé).
SUPPORTED_TEST_PROVIDERS = frozenset({"ollama", *llm.PROFILES})


class SettingsError(ValueError):
    """Paramètre invalide dans l'écran Paramètres."""


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def get_environment_diagnostics(base_dir: Path) -> dict[str, Any]:
    """Vérifie la présence des outils système et bibliothèques Python (sans exposer de chemins privés)."""
    sys_tools = [
        ("pdflatex", "LaTeX (pdflatex)", "Compilation des sujets et aperçus", True),
        ("tesseract", "Tesseract OCR", "Reconnaissance locale des noms (optionnel)", False),
        ("ollama", "Ollama", "LLM / OCR 100 % local", False),
        ("auto-multiple-choice", "Auto Multiple Choice", "Projets AMC legacy (optionnel)", False),
        ("claude", "Claude Code CLI", "IA cloud optionnelle (hors UE)", False),
        ("agy", "Antigravity CLI", "IA cloud optionnelle (hors UE)", False),
    ]
    from core.compiler import find_pdflatex

    tools_out = [
        {
            "id": cmd,
            "name": label,
            "role": role,
            "required": required,
            "available": (find_pdflatex() is not None) if cmd == "pdflatex" else (shutil.which(cmd) is not None),
        }
        for cmd, label, role, required in sys_tools
    ]

    py_libs = [
        ("pymupdf", "PyMuPDF", "Rendu PDF et vignettes WebP", True),
        ("PIL", "Pillow", "Traitement d'images et WebP", True),
        ("cv2", "OpenCV", "Correction optique OMR", True),
        ("sympy", "SymPy", "Équivalence mathématique locale", True),
        ("rapidocr_onnxruntime", "RapidOCR (ONNX)", "OCR local léger sans GPU", False),
        ("playwright", "Playwright", "Synchronisation automatique Éléa", False),
    ]
    libs_out = [
        {
            "id": mod,
            "name": label,
            "role": role,
            "required": required,
            "available": _has_module(mod),
        }
        for mod, label, role, required in py_libs
    ]

    # Banque active (source unique) : <base>/banque, sinon résolution core.paths.bank_root
    questions_root = bank_root(base_dir)
    evals_root = base_dir / "evaluations"
    return {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "bank_present": questions_root.is_dir(),
        "evaluations_present": evals_root.is_dir(),
        "system_tools": tools_out,
        "python_libs": libs_out,
    }


def get_connections_status(privacy_state: PrivacyState, config_dir: Path | None = None) -> dict[str, Any]:
    """État des connexions IA par niveau RGPD, sans jamais exposer de secret."""
    snap = privacy_mod.snapshot(privacy_state)
    local_only = privacy_state.local_only
    try:
        albert_configured = bool(llm.profile_api_key("albert", config_dir))
    except secrets_mod.SecretsError:
        albert_configured = False
    ollama_installed = shutil.which("ollama") is not None
    claude_installed = shutil.which("claude") is not None
    agy_installed = shutil.which("agy") is not None

    return {
        "privacy": snap,
        "profiles": [
            {
                "id": "ollama",
                "name": "Ollama (Local)",
                "tier": "local",
                "tier_label": "100 % local",
                "configured": ollama_installed,
                "blocked": False,
                "testable": True,
                "endpoint": config.ollama_host(),
                "models": [config.ollama_ocr_model(), config.ollama_vision_model()],
                "note": "Aucune donnée ne quitte votre machine.",
            },
            {
                "id": "albert",
                "name": "Albert (Étalab)",
                "tier": "sovereign",
                "tier_label": "Souverain FR",
                "configured": albert_configured,
                "blocked": local_only,
                "testable": True,
                "endpoint": config.albert_base_url(),
                "models": [
                    config.albert_generation_model(),
                    config.albert_ocr_model(),
                    config.albert_vision_model(),
                ],
                "note": (
                    "Clé Albert détectée (trousseau, secrets.env ou .env)."
                    if albert_configured
                    else "Enregistrez une clé Albert dans « Moteur IA » ci-dessous pour activer Albert."
                ),
            },
            {
                "id": "cloud_cli",
                "name": "CLI Cloud (Claude / agy)",
                "tier": "cloud",
                "tier_label": "Cloud tiers",
                "configured": claude_installed or agy_installed,
                "blocked": local_only,
                "testable": False,
                "endpoint": "CLI locale",
                "models": [m for m, ok in (("claude", claude_installed), ("agy", agy_installed)) if ok],
                "note": "Soumis à consentement explicite avant tout envoi de données élèves.",
            },
        ],
    }


def test_connection(
    provider: str,
    privacy_state: PrivacyState,
    timeout_s: float = 4.0,
    config_dir: Path | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Teste la connectivité d'un profil (``ollama`` natif, autres via ``/models`` OpenAI-compatible).

    Aucun contenu n'est envoyé : seule la liste des modèles est demandée.
    """
    clean = (provider or "").strip().lower()
    if clean not in SUPPORTED_TEST_PROVIDERS:
        raise SettingsError(f"Fournisseur non testable : {provider!r}.")

    start = time.monotonic()

    if clean == "ollama":
        host = config.ollama_host().rstrip("/")
        url = f"{host}/api/tags"
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                import json

                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m.get("name", "") for m in body.get("models", []) if isinstance(m, dict) and m.get("name")]
            elapsed = round((time.monotonic() - start) * 1000)
            return {
                "provider": "ollama",
                "ok": True,
                "blocked": False,
                "latency_ms": elapsed,
                "models": models[:12],
                "message": f"Ollama joignable ({len(models)} modèle(s) local/locaux).",
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            elapsed = round((time.monotonic() - start) * 1000)
            return {
                "provider": "ollama",
                "ok": False,
                "blocked": False,
                "latency_ms": elapsed,
                "models": [],
                "message": f"Ollama injoignable sur {host} ({type(exc).__name__}).",
            }

    return _test_openai_compat(clean, privacy_state, timeout_s, config_dir, transport)


# --------------------------------------------------------------------------- connecteur OpenAI-compatible


def _remote_blocked(prof: llm.Profile, privacy_state: PrivacyState) -> bool:
    return (not prof.local) and privacy_state.local_only


def _safe_key(prof: llm.Profile, config_dir: Path | None) -> tuple[str | None, str]:
    """(clé, erreur) — l'erreur est un message affichable (jamais la clé)."""
    try:
        return llm.profile_api_key(prof, config_dir), ""
    except secrets_mod.SecretsError as exc:
        return None, str(exc)


def _profile_or_error(provider: str) -> llm.Profile:
    try:
        return llm.get_profile(provider)
    except llm.LLMConfigError as exc:
        raise SettingsError(str(exc)) from exc


def _test_openai_compat(
    provider: str,
    privacy_state: PrivacyState,
    timeout_s: float,
    config_dir: Path | None,
    transport: Any = None,
) -> dict[str, Any]:
    prof = llm.get_profile(provider)
    result: dict[str, Any] = {
        "provider": prof.id,
        "ok": False,
        "blocked": False,
        "latency_ms": 0,
        "models": [],
        "message": "",
    }
    if _remote_blocked(prof, privacy_state):
        result.update(blocked=True, message="Mode 100 % local verrouillé : test distant bloqué.")
        return result

    settings = llm.load_settings(config_dir)
    base_url = prof.base_url
    if prof.editable_url and settings.provider == prof.id and settings.base_url:
        base_url = settings.base_url
    if not base_url:
        result["message"] = "URL du serveur non configurée : enregistrez d'abord le profil."
        return result

    key, key_error = _safe_key(prof, config_dir)
    if key_error:
        result["message"] = key_error
        return result
    if prof.requires_key and not key:
        result["message"] = f"Clé d'API {prof.name} absente."
        return result

    try:
        client = llm.OpenAICompatClient(base_url, api_key=key, timeout=timeout_s, profile=prof, transport=transport)
    except llm.LLMConfigError as exc:
        result["message"] = str(exc)
        return result

    if not prof.local:
        try:
            privacy_state.record_call(prof.id, "test de connexion (aucune donnée)")
        except RemoteCallBlockedError:
            result.update(blocked=True, message="Mode 100 % local verrouillé : test distant bloqué.")
            return result

    ping = client.ping()
    result.update(ok=ping["ok"], latency_ms=ping["latency_ms"], models=ping["models"][:12], message=ping["message"])
    return result


def get_llm_overview(privacy_state: PrivacyState, config_dir: Path | None = None) -> dict[str, Any]:
    """Profils OpenAI-compatibles, moteur actif et clés **masquées** (jamais en clair)."""
    settings = llm.load_settings(config_dir)
    try:
        backend = secrets_mod.active_backend()
    except Exception:
        backend = secrets_mod.BACKEND_FILE
    profiles = []
    for prof in llm.PROFILES.values():
        key, key_error = _safe_key(prof, config_dir)
        active = settings.provider == prof.id
        profiles.append(
            {
                **prof.as_dict(),
                "base_url": settings.effective_base_url() if active else prof.base_url,
                "active": active,
                "model": settings.model if active else prof.default_model,
                "vision_model": settings.vision_model if active else "",
                "has_key": bool(key),
                "key_masked": secrets_mod.mask_secret(key),
                "key_error": key_error,
                "blocked": _remote_blocked(prof, privacy_state),
                "acknowledged": active and settings.offshore_acknowledged,
            }
        )
    return {
        "active": settings.to_public_dict(),
        "ai_available": llm.ai_available(settings, config_dir),
        "secrets_backend": backend,
        "profiles": profiles,
    }


def store_api_key(provider: str, value: str, config_dir: Path | None = None) -> dict[str, Any]:
    """Enregistre une clé ; ne renvoie que sa forme masquée et le moteur de stockage."""
    prof = _profile_or_error(provider)
    try:
        backend = secrets_mod.set_secret(prof.id, value, config_dir=config_dir)
    except secrets_mod.SecretsError as exc:
        raise SettingsError(str(exc)) from exc
    return {
        "provider": prof.id,
        "has_key": True,
        "key_masked": secrets_mod.mask_secret(value),
        "backend": backend,
    }


def remove_api_key(provider: str, config_dir: Path | None = None) -> dict[str, Any]:
    """Supprime la clé du profil (trousseau et ``secrets.env``)."""
    prof = _profile_or_error(provider)
    try:
        removed = secrets_mod.delete_secret(prof.id, config_dir=config_dir)
    except secrets_mod.SecretsError as exc:
        raise SettingsError(str(exc)) from exc
    return {"provider": prof.id, "has_key": False, "key_masked": "", "removed": removed}


def save_llm_profile(
    provider: str,
    *,
    base_url: str = "",
    model: str = "",
    vision_model: str = "",
    acknowledge_offshore: bool = False,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Active un profil (``provider`` vide = IA désactivée) ; avertissement hors UE bloquant."""
    clean = (provider or "").strip().lower()
    if clean:
        _profile_or_error(clean)
    settings = llm.LLMSettings(
        provider=clean,
        base_url=base_url,
        model=model,
        vision_model=vision_model,
        offshore_acknowledged=bool(acknowledge_offshore),
    )
    try:
        llm.save_settings(settings, config_dir)
    except llm.LLMError as exc:
        raise SettingsError(str(exc)) from exc
    return {"active": settings.to_public_dict(), "ai_available": llm.ai_available(settings, config_dir)}


# --------------------------------------------------------------------------- dossiers, intégrations, apparence

# Champ de l'API -> clé pointée de core.config (liste blanche de save_user_config).
CONFIG_FIELDS: dict[str, str] = {
    "banque_dir": "paths.banque_dir",
    "courses_dir": "paths.courses_dir",
    "official_bo_pdf": "paths.official_bo_pdf",
    "elea_url": "integrations.elea_url",
    "webdav_url": "integrations.webdav_url",
    "webdav_username": "integrations.webdav_username",
    "webdav_levels": "integrations.webdav_levels",
    "webdav_subjects": "integrations.webdav_subjects",
    "theme": "ui.theme",
    "density": "ui.density",
    "first_run_done": "ui.first_run_done",
}
# Variables d'environnement prioritaires sur le fichier (champ signalé comme verrouillé).
_ENV_LOCKS: dict[str, str] = {
    "banque_dir": "QCM_BANQUE_DIR",
    "courses_dir": "AMC_COURSES_DIR",
    "official_bo_pdf": "AMC_BO_PDF",
}
_DENSITY_ALIASES = {"confort": "comfortable", "comfortable": "comfortable", "compact": "compact"}
_MAX_PATH_LEN = 1024
_MAX_URL_LEN = 2000


def _has_control_chars(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def _env_locked(field: str) -> bool:
    env = _ENV_LOCKS.get(field)
    return bool(env and (os.environ.get(env) or "").strip())


def suggested_courses_dir(workspace: Path) -> str:
    """``~/Documents/Cours`` s'il existe, sinon ``<espace de travail>/cours``."""
    documents = Path.home() / "Documents" / "Cours"
    return str(documents if documents.is_dir() else Path(workspace) / "cours")


def get_user_configuration(workspace: Path | None = None, config_dir: Path | None = None) -> dict[str, Any]:
    """Réglages modifiables dans Paramètres (aucun secret) + espace de travail en lecture seule."""
    studio = resolve_paths()
    ws = Path(workspace) if workspace is not None else studio.workspace
    prefs = config.ui_preferences()
    webdav_pw = secrets_mod.get_secret("webdav", config_dir=config_dir)
    return {
        "workspace": str(ws),
        "legacy": studio.legacy,
        "config_file": config.user_config_file_path(),
        "banque_dir": str(config.get("paths", "banque_dir", "") or ""),
        "banque_dir_effective": str(studio.banque),
        "banque_dir_default": str(ws / "banque"),
        "courses_dir": str(config.get("paths", "courses_dir", "") or ""),
        "courses_dir_effective": config.courses_dir(),
        "courses_dir_suggestion": suggested_courses_dir(ws),
        "official_bo_pdf": str(config.get("paths", "official_bo_pdf", "") or ""),
        "elea_url": config.elea_url(),
        "webdav_url": str(config.get("integrations", "webdav_url", "") or ""),
        "webdav_username": str(config.get("integrations", "webdav_username", "") or ""),
        "webdav_levels": str(config.get("integrations", "webdav_levels", "") or ""),
        "webdav_subjects": str(config.get("integrations", "webdav_subjects", "") or ""),
        "webdav_has_password": bool(webdav_pw),
        "webdav_password_masked": secrets_mod.mask_secret(webdav_pw),
        "theme": prefs["theme"],
        "density": prefs["density"],
        "first_run_done": prefs["first_run_done"],
        "locked": {field: _env_locked(field) for field in _ENV_LOCKS},
    }


def _clean_path(field: str, raw: Any, workspace: Path | None = None) -> tuple[str, str]:
    """(valeur nettoyée, avertissement éventuel) pour un chemin saisi.

    Un chemin relatif est vérifié depuis l'espace de travail, comme le fait ``config.path``.
    """
    if not isinstance(raw, str):
        raise SettingsError(f"{field} : chaîne attendue.")
    value = raw.strip()
    if len(value) > _MAX_PATH_LEN or _has_control_chars(value):
        raise SettingsError(f"{field} : chemin invalide.")
    if not value:
        return "", ""
    expanded = Path(os.path.expandvars(value)).expanduser()
    if not expanded.is_absolute():
        expanded = (Path(workspace) if workspace is not None else resolve_paths().workspace) / expanded
    if field == "official_bo_pdf":
        if expanded.suffix.lower() != ".pdf":
            raise SettingsError("Le PDF officiel (BO) doit être un fichier .pdf.")
        if not expanded.is_file():
            return value, "Le PDF officiel indiqué n'existe pas (encore) : vérifiez le chemin."
        return value, ""
    label = "de la banque" if field == "banque_dir" else "de cours"
    if expanded.exists() and not expanded.is_dir():
        raise SettingsError(f"Le dossier {label} indiqué est un fichier, pas un dossier.")
    if not expanded.exists():
        return value, f"Le dossier {label} indiqué n'existe pas (encore) : il sera ignoré jusqu'à sa création."
    return value, ""


def _clean_elea_url(raw: Any) -> str:
    if not isinstance(raw, str):
        raise SettingsError("URL Éléa : chaîne attendue.")
    value = raw.strip()
    if not value:
        return ""
    if len(value) > _MAX_URL_LEN or _has_control_chars(value):
        raise SettingsError("URL Éléa invalide.")
    from core.elea_client import parse_elea_url

    if urlparse(value).scheme.lower() not in ("http", "https"):
        raise SettingsError("L'URL Éléa doit commencer par https://.")
    try:
        parse_elea_url(value)
    except ValueError as exc:
        raise SettingsError(str(exc)) from exc
    return value


def save_user_configuration(payload: dict[str, Any], workspace: Path | None = None) -> dict[str, Any]:
    """Valide puis enregistre les champs fournis (champs absents ou ``None`` : inchangés)."""
    patch: dict[str, Any] = {}
    warnings: list[str] = []
    for field, dotted in CONFIG_FIELDS.items():
        raw = payload.get(field)
        if raw is None:
            continue
        if field in ("banque_dir", "courses_dir", "official_bo_pdf"):
            value, warning = _clean_path(field, raw, workspace)
            if warning:
                warnings.append(warning)
            if _env_locked(field):
                warnings.append(f"{_ENV_LOCKS[field]} est défini : la variable d'environnement reste prioritaire.")
        elif field == "elea_url":
            value = _clean_elea_url(raw)
        elif field == "webdav_url":
            from core.webdav_sync import WebDAVError, validate_webdav_url

            if not isinstance(raw, str):
                raise SettingsError("URL WebDAV : chaîne attendue.")
            try:
                value = validate_webdav_url(raw)
            except WebDAVError as exc:
                raise SettingsError(str(exc)) from exc
        elif field == "webdav_username":
            if not isinstance(raw, str):
                raise SettingsError("Identifiant WebDAV : chaîne attendue.")
            value = raw.strip()
            if len(value) > 200 or _has_control_chars(value):
                raise SettingsError("Identifiant WebDAV invalide.")
        elif field in ("webdav_levels", "webdav_subjects"):
            if not isinstance(raw, str):
                raise SettingsError(f"{field} : chaîne attendue.")
            if len(raw) > 500 or _has_control_chars(raw):
                raise SettingsError(f"{field} : valeur invalide.")
            value = ", ".join(p.strip() for p in raw.split(",") if p.strip())
        elif field == "theme":
            if raw not in config.UI_THEMES:
                raise SettingsError("Thème inconnu (light ou dark).")
            value = raw
        elif field == "density":
            value = _DENSITY_ALIASES.get(str(raw))
            if value is None:
                raise SettingsError("Densité inconnue (comfortable ou compact).")
        else:  # first_run_done
            if not isinstance(raw, bool):
                raise SettingsError("first_run_done : booléen attendu.")
            value = raw
        patch[dotted] = value
    if not patch:
        raise SettingsError("Aucun réglage à enregistrer.")
    try:
        config.save_user_config(patch)
    except (OSError, ValueError) as exc:
        raise SettingsError(f"Enregistrement impossible : {exc}") from exc
    return {**get_user_configuration(workspace), "warnings": warnings}


def store_webdav_password(value: str, config_dir: Path | None = None) -> dict[str, Any]:
    """Enregistre le mot de passe d'application WebDAV dans le trousseau sécurisé."""
    try:
        backend = secrets_mod.set_secret("webdav", value, config_dir=config_dir)
    except secrets_mod.SecretsError as exc:
        raise SettingsError(str(exc)) from exc
    return {
        "has_password": True,
        "password_masked": secrets_mod.mask_secret(value),
        "backend": backend,
    }


def remove_webdav_password(config_dir: Path | None = None) -> dict[str, Any]:
    """Supprime le mot de passe d'application WebDAV."""
    try:
        secrets_mod.delete_secret("webdav", config_dir=config_dir)
    except secrets_mod.SecretsError as exc:
        raise SettingsError(str(exc)) from exc
    return {"has_password": False, "password_masked": ""}


def test_webdav(
    url: str | None = None,
    username: str | None = None,
    password: str | None = None,
    config_dir: Path | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """Teste la connexion WebDAV (utilise les valeurs saisies ou enregistrées)."""
    from core.webdav_sync import test_connection as webdav_test

    eff_url = (url if url is not None else str(config.get("integrations", "webdav_url", "") or "")).strip()
    eff_user = (username if username is not None else str(config.get("integrations", "webdav_username", "") or "")).strip()
    eff_pw = password if (password is not None and password.strip()) else (secrets_mod.get_secret("webdav", config_dir=config_dir) or "")
    return webdav_test(eff_url, eff_user, eff_pw, transport=transport)


def ui_template_context() -> dict[str, Any]:
    """Apparence appliquée côté serveur dans ``base.html`` (``data-theme`` / ``data-density``)."""
    try:
        prefs = config.ui_preferences()
    except Exception:  # une page doit toujours pouvoir s'afficher
        prefs = {"theme": "light", "density": "comfortable", "first_run_done": True}
    return {
        "theme": prefs["theme"],
        # Valeurs historiques des attributs HTML / CSS : "confort" | "compact"
        "density_attr": "compact" if prefs["density"] == "compact" else "confort",
        "first_run_done": prefs["first_run_done"],
    }
