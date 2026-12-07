# SPDX-License-Identifier: AGPL-3.0-or-later
"""Point d'entrée : ``python -m web [--port 0] [--no-browser]``.

Le serveur écoute **exclusivement** sur 127.0.0.1. Un jeton de session est généré à chaque
lancement ; l'URL d'accès (contenant ce jeton) est affichée dans le terminal et ouverte dans
le navigateur une fois le serveur prêt.
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import uvicorn

from core.paths import portable_root, resolve_paths
from web.app import create_app
from web.security import generate_session_token

HOST = "127.0.0.1"


def _pick_port(requested: int) -> int:
    """Port demandé, ou port libre attribué par le système si ``0``."""
    if requested:
        return requested
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def _ensure_portable_workspace() -> None:
    """En mode portable (fichier ``PORTABLE``), initialise ``workspace/`` au 1er lancement."""
    if portable_root() is None:
        return
    paths = resolve_paths()
    for sub in (paths.data, paths.evaluations, paths.banque, paths.exports, paths.scans, paths.logs):
        sub.mkdir(parents=True, exist_ok=True)
    if not any(paths.banque.iterdir()):
        for src in (paths.app / "src" / "questions", paths.app / "demo" / "banque"):
            if src.is_dir():
                shutil.copytree(src, paths.banque, dirs_exist_ok=True)
                break
    if not any(paths.data.iterdir()):
        demo_data = paths.app / "demo" / "data"
        if demo_data.is_dir():
            shutil.copytree(demo_data, paths.data, dirs_exist_ok=True)


def _session_url_file() -> Path:
    return resolve_paths().cache_dir / "session.url"


def _running_session_url() -> str | None:
    """Retourne l'URL d'une instance locale déjà active (si le port répond sur 127.0.0.1)."""
    sf = _session_url_file()
    if not sf.is_file():
        return None
    try:
        url = sf.read_text(encoding="utf-8").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
            return None
        with socket.create_connection((HOST, parsed.port), timeout=0.4):
            return url
    except OSError:
        return None


def _write_session_url(url: str) -> None:
    sf = _session_url_file()
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(url, encoding="utf-8")
        if os.name != "nt":
            os.chmod(sf, 0o600)
    except OSError:
        pass


def _clear_session_url() -> None:
    try:
        _session_url_file().unlink(missing_ok=True)
    except OSError:
        pass


def _open_when_ready(server: uvicorn.Server, url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.1)
    if server.started:
        webbrowser.open(url, new=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m web", description="Interface Web locale de QCM Studio")
    parser.add_argument("--port", type=int, default=0, help="Port d'écoute (0 = port libre automatique)")
    parser.add_argument("--no-browser", action="store_true", help="Ne pas ouvrir le navigateur")
    parser.add_argument("--base-dir", type=Path, default=None, help="Racine du projet QCM Studio")
    args = parser.parse_args(argv)

    if not 0 <= args.port <= 65535:
        parser.error("--port doit être compris entre 0 et 65535")

    _ensure_portable_workspace()

    if args.port == 0 and not args.no_browser:
        existing = _running_session_url()
        if existing:
            print("QCM Studio tourne déjà — ouverture du navigateur…", flush=True)
            webbrowser.open(existing, new=2)
            return 0

    token = generate_session_token()
    port = _pick_port(args.port)
    app = create_app(base_dir=args.base_dir, session_token=token)
    url = f"http://{HOST}:{port}/auth?token={token}"

    print("QCM Studio — interface Web locale", flush=True)
    print(f"Accès (ne partagez pas ce lien) : {url}", flush=True)

    _write_session_url(url)
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=port, log_level="warning", proxy_headers=False, server_header=False)
    )
    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(server, url), daemon=True).start()
    try:
        server.run()
    finally:
        _clear_session_url()
    return 0


if __name__ == "__main__":
    sys.exit(main())
