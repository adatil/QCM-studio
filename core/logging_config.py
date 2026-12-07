#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Configuration centralisée de la journalisation (logging) d'AMC Studio.

Configure le logger racine avec :
  - un gestionnaire console (StreamHandler) ;
  - un fichier rotatif (RotatingFileHandler) dans <logs_dir>/amc_studio.log
    (dossier configurable via config.json -> paths.logs_dir ou AMC_LOGS_DIR).

Usage au démarrage d'un point d'entrée (script CLI, outil) :
    from core.logging_config import setup_logging
    setup_logging()
"""

import logging
import os
from logging.handlers import RotatingFileHandler

from core import config
from core.paths import resolve_paths

DEFAULT_LOG_FILENAME = "amc_studio.log"
DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 Mo par fichier
DEFAULT_BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_HANDLER_MARKER = "_amc_studio_handler"


def _parse_level(level, default=logging.INFO):
    if isinstance(level, int):
        return level
    if isinstance(level, str) and level.strip():
        resolved = getattr(logging, level.strip().upper(), None)
        if isinstance(resolved, int):
            return resolved
    return default


def get_log_file_path(log_dir=None, log_filename=DEFAULT_LOG_FILENAME):
    """Chemin complet du fichier de journalisation."""
    base_dir = log_dir or config.path("paths", "logs_dir")
    if not base_dir:
        base_dir = os.fspath(resolve_paths().logs)
    return os.path.join(base_dir, log_filename)


def setup_logging(
    log_dir=None,
    level=None,
    console_level=None,
    log_filename=DEFAULT_LOG_FILENAME,
    max_bytes=DEFAULT_MAX_BYTES,
    backup_count=DEFAULT_BACKUP_COUNT,
    force=False,
):
    """Initialise la journalisation (console + fichier rotatif).

    Idempotent par défaut : les appels répétés n'ajoutent pas de gestionnaires
    en double, sans toucher aux gestionnaires tiers (ex. pytest caplog).
    Passer force=True pour réinitialiser les gestionnaires AMC Studio.
    """
    root_logger = logging.getLogger()

    existing_amc = [h for h in root_logger.handlers if getattr(h, _HANDLER_MARKER, False)]
    if existing_amc and not force:
        return root_logger

    if force:
        for handler in existing_amc:
            root_logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    env_level = os.environ.get("AMC_LOG_LEVEL")
    file_lvl = _parse_level(level if level is not None else env_level, default=logging.INFO)
    cons_lvl = _parse_level(
        console_level if console_level is not None else env_level,
        default=logging.WARNING,
    )

    root_logger.setLevel(min(file_lvl, cons_lvl))
    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(cons_lvl)
    console_handler.setFormatter(formatter)
    setattr(console_handler, _HANDLER_MARKER, True)
    root_logger.addHandler(console_handler)

    log_path = get_log_file_path(log_dir=log_dir, log_filename=log_filename)
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        file_handler.setLevel(file_lvl)
        file_handler.setFormatter(formatter)
        setattr(file_handler, _HANDLER_MARKER, True)
        root_logger.addHandler(file_handler)
    except OSError as exc:
        root_logger.warning("Impossible d'ouvrir le fichier de log %s : %s", log_path, exc)

    return root_logger


def get_logger(name):
    """Raccourci pour récupérer un logger nommé."""
    return logging.getLogger(name)
