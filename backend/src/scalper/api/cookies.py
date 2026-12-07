"""Auth cookies.

* ``sc_access``  — short-lived JWT, httpOnly, path=/api
* ``sc_refresh`` — opaque rotating token, httpOnly, SameSite=Strict, path=/api/auth
* ``sc_csrf``    — double-submit CSRF token, readable by JS (sent back in X-CSRF-Token)

No token is ever placed in localStorage or a response body.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import Response

from scalper.core.config import Settings

ACCESS_COOKIE = "sc_access"
REFRESH_COOKIE = "sc_refresh"
CSRF_COOKIE = "sc_csrf"
CSRF_HEADER = "x-csrf-token"

ACCESS_PATH = "/api"
REFRESH_PATH = "/api/auth"


def _max_age(expires: datetime, now: datetime) -> int:
    return max(0, int((expires - now).total_seconds()))


def set_auth_cookies(
    response: Response,
    settings: Settings,
    *,
    access_token: str,
    access_expires: datetime,
    refresh_token: str,
    refresh_expires: datetime,
    now: datetime,
) -> None:
    response.set_cookie(
        ACCESS_COOKIE, access_token, max_age=_max_age(access_expires, now), path=ACCESS_PATH,
        httponly=True, secure=settings.cookie_secure, samesite="lax",
    )  # fmt: skip
    response.set_cookie(
        REFRESH_COOKIE, refresh_token, max_age=_max_age(refresh_expires, now), path=REFRESH_PATH,
        httponly=True, secure=settings.cookie_secure, samesite="strict",
    )  # fmt: skip


def set_csrf_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE, token, max_age=60 * 60 * 24 * 30, path="/",
        httponly=False, secure=settings.cookie_secure, samesite="strict",
    )  # fmt: skip


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        ACCESS_COOKIE, path=ACCESS_PATH, secure=settings.cookie_secure, httponly=True,
        samesite="lax",
    )  # fmt: skip
    response.delete_cookie(
        REFRESH_COOKIE, path=REFRESH_PATH, secure=settings.cookie_secure, httponly=True,
        samesite="strict",
    )  # fmt: skip
