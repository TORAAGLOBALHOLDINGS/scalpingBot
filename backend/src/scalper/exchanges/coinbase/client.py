"""Minimal async REST client for Coinbase Advanced Trade (``/api/v3/brokerage``).

Design rules:
* JSON is parsed with ``parse_float=Decimal``, so no float ever reaches accounting.
* Only idempotent requests (GET) are retried automatically. Order-creating POSTs
  (Phase 8) are NEVER retried here; the execution layer reconciles by client_order_id.
* Errors are mapped to ``scalper.exchanges.base`` exception types with messages that
  never include headers, tokens or key material.
* A client-side token bucket keeps us under the per-key private rate limit.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.logging import get_logger
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeRateLimited,
    ExchangeRejected,
    ExchangeUnavailable,
)
from scalper.exchanges.coinbase.auth import CoinbaseSigner

log = get_logger("coinbase")

BASE_URLS = {
    ExchangeEnvironment.PRODUCTION: "https://api.coinbase.com",
    # Static mock sandbox: canned responses, no authentication (ADR-001).
    ExchangeEnvironment.SANDBOX: "https://api-sandbox.coinbase.com",
}
API_PREFIX = "/api/v3/brokerage"
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_GET_ATTEMPTS = 3


class TokenBucket:
    def __init__(self, rate_per_sec: float, burst: int) -> None:
        self.rate = rate_per_sec
        self.capacity = burst
        self.tokens = float(burst)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        code = body.get("error") or body.get("error_response", {}).get("error") or ""
        msg = body.get("message") or body.get("error_details") or ""
        return f"HTTP {resp.status_code} {code} {msg}".strip()[:300]
    except (ValueError, AttributeError):
        return f"HTTP {resp.status_code}"


class CoinbaseRestClient:
    def __init__(
        self,
        environment: ExchangeEnvironment,
        signer: CoinbaseSigner | None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 8.0,
        backoff_base: float = 0.25,
    ) -> None:
        self.environment = environment
        self.base_url = BASE_URLS[environment]
        self.host = httpx.URL(self.base_url).host
        self._signer = signer
        self._bucket = TokenBucket(rate_per_sec, burst=int(rate_per_sec))
        self._backoff = backoff_base
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            headers={"User-Agent": "scalper/0.1", "Accept": "application/json"},
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    def _headers(
        self, method: str, path: str, auth: bool, *, has_body: bool = False
    ) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"} if has_body else {}
        # The static sandbox requires no authentication; never send keys there.
        if not auth or self.environment is ExchangeEnvironment.SANDBOX:
            return headers
        if self._signer is None:
            raise ExchangeAuthError("credentials required for private endpoint")
        headers["Authorization"] = f"Bearer {self._signer.rest_jwt(method, self.host, path)}"
        return headers

    async def _send_once(
        self, method: str, path: str, params: dict[str, Any] | None, body: Any, auth: bool
    ) -> Any:
        await self._bucket.acquire()
        has_body = body is not None
        hdrs = self._headers(method, path, auth, has_body=has_body)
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
        except httpx.TransportError as exc:
            raise ExchangeUnavailable(f"{method} {path}: {type(exc).__name__}") from None

        if resp.status_code in (401, 403):
            raise ExchangeAuthError(_error_message(resp))
        if resp.status_code == 429:
            retry_after = resp.headers.get("retry-after")
            raise ExchangeRateLimited(
                _error_message(resp), float(retry_after) if retry_after else None
            )
        if resp.status_code >= 500:
            raise ExchangeUnavailable(_error_message(resp))
        if resp.status_code >= 400:
            raise ExchangeRejected(_error_message(resp))
        try:
            return json.loads(resp.content, parse_float=Decimal)
        except ValueError:
            raise ExchangeError(f"{method} {path}: invalid JSON response") from None

    async def get(
        self, endpoint: str, params: dict[str, Any] | None = None, *, auth: bool = True
    ) -> Any:
        path = f"{API_PREFIX}{endpoint}"
        for attempt in range(1, MAX_GET_ATTEMPTS + 1):
            try:
                return await self._send_once("GET", path, params, None, auth)
            except ExchangeUnavailable as exc:
                if attempt == MAX_GET_ATTEMPTS:
                    raise
                delay = self._backoff * (2 ** (attempt - 1)) * (1 + random.random())  # noqa: S311
                if isinstance(exc, ExchangeRateLimited) and exc.retry_after:
                    delay = max(delay, exc.retry_after)
                log.warning("coinbase_get_retry", path=path, attempt=attempt, error=str(exc))
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def post(self, endpoint: str, body: dict[str, Any], *, auth: bool = True) -> Any:
        """Send a single POST request. NEVER automatically retried: order submission
        uncertainty must propagate as ``ExchangeUnavailable`` so ``OrderManager`` moves the
        order to ``UNKNOWN`` and reconciles by ``client_order_id``."""
        path = f"{API_PREFIX}{endpoint}"
        return await self._send_once("POST", path, None, body, auth)
