"""SSRF-hardened async REST client & credential validator for the MetaTrader 5 (MT5) HTTPS Bridge.

Why an HTTPS Bridge?
MetaQuotes' official ``MetaTrader5`` Python package ships exclusively as a Windows ``win_amd64``
C-extension communicating over local named-pipe IPC with ``terminal64.exe``. Because Scalper runs
in hardened Linux containers (``python:3.12-slim-bookworm``) and macOS, ``scalper.exchanges.mt5``
communicates over authenticated HTTPS + WebSocket with an isolated MT5 Bridge endpoint while
storing the MT5 account login & Bearer API token sealed at rest via ``KeyRing`` (AES-256-GCM).

Safety invariants:
1. Bridge URLs are strictly validated against SSRF (no embedded credentials, no non-HTTP(S)
   schemes, no cloud-metadata/link-local/unspecified IPs, and HTTPS mandatory in production).
2. JSON responses are parsed with ``parse_float=Decimal`` (never IEEE floats).
3. Only idempotent ``GET`` requests are retried; ``POST`` / ``DELETE`` order mutations are NEVER
   retried so ``OrderManager`` transitions to ``UNKNOWN`` on timeout and reconciles by
   deterministic ``client_order_id``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import random
import re
import ssl
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from scalper.core.config import get_settings
from scalper.domain.enums import ExchangeEnvironment
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeRateLimited,
    ExchangeRejected,
    ExchangeUnavailable,
)
from scalper.exchanges.coinbase.client import TokenBucket

DEFAULT_BRIDGE_URLS: dict[ExchangeEnvironment, str] = {
    ExchangeEnvironment.SANDBOX: "https://mt5-sandbox-bridge.example.invalid",
    ExchangeEnvironment.PRODUCTION: "https://mt5-bridge.example.invalid",
}

DEFAULT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_GET_ATTEMPTS = 3

_LOGIN_RE = re.compile(r"^[A-Za-z0-9_\-]{4,32}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-./+=]{16,256}$")
_BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "instance-data",
        "169.254.169.254",
        "100.100.100.200",
    }
)


def validate_mt5_bridge_url(
    raw_url: str,
    *,
    require_https: bool = True,
    allow_loopback: bool = False,
) -> str:
    """Validate and normalize an MT5 Bridge base URL against SSRF vectors."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("MT5 Bridge URL cannot be empty.")
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"https", "http"}:
        raise ValueError("MT5 Bridge URL must use https:// (or http:// only for local loopback).")
    if parsed.username or parsed.password:
        raise ValueError("MT5 Bridge URL must not contain embedded user:password credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("MT5 Bridge URL must not include query strings or URL fragments.")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("MT5 Bridge URL is missing a valid hostname.")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".internal"):
        raise ValueError(f"MT5 Bridge host {host!r} is blocked by SSRF security policy.")

    is_loopback_host = host == "localhost"
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast:
            raise ValueError(f"MT5 Bridge IP {host!r} is blocked by SSRF security policy.")
        if ip_obj.is_loopback:
            is_loopback_host = True
            if not allow_loopback:
                raise ValueError("Loopback MT5 Bridge IPs are disabled in production policy.")
        elif ip_obj.is_private and require_https and not allow_loopback:
            raise ValueError("Private RFC-1918 MT5 Bridge IPs require explicit local allowance.")
    except ValueError as exc:
        if "SSRF" in str(exc) or "Loopback" in str(exc) or "Private" in str(exc):
            raise

    if scheme == "http" and require_https and not (allow_loopback and is_loopback_host):
        raise ValueError("MT5 Bridge URL must use https://.")

    return cleaned


@dataclass(frozen=True, slots=True)
class Mt5Credentials:
    account_login: str
    bridge_token: str = ""
    bridge_url: str | None = None

    def __repr__(self) -> str:
        return (
            f"Mt5Credentials(account_login={self.account_login!r}, "
            f"bridge_url={self.bridge_url!r}, bridge_token='***')"
        )

    def auth_headers(self) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.bridge_token}"}
        if self.account_login:
            headers["X-MT5-Account"] = self.account_login
        return headers


def normalize_mt5_credentials(api_key: str, api_secret: str) -> tuple[str, str]:
    """Validate & normalize MT5 ``api_key`` (``<login>`` or ``<https://bridge>|<login>``)
    and ``api_secret`` (Bearer bridge token).
    """
    raw_key = api_key.strip()
    token = api_secret.strip()
    if not _TOKEN_RE.match(token):
        raise ValueError(
            "Invalid MT5 Bridge Token format (expected 16-256 URL-safe/base64 characters "
            "with no whitespace)."
        )

    if "|" in raw_key:
        raw_url, _, raw_login = raw_key.rpartition("|")
        url = validate_mt5_bridge_url(raw_url, require_https=True, allow_loopback=False)
        login = raw_login.strip()
        if not _LOGIN_RE.match(login):
            raise ValueError(
                "Invalid MT5 Account Login after '|' (expected 4-32 alphanumeric characters)."
            )
        return f"{url}|{login}", token

    if not _LOGIN_RE.match(raw_key):
        raise ValueError(
            "Invalid MT5 Account Identifier (expected '<account_login>' or "
            "'https://bridge.host|<account_login>')."
        )
    return raw_key, token


def load_mt5_credentials(
    api_key: str,
    api_secret: str,
    *,
    allow_loopback: bool = False,
) -> Mt5Credentials:
    raw_key = api_key.strip()
    token = api_secret.strip()
    if not _TOKEN_RE.match(token):
        raise ValueError("Invalid MT5 Bridge Token format.")
    if "|" in raw_key:
        raw_url, _, raw_login = raw_key.rpartition("|")
        url = validate_mt5_bridge_url(
            raw_url,
            require_https=not allow_loopback,
            allow_loopback=allow_loopback,
        )
        login = raw_login.strip()
        if not _LOGIN_RE.match(login):
            raise ValueError("Invalid MT5 Account Login.")
        return Mt5Credentials(account_login=login, bridge_token=token, bridge_url=url)
    if not _LOGIN_RE.match(raw_key):
        raise ValueError("Invalid MT5 Account Login.")
    return Mt5Credentials(account_login=raw_key, bridge_token=token, bridge_url=None)


def resolve_managed_mt5_credentials() -> Mt5Credentials | None:
    """Resolve process-level MT5 Bridge credentials for public symbol/candle/tick market data.

    Checks explicit ``SCALPER_MT5_API_KEY`` / ``SCALPER_MT5_API_SECRET`` first, then falls back
    to the managed container ``SCALPER_MT5_BRIDGE_URL`` + ``SCALPER_MT5_BRIDGE_TOKEN``.
    Never authorizes account mutations without an explicit linked ``ExchangeAccount`` login.
    """
    key = os.environ.get("SCALPER_MT5_API_KEY", "").strip()
    secret = os.environ.get("SCALPER_MT5_API_SECRET", "").strip()
    if key and secret:
        try:
            return load_mt5_credentials(key, secret, allow_loopback=True)
        except ValueError:
            pass

    s = get_settings()
    raw_url = os.environ.get("SCALPER_MT5_BRIDGE_URL", "").strip() or (
        (s.mt5_bridge_url or "").strip()
    )
    token = (
        os.environ.get("SCALPER_MT5_BRIDGE_TOKEN", "").strip()
        or os.environ.get("MT5_BRIDGE_TOKEN", "").strip()
        or (s.mt5_bridge_token.get_secret_value().strip() if s.mt5_bridge_token else "")
    )
    if not raw_url or not token or not _TOKEN_RE.match(token):
        return None
    allow_local = s.app_env.value != "production"
    try:
        clean_url = validate_mt5_bridge_url(
            raw_url,
            require_https=not allow_local,
            allow_loopback=allow_local,
        )
    except ValueError:
        return None
    return Mt5Credentials(account_login="", bridge_token=token, bridge_url=clean_url)


def build_mt5_ssl_context(ca_cert_path: str | None = None) -> ssl.SSLContext | bool:
    """Return an ``ssl.SSLContext`` trusting the internal ``mt5-bridge`` CA PEM when configured,
    falling back to the system trust store (``True``) when absent."""
    raw = (
        ca_cert_path
        or os.environ.get("SCALPER_MT5_BRIDGE_CA_CERT", "").strip()
        or (get_settings().mt5_bridge_ca_cert or "").strip()
    )
    if raw:
        p = Path(raw)
        if p.is_file():
            ctx = ssl.create_default_context()
            ctx.load_verify_locations(cafile=str(p))
            return ctx
    return True


def _resolve_bridge_base_url(
    environment: ExchangeEnvironment,
    credentials: Mt5Credentials | None,
    explicit_base_url: str | None,
) -> str:
    if explicit_base_url:
        return validate_mt5_bridge_url(
            explicit_base_url,
            require_https=(environment is ExchangeEnvironment.PRODUCTION),
            allow_loopback=(environment is not ExchangeEnvironment.PRODUCTION),
        )
    if credentials is not None and credentials.bridge_url:
        return credentials.bridge_url
    env_url = (
        os.environ.get("SCALPER_MT5_BRIDGE_URL", "").strip()
        or (get_settings().mt5_bridge_url or "").strip()
    )
    if env_url:
        return validate_mt5_bridge_url(
            env_url,
            require_https=(environment is ExchangeEnvironment.PRODUCTION),
            allow_loopback=(environment is not ExchangeEnvironment.PRODUCTION),
        )
    return DEFAULT_BRIDGE_URLS[environment]


def _safe_error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = body.get("code") or body.get("retcode") or ""
            msg = body.get("message") or body.get("comment") or ""
            return f"HTTP {resp.status_code} {code} {msg}".strip()[:260]
    except (ValueError, AttributeError):
        pass
    return f"HTTP {resp.status_code}"


class Mt5BridgeClient:
    """Async HTTP client for an authenticated MetaTrader 5 Bridge API (``/v1/...``)."""

    def __init__(
        self,
        environment: ExchangeEnvironment,
        credentials: Mt5Credentials | None,
        *,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        ca_cert_path: str | None = None,
        rate_per_sec: float = 15.0,
        backoff_base: float = 0.25,
    ) -> None:
        self.environment = environment
        self.base_url = _resolve_bridge_base_url(environment, credentials, base_url)
        self._creds = credentials
        self._bucket = TokenBucket(rate_per_sec, burst=max(1, int(rate_per_sec)))
        self._backoff = backoff_base
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=DEFAULT_TIMEOUT,
            transport=transport,
            verify=build_mt5_ssl_context(ca_cert_path),
            headers={"User-Agent": "scalper-mt5/0.9", "Accept": "application/json"},
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    def _headers(self, *, auth: bool, has_body: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"} if has_body else {}
        if not auth:
            return headers
        if self._creds is None or not self._creds.bridge_token:
            raise ExchangeAuthError("MT5 Bridge credentials required for authenticated endpoint")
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
            raise ExchangeUnavailable(f"MT5 Bridge {method} {path}: timeout") from None
        except httpx.HTTPError as exc:
            raise ExchangeUnavailable(f"MT5 Bridge {method} {path}: {type(exc).__name__}") from None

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
            raise ExchangeError(
                f"MT5 Bridge {method} {path}: malformed JSON response ({exc})"
            ) from None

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
