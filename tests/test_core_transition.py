"""Tests de la pré-transition partagée : core.progress et core.project_lock."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.progress import CallbackProgressReporter, NullProgressReporter, ProgressReporter
from core.project_lock import (
    LOCK_FILENAME,
    ProjectLock,
    ProjectLockedError,
    is_project_locked,
)

# --------------------------------------------------------------------------- progress


def test_null_reporter_is_noop_and_never_cancelled():
    rep = NullProgressReporter()
    assert isinstance(rep, ProgressReporter)
    assert rep.update(50, "moitié", extra=1) is None
    assert rep.log("ligne", level="warning") is None
    assert rep.cancelled() is False


def test_null_reporter_thread_safe():
    rep = NullProgressReporter()
    errors: list[BaseException] = []

    def worker():
        try:
            for i in range(500):
                rep.update(i / 5, "x")
                rep.log("y")
                assert rep.cancelled() is False
        except BaseException as exc:  # pragma: no cover - diagnostic
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_callback_reporter_forwards_events():
    updates: list[tuple[float, str, dict]] = []
    logs: list[tuple[str, str]] = []
    rep = CallbackProgressReporter(
        on_update=lambda p, m, d: updates.append((p, m, d)),
        on_log=lambda line, level: logs.append((line, level)),
    )
    assert isinstance(rep, ProgressReporter)

    rep.update(42.5, "copie 3/7", copie=3, total=7)
    rep.log("OK")
    rep.log("Attention", level="warning")

    assert updates == [(42.5, "copie 3/7", {"copie": 3, "total": 7})]
    assert logs == [("OK", "info"), ("Attention", "warning")]
    assert rep.last_pct == 42.5
    assert rep.last_message == "copie 3/7"


def test_callback_reporter_clamps_percentage():
    seen: list[float] = []
    rep = CallbackProgressReporter(on_update=lambda p, m, d: seen.append(p))
    rep.update(-10)
    rep.update(250)
    rep.update(float("nan"))
    assert seen == [0.0, 100.0, 0.0]


def test_callback_reporter_without_callbacks():
    rep = CallbackProgressReporter()
    rep.update(10, "a")
    rep.log("b")
    assert rep.cancelled() is False


def test_callback_reporter_cancellation():
    flag = {"stop": False}
    rep = CallbackProgressReporter(is_cancelled=lambda: flag["stop"])
    assert rep.cancelled() is False
    flag["stop"] = True
    assert rep.cancelled() is True

    rep2 = CallbackProgressReporter()
    rep2.cancel()
    assert rep2.cancelled() is True


# ------------------------------------------------------------------------ project_lock


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _write_lock(directory: Path, **payload) -> Path:
    path = directory / LOCK_FILENAME
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_lock_acquire_and_release(tmp_path):
    lock_file = tmp_path / LOCK_FILENAME
    with ProjectLock(tmp_path, owner="tkinter") as lock:
        assert lock.acquired
        assert lock_file.exists()
        data = json.loads(lock_file.read_text(encoding="utf-8"))
        assert data["pid"] == os.getpid()
        assert data["owner"] == "tkinter"
        assert isinstance(data["acquired_at"], float)
    assert not lock.acquired
    assert not lock_file.exists()


def test_lock_released_on_exception(tmp_path):
    with pytest.raises(ValueError):
        with ProjectLock(tmp_path):
            raise ValueError("boom")
    assert not (tmp_path / LOCK_FILENAME).exists()


def test_double_lock_refused(tmp_path):
    with ProjectLock(tmp_path, owner="web"):
        with pytest.raises(ProjectLockedError) as excinfo:
            with ProjectLock(tmp_path, owner="tkinter"):
                pass  # pragma: no cover
        err = excinfo.value
        assert isinstance(err, RuntimeError)
        assert err.owner == "web"
        assert err.pid == os.getpid()
        assert err.lock_path == tmp_path / LOCK_FILENAME
        # Le verrou du premier détenteur est intact.
        assert (tmp_path / LOCK_FILENAME).exists()
    assert not (tmp_path / LOCK_FILENAME).exists()


def test_same_instance_cannot_acquire_twice(tmp_path):
    lock = ProjectLock(tmp_path)
    lock.acquire()
    try:
        with pytest.raises(RuntimeError):
            lock.acquire()
    finally:
        lock.release()
    lock.release()  # idempotent


def test_lock_can_be_reacquired_after_release(tmp_path):
    with ProjectLock(tmp_path):
        pass
    with ProjectLock(tmp_path, owner="tkinter"):
        assert is_project_locked(tmp_path)["owner"] == "tkinter"


def test_stale_lock_dead_pid_is_reclaimed(tmp_path):
    _write_lock(tmp_path, pid=_dead_pid(), owner="tkinter", acquired_at=time.time())
    assert is_project_locked(tmp_path) is None
    with ProjectLock(tmp_path, owner="web"):
        data = json.loads((tmp_path / LOCK_FILENAME).read_text(encoding="utf-8"))
        assert data["owner"] == "web"
        assert data["pid"] == os.getpid()


def test_stale_lock_expired_is_reclaimed(tmp_path):
    _write_lock(tmp_path, pid=os.getpid(), owner="tkinter", acquired_at=time.time() - 10_000)
    assert is_project_locked(tmp_path) is None
    assert is_project_locked(tmp_path, stale_after_s=100_000) is not None
    with ProjectLock(tmp_path, owner="web", stale_after_s=60):
        assert is_project_locked(tmp_path)["owner"] == "web"


def test_live_lock_not_expired_is_respected(tmp_path):
    _write_lock(tmp_path, pid=os.getpid(), owner="tkinter", acquired_at=time.time())
    with pytest.raises(ProjectLockedError):
        with ProjectLock(tmp_path):
            pass  # pragma: no cover
    assert (tmp_path / LOCK_FILENAME).exists()


def test_corrupt_old_lock_is_reclaimed(tmp_path):
    path = tmp_path / LOCK_FILENAME
    path.write_text("{pas du json", encoding="utf-8")
    old = time.time() - 120
    os.utime(path, (old, old))
    with ProjectLock(tmp_path):
        assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_release_does_not_remove_foreign_lock(tmp_path):
    lock = ProjectLock(tmp_path)
    lock.acquire()
    # Un autre processus a « volé » le verrou (ex. reprise après expiration).
    _write_lock(tmp_path, pid=os.getpid(), owner="autre", acquired_at=time.time(), token="x")
    lock.release()
    assert is_project_locked(tmp_path)["owner"] == "autre"


def test_is_project_locked(tmp_path):
    assert is_project_locked(tmp_path) is None
    with ProjectLock(tmp_path, owner="web"):
        info = is_project_locked(tmp_path)
        assert info is not None
        assert info["owner"] == "web"
        assert info["pid"] == os.getpid()
        assert "acquired_at" in info
    assert is_project_locked(tmp_path) is None


def test_is_project_locked_does_not_delete_stale(tmp_path):
    path = _write_lock(tmp_path, pid=_dead_pid(), owner="tkinter", acquired_at=time.time())
    assert is_project_locked(tmp_path) is None
    assert path.exists()


def test_lock_missing_directory_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        with ProjectLock(tmp_path / "absent"):
            pass  # pragma: no cover
