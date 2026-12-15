"""Async REST client for the tastytrade Open API.

Safety & reliability invariants:
1. Every request carries ``User-Agent: scalper/<version>`` (tastytrade rejects requests
   without a ``<product>/<version>`` user agent) and a fresh OAuth bearer token.
2. JSON is parsed with ``parse_float=Decimal`` (never IEEE floats).
3. Only idempotent ``GET`` requests are retried on timeouts / 5xx / 429. ``POST`` / ``PUT`` /
   ``DELETE`` are NEVER retried after the request may have reached the broker; the options OMS
   reconciles unknown outcomes by client order id instead.
4. A ``401`` triggers exactly one token renewal and replay (the broker did not process an
   unauthenticated request, so replay is safe for every method).
5. Every interaction is logged (method, path template, status, latency) without headers,
   tokens, or bodies, and counted in Prometheus.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from decimal import Decimal
from typing import Any

import httpx
from prometheus_client import Counter, Histogram

from scalper.core.logging import get_logger
from scalper.options.brokers.base import (
    BrokerAuthError,
    BrokerCredentials,
    BrokerError,
    BrokerRateLimited,
    BrokerRejected,
    BrokerUnavailable,
)
from scalper.options.brokers.ratelimit import TokenBucket
from scalper.options.brokers.tastytrade.auth import TastytradeTokenManager
from scalper.options.domain.enums import OptionsEnvironment

log = get_logger("options.tastytrade.client")

BASE_URLS: dict[OptionsEnvironment, str] = {
    OptionsEnvironment.SANDBOX: "https://api.cert.tastyworks.com",
    OptionsEnvironment.PRODUCTION: "https://api.tastyworks.com",
}
USER_AGENT = "scalper/0.5"
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_GET_ATTEMPTS = 3

BROKER_REQUESTS = Counter(
    "scalper_options_broker_requests_total",
    "Options brokerage HTTP requests",
    ["broker", "method", "outcome"],
)
BROKER_LATENCY = Histogram(
    "scalper_options_broker_request_seconds",
    "Options brokerage HTTP request latency",
    ["broker", "method"],
)


def _safe_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        msg = str(err.get("message") or "")
        nested = err.get("errors")
        if isinstance(nested, list) and nested:
            extra = "; ".join(
                str(e.get("message") or e.get("code") or "") for e in nested if isinstance(e, dict)
            )
            msg = f"{msg} ({extra})" if extra else msg
        return f"HTTP {resp.status_code} {code} {msg}".strip()[:400]
    return f"HTTP {resp.status_code}"


class TastytradeClient:
    def __init__(
        self,
        environment: OptionsEnvironment,
        credentials: BrokerCredentials,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 5.0,
        backoff_base: float = 0.25,
    ) -> None:
        self.environment = environment
        self.base_url = base_url or BASE_URLS[environment]
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            follow_redirects=False,
        )
        self.tokens = TastytradeTokenManager(self._http, credentials, user_agent=USER_AGENT)
        self._bucket = TokenBucket(rate_per_sec, burst=max(1, int(rate_per_sec)))
        self._backoff = backoff_base

    async def close(self) -> None:
        await self._http.aclose()

    async def _send_once(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None,
        body: Any,
        log_path: str,
    ) -> Any:
        await self._bucket.acquire()
        token = await self.tokens.access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(body)
        started = time.monotonic()
        try:
            resp = await self._http.request(
                method, path, params=params, headers=headers, content=content
            )
        except httpx.TimeoutException:
            BROKER_REQUESTS.labels("tastytrade", method, "timeout").inc()
            log.warning("options_broker_request", method=method, path=log_path, outcome="timeout")
            raise BrokerUnavailable(f"{method} {log_path}: timeout") from None
        except httpx.HTTPError as exc:
            BROKER_REQUESTS.labels("tastytrade", method, "network_error").inc()
            log.warning(
                "options_broker_request",
                method=method,
                path=log_path,
                outcome="network_error",
                error=type(exc).__name__,
            )
            raise BrokerUnavailable(f"{method} {log_path}: {type(exc).__name__}") from None
        finally:
            BROKER_LATENCY.labels("tastytrade", method).observe(time.monotonic() - started)

        sc = resp.status_code
        BROKER_REQUESTS.labels("tastytrade", method, str(sc)).inc()
        log.info(
            "options_broker_request",
            method=method,
            path=log_path,
            status=sc,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        if sc == 401:
            raise BrokerAuthError(_safe_error(resp))
        if sc == 403:
            raise BrokerRejected(f"permission denied: {_safe_error(resp)}")
        if sc == 429:
            retry_after: float | None = None
            hdr = resp.headers.get("Retry-After")
            if hdr:
                try:
                    retry_after = float(hdr)
                except ValueError:
                    retry_after = None
            raise BrokerRateLimited(_safe_error(resp), retry_after=retry_after)
        if sc >= 500:
            raise BrokerUnavailable(_safe_error(resp))
        if sc >= 400:
            raise BrokerRejected(_safe_error(resp))
        if sc == 204 or not resp.content:
            return {}
        try:
            return json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerError(f"{method} {log_path}: malformed JSON response") from None

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        log_path: str | None = None,
    ) -> Any:
        lp = log_path or path
        try:
            return await self._send_once(method, path, params=params, body=body, log_path=lp)
        except BrokerAuthError:
            # Access token expired/revoked server-side: renew once and replay (safe: the broker
            # did not process an unauthenticated request). A second 401 is fatal.
            self.tokens.invalidate()
            return await self._send_once(method, path, params=params, body=body, log_path=lp)

    async def get(
        self, path: str, params: dict[str, Any] | None = None, *, log_path: str | None = None
    ) -> Any:
        last: BrokerUnavailable | None = None
        for attempt in range(MAX_GET_ATTEMPTS):
            try:
                return await self._send("GET", path, params=params, log_path=log_path)
            except BrokerRateLimited as exc:
                last = exc
                delay = (
                    exc.retry_after if exc.retry_after is not None else self._backoff * 2**attempt
                )
            except BrokerUnavailable as exc:
                last = exc
                delay = self._backoff * 2**attempt * (0.8 + 0.4 * random.random())  # noqa: S311
            if attempt + 1 < MAX_GET_ATTEMPTS:
                await asyncio.sleep(min(delay, 5.0))
        assert last is not None
        raise last

    async def post(self, path: str, body: Any, *, log_path: str | None = None) -> Any:
        """Non-idempotent: never retried on timeout/5xx."""
        return await self._send("POST", path, body=body, log_path=log_path)

    async def put(self, path: str, body: Any, *, log_path: str | None = None) -> Any:
        return await self._send("PUT", path, body=body, log_path=log_path)

    async def delete(self, path: str, *, log_path: str | None = None) -> Any:
        return await self._send("DELETE", path, log_path=log_path)
