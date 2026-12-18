# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests du connecteur WebDAV incrémental (Nuage / Nextcloud) et de son intégration Web."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from core import config, secrets, webdav_sync
from web.app import create_app
from web.security import TOKEN_HEADER


class _FakeWebDAV:
    """Serveur WebDAV minimal en mémoire pour ``httpx.MockTransport``."""

    def __init__(self, base_path: str = "/remote.php/dav/files/prof/QCM-Banque") -> None:
        self.base_path = base_path.rstrip("/")
        self.files: dict[str, tuple[bytes, str]] = {}
        self.dirs: set[str] = set()
        self.calls: list[tuple[str, str]] = []
        self._seq = 0

    def put_remote(self, relpath: str, content: bytes) -> str:
        self._seq += 1
        etag = f"e{self._seq}"
        self.files[relpath] = (content, etag)
        parts = relpath.split("/")[:-1]
        acc = ""
        for p in parts:
            acc = f"{acc}/{p}" if acc else p
            self.dirs.add(acc)
        return etag

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = unquote(urlparse(str(request.url)).path)
        self.calls.append((request.method, path))
        rel = path[len(self.base_path) :].strip("/") if path.startswith(self.base_path) else ""

        if request.method == "PROPFIND":
            depth = request.headers.get("Depth", "0")
            if depth == "0":
                return httpx.Response(207, text='<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"/>')
            rows = [
                f"<d:response><d:href>{self.base_path}/</d:href>"
                "<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            ]
            for d in sorted(self.dirs):
                rows.append(
                    f"<d:response><d:href>{self.base_path}/{d}/</d:href>"
                    "<d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop>"
                    "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                )
            for frel, (_data, etag) in sorted(self.files.items()):
                rows.append(
                    f"<d:response><d:href>{self.base_path}/{frel}</d:href>"
                    f"<d:propstat><d:prop><d:getetag>\"{etag}\"</d:getetag><d:resourcetype/></d:prop>"
                    "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                )
            xml = f'<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:">{"".join(rows)}</d:multistatus>'
            return httpx.Response(207, text=xml)

        if request.method == "MKCOL":
            self.dirs.add(rel)
            return httpx.Response(201)

        if request.method == "GET":
            if rel not in self.files:
                return httpx.Response(404)
            data, etag = self.files[rel]
            return httpx.Response(200, content=data, headers={"ETag": f'"{etag}"'})

        if request.method == "PUT":
            if_match = request.headers.get("If-Match")
            if if_match and rel in self.files:
                cur_etag = self.files[rel][1]
                if if_match.strip('"') != cur_etag:
                    return httpx.Response(412)
            etag = self.put_remote(rel, request.content)
            return httpx.Response(201, headers={"ETag": f'"{etag}"'})

        return httpx.Response(405)


def test_validate_webdav_url() -> None:
    assert webdav_sync.validate_webdav_url("https://nuage.exemple.fr/dav/Banque/") == "https://nuage.exemple.fr/dav/Banque"
    assert webdav_sync.validate_webdav_url("http://127.0.0.1:8080/dav") == "http://127.0.0.1:8080/dav"
    assert webdav_sync.validate_webdav_url("") == ""
    with pytest.raises(webdav_sync.WebDAVError):
        webdav_sync.validate_webdav_url("http://nuage.exemple.fr/dav")


def test_webdav_test_connection_statuses() -> None:
    srv = _FakeWebDAV()
    ok = webdav_sync.test_connection(
        "https://nuage.exemple.fr/remote.php/dav/files/prof/QCM-Banque",
        "prof",
        "app-pw",
        transport=httpx.MockTransport(srv.handler),
    )
    assert ok["ok"] is True

    unauth = webdav_sync.test_connection(
        "https://nuage.exemple.fr/dav",
        "prof",
        "bad",
        transport=httpx.MockTransport(lambda req: httpx.Response(401)),
    )
    assert unauth["ok"] is False and unauth["status"] == 401


def test_webdav_incremental_pull_push_and_conflict(tmp_path: Path) -> None:
    srv = _FakeWebDAV()
    remote_tex = b"% SPDX-License-Identifier: CC-BY-SA-4.0\n\\element{snt-web}{\\begin{question}{wd-1}\nQ?\n\\begin{choices}\\correctchoice{A}\\wrongchoice{B}\\end{choices}\\end{question}}\n"
    srv.put_remote("2nde/snt/snt-web.tex", remote_tex)
    srv.put_remote(".git/config", b"secret")
    srv.put_remote("2nde/snt/malware.exe", b"mz")

    bank = tmp_path / "banque"
    manifest = tmp_path / "cache" / "webdav_sync.json"
    transport = httpx.MockTransport(srv.handler)
    url = "https://nuage.exemple.fr/remote.php/dav/files/prof/QCM-Banque"

    # 1. Pull initial (ignore .git et .exe)
    r1 = webdav_sync.sync_bank(bank, url, "prof", "pw", manifest_path=manifest, transport=transport)
    assert r1["pulled"] == ["2nde/snt/snt-web.tex"]
    assert r1["pushed"] == []
    assert not (bank / ".git").exists()
    assert not (bank / "2nde" / "snt" / "malware.exe").exists()

    # 2. Aucune modif → 0 GET/PUT
    srv.calls.clear()
    r2 = webdav_sync.sync_bank(bank, url, "prof", "pw", manifest_path=manifest, transport=transport)
    assert r2["unchanged"] == 1
    assert [m for m, _p in srv.calls] == ["PROPFIND"]

    # 3. Ajout local → push
    local_new = bank / "2nde" / "maths" / "calcul.tex"
    local_new.parent.mkdir(parents=True)
    local_new.write_text("% new", encoding="utf-8")
    r3 = webdav_sync.sync_bank(bank, url, "prof", "pw", manifest_path=manifest, transport=transport)
    assert r3["pushed"] == ["2nde/maths/calcul.tex"]
    assert "2nde/maths/calcul.tex" in srv.files

    # 4. Conflit (modifié des deux côtés) → copie .conflit.* préservée
    srv.put_remote("2nde/snt/snt-web.tex", b"% remote version")
    (bank / "2nde" / "snt" / "snt-web.tex").write_text("% local version", encoding="utf-8")
    r4 = webdav_sync.sync_bank(bank, url, "prof", "pw", manifest_path=manifest, transport=transport)
    assert len(r4["conflicts"]) == 1
    backup = bank / r4["conflicts"][0]["backup"]
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == "% local version"
    assert (bank / "2nde" / "snt" / "snt-web.tex").read_bytes() == b"% remote version"
    assert hashlib.sha256((bank / "2nde" / "snt" / "snt-web.tex").read_bytes()).hexdigest()


def test_web_settings_and_bank_sync_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in [*config.ENV_OVERRIDES, "AMC_CONFIG", "AMC_DOTENV", "QCM_BANQUE_DIR"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("QCM_STUDIO_SECRETS_BACKEND", "file")
    monkeypatch.setenv("AMC_CONFIG", str(tmp_path / "xdg" / "config.json"))
    monkeypatch.setenv("AMC_DOTENV", str(tmp_path / "absent.env"))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    config.reload_config()

    ws = tmp_path / "ws"
    (ws / "banque").mkdir(parents=True)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()

    srv = _FakeWebDAV()
    srv.put_remote(
        "2nde/snt/snt-cloud.tex",
        (
            "% SPDX-License-Identifier: CC-BY-SA-4.0\n"
            "\\element{snt-cloud}{\n"
            "  \\begin{question}{snt-cloud-01}\n"
            "    Question synchronisée depuis Nuage ?\n"
            "    \\begin{choices}\\correctchoice{Oui}\\wrongchoice{Non}\\end{choices}\n"
            "  \\end{question}\n"
            "}\n"
        ).encode(),
    )

    token = "webdav-test-token"
    app = create_app(
        base_dir=ws,
        session_token=token,
        allow_testserver=True,
        preview_dir=tmp_path / "_previews",
    )
    app.state.config_dir = cfg_dir
    app.state.webdav_transport = httpx.MockTransport(srv.handler)
    client = TestClient(app)
    headers = {TOKEN_HEADER: token}

    url = "https://nuage.exemple.fr/remote.php/dav/files/prof/QCM-Banque"
    assert client.post(
        "/api/parametres/configuration",
        json={"webdav_url": url, "webdav_username": "prof"},
        headers=headers,
    ).status_code == 200
    assert client.put(
        "/api/parametres/webdav/mot-de-passe",
        json={"value": "super-secret-app-pw"},
        headers=headers,
    ).status_code == 200
    assert secrets.get_secret("webdav", config_dir=cfg_dir) == "super-secret-app-pw"

    t_resp = client.post("/api/parametres/webdav/tester", json={}, headers=headers)
    assert t_resp.status_code == 200 and t_resp.json()["ok"] is True

    sync_resp = client.post("/api/banque/webdav/sync", headers=headers)
    assert sync_resp.status_code == 200
    sdata = sync_resp.json()
    assert sdata["pulled"] == ["2nde/snt/snt-cloud.tex"]

    # studio.db a été rafraîchi : la question est immédiatement trouvable dans /api/banque/questions
    q_resp = client.get("/api/banque/questions?subject=snt", headers=headers)
    assert q_resp.status_code == 200
    qids = [q["qid"] for q in q_resp.json()["questions"]]
    assert "snt-cloud-01" in qids


def test_webdav_read_only_share_skips_pushes_and_pulls_updates(tmp_path: Path) -> None:
    srv = _FakeWebDAV()
    srv.put_remote("2nde/snt/partage.tex", b"% remote shared")

    def ro_handler(request: httpx.Request) -> httpx.Response:
        if request.method in ("MKCOL", "PUT"):
            return httpx.Response(403)
        return srv.handler(request)

    bank = tmp_path / "banque"
    (bank / "2nde" / "maths").mkdir(parents=True)
    (bank / "2nde" / "maths" / "perso.tex").write_text("% local only", encoding="utf-8")

    manifest = tmp_path / "cache" / "webdav_sync.json"
    res = webdav_sync.sync_bank(
        bank,
        "https://nuage.exemple.fr/remote.php/dav/files/prof/QCM-Banque",
        "collegue",
        "pw",
        manifest_path=manifest,
        transport=httpx.MockTransport(ro_handler),
    )
    assert res["ok"] is True
    assert res["read_only"] is True
    assert res["pulled"] == ["2nde/snt/partage.tex"]
    assert res["pushed"] == []
    assert res["skipped_push"] == ["2nde/maths/perso.tex"]
    assert (bank / "2nde" / "snt" / "partage.tex").read_bytes() == b"% remote shared"
    assert (bank / "2nde" / "maths" / "perso.tex").read_text(encoding="utf-8") == "% local only"


def test_webdav_selective_filter_by_subject_and_level(tmp_path: Path) -> None:
    srv = _FakeWebDAV()
    srv.put_remote("2nde/maths/automatismes/calc.tex", b"% 2nde maths")
    srv.put_remote("1ere/maths/derivees.tex", b"% 1ere maths")
    srv.put_remote("2nde/histoire/reperes.tex", b"% 2nde histoire")
    srv.put_remote("nsi/listes.tex", b"% subject-root nsi")

    bank = tmp_path / "banque"
    (bank / "2nde" / "svt").mkdir(parents=True)
    (bank / "2nde" / "svt" / "cellule.tex").write_text("% local svt", encoding="utf-8")

    manifest = tmp_path / "cache" / "webdav_sync.json"
    res = webdav_sync.sync_bank(
        bank,
        "https://nuage.exemple.fr/remote.php/dav/files/prof/QCM-Banque",
        "prof",
        "pw",
        manifest_path=manifest,
        include_levels="2nde",
        include_subjects="maths",
        transport=httpx.MockTransport(srv.handler),
    )
    assert res["ok"] is True
    assert res["pulled"] == ["2nde/maths/automatismes/calc.tex"]
    assert res["pushed"] == []
    assert res["filtered_out"] == 4
    assert (bank / "2nde" / "maths" / "automatismes" / "calc.tex").is_file()
    assert not (bank / "1ere" / "maths" / "derivees.tex").exists()
    assert not (bank / "2nde" / "histoire" / "reperes.tex").exists()
    assert "2nde/svt/cellule.tex" not in srv.files


