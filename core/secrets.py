# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stockage des clés d'API de QCM Studio (trousseau système, repli ``secrets.env`` 0600).

Ordre d'utilisation :

1. ``keyring`` (service ``qcm-studio``) s'il est installé **et** qu'un vrai trousseau est
   disponible (Secret Service / KWallet sous Linux, Trousseau macOS, Credential Manager Windows) ;
2. sinon ``<config_dir>/secrets.env`` (``~/.config/qcm-studio/secrets.env``), lignes
   ``CLE=VALEUR`` créées avec les permissions ``0600``.

Garde-fous :

* le fichier de repli est **refusé** (:class:`InsecureSecretsFileError`) si ses permissions POSIX
  sont plus larges que ``0600`` ou s'il s'agit d'un lien symbolique ;
* aucune valeur de secret n'est jamais journalisée ni incluse dans un message d'erreur ;
  utiliser :func:`mask_secret` pour tout affichage (``••••abcd``).

La variable d'environnement ``QCM_STUDIO_SECRETS_BACKEND`` (``auto`` | ``keyring`` | ``file``)
permet de forcer un moteur (``file`` est utile en environnement sans session graphique).
"""

from __future__ import annotations

import logging
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "BACKEND_ENV_VAR",
    "BACKEND_FILE",
    "BACKEND_KEYRING",
    "SECRETS_FILENAME",
    "SERVICE_NAME",
    "InsecureSecretsFileError",
    "SecretsError",
    "active_backend",
    "delete_secret",
    "get_secret",
    "mask_secret",
    "secrets_file",
    "set_secret",
]

SERVICE_NAME = "qcm-studio"
SECRETS_FILENAME = "secrets.env"
BACKEND_ENV_VAR = "QCM_STUDIO_SECRETS_BACKEND"
BACKEND_KEYRING = "keyring"
BACKEND_FILE = "fichier"

MASK = "••••"
_PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_MAX_SECRET_LEN = 4096


class SecretsError(RuntimeError):
    """Erreur de stockage des secrets (le message ne contient jamais la valeur du secret)."""


class InsecureSecretsFileError(SecretsError):
    """``secrets.env`` est lisible par d'autres utilisateurs (permissions > 0600) ou est un lien."""


# --------------------------------------------------------------------------- utilitaires


def mask_secret(value: str | None) -> str:
    """Forme masquée d'un secret : ``••••abcd`` (4 derniers caractères), ``""`` si vide.

    Les secrets courts (< 12 caractères) sont entièrement masqués pour ne rien divulguer.
    """
    if not value:
        return ""
    clean = str(value).strip()
    if not clean:
        return ""
    if len(clean) < 12:
        return MASK
    return MASK + clean[-4:]


def _normalize_provider(provider: str) -> str:
    clean = (provider or "").strip().lower()
    if not _PROVIDER_RE.match(clean):
        raise SecretsError(f"Identifiant de fournisseur invalide : {provider!r}")
    return clean


def _env_key(provider: str) -> str:
    return provider.upper().replace("-", "_") + "_API_KEY"


def _validate_value(value: str) -> str:
    if not isinstance(value, str):
        raise SecretsError("Le secret doit être une chaîne de caractères.")
    clean = value.strip()
    if not clean:
        raise SecretsError("Secret vide refusé.")
    if len(clean) > _MAX_SECRET_LEN:
        raise SecretsError("Secret trop long.")
    if any(ch in clean for ch in ("\n", "\r", "\x00")):
        raise SecretsError("Le secret ne doit pas contenir de retour à la ligne.")
    return clean


def _config_dir(config_dir: str | os.PathLike[str] | None) -> Path:
    if config_dir is not None:
        return Path(config_dir)
    from core.paths import resolve_paths

    return resolve_paths().config_dir


def secrets_file(config_dir: str | os.PathLike[str] | None = None) -> Path:
    """Chemin du fichier de repli ``<config_dir>/secrets.env``."""
    return _config_dir(config_dir) / SECRETS_FILENAME


# --------------------------------------------------------------------------- moteur keyring


def _load_keyring() -> Any | None:
    """Module ``keyring`` utilisable, ou ``None`` (absent, trousseau factice ou en échec)."""
    try:
        import keyring
    except Exception:  # ImportError, mais aussi erreurs d'initialisation de backends tiers
        return None
    try:
        backend = keyring.get_keyring()
    except Exception as exc:
        logger.debug("keyring indisponible : %s", type(exc).__name__)
        return None
    module = type(backend).__module__ or ""
    # keyring.backends.fail / null : aucun trousseau réel (session sans D-Bus, conteneur…).
    if module.startswith(("keyring.backends.fail", "keyring.backends.null")):
        return None
    try:
        if float(getattr(backend, "priority", 1)) <= 0:
            return None
    except (TypeError, ValueError):
        pass
    return keyring


def _requested_backend() -> str:
    value = (os.environ.get(BACKEND_ENV_VAR) or "auto").strip().lower()
    if value in {"file", "fichier", "env"}:
        return "file"
    if value == "keyring":
        return "keyring"
    return "auto"


def _keyring_or_none() -> Any | None:
    if _requested_backend() == "file":
        return None
    return _load_keyring()


def active_backend() -> str:
    """Moteur effectivement utilisé pour les nouveaux secrets : ``keyring`` ou ``fichier``."""
    return BACKEND_KEYRING if _keyring_or_none() is not None else BACKEND_FILE


# --------------------------------------------------------------------------- moteur fichier


def _check_file_security(path: Path) -> bool:
    """Vrai si le fichier existe et est sûr ; faux s'il n'existe pas ; lève sinon."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise InsecureSecretsFileError(
            f"{path} n'est pas un fichier ordinaire : lecture des secrets refusée."
        )
    if os.name == "posix":
        if st.st_mode & 0o077:
            raise InsecureSecretsFileError(
                f"Permissions trop larges sur {path} ({stat.S_IMODE(st.st_mode):04o}) : "
                f"lecture refusée. Corrigez avec : chmod 600 {path}"
            )
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise InsecureSecretsFileError(f"{path} n'appartient pas à l'utilisateur courant.")
    return True


def _read_file(path: Path) -> dict[str, str]:
    if not _check_file_security(path):
        return {}
    values: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export ") :].strip()
                val = val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
                    val = val[1:-1]
                if key:
                    values[key] = val
    except OSError as exc:
        raise SecretsError(f"Lecture impossible de {path} ({type(exc).__name__}).") from exc
    return values


def _write_file(path: Path, values: dict[str, str]) -> None:
    """Réécriture atomique du fichier (créé en 0600, dossier parent en 0700)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lines = [
        "# QCM Studio — clés d'API (repli sans trousseau système). Ne pas partager.\n",
        *(f"{key}={val}\n" for key, val in sorted(values.items())),
    ]
    # mkstemp crée le fichier en 0600 (O_EXCL) : la valeur n'est jamais lisible par un tiers.
    fd, tmp_name = tempfile.mkstemp(prefix=".secrets-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------- API publique


def get_secret(provider: str, *, config_dir: str | os.PathLike[str] | None = None) -> str | None:
    """Secret du fournisseur (trousseau puis ``secrets.env``), ``None`` s'il n'est pas défini.

    Lève :class:`InsecureSecretsFileError` si ``secrets.env`` doit être lu mais que ses
    permissions sont trop larges.
    """
    name = _normalize_provider(provider)
    kr = _keyring_or_none()
    if kr is not None:
        try:
            value = kr.get_password(SERVICE_NAME, name)
        except Exception as exc:
            logger.warning("Lecture du trousseau impossible (%s) : repli fichier.", type(exc).__name__)
            value = None
        if value:
            return value
    value = _read_file(secrets_file(config_dir)).get(_env_key(name))
    return value or None


def set_secret(provider: str, value: str, *, config_dir: str | os.PathLike[str] | None = None) -> str:
    """Enregistre le secret ; renvoie le moteur utilisé (``keyring`` ou ``fichier``)."""
    name = _normalize_provider(provider)
    clean = _validate_value(value)
    kr = _keyring_or_none()
    if kr is not None:
        try:
            kr.set_password(SERVICE_NAME, name, clean)
        except Exception as exc:
            logger.warning("Écriture dans le trousseau impossible (%s) : repli fichier.", type(exc).__name__)
        else:
            # Évite qu'une ancienne valeur du fichier de repli ne survive au changement de moteur.
            path = secrets_file(config_dir)
            try:
                values = _read_file(path)
                if _env_key(name) in values:
                    values.pop(_env_key(name))
                    _write_file(path, values)
            except SecretsError as exc:
                logger.warning("Nettoyage de %s ignoré : %s", path.name, type(exc).__name__)
            logger.info("Secret %s enregistré dans le trousseau système.", name)
            return BACKEND_KEYRING
    path = secrets_file(config_dir)
    values = _read_file(path)
    values[_env_key(name)] = clean
    _write_file(path, values)
    logger.info("Secret %s enregistré dans %s (0600).", name, path.name)
    return BACKEND_FILE


def delete_secret(provider: str, *, config_dir: str | os.PathLike[str] | None = None) -> bool:
    """Supprime le secret partout où il est stocké ; vrai si quelque chose a été supprimé."""
    name = _normalize_provider(provider)
    removed = False
    kr = _keyring_or_none()
    if kr is not None:
        try:
            if kr.get_password(SERVICE_NAME, name) is not None:
                kr.delete_password(SERVICE_NAME, name)
                removed = True
        except Exception as exc:
            logger.warning("Suppression dans le trousseau impossible (%s).", type(exc).__name__)
    path = secrets_file(config_dir)
    values = _read_file(path)
    if _env_key(name) in values:
        values.pop(_env_key(name))
        _write_file(path, values)
        removed = True
    return removed
