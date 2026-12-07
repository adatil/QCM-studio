# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verrou coopératif inter-processus pour un dossier de projet / d'évaluation.

Empêche deux processus (serveur Web, outils en ligne de commande…) d'écrire simultanément
dans le même dossier. Le verrou est un fichier ``.amc_studio.lock`` créé de façon atomique
(``O_CREAT | O_EXCL``) contenant un JSON ``{"pid", "owner", "acquired_at", ...}``.

Il s'agit d'un verrou *coopératif* et *léger* : il ne protège que contre les
programmes qui l'utilisent, et la reprise d'un verrou obsolète reste « au mieux ».
"""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from pathlib import Path
from types import TracebackType
from typing import Any, Self

__all__ = [
    "LOCK_FILENAME",
    "ProjectLock",
    "ProjectLockedError",
    "is_project_locked",
]

LOCK_FILENAME = ".amc_studio.lock"
DEFAULT_STALE_AFTER_S = 3600.0
# Un fichier vide/illisible plus vieux que ce délai est considéré comme un reliquat
# (crash pendant l'écriture) plutôt que comme une écriture concurrente en cours.
_CORRUPT_GRACE_S = 10.0
_MAX_ACQUIRE_ATTEMPTS = 3


class ProjectLockedError(RuntimeError):
    """Levée lorsqu'un dossier est déjà verrouillé par un autre détenteur actif."""

    def __init__(self, lock_path: Path, owner: str | None = None, pid: int | None = None) -> None:
        self.lock_path = Path(lock_path)
        self.owner = owner
        self.pid = pid
        who = owner or "inconnu"
        pid_txt = f", PID {pid}" if pid is not None else ""
        super().__init__(f"Dossier déjà verrouillé par « {who} »{pid_txt} : {self.lock_path}")


def _lock_path(directory: str | Path) -> Path:
    return Path(directory) / LOCK_FILENAME


def _pid_alive(pid: int) -> bool:
    """Teste l'existence d'un PID local via ``os.kill(pid, 0)``."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # le processus existe mais appartient à un autre utilisateur
    except OSError:
        return True  # dans le doute, on considère le verrou comme actif
    return True


def _read_lock(path: Path) -> dict[str, Any] | None:
    """Lit le contenu du verrou. ``None`` si absent, ``{}`` si illisible ou corrompu."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _file_age(path: Path) -> float | None:
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def _is_stale(path: Path, info: dict[str, Any], stale_after_s: float) -> bool:
    """Détermine si un verrou existant peut être repris."""
    if not info:
        age = _file_age(path)
        return age is not None and age > min(_CORRUPT_GRACE_S, stale_after_s)

    acquired_at = info.get("acquired_at")
    if isinstance(acquired_at, int | float):
        age = time.time() - float(acquired_at)
    else:
        age = _file_age(path)
    if age is not None and age > stale_after_s:
        return True

    pid = info.get("pid")
    host = info.get("host")
    same_host = host is None or host == socket.gethostname()
    if isinstance(pid, int) and same_host and not _pid_alive(pid):
        return True
    return False


def _remove_if_unchanged(path: Path, expected: dict[str, Any]) -> None:
    """Supprime le verrou obsolète seulement s'il n'a pas été remplacé entre-temps."""
    current = _read_lock(path)
    if current is None:
        return
    if current == expected:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class ProjectLock:
    """Context manager de verrouillage d'un dossier.

    Exemple ::

        with ProjectLock(eval_dir, owner="web"):
            ...  # écritures dans eval_dir

    :param directory: dossier à protéger (doit exister).
    :param owner: identifiant lisible du détenteur (``"web"``, ``"cli"``…).
    :param stale_after_s: âge au-delà duquel un verrou est considéré comme obsolète.
    :raises ProjectLockedError: si un autre détenteur actif possède déjà le verrou.
    """

    def __init__(
        self,
        directory: str | Path,
        owner: str = "web",
        stale_after_s: float = DEFAULT_STALE_AFTER_S,
    ) -> None:
        self.directory = Path(directory)
        self.owner = owner
        self.stale_after_s = float(stale_after_s)
        self.lock_path = _lock_path(self.directory)
        self._token: str | None = None

    @property
    def acquired(self) -> bool:
        """Vrai si ce verrou est actuellement détenu par cette instance."""
        return self._token is not None

    def acquire(self) -> None:
        """Acquiert le verrou ou lève :class:`ProjectLockedError`."""
        if self._token is not None:
            raise RuntimeError(f"Verrou déjà acquis par cette instance : {self.lock_path}")

        token = uuid.uuid4().hex
        payload = {
            "pid": os.getpid(),
            "owner": self.owner,
            "acquired_at": time.time(),
            "host": socket.gethostname(),
            "token": token,
        }
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        for _ in range(_MAX_ACQUIRE_ATTEMPTS):
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                info = _read_lock(self.lock_path)
                if info is None:
                    continue  # libéré entre-temps : on retente
                if _is_stale(self.lock_path, info, self.stale_after_s):
                    _remove_if_unchanged(self.lock_path, info)
                    continue
                pid = info.get("pid")
                raise ProjectLockedError(
                    self.lock_path,
                    owner=info.get("owner") if isinstance(info.get("owner"), str) else None,
                    pid=pid if isinstance(pid, int) else None,
                ) from None
            try:
                view = memoryview(encoded)
                while view:
                    written = os.write(fd, view)
                    view = view[written:]
                os.fsync(fd)
            except BaseException:
                os.close(fd)
                self.lock_path.unlink(missing_ok=True)
                raise
            os.close(fd)
            self._token = token
            return

        info = _read_lock(self.lock_path) or {}
        pid = info.get("pid")
        raise ProjectLockedError(
            self.lock_path,
            owner=info.get("owner") if isinstance(info.get("owner"), str) else None,
            pid=pid if isinstance(pid, int) else None,
        )

    def release(self) -> None:
        """Libère le verrou s'il nous appartient toujours (idempotent)."""
        token, self._token = self._token, None
        if token is None:
            return
        info = _read_lock(self.lock_path)
        if info is not None and info.get("token") == token:
            self.lock_path.unlink(missing_ok=True)

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


def is_project_locked(
    directory: str | Path,
    stale_after_s: float = DEFAULT_STALE_AFTER_S,
) -> dict[str, Any] | None:
    """Retourne les informations du verrou actif, ou ``None`` si absent ou obsolète.

    Fonction en lecture seule : elle ne supprime jamais un verrou obsolète.
    """
    path = _lock_path(directory)
    info = _read_lock(path)
    if info is None or _is_stale(path, info, stale_after_s):
        return None
    return info
