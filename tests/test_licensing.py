"""Licences, en-têtes SPDX et mention AGPL §13 de l'interface web (lot 6a.4)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.add_spdx_headers import SPDX_LINE, TARGET_DIRS, add_header

LICENSE_TEXTS = {
    "AGPL-3.0-or-later.txt": "GNU AFFERO GENERAL PUBLIC LICENSE",
    "CC-BY-SA-4.0.txt": "Creative Commons Attribution-ShareAlike 4.0 International",
    "OFL-1.1.txt": "SIL OPEN FONT LICENSE",
    "LPPL-1.3c.txt": "The LaTeX Project Public License",
    "MIT.txt": "MIT License",
    "0BSD.txt": "",
}


def test_license_files_present():
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("GNU AFFERO GENERAL PUBLIC LICENSE")
    for name, marker in LICENSE_TEXTS.items():
        text = (ROOT / "LICENSES" / name).read_text(encoding="utf-8")
        assert len(text) > 300 and marker in text, name
    ofl = (ROOT / "LICENSES" / "OFL-1.1.txt").read_text(encoding="utf-8")
    assert "Inter" in ofl and "JetBrains Mono" in ofl


def test_pyproject_declares_agpl():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "qcm-studio"
    assert project["license"] == "AGPL-3.0-or-later"
    assert project["license-files"] == ["LICENSE", "LICENSES/*"]
    assert list(ROOT.glob("LICENSES/*"))


def _python_targets() -> list[Path]:
    if shutil.which("git") and (ROOT / ".git").exists():
        out = subprocess.run(
            ["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
    else:  # archive sans .git : tous les fichiers présents
        out = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*.py") if "__pycache__" not in p.parts]
    return [ROOT / f for f in out if f.split("/")[0] in TARGET_DIRS]


def test_every_app_python_file_has_spdx_header():
    targets = _python_targets()
    assert len(targets) > 50
    missing = [str(p.relative_to(ROOT)) for p in targets if SPDX_LINE not in p.read_text(encoding="utf-8")]
    assert missing == [], "lancer tools/add_spdx_headers.py --apply"


def test_add_header_keeps_shebang_and_encoding_and_is_idempotent():
    src = "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n\"\"\"Doc.\"\"\"\n"
    out = add_header(src)
    assert out.splitlines()[:3] == ["#!/usr/bin/env python3", "# -*- coding: utf-8 -*-", SPDX_LINE.strip()]
    assert add_header(out) == out
    assert add_header("x = 1\n") == SPDX_LINE + "x = 1\n"


def test_qcm_engine_sty_is_lppl():
    sty = (ROOT / "core" / "qcm_engine.sty").read_text(encoding="utf-8")
    assert sty.startswith("% SPDX-License-Identifier: LPPL-1.3c\n")
    assert "\\AMC@" not in sty  # aucune macro interne d'automultiplechoice.sty


def test_notice_credits_and_contributing():
    notice = (ROOT / "NOTICE.md").read_text(encoding="utf-8")
    for needle in ("Alexis Bienvenüe", "GPL-2.0-or-later", "LPPL-1.3c", "appartiennent à leur auteur", "§13"):
        assert needle in notice, needle
    credits = (ROOT / "CREDITS.md").read_text(encoding="utf-8")
    assert "OFL-1.1" in credits and "Alpine.js" in credits and "htmx" in credits
    for doc in (ROOT / "CONTRIBUTING.md", ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.md"):
        text = doc.read_text(encoding="utf-8").lower()
        for needle in ("copies", "scans", "students", "jamais"):
            assert needle in text, (doc.name, needle)


# --------------------------------------------------------------------------- interface web

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from web import security
from web.app import create_app
from web.routers import privacy as privacy_module

TOKEN = "jeton-de-test-licence-0123456789"


@pytest.fixture
def auth_client(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy_module.config, "albert_api_key", lambda: "")
    monkeypatch.setattr(privacy_module.shutil, "which", lambda name: None)
    app = create_app(base_dir=tmp_path, session_token=TOKEN, allow_testserver=True)
    with TestClient(app, headers={security.TOKEN_HEADER: TOKEN}) as c:
        yield c


def test_footer_shows_agpl_notice_without_inline_style(auth_client):
    html = auth_client.get("/conception").text
    assert 'href="/licence"' in html
    assert "QCM Studio · AGPL-3.0-or-later" in html
    assert "style=" not in html and "<style" not in html


def test_licence_route_serves_agpl_and_source_offer(auth_client):
    resp = auth_client.get("/licence")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert "QCM Studio · AGPL-3.0-or-later" in resp.text
    assert "article 13" in resp.text
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in resp.text
