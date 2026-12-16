# SPDX-License-Identifier: AGPL-3.0-or-later
"""Résolution centralisée des chemins de QCM Studio (séparation code / espace de travail).

Deux racines distinctes :

* **application** (``StudioPaths.app``, :func:`code_root`) : code, gabarits LaTeX, ``core/`` —
  considérée comme lecture seule une fois installée ;
* **espace de travail** (``StudioPaths.workspace``) : données personnelles (``data/``,
  ``evaluations/``, ``exports/``, ``scans/``, ``logs/``, banque de questions).

Ordre de résolution de l'espace de travail (:func:`resolve_paths`) :

1. variable d'environnement ``QCM_STUDIO_HOME`` (alias historiques : ``AMC_WORKSPACE``,
   ``AMC_STUDIO_HOME``) ;
2. clé ``workspace`` de ``<config_dir>/config.json`` (``~/.config/qcm-studio/config.json``) ;
3. **mode historique** si ``<app>/data/`` existe : ``workspace = app`` et banque
   ``<app>/src/questions`` si elle existe encore, sinon ``<app>/demo/banque`` (poste de
   développement, rien n'est déplacé) ;
4. sinon ``~/QCM-Studio`` (banque ``<workspace>/banque``).

Une seule source de vérité : la banque réelle vit dans l'espace de travail
(``<workspace>/banque``, dépôt Git privé), le dépôt applicatif ne livre que ``demo/banque``.
Si le mode historique est actif alors qu'un espace de travail existe (clé ``workspace`` de
``config.json`` ou ``~/QCM-Studio``), un avertissement est journalisé
(:func:`legacy_mode_warning`).

Les dossiers de configuration / cache suivent ``platformdirs`` s'il est installé, sinon XDG
(``$XDG_CONFIG_HOME`` / ``$XDG_CACHE_HOME``, défauts ``~/.config`` / ``~/.cache``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "APP_NAME",
    "BANQUE_ENV_VAR",
    "DEFAULT_WORKSPACE_DIRNAME",
    "HOME_ENV_VAR",
    "PORTABLE_MARKER",
    "WORKSPACE_ENV_VARS",
    "StudioPaths",
    "app_file",
    "bank_root",
    "build_tmpdir",
    "code_root",
    "data_dir",
    "evaluations_dir",
    "legacy_mode_warning",
    "make_command",
    "portable_root",
    "questions_dir",
    "resolve_paths",
    "STUDIO_DB_FILENAME",
    "studio_db_path",
    "templates",
    "user_cache_dir",
    "user_config_dir",
    "workspace_root",
]

APP_NAME = "qcm-studio"
DEFAULT_WORKSPACE_DIRNAME = "QCM-Studio"
HOME_ENV_VAR = "QCM_STUDIO_HOME"
BANQUE_ENV_VAR = "QCM_BANQUE_DIR"
PORTABLE_MARKER = "PORTABLE"
# Alias historiques (AMC Studio), consultés après QCM_STUDIO_HOME.
WORKSPACE_ENV_VARS: tuple[str, ...] = ("AMC_WORKSPACE", "AMC_STUDIO_HOME")
CONFIG_FILENAME = "config.json"
# Index SQLite de la banque + base d'activité (core/studio_db.py), toujours reconstructible.
STUDIO_DB_FILENAME = "studio.db"

_CODE_ROOT = Path(__file__).resolve().parent.parent
_JOB_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def code_root() -> Path:
    """Racine du code de l'application (dossier contenant ``core/``)."""
    return _CODE_ROOT


def portable_root(app: str | os.PathLike[str] | None = None) -> Path | None:
    """Retourne la racine du dossier portable si un fichier marqueur ``PORTABLE`` existe.

    Cherche ``<app>/PORTABLE`` puis ``<app.parent>/PORTABLE`` (agencement ZIP portable
    ``QCM-Studio/{PORTABLE,app/,python/,tinytex/,workspace/,config/,cache/}``).
    """
    app_dir = Path(app).resolve() if app is not None else code_root()
    for candidate in (app_dir, app_dir.parent):
        if (candidate / PORTABLE_MARKER).is_file():
            return candidate
    return None


def _as_path(value: str | os.PathLike[str]) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(os.fspath(value)))).resolve()


# --------------------------------------------------------------------------- dossiers utilisateur


def _xdg_dir(env_name: str, fallback: str) -> Path:
    raw = (os.environ.get(env_name) or "").strip()
    # La spécification XDG impose d'ignorer les valeurs relatives.
    base = Path(raw) if raw and os.path.isabs(raw) else Path.home() / fallback
    return base / APP_NAME


def _windows_app_dir(kind: str) -> Path:
    base = (os.environ.get("LOCALAPPDATA") or "").strip()
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / APP_NAME / kind


def user_config_dir() -> Path:
    """Dossier de configuration utilisateur (portable, Windows ``%LOCALAPPDATA%`` ou XDG)."""
    portable = portable_root()
    if portable is not None:
        return portable / "config"
    try:
        from platformdirs import user_config_dir as _pd_config
    except ImportError:
        if os.name == "nt":
            return _windows_app_dir("config")
        return _xdg_dir("XDG_CONFIG_HOME", ".config")
    return Path(_pd_config(APP_NAME, appauthor=False))


def user_cache_dir() -> Path:
    """Dossier de cache utilisateur (portable, Windows ``%LOCALAPPDATA%`` ou XDG)."""
    portable = portable_root()
    if portable is not None:
        return portable / "cache"
    try:
        from platformdirs import user_cache_dir as _pd_cache
    except ImportError:
        if os.name == "nt":
            return _windows_app_dir("cache")
        return _xdg_dir("XDG_CACHE_HOME", ".cache")
    return Path(_pd_cache(APP_NAME, appauthor=False))


# --------------------------------------------------------------------------- StudioPaths


@dataclass(frozen=True)
class StudioPaths:
    """Chemins résolus d'une instance de QCM Studio."""

    app: Path
    workspace: Path
    config_dir: Path
    cache_dir: Path
    legacy: bool = False
    banque_override: Path | None = None

    @property
    def data(self) -> Path:
        return self.workspace / "data"

    @property
    def evaluations(self) -> Path:
        return self.workspace / "evaluations"

    @property
    def banque(self) -> Path:
        """Banque de questions : surcharge ``banque_dir`` (``QCM_BANQUE_DIR`` ou ``config.json``),
        sinon ``<workspace>/banque`` ou, en mode historique, ``<app>/src/questions`` / ``<app>/demo/banque``."""
        if self.banque_override is not None:
            return self.banque_override
        if self.legacy:
            historic = self.app / "src" / "questions"
            return historic if historic.is_dir() else self.app / "demo" / "banque"
        return self.workspace / "banque"

    @property
    def exports(self) -> Path:
        return self.workspace / "exports"

    @property
    def scans(self) -> Path:
        return self.workspace / "scans"

    @property
    def logs(self) -> Path:
        return self.workspace / "logs"

    @property
    def courses(self) -> Path:
        """Supports de cours par défaut (sélecteur de la génération IA)."""
        return self.workspace / "cours"

    @property
    def config_file(self) -> Path:
        return self.config_dir / CONFIG_FILENAME

    @property
    def studio_db(self) -> Path:
        """Index SQLite ``studio.db`` (voir :func:`studio_db_path`)."""
        return studio_db_path(self.workspace)

    def build_dir(self, job: str) -> Path:
        """Dossier de compilation ``<cache_dir>/build/<job>`` (créé à la demande).

        ``job`` est un nom simple (pas de séparateur de chemin) afin de ne jamais sortir du cache.
        """
        if not job or not _JOB_RE.match(job) or job in {".", ".."}:
            raise ValueError(f"Nom de job de compilation invalide : {job!r}")
        path = self.cache_dir / "build" / job
        path.mkdir(parents=True, exist_ok=True)
        return path


def _workspace_from_env() -> Path | None:
    for name in (HOME_ENV_VAR, *WORKSPACE_ENV_VARS):
        value = (os.environ.get(name) or "").strip()
        if value:
            return _as_path(value)
    return None


def _config_payload(config_file: Path) -> dict:
    if not config_file.is_file():
        return {}
    try:
        with open(config_file, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.warning("Configuration %s ignorée (illisible) : %s", config_file, exc)
        return {}
    return payload if isinstance(payload, dict) else {}


def _workspace_from_config(config_file: Path) -> Path | None:
    value = _config_payload(config_file).get("workspace")
    if isinstance(value, str) and value.strip():
        return _as_path(value.strip())
    return None


def _banque_from_env() -> Path | None:
    value = (os.environ.get(BANQUE_ENV_VAR) or "").strip()
    return _as_path(value) if value else None


def _banque_from_config(config_file: Path) -> Path | None:
    payload = _config_payload(config_file)
    value = payload.get("banque_dir")
    if not (isinstance(value, str) and value.strip()):
        paths_sec = payload.get("paths")
        if isinstance(paths_sec, dict):
            value = paths_sec.get("banque_dir")
    if isinstance(value, str) and value.strip():
        return _as_path(value.strip())
    return None


def resolve_paths(app: str | os.PathLike[str] | None = None) -> StudioPaths:
    """Résout les chemins de QCM Studio (voir l'ordre de priorité dans la docstring du module).

    ``app`` permet de simuler une autre racine applicative (tests) ; défaut : :func:`code_root`.
    """
    app_dir = Path(app).resolve() if app is not None else code_root()
    portable = portable_root(app_dir)
    if portable is not None:
        config_dir = portable / "config"
        cache_dir = portable / "cache"
    else:
        config_dir = user_config_dir()
        cache_dir = user_cache_dir()

    workspace = _workspace_from_env() or _workspace_from_config(config_dir / CONFIG_FILENAME)
    if workspace is not None:
        # Pointer explicitement l'espace de travail sur le code revient au mode historique.
        legacy = workspace == app_dir
    elif portable is not None:
        workspace, legacy = (portable / "workspace").resolve(), False
    elif (app_dir / "data").is_dir():
        workspace, legacy = app_dir, True
    else:
        workspace, legacy = (Path.home() / DEFAULT_WORKSPACE_DIRNAME).resolve(), False

    banque_override = _banque_from_env() or _banque_from_config(config_dir / CONFIG_FILENAME)
    paths = StudioPaths(
        app=app_dir,
        workspace=workspace,
        config_dir=config_dir,
        cache_dir=cache_dir,
        legacy=legacy,
        banque_override=banque_override,
    )
    if legacy:
        legacy_mode_warning(paths)
    return paths


# Avertissements « mode historique » déjà journalisés (un seul par couple app / espace ignoré).
_LEGACY_WARNED: set[tuple[Path, tuple[Path, ...]]] = set()


def legacy_mode_warning(
    paths: StudioPaths | None = None,
    *,
    log: bool = True,
    once: bool = True,
    bank: Path | None = None,
) -> str | None:
    """Signale le mode historique (``base_dir`` = dépôt) quand un espace de travail existe ailleurs.

    Un espace de travail « existant » est la clé ``workspace`` de ``<config_dir>/config.json``
    (si elle désigne un dossier autre que l'application) ou ``~/QCM-Studio``. Dans ce cas la banque
    et les données de cet espace sont ignorées : risque de travailler sur une mauvaise source.

    Retourne le message (``None`` si rien à signaler) et le journalise en ``WARNING`` (une seule
    fois par configuration si ``once``). ``bank`` : banque réellement utilisée si elle diffère de
    ``paths.banque`` (ex. ``base_dir`` forcé sur le dépôt).
    """
    paths = paths if paths is not None else resolve_paths()
    if not paths.legacy:
        return None
    shadowed: list[Path] = []
    configured = _workspace_from_config(paths.config_file)
    if configured is not None and configured != paths.app and configured.is_dir():
        shadowed.append(configured)
    default = Path.home() / DEFAULT_WORKSPACE_DIRNAME
    if default.is_dir():
        default = default.resolve()
        if default != paths.app and default not in shadowed:
            shadowed.append(default)
    if not shadowed:
        return None
    message = (
        f"Mode historique actif : l'espace de travail est le dépôt applicatif ({paths.app}) et la "
        f"banque utilisée est {bank if bank is not None else paths.banque}, alors qu'un espace de "
        f"travail existe ({', '.join(map(str, shadowed))}) : ses données (data/, evaluations/…) "
        f"et éventuellement sa banque sont IGNORÉES. "
        f"Définir {HOME_ENV_VAR} ou la clé « workspace » de {paths.config_file} pour l'utiliser."
    )
    key = (paths.app, tuple(shadowed))
    if log and (not once or key not in _LEGACY_WARNED):
        _LEGACY_WARNED.add(key)
        logger.warning(message)
    return message


# --------------------------------------------------------------------------- compilation via make


def make_command(
    paths: StudioPaths,
    target: str,
    build_dir: str | os.PathLike[str],
    *variables: str,
    banque: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Commande ``make -C <build_dir> -f <app>/Makefile <target> APP_DIR=… DATA_DIR=…``.

    Le Makefile exporte ``TEXINPUTS=.:<app>/:<app>/core//:<app>/src//:`` pour trouver les gabarits.
    ``banque`` (facultatif) fixe ``BANQUE_DIR`` ; défaut côté Makefile : ``<app>/demo/banque``.
    """
    cmd = [
        "make",
        "--no-print-directory",
        "-C",
        os.fspath(build_dir),
        "-f",
        os.fspath(paths.app / "Makefile"),
        target,
        f"APP_DIR={paths.app}/",
        f"DATA_DIR={paths.data}",
    ]
    if banque is not None:
        cmd.append(f"BANQUE_DIR={os.fspath(banque)}")
    cmd.extend(variables)
    return cmd


# --------------------------------------------------------------------------- API historique (R2)


def workspace_root(override: str | os.PathLike[str] | None = None) -> Path:
    """Racine de l'espace de travail.

    Priorité : ``override`` > :func:`resolve_paths` (``$QCM_STUDIO_HOME``, ``$AMC_WORKSPACE``,
    ``$AMC_STUDIO_HOME``, ``config.json``, mode historique, ``~/QCM-Studio``).
    """
    if override:
        return _as_path(override)
    return resolve_paths().workspace


def app_file(base_dir: str | os.PathLike[str] | None, *parts: str) -> Path:
    """Ressource applicative ``<base_dir>/<parts>`` si elle existe, sinon ``<code_root>/<parts>``.

    Permet aux fonctions qui reçoivent l'espace de travail (``base_dir``) de retrouver les
    gabarits (``core/``, ``src/preamble.tex``…) quand celui-ci est séparé du code.
    """
    if base_dir is not None:
        candidate = Path(base_dir).resolve().joinpath(*parts)
        if candidate.exists():
            return candidate
    return code_root().joinpath(*parts)


def questions_dir(base_dir: str | os.PathLike[str] | None = None) -> Path:
    """Alias historique de :func:`bank_root` (banque active, jamais une copie cachée du code).

    Autrefois repli sur ``<code>/src/questions`` : supprimé (une seule source de vérité).
    """
    return bank_root(base_dir)


def bank_root(
    base_dir: str | os.PathLike[str] | None = None,
    banque_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Banque de questions active (racine contenant ``<niveau>/<matière>/<thème>.tex``).

    Priorité :

    1. ``banque_dir`` explicite ;
    2. ``<base_dir>/banque`` s'il existe (espace de travail séparé, ex. ``~/QCM-Studio``) ;
    3. ``<base_dir>/src/questions`` s'il existe (mode historique, tests isolés) ;
    4. :func:`resolve_paths` ``.banque`` si ``base_dir`` est absent ou désigne l'espace de travail
       / l'application courants ;
    5. sinon ``<base_dir>/src/questions`` (comportement historique, même s'il n'existe pas).
    """
    if banque_dir is not None:
        return _as_path(banque_dir)
    paths = resolve_paths()
    if base_dir is None or Path(base_dir).resolve() in (paths.workspace, paths.app):
        if paths.banque_override is not None:
            return paths.banque_override
    if base_dir is not None:
        base = Path(base_dir).resolve()
        for candidate in (base / "banque", base / "src" / "questions"):
            if candidate.is_dir():
                return candidate
    if base_dir is None or Path(base_dir).resolve() in (paths.workspace, paths.app):
        return paths.banque
    return Path(base_dir).resolve() / "src" / "questions"


def data_dir(workspace: str | os.PathLike[str] | None = None) -> Path:
    """Dossier ``data/`` (listes d'élèves) de l'espace de travail."""
    return workspace_root(workspace) / "data"


def evaluations_dir(workspace: str | os.PathLike[str] | None = None) -> Path:
    """Dossier ``evaluations/`` (archives des évaluations) de l'espace de travail."""
    return workspace_root(workspace) / "evaluations"


def studio_db_path(workspace: str | os.PathLike[str] | None = None) -> Path:
    """Base SQLite ``studio.db`` (index de la banque + suivi) de l'espace de travail.

    ``<workspace>/studio.db`` en règle générale. Si l'espace de travail est le dépôt applicatif
    (mode historique), la base va dans le cache utilisateur (``<cache>/studio-<hash>.db``) afin de
    ne jamais rien écrire dans le code. La base est un index dérivé : la supprimer est sans risque.
    """
    ws = workspace_root(workspace)
    if ws == code_root():
        import hashlib

        digest = hashlib.sha1(os.fspath(ws).encode("utf-8")).hexdigest()[:12]
        return user_cache_dir() / f"studio-{digest}.db"
    return ws / STUDIO_DB_FILENAME


def templates(base_dir: str | os.PathLike[str] | None = None) -> tuple[Path, Path]:
    """``(main.template.tex, src/preamble.tex)`` de ``base_dir`` (défaut : racine du code).

    L'existence des fichiers n'est pas vérifiée : c'est à l'appelant de le faire.
    """
    base = Path(base_dir).resolve() if base_dir is not None else code_root()
    return base / "main.template.tex", base / "src" / "preamble.tex"


def build_tmpdir(prefix: str = "amc_build_") -> tempfile.TemporaryDirectory[str]:
    """Dossier temporaire isolé pour une compilation (supprimé à la sortie du ``with``)."""
    return tempfile.TemporaryDirectory(prefix=prefix)
