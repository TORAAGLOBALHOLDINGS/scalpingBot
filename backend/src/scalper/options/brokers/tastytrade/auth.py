"""tastytrade OAuth2 access-token management.

tastytrade decommissioned the legacy ``POST /sessions`` login; the Open API requires OAuth2.
A long-lived refresh token (+ OAuth client id/secret) is exchanged at ``POST /oauth/token``
for a short-lived (~15 minute) bearer access token. This manager:

* caches the access token and renews it ``REFRESH_SKEW`` seconds before expiry,
* serialises concurrent renewals behind a lock (single in-flight refresh),
* captures a rotated refresh token if the server returns one, so the caller can re-encrypt
  and persist it (``rotated_refresh_token``),
* never logs or embeds token / secret material in exception messages.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.logging import get_logger
from scalper.options.brokers.base import (
    BrokerAuthError,
    BrokerCredentials,
    BrokerRateLimited,
    BrokerUnavailable,
)

log = get_logger("options.tastytrade.auth")

TOKEN_PATH = "/oauth/token"  # noqa: S105 - URL path, not a secret
REFRESH_SKEW = 60.0  # seconds
DEFAULT_TTL = 900.0  # tastytrade access tokens are valid ~15 minutes


class TastytradeTokenManager:
    def __init__(
        self,
        http: httpx.AsyncClient,
        credentials: BrokerCredentials,
        *,
        user_agent: str,
        clock: Any = time.monotonic,
    ) -> None:
        self._http = http
        self._creds = credentials
        self._ua = user_agent
        self._clock = clock
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()
        self._rotated_refresh: str | None = None
        self.refresh_count = 0

    @property
    def rotated_refresh_token(self) -> str | None:
        return self._rotated_refresh

    @property
    def remaining_ttl_seconds(self) -> float:
        return max(0.0, float(self._expires_at - self._clock()))

    def invalidate(self) -> None:
        self._token = None
        self._expires_at = 0.0

    def _valid(self) -> bool:
        return self._token is not None and self._clock() < self._expires_at - REFRESH_SKEW

    async def access_token(self) -> str:
        if self._valid():
            assert self._token is not None
            return self._token
        async with self._lock:
            if self._valid():
                assert self._token is not None
                return self._token
            await self._refresh()
            assert self._token is not None
            return self._token

    async def _refresh(self) -> None:
        refresh_token = self._rotated_refresh or self._creds.refresh_token
        body = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self._creds.client_id,
            "client_secret": self._creds.client_secret,
        }
        try:
            resp = await self._http.post(
                TOKEN_PATH,
                content=json.dumps(body),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": self._ua,
                },
            )
        except httpx.TimeoutException:
            raise BrokerUnavailable("tastytrade token refresh timed out") from None
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(
                f"tastytrade token refresh failed: {type(exc).__name__}"
            ) from None

        if resp.status_code == 429:
            raise BrokerRateLimited("tastytrade token endpoint rate limited")
        if resp.status_code >= 500:
            raw_txt = resp.text.strip()
            detail = ""
            if raw_txt and not raw_txt.startswith(("{", "[", "<")):
                cleaned = re.sub(r"[^A-Za-z0-9 _.:/-]", "", raw_txt).strip()[:60]
                if cleaned:
                    detail = f" ({cleaned})"
            raise BrokerUnavailable(f"tastytrade token endpoint HTTP {resp.status_code}{detail}")
        if resp.status_code >= 400:
            log.warning("options_tastytrade_token_rejected", status=resp.status_code)
            raise BrokerAuthError(
                "tastytrade rejected the OAuth refresh token or client credentials "
                f"(HTTP {resp.status_code}). Re-generate the refresh token and reconnect."
            )
        try:
            data = json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerUnavailable("tastytrade token endpoint returned malformed JSON") from None
        payload = data.get("data", data) if isinstance(data, dict) else {}
        token = payload.get("access_token") or payload.get("access-token")
        if not isinstance(token, str) or not token:
            raise BrokerAuthError("tastytrade token response did not include an access token")
        ttl_raw = payload.get("expires_in") or payload.get("expires-in") or DEFAULT_TTL
        try:
            ttl = float(ttl_raw)
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL
        new_refresh = payload.get("refresh_token") or payload.get("refresh-token")
        if isinstance(new_refresh, str) and new_refresh and new_refresh != refresh_token:
            self._rotated_refresh = new_refresh
        self._token = token
        self._expires_at = self._clock() + max(30.0, ttl)
        self.refresh_count += 1
        log.info("options_tastytrade_token_refreshed", ttl_seconds=int(ttl))
