"""Tests du socle Web : sécurité (Host, jeton, cookie, CSP), confidentialité, tâches + SSE."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from core.progress import ProgressReporter
from web import security
from web.app import create_app
from web.jobs import Job, JobManager, WebProgressReporter
from web.routers import privacy as privacy_module

TOKEN = "jeton-de-test-0123456789"
EXPECTED_CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
)


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch):
    """Aucun accès au vrai .env ni aux binaires de la machine pendant les tests."""
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: None)


@pytest.fixture
def app(tmp_path):
    return create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=True)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def auth_client(app):
    with TestClient(app, headers={security.TOKEN_HEADER: TOKEN}) as c:
        yield c


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            key, _, value = line.partition(":")
            fields[key] = value.lstrip(" ")
        if "event" in fields:
            events.append(
                {"id": int(fields["id"]), "event": fields["event"], "data": json.loads(fields["data"])}
            )
    return events


def _collect_stream(manager: JobManager, jid: str, last_id: int = -1) -> list[dict]:
    async def run() -> str:
        chunks = []
        async for chunk in manager.stream(jid, last_id=last_id, poll_interval=0.01):
            chunks.append(chunk)
        return "".join(chunks)

    return _parse_sse(asyncio.run(run()))


def _ok_task(reporter, n, suffix=""):
    reporter.update(25, "début")
    reporter.log("ligne de journal")
    reporter.update(75, "presque", etape=2)
    return {"total": n * 2, "suffix": suffix}


# --------------------------------------------------------------------------- sécurité


def test_generate_session_token_is_random_and_long():
    a, b = security.generate_session_token(), security.generate_session_token()
    assert a != b
    assert len(a) >= 40


@pytest.mark.parametrize("path", ["/", "/conception", "/api/jobs", "/api/confidentialite/etat"])
def test_rejects_requests_without_token(client, path):
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == 403


def test_rejects_wrong_token_header_and_cookie(app):
    with TestClient(app, headers={security.TOKEN_HEADER: "mauvais"}) as c:
        assert c.get("/conception").status_code == 403
    with TestClient(app, cookies={security.COOKIE_NAME: "mauvais"}) as c:
        assert c.get("/conception").status_code == 403


def test_accepts_token_header(auth_client):
    resp = auth_client.get("/conception")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Conception" in resp.text


@pytest.mark.parametrize("host", ["evil.com", "localhost.evil.com", "127.0.0.1.nip.io", "[::1]", "localhost:abc"])
def test_rejects_foreign_host_even_with_token(auth_client, host):
    resp = auth_client.get("/conception", headers={"Host": host})
    assert resp.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8765", "localhost", "LOCALHOST:8000"])
def test_accepts_local_hosts(auth_client, host):
    assert auth_client.get("/conception", headers={"Host": host}).status_code == 200


def test_testserver_host_refused_unless_allowed(tmp_path):
    strict = create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=False)
    with TestClient(strict, headers={security.TOKEN_HEADER: TOKEN}) as c:
        assert c.get("/conception").status_code == 403
        assert c.get("/conception", headers={"Host": "127.0.0.1:9000"}).status_code == 200


def test_static_is_public_but_host_checked(client):
    resp = client.get("/static/css/tokens.css")
    assert resp.status_code == 200
    assert resp.headers["content-security-policy"] == EXPECTED_CSP
    assert client.get("/static/css/tokens.css", headers={"Host": "evil.com"}).status_code == 403


def test_auth_flow_sets_strict_cookie_and_redirects(client):
    assert client.get("/auth", params={"token": "faux"}, follow_redirects=False).status_code == 403
    assert client.get("/auth", follow_redirects=False).status_code == 403

    resp = client.get("/auth", params={"token": TOKEN}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/conception"
    cookie = resp.headers["set-cookie"]
    lowered = cookie.lower()
    assert cookie.startswith(f"{security.COOKIE_NAME}={TOKEN}")
    assert "httponly" in lowered
    assert "samesite=strict" in lowered
    assert "path=/" in lowered

    # Le cookie posé suffit ensuite pour naviguer.
    page = client.get("/conception")
    assert page.status_code == 200
    root = client.get("/", follow_redirects=False)
    assert root.status_code == 303
    assert root.headers["location"] == "/conception"


@pytest.mark.parametrize("path", ["/correction", "/suivi", "/parametres"])
def test_placeholder_pages_render(auth_client, path):
    resp = auth_client.get(path)
    assert resp.status_code == 200
    assert 'aria-current="page"' in resp.text


def test_security_headers_on_success_and_on_refusal(client, auth_client):
    for resp in (auth_client.get("/conception"), client.get("/conception"), client.get("/auth")):
        assert resp.headers["content-security-policy"] == EXPECTED_CSP
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["referrer-policy"] == "no-referrer"


def test_base_template_has_no_inline_code_nor_cdn(auth_client):
    html = auth_client.get("/conception").text
    assert "<style" not in html
    assert "style=" not in html
    assert "http://" not in html and "https://" not in html
    for src in (
        "/static/vendor/htmx.min.js",
        "/static/vendor/htmx-sse.js",
        "/static/vendor/alpine-csp.min.js",
        "/static/js/app.js",
    ):
        assert f'src="{src}"' in html
    # Toutes les balises <script> chargent un fichier (pas de script inline).
    assert html.count("<script") == html.count("<script src=")


# --------------------------------------------------------------------------- confidentialité


def test_privacy_state_defaults_to_local(auth_client):
    data = auth_client.get("/api/confidentialite/etat").json()
    assert data["etat"] == "local"
    assert data["local_uniquement"] is False
    assert data["distant_autorise"] is True
    assert set(data["fournisseurs"]) == {"ollama", "albert", "claude", "agy"}
    assert all(p["disponible"] is False for p in data["fournisseurs"].values())
    assert data["journal"] == []


def test_privacy_state_never_exposes_secrets_or_paths(auth_client, monkeypatch):
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "sk-ultra-secret-42")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: f"/opt/cachette/bin/{name}")
    resp = auth_client.get("/api/confidentialite/etat")
    data = resp.json()
    assert data["fournisseurs"]["albert"]["disponible"] is True
    assert data["fournisseurs"]["ollama"]["disponible"] is True
    assert data["fournisseurs"]["claude"]["disponible"] is True
    assert "sk-ultra-secret-42" not in resp.text
    assert "/opt/cachette" not in resp.text


def test_cut_remote_locks_local_only(app, auth_client):
    state = app.state.privacy_state
    state.record_call("albert", "génération")
    assert auth_client.get("/api/confidentialite/etat").json()["etat"] == "distant"

    resp = auth_client.post("/api/confidentialite/couper-distant")
    assert resp.status_code == 200
    data = resp.json()
    assert data["local_uniquement"] is True
    assert data["distant_autorise"] is False
    assert data["etat"] == "local-verrouille"
    assert data["journal"][0]["fournisseur"] == "albert"

    with pytest.raises(privacy_module.RemoteCallBlockedError):
        state.record_call("claude", "correction")
    assert len(state.journal()) == 1


def test_cut_remote_requires_token(client):
    assert client.post("/api/confidentialite/couper-distant").status_code == 403


# --------------------------------------------------------------------------- tâches


def test_web_reporter_implements_protocol():
    job = Job("x")
    reporter = WebProgressReporter(job)
    assert isinstance(reporter, ProgressReporter)
    reporter.update(150, "trop")
    assert job.pct == 100.0
    assert reporter.cancelled() is False
    job.request_cancel()
    assert reporter.cancelled() is True


def test_job_manager_full_cycle_and_replay():
    manager = JobManager(max_workers=2)
    try:
        jid = manager.submit(_ok_task, 21, suffix="!", label="Calcul")
        job = manager.get(jid)
        assert job is not None and job.label == "Calcul"
        assert job.wait(5)
        assert job.status == "done"
        assert job.result == {"total": 42, "suffix": "!"}

        events = _collect_stream(manager, jid)
        names = [e["event"] for e in events]
        assert names == ["status", "status", "progress", "log", "progress", "done"]
        assert [e["id"] for e in events] == list(range(len(events)))
        assert events[2]["data"] == {"pct": 25.0, "message": "début"}
        assert events[4]["data"]["etape"] == 2
        assert events[-1]["data"]["result"] == {"total": 42, "suffix": "!"}

        replay = _collect_stream(manager, jid, last_id=3)
        assert [e["id"] for e in replay] == [4, 5]

        assert [j.id for j in manager.list_recent()] == [jid]
        assert manager.cancel(jid) is False  # déjà terminée
        assert manager.cancel("inconnue") is False
        assert manager.get("inconnue") is None
    finally:
        manager.shutdown(wait=True)


def test_job_manager_error_is_reported():
    def boom(reporter):
        raise ValueError("cassé")

    manager = JobManager()
    try:
        jid = manager.submit(boom, label="Échec")
        job = manager.get(jid)
        assert job.wait(5)
        assert job.status == "error"
        events = _collect_stream(manager, jid)
        assert events[-1]["event"] == "error"
        assert events[-1]["data"]["error"] == "cassé"
    finally:
        manager.shutdown(wait=True)


def test_job_manager_cancel_running_job():
    started = threading.Event()

    def slow(reporter):
        started.set()
        deadline = time.monotonic() + 5
        while not reporter.cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        return "fini"

    manager = JobManager()
    try:
        jid = manager.submit(slow, label="Long")
        assert started.wait(5)
        assert manager.cancel(jid) is True
        job = manager.get(jid)
        assert job.wait(5)
        assert job.status == "cancelled"
        assert job.result is None
        events = _collect_stream(manager, jid)
        assert events[-1]["event"] == "cancelled"
        assert any(e["event"] == "log" and "Annulation" in e["data"]["line"] for e in events)
    finally:
        manager.shutdown(wait=True)


def test_job_manager_cancel_pending_job_never_runs():
    release = threading.Event()
    ran = threading.Event()

    def blocker(reporter):
        release.wait(5)

    def never(reporter):
        ran.set()

    manager = JobManager(max_workers=1)
    try:
        first = manager.submit(blocker, label="Bloquant")
        second = manager.submit(never, label="En attente")
        assert manager.get(second).status == "pending"
        assert manager.cancel(second) is True
        assert manager.get(second).wait(1)
        assert manager.get(second).status == "cancelled"
        release.set()
        assert manager.get(first).wait(5)
        assert not ran.is_set()
    finally:
        release.set()
        manager.shutdown(wait=True)


def test_stream_unknown_job_yields_error():
    manager = JobManager()
    try:
        events = _collect_stream(manager, "absente")
        assert events == [{"id": 0, "event": "error", "data": {"error": "Tâche inconnue"}}]
    finally:
        manager.shutdown(wait=True)


def test_jobs_api_and_sse_endpoint(app, auth_client):
    manager: JobManager = app.state.job_manager
    jid = manager.submit(_ok_task, 5, label="API")
    assert manager.get(jid).wait(5)

    listing = auth_client.get("/api/jobs").json()
    assert [j["id"] for j in listing["jobs"]] == [jid]

    detail = auth_client.get(f"/api/jobs/{jid}").json()
    assert detail["status"] == "done"
    assert detail["pct"] == 100.0
    assert detail["label"] == "API"

    resp = auth_client.get(f"/api/jobs/{jid}/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["content-security-policy"] == EXPECTED_CSP
    events = _parse_sse(resp.text)
    assert events[-1]["event"] == "done"
    assert events[-1]["data"]["result"] == {"total": 10, "suffix": ""}

    replay = _parse_sse(auth_client.get(f"/api/jobs/{jid}/events", headers={"Last-Event-ID": "4"}).text)
    assert [e["id"] for e in replay] == [5]

    assert auth_client.delete(f"/api/jobs/{jid}").json()["cancelled"] is False
    assert auth_client.get("/api/jobs/inconnue").status_code == 404
    assert auth_client.delete("/api/jobs/inconnue").status_code == 404
    assert auth_client.get("/api/jobs/inconnue/events").status_code == 404


def test_jobs_api_cancel_running(app, auth_client):
    started = threading.Event()

    def slow(reporter):
        started.set()
        while not reporter.cancelled():
            time.sleep(0.01)

    manager: JobManager = app.state.job_manager
    jid = manager.submit(slow, label="Annulable")
    assert started.wait(5)
    resp = auth_client.delete(f"/api/jobs/{jid}")
    assert resp.status_code == 200
    assert resp.json()["cancelled"] is True
    assert manager.get(jid).wait(5)
    events = _parse_sse(auth_client.get(f"/api/jobs/{jid}/events").text)
    assert events[-1]["event"] == "cancelled"
