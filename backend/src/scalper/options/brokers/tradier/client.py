"""Async REST client for the Tradier Brokerage API v1.

Safety & reliability invariants:
1. Authenticates via ``Authorization: Bearer <access_token>`` (stored encrypted in
   ``BrokerCredentials.client_secret``), with optional OAuth refresh-token renewal when a
   non-placeholder ``refresh_token`` is configured.
2. Parses all JSON payloads with ``parse_float=Decimal`` (zero IEEE float rounding).
3. Retries ONLY idempotent ``GET`` requests on network errors, timeouts, 5xx, or 429
   (honoring Tradier ``X-Ratelimit-Expiry`` when present). ``POST``, ``PUT``, and ``DELETE``
   order mutations are NEVER retried after the request may have reached Tradier.
4. Logs every interaction (method, path template, status, latency) without tokens, headers,
   or bodies, and increments Prometheus metrics under ``broker="tradier"``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from decimal import Decimal
from typing import Any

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

log = get_logger("options.tradier.client")

BASE_URLS: dict[OptionsEnvironment, str] = {
    OptionsEnvironment.SANDBOX: "https://api.sandbox.tradier.com/v1",
    OptionsEnvironment.PRODUCTION: "https://api.tradier.com/v1",
}
USER_AGENT = "scalper/0.5"
DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_GET_ATTEMPTS = 3
NO_REFRESH_SENTINEL = "-"


def _safe_tradier_error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        text = resp.text.strip()[:240]
        return f"HTTP {resp.status_code} {text}".strip()
    if isinstance(body, dict):
        fault = body.get("fault")
        if isinstance(fault, dict):
            fstr = str(fault.get("faultstring") or "")
            return f"HTTP {resp.status_code} {fstr}".strip()[:300]
        errs = body.get("errors")
        if isinstance(errs, dict):
            err_list = errs.get("error")
            if isinstance(err_list, list):
                joined = "; ".join(str(x) for x in err_list)
                return f"HTTP {resp.status_code} {joined}".strip()[:300]
            if err_list:
                return f"HTTP {resp.status_code} {err_list}".strip()[:300]
        if body.get("error"):
            return f"HTTP {resp.status_code} {body.get('error')}".strip()[:300]
    return f"HTTP {resp.status_code}"


def _ratelimit_wait_seconds(resp: httpx.Response) -> float | None:
    ra = resp.headers.get("Retry-After")
    if ra:
        try:
            return max(0.05, min(30.0, float(ra)))
        except ValueError:
            pass
    exp = resp.headers.get("X-Ratelimit-Expiry")
    if exp:
        try:
            # Tradier X-Ratelimit-Expiry is epoch ms or epoch s
            raw_v = float(exp)
            exp_s = raw_v / 1000.0 if raw_v > 10_000_000_000 else raw_v
            delta = exp_s - time.time()
            if delta > 0:
                return max(0.05, min(30.0, delta))
        except ValueError:
            pass
    return None


class TradierClient:
    def __init__(
        self,
        environment: OptionsEnvironment,
        credentials: BrokerCredentials,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_per_sec: float = 2.0,
        backoff_base: float = 0.25,
    ) -> None:
        self.environment = environment
        self.base_url = (base_url or BASE_URLS[environment]).rstrip("/")
        self._creds = credentials
        self._access_token = credentials.client_secret.strip()
        self._rotated_refresh: str | None = None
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
        ref = (self._rotated_refresh or self._creds.refresh_token).strip()
        return bool(ref and ref != NO_REFRESH_SENTINEL and self._creds.client_id.strip())

    async def _refresh_oauth_token(self) -> None:
        ref = (self._rotated_refresh or self._creds.refresh_token).strip()
        basic_raw = f"{self._creds.client_id}:{self._creds.client_secret}".encode()
        basic_b64 = base64.b64encode(basic_raw).decode("ascii")
        headers = {
            "Authorization": f"Basic {basic_b64}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        try:
            resp = await self._http.post(
                "/oauth/refreshtoken",
                data={"grant_type": "refresh_token", "refresh_token": ref},
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise BrokerUnavailable(f"Tradier OAuth refresh failed: {type(exc).__name__}") from None
        if resp.status_code in {400, 401, 403}:
            raise BrokerAuthError("Tradier rejected OAuth refresh token")
        if resp.status_code >= 500:
            raise BrokerUnavailable(f"Tradier OAuth refresh HTTP {resp.status_code}")
        try:
            payload = json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerError("Tradier OAuth refresh returned invalid JSON") from None
        new_tok = str((payload or {}).get("access_token") or "").strip()
        if not new_tok:
            raise BrokerAuthError("Tradier OAuth refresh missing access_token")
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
        form_data: dict[str, Any] | None,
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
                data=form_data,
                headers=headers,
            )
        except httpx.TimeoutException:
            BROKER_REQUESTS.labels("tradier", method, "timeout").inc()
            log.warning(
                "options_broker_request",
                broker="tradier",
                method=method,
                path=log_path,
                outcome="timeout",
            )
            raise BrokerUnavailable(f"{method} {log_path}: timeout") from None
        except httpx.HTTPError as exc:
            BROKER_REQUESTS.labels("tradier", method, "network_error").inc()
            log.warning(
                "options_broker_request",
                broker="tradier",
                method=method,
                path=log_path,
                outcome="network_error",
                error=type(exc).__name__,
            )
            raise BrokerUnavailable(f"{method} {log_path}: {type(exc).__name__}") from None
        finally:
            BROKER_LATENCY.labels("tradier", method).observe(time.monotonic() - started)

        sc = resp.status_code
        latency_ms = round((time.monotonic() - started) * 1000)
        log.info(
            "options_broker_request",
            broker="tradier",
            method=method,
            path=log_path,
            status=sc,
            latency_ms=latency_ms,
        )

        if sc in {401, 403}:
            BROKER_REQUESTS.labels("tradier", method, f"http_{sc}").inc()
            raise BrokerAuthError(f"Tradier authentication rejected (HTTP {sc})")
        if sc == 429:
            BROKER_REQUESTS.labels("tradier", method, "http_429").inc()
            raise BrokerRateLimited(
                f"{method} {log_path}: rate limited",
                retry_after=_ratelimit_wait_seconds(resp),
            )
        if sc >= 500:
            BROKER_REQUESTS.labels("tradier", method, f"http_{sc}").inc()
            raise BrokerUnavailable(f"{method} {log_path}: HTTP {sc}")
        if sc >= 400:
            BROKER_REQUESTS.labels("tradier", method, f"http_{sc}").inc()
            raise BrokerRejected(_safe_tradier_error(resp))

        BROKER_REQUESTS.labels("tradier", method, f"http_{sc}").inc()
        if sc == 204 or not resp.text.strip():
            return {}
        try:
            parsed = json.loads(resp.text, parse_float=Decimal)
        except ValueError:
            raise BrokerError(f"{method} {log_path}: non-JSON response") from None
        if isinstance(parsed, dict) and isinstance(parsed.get("errors"), dict):
            err_obj = parsed["errors"].get("error")
            msg = "; ".join(str(x) for x in err_obj) if isinstance(err_obj, list) else str(err_obj)
            raise BrokerRejected(msg[:300])
        return parsed

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form_data: dict[str, Any] | None = None,
        log_path: str | None = None,
    ) -> Any:
        lp = log_path or path
        idempotent = method == "GET"
        max_attempts = MAX_GET_ATTEMPTS if idempotent else 1
        refreshed = False

        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._send_once(
                    method, path, params=params, form_data=form_data, log_path=lp
                )
            except BrokerAuthError:
                if refreshed or not self._can_refresh_oauth():
                    raise
                refreshed = True
                await self._refresh_oauth_token()
                attempt -= 1
            except BrokerRateLimited as exc:
                if not idempotent or attempt >= max_attempts:
                    raise
                wait = (
                    exc.retry_after
                    if exc.retry_after is not None
                    else self._backoff * (2 ** (attempt - 1))
                )
                await asyncio.sleep(min(wait, 10.0))
            except BrokerUnavailable:
                if not idempotent or attempt >= max_attempts:
                    raise
                jitter = random.uniform(0.8, 1.2)  # noqa: S311 - retry jitter, not crypto
                await asyncio.sleep(self._backoff * (2 ** (attempt - 1)) * jitter)

    async def get(
        self, path: str, params: dict[str, Any] | None = None, *, log_path: str | None = None
    ) -> Any:
        return await self._request("GET", path, params=params, log_path=log_path)

    async def post_form(
        self, path: str, form_data: dict[str, Any], *, log_path: str | None = None
    ) -> Any:
        return await self._request("POST", path, form_data=form_data, log_path=log_path)

    async def put_form(
        self, path: str, form_data: dict[str, Any], *, log_path: str | None = None
    ) -> Any:
        return await self._request("PUT", path, form_data=form_data, log_path=log_path)

    async def delete(self, path: str, *, log_path: str | None = None) -> Any:
        return await self._request("DELETE", path, log_path=log_path)
