"""Async REST client for the Interactive Brokers (IBKR) Client Portal / Web API v1.

Safety & reliability invariants:
1. Authenticates via ``Authorization: Bearer <access_token>`` (stored encrypted in
   ``BrokerCredentials.client_secret``). Supports both IBKR Web API OAuth 2.0
   (``https://api.ibkr.com/v1/api`` with optional OAuth ``refresh_token``) and self-hosted
   IBKR Client Portal Gateway URLs passed in ``refresh_token`` (validated against SSRF /
   cleartext non-loopback HTTP).
2. Parses all JSON payloads with ``parse_float=Decimal`` (zero IEEE float rounding).
3. Enforces a token-bucket rate limiter (default 5 req/s, well below IBKR's 10 req/s global
   Web API ceiling) and honors ``Retry-After`` on HTTP 429.
4. Retries ONLY idempotent ``GET`` requests and read-only pre-flight endpoints
   (``/whatif``, ``/tickle``, ``/iserver/auth/ssodh/init``) on network errors, timeouts,
   5xx, or 429. Order mutations (``POST .../orders``, ``POST .../order/{id}``,
   ``DELETE .../order/{id}``) are NEVER blindly retried after the request may have reached IBKR.
5. Logs every interaction (method, path template, status, latency) without tokens, headers,
   or bodies, and increments Prometheus metrics under ``broker="ibkr"``.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx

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
from scalper.options.brokers.tastytrade.client import BROKER_LATENCY, BROKER_REQUESTS
from scalper.options.domain.enums import OptionsEnvironment

log = get_logger("options.ibkr.client")

DEFAULT_WEB_API_URL = "https://api.ibkr.com/v1/api"
BASE_URLS: dict[OptionsEnvironment, str] = {
    OptionsEnvironment.SANDBOX: DEFAULT_WEB_API_URL,
    OptionsEnvironment.PRODUCTION: DEFAULT_WEB_API_URL,
}
USER_AGENT = "scalper/0.6"
DEFAULT_TIMEOUT = httpx.Timeout(12.0, connect=5.0)
MAX_READ_ATTEMPTS = 3
NO_REFRESH_SENTINEL = "-"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "host.containers.internal"})


def is_gateway_url(raw: str) -> bool:
    txt = raw.strip().lower()
    return txt.startswith("https://") or txt.startswith("http://")


def normalize_ibkr_gateway_url(raw: str, *, allow_http_loopback: bool = True) -> str:
    """Validate and normalize an IBKR Client Portal Gateway base URL to ``.../v1/api``."""
    cleaned = raw.strip().rstrip("/")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Invalid IBKR Gateway URL: missing hostname.")
    if parsed.username or parsed.password:
        raise ValueError("IBKR Gateway URL must not embed credentials in the URL.")
    if parsed.query or parsed.fragment:
        raise ValueError("IBKR Gateway URL must not contain query parameters or fragments.")
    if scheme == "http":
        if not allow_http_loopback or host not in _LOOPBACK_HOSTS:
            raise ValueError(
                "IBKR Gateway URL must use HTTPS (HTTP is allowed only for local loopback)."
            )
    elif scheme != "https":
        raise ValueError("IBKR Gateway URL must start with https://.")

    path = parsed.path.rstrip("/")
    if not path:
        path = "/v1/api"
    elif not path.endswith("/v1/api"):
        if path == "/v1":
            path = "/v1/api"
        else:
            path = f"{path}/v1/api"
    netloc = parsed.netloc
    return f"{scheme}://{netloc}{path}"


def _safe_ibkr_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        text = resp.text.strip()[:240]
        return f"HTTP {resp.status_code} {text}".strip()
    if isinstance(body, dict):
        for key in ("error", "message", "errorDescription", "statusText"):
            val = body.get(key)
            if val:
                return f"HTTP {resp.status_code} {val}".strip()[:300]
    if isinstance(body, list) and body and isinstance(body[0], dict):
        first = body[0]
        err = first.get("error") or first.get("message")
        if err:
            return f"HTTP {resp.status_code} {err}".strip()[:300]
    return f"HTTP {resp.status_code}"


def _ratelimit_wait_seconds(resp: httpx.Response) -> float | None:
    ra = resp.headers.get("Retry-After")
    if ra:
        try:
            return max(0.05, min(30.0, float(ra)))
        except ValueError:
            pass
    return None


class IbkrClient:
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
        self._creds = credentials
        self._access_token = credentials.client_secret.strip()
        self._rotated_refresh: str | None = None

        raw_ref = credentials.refresh_token.strip()
        if base_url:
            resolved_url = base_url.rstrip("/")
            self._uses_custom_gateway = True
        elif raw_ref and raw_ref != NO_REFRESH_SENTINEL and is_gateway_url(raw_ref):
            resolved_url = normalize_ibkr_gateway_url(
                raw_ref,
                allow_http_loopback=(environment is OptionsEnvironment.SANDBOX),
            )
            self._uses_custom_gateway = True
        else:
            resolved_url = BASE_URLS[environment].rstrip("/")
            self._uses_custom_gateway = False

        self.base_url = resolved_url
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            follow_redirects=False,
        )
        self._bucket = TokenBucket(rate_per_sec, burst=max(1, int(rate_per_sec * 2)))
        self._backoff = backoff_base

    def rotated_refresh_token(self) -> str | None:
        return self._rotated_refresh

    async def close(self) -> None:
        await self._http.aclose()

    def _can_refresh_oauth(self) -> bool:
        if self._uses_custom_gateway:
            return False
        ref = (self._rotated_refresh or self._creds.refresh_token).strip()
        return bool(ref and ref != NO_REFRESH_SENTINEL and not is_gateway_url(ref))

    async def _refresh_oauth_token(self) -> None:
        ref = (self._rotated_refresh or self._creds.refresh_token).strip()
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        try:
            resp = await self._http.post(
                "/oauth2/api/v1/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": ref,
                    "client_id": self._creds.client_id.strip(),
                },
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"IBKR OAuth refresh failed: {type(exc).__name__}") from None
        if resp.status_code in {400, 401, 403}:
            raise BrokerAuthError("IBKR rejected OAuth refresh token")
        if resp.status_code >= 500:
            raise BrokerUnavailable(f"IBKR OAuth refresh HTTP {resp.status_code}")
        try:
            payload = json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerError("IBKR OAuth refresh returned invalid JSON") from None
        new_tok = str((payload or {}).get("access_token") or "").strip()
        if not new_tok:
            raise BrokerAuthError("IBKR OAuth refresh missing access_token")
        self._access_token = new_tok
        new_ref = str((payload or {}).get("refresh_token") or "").strip()
        if new_ref and new_ref != ref:
            self._rotated_refresh = new_ref

    async def _send_once(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None,
        json_body: Any | None,
        log_path: str,
    ) -> Any:
        await self._bucket.acquire()
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        started = time.monotonic()
        try:
            resp = await self._http.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.TimeoutException:
            BROKER_REQUESTS.labels("ibkr", method, "timeout").inc()
            log.warning(
                "options_broker_request",
                broker="ibkr",
                method=method,
                path=log_path,
                outcome="timeout",
            )
            raise BrokerUnavailable(f"{method} {log_path}: timeout") from None
        except httpx.HTTPError as exc:
            BROKER_REQUESTS.labels("ibkr", method, "network_error").inc()
            log.warning(
                "options_broker_request",
                broker="ibkr",
                method=method,
                path=log_path,
                outcome="network_error",
                error=type(exc).__name__,
            )
            raise BrokerUnavailable(f"{method} {log_path}: {type(exc).__name__}") from None
        finally:
            BROKER_LATENCY.labels("ibkr", method).observe(time.monotonic() - started)

        sc = resp.status_code
        latency_ms = round((time.monotonic() - started) * 1000)
        log.info(
            "options_broker_request",
            broker="ibkr",
            method=method,
            path=log_path,
            status=sc,
            latency_ms=latency_ms,
        )

        if sc in {401, 403}:
            BROKER_REQUESTS.labels("ibkr", method, f"http_{sc}").inc()
            raise BrokerAuthError(f"IBKR authentication rejected (HTTP {sc})")
        if sc == 429:
            BROKER_REQUESTS.labels("ibkr", method, "http_429").inc()
            raise BrokerRateLimited(
                f"{method} {log_path}: rate limited",
                retry_after=_ratelimit_wait_seconds(resp),
            )
        if sc >= 500:
            BROKER_REQUESTS.labels("ibkr", method, f"http_{sc}").inc()
            raise BrokerUnavailable(f"{method} {log_path}: HTTP {sc}")
        if sc >= 400:
            BROKER_REQUESTS.labels("ibkr", method, f"http_{sc}").inc()
            raise BrokerRejected(_safe_ibkr_error(resp))

        BROKER_REQUESTS.labels("ibkr", method, f"http_{sc}").inc()
        if sc == 204 or not resp.text.strip():
            return {}
        try:
            return json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerError(f"{method} {log_path}: non-JSON response") from None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        log_path: str | None = None,
        safe_to_retry: bool | None = None,
    ) -> Any:
        lp = log_path or path
        retryable = (method == "GET") if safe_to_retry is None else safe_to_retry
        max_attempts = MAX_READ_ATTEMPTS if retryable else 1
        refreshed = False

        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._send_once(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    log_path=lp,
                )
            except BrokerAuthError:
                if refreshed or not self._can_refresh_oauth():
                    raise
                refreshed = True
                await self._refresh_oauth_token()
                attempt -= 1
            except BrokerRateLimited as exc:
                if not retryable or attempt >= max_attempts:
                    raise
                wait = (
                    exc.retry_after
                    if exc.retry_after is not None
                    else self._backoff * (2 ** (attempt - 1))
                )
                await asyncio.sleep(min(wait, 10.0))
            except BrokerUnavailable:
                if not retryable or attempt >= max_attempts:
                    raise
                jitter = random.uniform(0.8, 1.2)  # noqa: S311 - retry jitter, not crypto
                await asyncio.sleep(self._backoff * (2 ** (attempt - 1)) * jitter)

    async def get(
        self, path: str, params: dict[str, Any] | None = None, *, log_path: str | None = None
    ) -> Any:
        return await self._request("GET", path, params=params, log_path=log_path)

    async def post_json(
        self,
        path: str,
        json_body: Any | None = None,
        *,
        log_path: str | None = None,
        safe_to_retry: bool = False,
    ) -> Any:
        return await self._request(
            "POST",
            path,
            json_body=json_body,
            log_path=log_path,
            safe_to_retry=safe_to_retry,
        )

    async def delete(self, path: str, *, log_path: str | None = None) -> Any:
        return await self._request("DELETE", path, log_path=log_path, safe_to_retry=False)
