# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exécution des tâches longues en arrière-plan et diffusion de leur progression (SSE).

Chaque tâche reçoit un :class:`WebProgressReporter` en **premier argument positionnel** :

    def generer(reporter, projet):
        reporter.update(10, "Compilation…")
        if reporter.cancelled():
            return None
        ...

    jid = manager.submit(generer, "projet-a", label="Génération du sujet")

Les événements (``status``, ``progress``, ``log``, ``done``, ``error``, ``cancelled``) sont
numérotés à partir de 0 et conservés : un client SSE qui se reconnecte avec
``Last-Event-ID`` reçoit uniquement les événements manquants.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from core.progress import _clamp_pct

__all__ = [
    "TERMINAL_EVENTS",
    "Job",
    "JobEvent",
    "JobManager",
    "WebProgressReporter",
    "format_sse",
]

logger = logging.getLogger(__name__)

PENDING = "pending"
RUNNING = "running"
DONE = "done"
ERROR = "error"
CANCELLED = "cancelled"
FINISHED_STATUSES = frozenset({DONE, ERROR, CANCELLED})
TERMINAL_EVENTS = frozenset({"done", "error", "cancelled"})


@dataclass(frozen=True, slots=True)
class JobEvent:
    """Événement horodaté d'une tâche."""

    id: int
    event: str
    data: dict[str, Any]
    ts: float


def _json_dumps(data: Any) -> str:
    """Sérialisation JSON compacte sur une seule ligne (repli ``str`` pour l'exotique)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)


def format_sse(event: JobEvent) -> str:
    """Formate un événement selon le protocole Server-Sent Events."""
    return f"id: {event.id}\nevent: {event.event}\ndata: {_json_dumps(event.data)}\n\n"


class Job:
    """État d'une tâche et historique rejouable de ses événements (thread-safe)."""

    def __init__(self, label: str = "") -> None:
        self.id = uuid.uuid4().hex[:12]
        self.label = label or "Tâche"
        self.status = PENDING
        self.pct = 0.0
        self.message = ""
        self.result: Any = None
        self.error: str | None = None
        self.created_at = time.time()
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.future: Future[Any] | None = None
        self._events: list[JobEvent] = []
        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._finished_event = threading.Event()

    # ------------------------------------------------------------------ événements
    def add_event(self, event: str, data: dict[str, Any] | None = None) -> JobEvent:
        with self._lock:
            evt = JobEvent(id=len(self._events), event=event, data=dict(data or {}), ts=time.time())
            self._events.append(evt)
            return evt

    def events_after(self, last_id: int = -1) -> list[JobEvent]:
        """Événements d'identifiant strictement supérieur à ``last_id``."""
        start = max(last_id + 1, 0)
        with self._lock:
            return self._events[start:]

    @property
    def event_count(self) -> int:
        with self._lock:
            return len(self._events)

    # ------------------------------------------------------------------ cycle de vie
    @property
    def is_finished(self) -> bool:
        return self.status in FINISHED_STATUSES

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def _set_running(self) -> None:
        with self._lock:
            self.status = RUNNING
            self.started_at = time.time()
        self.add_event("status", {"status": RUNNING})

    def _finish(self, status: str, event: str, data: dict[str, Any]) -> None:
        # Statut et événement terminal publiés atomiquement : un flux SSE ne peut pas
        # observer « terminé » sans trouver l'événement final dans l'historique.
        with self._lock:
            if self.status in FINISHED_STATUSES:
                return
            self.status = status
            self.finished_at = time.time()
            if status == DONE:
                self.pct = 100.0
            self.add_event(event, {"status": status, **data})
        self._finished_event.set()

    def wait(self, timeout: float | None = None) -> bool:
        """Bloque jusqu'à la fin de la tâche ; vrai si elle est terminée."""
        return self._finished_event.wait(timeout)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "label": self.label,
                "status": self.status,
                "pct": round(self.pct, 1),
                "message": self.message,
                "error": self.error,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "cancel_requested": self._cancel_event.is_set(),
                "last_event_id": len(self._events) - 1,
            }


class WebProgressReporter:
    """Implémentation de :class:`core.progress.ProgressReporter` alimentant un :class:`Job`."""

    def __init__(self, job: Job) -> None:
        self._job = job

    def update(self, pct: float, message: str = "", **data: Any) -> None:
        value = _clamp_pct(pct)
        self._job.pct = value
        self._job.message = message
        self._job.add_event("progress", {"pct": value, "message": message, **data})

    def log(self, line: str, level: str = "info") -> None:
        self._job.add_event("log", {"line": str(line), "level": level})

    def cancelled(self) -> bool:
        return self._job.cancel_requested


class JobManager:
    """Pool de tâches (2 en parallèle par défaut) avec historique borné."""

    def __init__(self, max_workers: int = 2, max_history: int = 100) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="amc-job")
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._max_history = max_history

    def submit(self, fn: Callable[..., Any], *args: Any, label: str = "", **kwargs: Any) -> str:
        """Planifie ``fn(reporter, *args, **kwargs)`` et renvoie l'identifiant de la tâche."""
        job = Job(label=label or getattr(fn, "__name__", "Tâche"))
        job.add_event("status", {"status": PENDING, "label": job.label})
        with self._lock:
            self._jobs[job.id] = job
            self._prune_locked()
        job.future = self._executor.submit(self._run, job, fn, args, kwargs)
        return job.id

    def _run(self, job: Job, fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        if job.cancel_requested:
            job._finish(CANCELLED, "cancelled", {})
            return
        job._set_running()
        reporter = WebProgressReporter(job)
        try:
            result = fn(reporter, *args, **kwargs)
        except Exception as exc:
            logger.exception("Échec de la tâche %s (%s)", job.id, job.label)
            job.error = str(exc) or exc.__class__.__name__
            job._finish(ERROR, "error", {"error": job.error})
            return
        if job.cancel_requested:
            job._finish(CANCELLED, "cancelled", {})
            return
        job.result = result
        job._finish(DONE, "done", {"result": result})

    def _prune_locked(self) -> None:
        if len(self._jobs) <= self._max_history:
            return
        finished = sorted((j for j in self._jobs.values() if j.is_finished), key=lambda j: j.created_at)
        for job in finished[: len(self._jobs) - self._max_history]:
            del self._jobs[job.id]

    def get(self, jid: str) -> Job | None:
        with self._lock:
            return self._jobs.get(jid)

    def list_recent(self, limit: int = 20) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs[: max(limit, 0)]

    def cancel(self, jid: str) -> bool:
        """Demande l'annulation ; faux si la tâche est inconnue ou déjà terminée."""
        job = self.get(jid)
        if job is None or job.is_finished:
            return False
        job.request_cancel()
        job.add_event("log", {"line": "Annulation demandée", "level": "warning"})
        if job.future is not None and job.future.cancel():
            # Jamais démarrée : _run ne s'exécutera pas, on clôt nous-mêmes.
            job._finish(CANCELLED, "cancelled", {})
        return True

    async def stream(
        self,
        jid: str,
        last_id: int = -1,
        poll_interval: float = 0.15,
        heartbeat: float = 15.0,
    ) -> AsyncIterator[str]:
        """Génère les chunks SSE d'une tâche, en rejouant ceux postérieurs à ``last_id``."""
        job = self.get(jid)
        if job is None:
            yield format_sse(JobEvent(id=0, event="error", data={"error": "Tâche inconnue"}, ts=time.time()))
            return
        yield "retry: 3000\n\n"
        last_sent = time.monotonic()
        while True:
            events = job.events_after(last_id)
            for evt in events:
                last_id = evt.id
                yield format_sse(evt)
                if evt.event in TERMINAL_EVENTS:
                    return
            if events:
                last_sent = time.monotonic()
            elif job.is_finished and not job.events_after(last_id):
                return
            elif time.monotonic() - last_sent >= heartbeat:
                last_sent = time.monotonic()
                yield ": ping\n\n"
            await asyncio.sleep(poll_interval)

    def shutdown(self, wait: bool = False) -> None:
        for job in self.list_recent(limit=self._max_history):
            if not job.is_finished:
                job.request_cancel()
                if job.future is not None and job.future.cancel():
                    job._finish(CANCELLED, "cancelled", {})
        self._executor.shutdown(wait=wait, cancel_futures=True)
