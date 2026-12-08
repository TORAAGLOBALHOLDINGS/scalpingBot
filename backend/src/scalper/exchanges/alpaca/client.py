"""Async REST client & credential validator for Alpaca Markets Trading & Data APIs v2.

Design & safety invariants:
1. JSON responses are parsed strictly with ``parse_float=Decimal`` (never IEEE floats).
2. Only idempotent ``GET`` requests are retried automatically; order-mutating ``POST`` / ``DELETE``
   calls are NEVER retried so ``OrderManager`` reconciles deterministically via ``client_order_id``.
3. Errors map to ``scalper.exchanges.base`` exception types with messages scrubbed of any header,
   API key, or secret material.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeRateLimited,
    ExchangeRejected,
    ExchangeUnavailable,
)
from scalper.exchanges.coinbase.client import TokenBucket

TRADING_BASE_URLS: dict[ExchangeEnvironment, str] = {
    ExchangeEnvironment.SANDBOX: "https://paper-api.alpaca.markets",
    ExchangeEnvironment.PRODUCTION: "https://api.alpaca.markets",
}
DATA_BASE_URL = "https://data.alpaca.markets"

DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_GET_ATTEMPTS = 3

_KEY_RE = re.compile(r"^[A-Z0-9]{12,64}$")
_SECRET_RE = re.compile(r"^[A-Za-z0-9_\-/+=]{16,256}$")


@dataclass(frozen=True, slots=True)
class AlpacaCredentials:
    api_key: str
    api_secret: str

    def auth_headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.api_secret,
        }


def normalize_alpaca_credentials(api_key: str, api_secret: str) -> tuple[str, str]:
    """Validate and normalize Alpaca ``APCA-API-KEY-ID`` and ``APCA-API-SECRET-KEY``."""
    k = api_key.strip().upper()
    s = api_secret.strip()
    if not _KEY_RE.match(k):
        raise ValueError(
            "Invalid Alpaca API Key ID format (expected 12-64 uppercase alphanumeric characters, "
            "e.g. PK... for Paper/Sandbox or AK... for Live)."
        )
    if not _SECRET_RE.match(s):
        raise ValueError(
            "Invalid Alpaca API Secret Key format (expected 16-256 non-whitespace characters)."
        )
    return k, s


def load_alpaca_credentials(api_key: str, api_secret: str) -> AlpacaCredentials:
    k, s = normalize_alpaca_credentials(api_key, api_secret)
    return AlpacaCredentials(api_key=k, api_secret=s)


def _safe_error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = body.get("code") or ""
            msg = body.get("message") or ""
            return f"HTTP {resp.status_code} {code} {msg}".strip()[:300]
    except (ValueError, AttributeError):
        pass
    return f"HTTP {resp.status_code}"


class AlpacaRestClient:
    """Async HTTP client for Alpaca Trading v2 (``paper-api`` / ``api``) or Market Data v2."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: AlpacaCredentials | None,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 10.0,
        backoff_base: float = 0.25,
    ) -> None:
        self.environment = environment
        self.base_url = base_url or TRADING_BASE_URLS[environment]
        self._creds = credentials
        self._bucket = TokenBucket(rate_per_sec, burst=max(1, int(rate_per_sec)))
        self._backoff = backoff_base
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            headers={"User-Agent": "scalper/0.4", "Accept": "application/json"},
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    def _headers(self, *, auth: bool, has_body: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"} if has_body else {}
        if not auth:
            return headers
        if self._creds is None:
            raise ExchangeAuthError("Alpaca API credentials required for authenticated endpoint")
        headers.update(self._creds.auth_headers())
        return headers

    async def _send_once(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None,
        body: Any,
        auth: bool,
    ) -> Any:
        await self._bucket.acquire()
        has_body = body is not None
        hdrs = self._headers(auth=auth, has_body=has_body)
        try:
            resp = await self._http.request(
                method,
                path,
                params=params,
                headers=hdrs,
                content=json.dumps(body) if has_body else None,
            )
        except httpx.TimeoutException:
            raise ExchangeUnavailable(f"{method} {path}: timeout") from None
        except httpx.HTTPError as exc:
            raise ExchangeUnavailable(f"{method} {path}: {type(exc).__name__}") from None

        sc = resp.status_code
        if sc in (401, 403):
            raise ExchangeAuthError(_safe_error_message(resp))
        if sc == 429:
            retry_hdr = resp.headers.get("Retry-After")
            retry_s: float | None = None
            if retry_hdr:
                try:
                    retry_s = float(retry_hdr)
                except ValueError:
                    retry_s = None
            raise ExchangeRateLimited(_safe_error_message(resp), retry_after=retry_s)
        if sc >= 500:
            raise ExchangeUnavailable(_safe_error_message(resp))
        if sc >= 400:
            raise ExchangeRejected(_safe_error_message(resp))

        if sc == 204 or not resp.content:
            return {}
        try:
            return json.loads(resp.text, parse_float=Decimal)
        except ValueError as exc:
            raise ExchangeError(f"{method} {path}: malformed JSON response ({exc})") from None

    async def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        auth: bool = True,
    ) -> Any:
        last_err: ExchangeUnavailable | None = None
        for attempt in range(MAX_GET_ATTEMPTS):
            try:
                return await self._send_once("GET", path, params, None, auth)
            except ExchangeRateLimited as exc:
                last_err = exc
                delay = (
                    exc.retry_after if exc.retry_after is not None else self._backoff * (2**attempt)
                )
            except ExchangeUnavailable as exc:
                last_err = exc
                delay = self._backoff * (2**attempt) * (0.8 + 0.4 * random.random())  # noqa: S311
            if attempt + 1 < MAX_GET_ATTEMPTS:
                await asyncio.sleep(min(delay, 3.0))
        assert last_err is not None
        raise last_err

    async def post(self, path: str, body: dict[str, Any], *, auth: bool = True) -> Any:
        """Non-idempotent POST: NEVER retried automatically."""
        return await self._send_once("POST", path, None, body, auth)

    async def delete(
        self, path: str, params: dict[str, Any] | None = None, *, auth: bool = True
    ) -> Any:
        return await self._send_once("DELETE", path, params, None, auth)
