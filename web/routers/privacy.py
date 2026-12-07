# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tableau de bord de confidentialité (RGPD).

Expose l'état des moteurs d'IA disponibles **sans jamais divulguer de secret ni de chemin**,
le journal en mémoire des appels sortants, et un verrou « local uniquement » qui interdit
tout appel distant pour la durée de la session.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections import deque
from typing import Any

from fastapi import APIRouter, Request

from core import config

__all__ = ["PrivacyState", "RemoteCallBlockedError", "router"]

MODE_LOCAL = "local"
MODE_LOCAL_LOCKED = "local-verrouille"
MODE_REMOTE = "distant"


class RemoteCallBlockedError(RuntimeError):
    """Levée lorsqu'un appel distant est tenté alors que le verrou local est actif."""


class PrivacyState:
    """État de confidentialité de la session (en mémoire, thread-safe)."""

    def __init__(self, max_log: int = 200) -> None:
        self._lock = threading.Lock()
        self._local_only = False
        self._journal: deque[dict[str, Any]] = deque(maxlen=max_log)

    @property
    def local_only(self) -> bool:
        with self._lock:
            return self._local_only

    def lock_local_only(self) -> None:
        with self._lock:
            self._local_only = True

    @property
    def mode(self) -> str:
        with self._lock:
            if self._local_only:
                return MODE_LOCAL_LOCKED
            return MODE_REMOTE if self._journal else MODE_LOCAL

    def record_call(self, provider: str, purpose: str = "") -> None:
        """Journalise un appel sortant (sans contenu) ; refuse si le verrou local est actif."""
        with self._lock:
            if self._local_only:
                raise RemoteCallBlockedError(f"Appel distant vers {provider} bloqué (mode local verrouillé)")
            self._journal.append({"ts": time.time(), "fournisseur": provider, "usage": purpose})

    def journal(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._journal)


def _albert_configured() -> bool:
    try:
        if config.albert_api_key():  # repli historique ALBERT_API_KEY (.env / environnement)
            return True
        from core.secrets import get_secret

        return bool(get_secret("albert"))  # trousseau système ou secrets.env (0600)
    except Exception:
        return False


def detect_providers() -> dict[str, dict[str, Any]]:
    """Disponibilité des moteurs (booléens uniquement : aucun chemin ni clé exposé)."""
    return {
        "ollama": {"disponible": shutil.which("ollama") is not None, "categorie": "local"},
        "albert": {"disponible": _albert_configured(), "categorie": "souverain"},
        "claude": {"disponible": shutil.which("claude") is not None, "categorie": "cloud"},
        "agy": {"disponible": shutil.which("agy") is not None, "categorie": "cloud"},
    }


def snapshot(state: PrivacyState) -> dict[str, Any]:
    local_only = state.local_only
    return {
        "etat": state.mode,
        "local_uniquement": local_only,
        "distant_autorise": not local_only,
        "fournisseurs": detect_providers(),
        "journal": state.journal(),
    }


router = APIRouter(prefix="/api/confidentialite", tags=["confidentialite"])


@router.get("/etat")
async def privacy_status(request: Request) -> dict[str, Any]:
    return snapshot(request.app.state.privacy_state)


@router.post("/couper-distant")
async def cut_remote(request: Request) -> dict[str, Any]:
    state: PrivacyState = request.app.state.privacy_state
    state.lock_local_only()
    return snapshot(state)
