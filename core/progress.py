# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rapport de progression découplé de l'interface (Web, CLI, tests).

Les traitements longs (génération, correction, export…) reçoivent un objet respectant
le protocole :class:`ProgressReporter` plutôt qu'un widget concret. Cela permet de
réutiliser le même code métier depuis l'interface Web, la ligne de commande ou les tests.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "CallbackProgressReporter",
    "NullProgressReporter",
    "ProgressReporter",
]


@runtime_checkable
class ProgressReporter(Protocol):
    """Contrat minimal d'un rapporteur de progression."""

    def update(self, pct: float, message: str = "", **data: Any) -> None:
        """Signale l'avancement global (``pct`` entre 0 et 100) avec un message optionnel."""
        ...

    def log(self, line: str, level: str = "info") -> None:
        """Ajoute une ligne de journal (``level`` : ``debug``, ``info``, ``warning``, ``error``)."""
        ...

    def cancelled(self) -> bool:
        """Indique si l'utilisateur a demandé l'annulation du traitement en cours."""
        ...


class NullProgressReporter:
    """Implémentation neutre : ignore tout et n'est jamais annulée.

    Sans état, elle est naturellement thread-safe et peut être partagée librement.
    """

    __slots__ = ()

    def update(self, pct: float, message: str = "", **data: Any) -> None:
        """Ne fait rien."""

    def log(self, line: str, level: str = "info") -> None:
        """Ne fait rien."""

    def cancelled(self) -> bool:
        """Retourne toujours ``False``."""
        return False


def _clamp_pct(pct: float) -> float:
    """Ramène un pourcentage dans l'intervalle [0, 100]."""
    try:
        value = float(pct)
    except (TypeError, ValueError):
        return 0.0
    if value != value:  # NaN
        return 0.0
    return max(0.0, min(100.0, value))


class CallbackProgressReporter:
    """Rapporteur qui délègue à des callbacks optionnels.

    Pratique pour relayer la progression (les callbacks sont exécutés dans le thread
    appelant) ou pour capturer les événements dans des tests.

    :param on_update: appelé avec ``(pct, message, data)`` ; ``pct`` est borné à [0, 100].
    :param on_log: appelé avec ``(line, level)``.
    :param is_cancelled: interrogé par :meth:`cancelled` en plus du drapeau interne.
    """

    def __init__(
        self,
        on_update: Callable[[float, str, dict[str, Any]], None] | None = None,
        on_log: Callable[[str, str], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> None:
        self._on_update = on_update
        self._on_log = on_log
        self._is_cancelled = is_cancelled
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._last_pct = 0.0
        self._last_message = ""

    @property
    def last_pct(self) -> float:
        """Dernier pourcentage reçu (borné)."""
        with self._lock:
            return self._last_pct

    @property
    def last_message(self) -> str:
        """Dernier message de progression reçu."""
        with self._lock:
            return self._last_message

    def update(self, pct: float, message: str = "", **data: Any) -> None:
        """Mémorise l'état puis transmet au callback ``on_update`` s'il existe."""
        value = _clamp_pct(pct)
        with self._lock:
            self._last_pct = value
            self._last_message = message
        if self._on_update is not None:
            self._on_update(value, message, dict(data))

    def log(self, line: str, level: str = "info") -> None:
        """Transmet la ligne au callback ``on_log`` s'il existe."""
        if self._on_log is not None:
            self._on_log(line, level)

    def cancel(self) -> None:
        """Demande l'annulation (thread-safe)."""
        self._cancel_event.set()

    def cancelled(self) -> bool:
        """Vrai si :meth:`cancel` a été appelée ou si ``is_cancelled()`` renvoie vrai."""
        if self._cancel_event.is_set():
            return True
        if self._is_cancelled is not None:
            return bool(self._is_cancelled())
        return False
