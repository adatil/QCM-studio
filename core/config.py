#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Configuration centralisée d'AMC Studio.

Ordre de priorité (le dernier gagne) :
  1. valeurs par défaut ci-dessous (DEFAULTS) ;
  2. fichier JSON : $AMC_CONFIG s'il est défini, sinon <projet>/config.json en mode historique
     (core.paths) ou ~/.config/qcm-studio/config.json (facultatif, non versionné ;
     voir config.example.json) ;
  2 bis. en mode historique uniquement : les préférences gérées par l'interface
     (USER_CONFIG_KEYS, hors ``workspace``) de ~/.config/qcm-studio/config.json, afin que
     l'écran Paramètres fonctionne sans jamais réécrire <projet>/config.json ;
  3. variables d'environnement (voir ENV_OVERRIDES).

L'écriture passe exclusivement par :func:`save_user_config` (liste blanche, écriture atomique
en 0600 dans ~/.config/qcm-studio/config.json ou $AMC_CONFIG).

Les chemins relatifs (ex. paths.logs_dir) sont résolus depuis l'espace de travail.

Usage :
    from core import config
    config.get("ai", "ollama_ocr_model")      # -> "glm-ocr"
    config.path("paths", "courses_dir")       # -> chemin absolu (~ développé) ou ""
"""

import copy
import json
import logging
import os
import tempfile
import threading

from core.paths import code_root, resolve_paths

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.fspath(code_root())
# Emplacements historiques (mode développement : app/data/ présent)
DEFAULT_CONFIG_FILE = os.path.join(PROJECT_ROOT, "config.json")
DEFAULT_DOTENV_FILE = os.path.join(PROJECT_ROOT, ".env")

DEFAULTS = {
    "paths": {
        # Dossier de la banque de questions ("" = <espace de travail>/banque ; ex. dossier Nextcloud/Nuage).
        "banque_dir": "",
        # Dossier des supports de cours (sélecteur « Cours » de la génération IA).
        # "" = <espace de travail>/cours ; ex. "~/MesCours" dans config.json ou AMC_COURSES_DIR.
        "courses_dir": "",
        # PDF officiel des automatismes (BO), proposé automatiquement s'il existe
        "official_bo_pdf": "",
        # Exécutables des CLI d'IA ("" = détection automatique dans le PATH puis emplacement usuel)
        "claude_cli": "",
        "agy_cli": "",
        # Journal de l'application (relatif au projet si non absolu)
        "logs_dir": "logs",
    },
    "ai": {
        # Modèle agy par défaut pour la lecture d'images (réponses courtes, noms en mode cloud)
        "agy_vision_model": "gemini-3.8-flash-high",
        # Modèle agy par défaut pour la génération de questions
        "agy_generation_model": "claude-sonnet-5-5-medium",
        # Modèles proposés dans les menus (clé interne -> identifiant du modèle)
        "agy_models": {
            "gemini_flash": "gemini-3.8-flash-high",
            "gemini_carbon": "gemini-4-carbon-medium",
            "claude_sonnet": "claude-sonnet-5-5-medium",
            "claude_opus": "claude-opus-5-5-medium",
        },
        # Ollama (100 % local)
        "ollama_host": "http://localhost:11434",
        "ollama_ocr_model": "glm-ocr",
        "ollama_vision_model": "qwen2.5vl:3b",
        # Albert API (DINUM / État français, compatible OpenAI ; clé dans le trousseau via /parametres,
        # ALBERT_API_KEY dans .env reste lu pour compatibilité)
        "albert_base_url": "https://albert.api.etalab.gouv.fr/v1",
        "albert_generation_model": "openweight-large",
        "albert_code_model": "openweight-code",
        "albert_vision_model": "openweight-medium",
        "albert_ocr_model": "openweight-ocr",
    },
    "integrations": {
        # URL Éléa/Moodle proposée par défaut pour la synchronisation des notes ("" = aucune)
        "elea_url": "",
        # Synchronisation WebDAV de la banque (Nuage / Nextcloud ; mot de passe dans core.secrets)
        "webdav_url": "",
        "webdav_username": "",
        "webdav_levels": "",
        "webdav_subjects": "",
    },
    "ui": {
        # Apparence de l'interface web (persistée côté serveur : survit au port aléatoire)
        "theme": "light",  # light | dark
        "density": "comfortable",  # comfortable | compact
        # Faux tant que la bannière de premier démarrage n'a pas été masquée
        "first_run_done": False,
    },
}

# Clés modifiables depuis l'interface (save_user_config), en notation pointée section.clé.
USER_CONFIG_KEYS = frozenset(
    {
        "workspace",
        "paths.banque_dir",
        "paths.courses_dir",
        "paths.official_bo_pdf",
        "integrations.elea_url",
        "integrations.webdav_url",
        "integrations.webdav_username",
        "integrations.webdav_levels",
        "integrations.webdav_subjects",
        "ui.theme",
        "ui.density",
        "ui.first_run_done",
    }
)
UI_THEMES = ("light", "dark")
UI_DENSITIES = ("comfortable", "compact")
_MAX_USER_VALUE_LEN = 4096

# variable d'environnement -> (section, clé)
ENV_OVERRIDES = {
    "QCM_BANQUE_DIR": ("paths", "banque_dir"),
    "AMC_COURSES_DIR": ("paths", "courses_dir"),
    "AMC_BO_PDF": ("paths", "official_bo_pdf"),
    "AMC_CLAUDE_CLI": ("paths", "claude_cli"),
    "AMC_AGY_CLI": ("paths", "agy_cli"),
    "AMC_LOGS_DIR": ("paths", "logs_dir"),
    "AMC_AGY_VISION_MODEL": ("ai", "agy_vision_model"),
    "AMC_AGY_GENERATION_MODEL": ("ai", "agy_generation_model"),
    "OLLAMA_HOST": ("ai", "ollama_host"),
    "AMC_OLLAMA_OCR_MODEL": ("ai", "ollama_ocr_model"),
    "AMC_OLLAMA_VISION_MODEL": ("ai", "ollama_vision_model"),
    "ALBERT_BASE_URL": ("ai", "albert_base_url"),
    "AMC_ALBERT_GENERATION_MODEL": ("ai", "albert_generation_model"),
    "AMC_ALBERT_CODE_MODEL": ("ai", "albert_code_model"),
    "AMC_ALBERT_VISION_MODEL": ("ai", "albert_vision_model"),
    "AMC_ALBERT_OCR_MODEL": ("ai", "albert_ocr_model"),
}

_lock = threading.Lock()
_write_lock = threading.Lock()
_warned_legacy: set[tuple[str, tuple[str, ...]]] = set()
_cache = None
_loaded_from = None


def _deep_merge(base, override):
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def _studio_file(legacy_path, filename):
    """``legacy_path`` en mode historique, sinon ``<config_dir>/<filename>`` (core.paths)."""
    studio = resolve_paths()
    return legacy_path if studio.legacy else os.fspath(studio.config_dir / filename)


def config_file_path():
    return os.environ.get("AMC_CONFIG") or _studio_file(DEFAULT_CONFIG_FILE, "config.json")


def dotenv_file_path():
    return os.environ.get("AMC_DOTENV") or _studio_file(DEFAULT_DOTENV_FILE, ".env")


def read_dotenv(path=None):
    """Lit les paires CLE=VALEUR d'un fichier .env (sans dépendance externe).

    Retourne un dict vide si le fichier est absent ou illisible.
    """
    target = path or dotenv_file_path()
    result = {}
    if not target or not os.path.exists(target):
        return result
    try:
        with open(target, encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                    if "=" not in line:
                        continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    result[key] = value
    except OSError as exc:
        logger.warning("Fichier .env illisible (%s) : %s", target, exc)
    return result


def get_env_secret(name, dotenv_path=None):
    """Lit un secret depuis os.environ en priorité, puis depuis .env (jamais mis en cache JSON)."""
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    return (read_dotenv(dotenv_path).get(name) or "").strip()


def _flatten(payload, prefix=""):
    """``{"a": {"b": 1}, "c": 2}`` -> ``{"a.b": 1, "c": 2}`` (dictionnaires non vides aplatis)."""
    flat = {}
    for key, value in (payload or {}).items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            flat.update(_flatten(value, dotted + "."))
        else:
            flat[dotted] = value
    return flat


def _unflatten(flat):
    nested = {}
    for dotted, value in flat.items():
        node = nested
        parts = dotted.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return nested


def _filter_keys(payload, allowed):
    """Sépare les clés autorisées des autres : ``(gardées aplaties, ignorées)``.

    ``allowed`` contient des clés pointées (``ui.theme``) ou des sections entières notées
    ``section.*`` (ex. ``ai.*``). ``payload`` peut être imbriqué ou déjà aplati.
    """
    sections = {key[:-2] for key in allowed if key.endswith(".*")}
    kept, dropped = {}, []
    for dotted, value in _flatten(payload).items():
        section = dotted.split(".", 1)[0]
        if dotted in allowed or ("." in dotted and section in sections):
            kept[dotted] = value
        else:
            dropped.append(dotted)
    return kept, dropped


def _read_json_object(path):
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError("la racine du fichier doit être un objet JSON")
    payload.pop("_comment", None)
    return payload


def _valid_user_value(dotted, value):
    """Validation minimale des clés de :data:`USER_CONFIG_KEYS` (les autres sont acceptées)."""
    if dotted == "ui.theme":
        return value in UI_THEMES
    if dotted == "ui.density":
        return value in UI_DENSITIES
    if dotted == "ui.first_run_done":
        return isinstance(value, bool)
    if dotted in USER_CONFIG_KEYS:
        return isinstance(value, str) and len(value) <= _MAX_USER_VALUE_LEN and not any(
            ord(c) < 32 for c in value
        )
    return True


def _legacy_user_overlay(cfg, main_path):
    """Mode historique : applique les préférences UI de ``~/.config/qcm-studio/config.json``.

    En mode historique, le fichier principal est ``<projet>/config.json`` ; le fichier utilisateur
    ne sert qu'à ``workspace`` et aux clés gérées par l'interface. Toute autre clé y est ignorée :
    un avertissement le signale dans le journal.
    """
    if os.environ.get("AMC_CONFIG"):
        return
    studio = resolve_paths()
    if not studio.legacy:
        return
    user_file = os.fspath(studio.config_dir / "config.json")
    if os.path.abspath(user_file) == os.path.abspath(main_path) or not os.path.isfile(user_file):
        return
    try:
        payload = _read_json_object(user_file)
    except (OSError, ValueError) as exc:
        logger.warning("Configuration utilisateur %s ignorée (illisible) : %s", user_file, exc)
        return
    kept, dropped = _filter_keys(payload, USER_CONFIG_KEYS)
    kept = {k: v for k, v in kept.items() if k != "workspace" and _valid_user_value(k, v)}
    _deep_merge(cfg, _unflatten(kept))
    signature = (user_file, tuple(sorted(dropped)))
    if dropped and signature not in _warned_legacy:
        _warned_legacy.add(signature)  # une seule fois par contenu : pas de répétition à chaque rechargement
        logger.warning(
            "Mode historique (espace de travail = dépôt %s) : clés ignorées dans %s : %s. "
            "Seules %s y sont lues ; placez les autres réglages dans %s, ou passez à un espace "
            "de travail séparé avec « qcm-studio --import ».",
            studio.workspace,
            user_file,
            ", ".join(sorted(dropped)),
            ", ".join(sorted(USER_CONFIG_KEYS)),
            main_path,
        )


def _load():
    global _loaded_from
    cfg = copy.deepcopy(DEFAULTS)
    path = config_file_path()
    _loaded_from = None
    if os.path.exists(path):
        try:
            _deep_merge(cfg, _read_json_object(path))
            _loaded_from = path
        except (OSError, ValueError) as exc:
            logger.error("Configuration %s ignorée (illisible) : %s", path, exc)
    _legacy_user_overlay(cfg, path)
    dotenv_vars = read_dotenv()
    for env, (section, key) in ENV_OVERRIDES.items():
        value = os.environ.get(env) or dotenv_vars.get(env)
        if value:
            cfg.setdefault(section, {})[key] = value
    return cfg


def get_config():
    """Configuration complète (dict), chargée une fois puis mise en cache."""
    global _cache
    with _lock:
        if _cache is None:
            _cache = _load()
        return _cache


def reload_config():
    """Recharge la configuration (fichier + environnement). Utile aux tests."""
    global _cache
    with _lock:
        _cache = _load()
        return _cache


def user_config_file_path():
    """Fichier écrit par :func:`save_user_config` : ``$AMC_CONFIG``, sinon ``<config_dir>/config.json``.

    Contrairement à :func:`config_file_path`, ce n'est jamais ``<projet>/config.json`` : le fichier
    du dépôt (mode historique) n'est jamais réécrit par l'application.
    """
    return os.environ.get("AMC_CONFIG") or os.fspath(resolve_paths().config_dir / "config.json")


def _atomic_write_json(target, payload, *, secure_parent):
    parent = os.path.dirname(os.path.abspath(target))
    created = not os.path.isdir(parent)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    if created or secure_parent:
        os.chmod(parent, 0o700)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(target, 0o600)


def save_user_config(patch, allowed_keys=None):
    """Fusionne ``patch`` dans le config.json utilisateur puis recharge la configuration.

    * ``patch`` : dict imbriqué (``{"ui": {"theme": "dark"}}``) ou aplati (``{"ui.theme": "dark"}``) ;
    * seules les clés de ``allowed_keys`` (défaut : :data:`USER_CONFIG_KEYS`) sont écrites, les
      autres sont ignorées et journalisées ; ``"section.*"`` autorise une section entière ;
    * écriture atomique (fichier temporaire + ``os.replace``), fichier en 0600, dossier de
      configuration en 0700 ;
    * un fichier existant illisible n'est jamais écrasé (``ValueError``).

    Retourne le dict aplati des valeurs effectivement enregistrées.
    """
    if not isinstance(patch, dict):
        raise ValueError("La configuration à enregistrer doit être un objet JSON.")
    allowed = frozenset(allowed_keys) if allowed_keys is not None else USER_CONFIG_KEYS
    kept, dropped = _filter_keys(patch, allowed)
    if dropped:
        logger.warning("Clés de configuration non modifiables ignorées : %s", ", ".join(sorted(dropped)))
    invalid = sorted(k for k, v in kept.items() if not _valid_user_value(k, v))
    if invalid:
        raise ValueError(f"Valeur invalide pour : {', '.join(invalid)}")

    if kept:
        target = user_config_file_path()
        with _write_lock:
            existing = {}
            if os.path.exists(target):
                try:
                    existing = _read_json_object(target)
                except (OSError, ValueError) as exc:
                    raise ValueError(f"Configuration {target} illisible : non modifiée ({exc}).") from exc
            _deep_merge(existing, _unflatten(kept))
            _atomic_write_json(target, existing, secure_parent=not os.environ.get("AMC_CONFIG"))
        logger.info("Configuration utilisateur mise à jour (%s) : %s", target, ", ".join(sorted(kept)))
    reload_config()
    return kept


def loaded_from():
    """Chemin du config.json effectivement chargé (None si valeurs par défaut)."""
    get_config()
    return _loaded_from


def get(section, key, default=None):
    value = get_config().get(section, {}).get(key, default)
    return default if value is None else value


def path(section, key):
    """Chemin développé (~ et variables), absolu ; relatif à l'espace de travail sinon ; "" si vide.

    En mode historique, l'espace de travail est la racine du projet (comportement inchangé).
    """
    raw = get(section, key, "")
    if not raw:
        return ""
    expanded = os.path.expandvars(os.path.expanduser(str(raw)))
    if not os.path.isabs(expanded):
        expanded = os.path.join(os.fspath(resolve_paths().workspace), expanded)
    return os.path.normpath(expanded)


def agy_model(name):
    """Identifiant d'un modèle agy à partir de sa clé interne (ex. 'claude_opus')."""
    models = get("ai", "agy_models", {}) or {}
    return models.get(name) or DEFAULTS["ai"]["agy_models"].get(name, "")


# Raccourcis lisibles
def agy_vision_model():
    return get("ai", "agy_vision_model")


def agy_generation_model():
    return get("ai", "agy_generation_model")


def ollama_host():
    return get("ai", "ollama_host")


def ollama_ocr_model():
    return get("ai", "ollama_ocr_model")


def ollama_vision_model():
    return get("ai", "ollama_vision_model")


def albert_base_url():
    return str(get("ai", "albert_base_url") or "https://albert.api.etalab.gouv.fr/v1").strip().rstrip("/")


def albert_api_key():
    return get_env_secret("ALBERT_API_KEY")


def albert_generation_model():
    return get("ai", "albert_generation_model")


def albert_code_model():
    return get("ai", "albert_code_model")


def albert_vision_model():
    return get("ai", "albert_vision_model")


def albert_ocr_model():
    return get("ai", "albert_ocr_model")


def courses_dir():
    """Supports de cours : valeur configurée, sinon ``<espace de travail>/cours``."""
    return path("paths", "courses_dir") or os.fspath(resolve_paths().courses)


def official_bo_pdf():
    return path("paths", "official_bo_pdf")


def elea_url():
    """URL Éléa/Moodle par défaut (``integrations.elea_url``), "" si non configurée."""
    return str(get("integrations", "elea_url", "") or "").strip()


def ui_preferences():
    """Préférences d'apparence validées (valeur inconnue -> défaut)."""
    theme = get("ui", "theme", "light")
    density = get("ui", "density", "comfortable")
    return {
        "theme": theme if theme in UI_THEMES else "light",
        "density": density if density in UI_DENSITIES else "comfortable",
        "first_run_done": get("ui", "first_run_done", False) is True,
    }
