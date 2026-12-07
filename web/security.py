# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sécurité de l'interface Web locale.

- Jeton de session aléatoire généré au démarrage (transmis via l'URL ``/auth?token=...``).
- Middleware ASGI : filtrage de l'en-tête ``Host`` (anti DNS-rebinding), authentification
  par cookie ``amc_session`` ou en-tête ``X-AMC-Token``, en-têtes de sécurité stricts.

Le middleware est écrit en ASGI pur (et non ``BaseHTTPMiddleware``) pour ne pas
mettre en mémoire tampon les réponses en flux (SSE).
"""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Iterable

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "COOKIE_NAME",
    "SECURITY_HEADERS",
    "TOKEN_HEADER",
    "SecurityMiddleware",
    "auth_router",
    "generate_session_token",
    "is_allowed_host",
    "tokens_match",
]

COOKIE_NAME = "amc_session"
TOKEN_HEADER = "X-AMC-Token"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
TEST_HOST = "testserver"

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
)

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

DEFAULT_EXEMPT_PATHS: tuple[str, ...] = ("/auth",)
DEFAULT_EXEMPT_PREFIXES: tuple[str, ...] = ("/static/",)


def generate_session_token() -> str:
    """Jeton de session imprévisible (256 bits d'entropie)."""
    return secrets.token_urlsafe(32)


def tokens_match(candidate: str | None, expected: str | None) -> bool:
    """Comparaison en temps constant ; faux si l'une des valeurs est vide."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def is_allowed_host(host_header: str | None, allow_testserver: bool = False) -> bool:
    """Vrai si l'en-tête ``Host`` désigne la machine locale (avec ou sans ``:port``)."""
    host = (host_header or "").strip().lower()
    if not host or host.startswith("["):
        return False
    name, sep, port = host.partition(":")
    if sep and (not port.isdigit() or len(port) > 5):
        return False
    if name in LOCAL_HOSTS:
        return True
    return allow_testserver and name == TEST_HOST


class SecurityMiddleware:
    """Middleware ASGI : Host local, authentification par jeton, en-têtes de sécurité."""

    def __init__(
        self,
        app: ASGIApp,
        session_token: str,
        allow_testserver: bool = False,
        exempt_paths: Iterable[str] = DEFAULT_EXEMPT_PATHS,
        exempt_prefixes: Iterable[str] = DEFAULT_EXEMPT_PREFIXES,
    ) -> None:
        if not session_token:
            raise ValueError("session_token ne peut pas être vide")
        self.app = app
        self.session_token = session_token
        self.allow_testserver = allow_testserver
        self.exempt_paths = frozenset(exempt_paths)
        self.exempt_prefixes = tuple(exempt_prefixes)

    def _is_exempt(self, path: str) -> bool:
        return path in self.exempt_paths or path.startswith(self.exempt_prefixes)

    def _is_authenticated(self, scope: Scope) -> bool:
        conn = HTTPConnection(scope)
        if tokens_match(conn.cookies.get(COOKIE_NAME), self.session_token):
            return True
        return tokens_match(conn.headers.get(TOKEN_HEADER), self.session_token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        allowed = is_allowed_host(headers.get("host"), self.allow_testserver)
        if allowed and not self._is_exempt(scope.get("path", "")):
            allowed = self._is_authenticated(scope)

        if scope["type"] == "websocket":
            if not allowed:
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                mutable = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    mutable[name] = value
            await send(message)

        if not allowed:
            response = PlainTextResponse("403 Forbidden", status_code=403)
            await response(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)


auth_router = APIRouter()


@auth_router.get("/auth", include_in_schema=False)
async def authenticate(request: Request, token: str = "") -> Response:
    """Échange le jeton d'URL contre un cookie de session ``HttpOnly`` / ``SameSite=Strict``."""
    expected = getattr(request.app.state, "session_token", None)
    if not tokens_match(token, expected):
        return PlainTextResponse("403 Forbidden", status_code=403)
    response = RedirectResponse("/conception", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        expected,
        httponly=True,
        samesite="strict",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return response
