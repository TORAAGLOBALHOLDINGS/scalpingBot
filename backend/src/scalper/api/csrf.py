"""Double-submit-cookie CSRF protection for state-changing /api requests.

The client first calls ``GET /api/auth/csrf`` (sets the ``sc_csrf`` cookie), then
echoes the cookie value in the ``X-CSRF-Token`` header on every unsafe request.
A cross-site attacker can neither read the cookie nor set the header.
SameSite cookies provide a second layer.
"""

from __future__ import annotations

import hmac
import json

from starlette.types import ASGIApp, Receive, Scope, Send

from scalper.api.cookies import CSRF_COOKIE, CSRF_HEADER

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _parse_cookies(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class CsrfMiddleware:
    def __init__(self, app: ASGIApp, protected_prefix: str = "/api/") -> None:
        self.app = app
        self.prefix = protected_prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] in SAFE_METHODS
            or not scope["path"].startswith(self.prefix)
        ):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        cookie_token = _parse_cookies(headers.get("cookie", "")).get(CSRF_COOKIE, "")
        header_token = headers.get(CSRF_HEADER, "")
        if (
            len(cookie_token) >= 32
            and header_token
            and hmac.compare_digest(cookie_token.encode(), header_token.encode())
        ):
            await self.app(scope, receive, send)
            return

        body = json.dumps(
            {"error": {"code": "csrf_failed", "message": "Missing or invalid CSRF token"}}
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
