"""tastytrade Account Streamer WebSocket client (`wss://streamer.cert.tastyworks.com` /
`wss://streamer.tastyworks.com`).

Protocol flow (tastytrade OAuth2 Account Streamer):
1. Open WebSocket to environment-specific streamer URL.
2. Send `connect` action subscribing to account numbers with `auth-token: "Bearer <access_token>"`.
3. Receive `{"status": "ok", "action": "connect", ...}` confirmation (or `"status": "error"`).
4. Send periodic `heartbeat` action with `auth-token: "Bearer <access_token>"` after `connect` ack.
5. Parse real-time `Order`, `CurrentPosition`, and `AccountBalance` notifications and notify the
   Options Engine reconciliation loop immediately via callback / wakeup event.
6. Proactively rotate the WebSocket connection ~60s before the 15-minute OAuth2 access token
   expires, and reconnect with bounded exponential backoff on disconnects.

Security invariant: `access_token` and `auth-token` values are NEVER logged or included in errors.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from scalper.core.logging import get_logger
from scalper.options.brokers.base import BrokerAuthError, BrokerError, BrokerUnavailable
from scalper.options.brokers.tastytrade.adapter import parse_tastytrade_order
from scalper.options.brokers.tastytrade.dxlink import WsConnectFn, default_dxlink_connect
from scalper.options.domain.enums import OptionsEnvironment
from scalper.options.oms.reconciler import BrokerOrderSnapshot

log = get_logger("options.tastytrade.account_streamer")

ACCOUNT_STREAMER_URLS: dict[OptionsEnvironment, str] = {
    OptionsEnvironment.SANDBOX: "wss://streamer.cert.tastyworks.com",
    OptionsEnvironment.PRODUCTION: "wss://streamer.tastyworks.com",
}


def _format_bearer(access_token: str) -> str:
    tok = access_token.strip()
    if not tok:
        raise BrokerAuthError("empty tastytrade access token for account streamer")
    if tok.lower().startswith("bearer "):
        return f"Bearer {tok[7:].strip()}"
    return f"Bearer {tok}"


def _opt_dec(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


@dataclass(frozen=True, slots=True)
class AccountStreamSession:
    websocket_url: str
    access_token: str
    account_numbers: tuple[str, ...]
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AccountStreamerEvent:
    event_type: str  # "Order" | "CurrentPosition" | "AccountBalance" | "other"
    account_number: str | None
    received_at: datetime
    order: BrokerOrderSnapshot | None = None
    symbol: str | None = None
    instrument_type: str | None = None
    quantity: Decimal | None = None
    direction: str | None = None
    cash_balance: Decimal | None = None
    net_liquidating_value: Decimal | None = None
    derivative_buying_power: Decimal | None = None


def parse_account_streamer_notifications(
    msg: Any,
    *,
    received_at: datetime | None = None,
) -> list[AccountStreamerEvent]:
    """Parse an inbound tastytrade Account Streamer JSON payload into typed events.

    Control acknowledgements (`action in {"connect", "heartbeat", "public-watchlists-subscribe"}`)
    return an empty list (handled directly by the connection state machine).
    """
    ts = received_at or datetime.now(UTC)
    candidates: list[dict[str, Any]] = []
    if isinstance(msg, list):
        candidates = [item for item in msg if isinstance(item, dict)]
    elif isinstance(msg, dict):
        if isinstance(msg.get("results"), list):
            candidates = [item for item in msg["results"] if isinstance(item, dict)]
        else:
            candidates = [msg]
    else:
        return []

    events: list[AccountStreamerEvent] = []
    for item in candidates:
        if item.get("action") and "type" not in item:
            continue
        raw_type = str(item.get("type") or "").strip()
        if not raw_type:
            continue
        data = item.get("data")
        if not isinstance(data, dict):
            continue
        acct_num_raw = data.get("account-number") or item.get("account-number")
        acct_num = str(acct_num_raw).strip().upper() if acct_num_raw else None

        if raw_type == "Order":
            parsed_order: BrokerOrderSnapshot | None = None
            try:
                parsed_order = parse_tastytrade_order(data)
            except BrokerError:
                # Multi-leg or non-option order; still emit event so positions/cash sync
                parsed_order = None
            events.append(
                AccountStreamerEvent(
                    event_type="Order",
                    account_number=acct_num,
                    received_at=ts,
                    order=parsed_order,
                    symbol=parsed_order.occ_symbol if parsed_order else None,
                )
            )
        elif raw_type == "CurrentPosition":
            qty = _opt_dec(data.get("quantity"))
            raw_dir = str(data.get("quantity-direction") or "").strip().lower()
            direction = (
                "short"
                if raw_dir.startswith("short")
                else ("zero" if raw_dir.startswith("zero") or qty == Decimal(0) else "long")
            )
            events.append(
                AccountStreamerEvent(
                    event_type="CurrentPosition",
                    account_number=acct_num,
                    received_at=ts,
                    symbol=str(data.get("symbol") or "").strip() or None,
                    instrument_type=str(data.get("instrument-type") or "").strip() or None,
                    quantity=qty,
                    direction=direction,
                )
            )
        elif raw_type == "AccountBalance":
            events.append(
                AccountStreamerEvent(
                    event_type="AccountBalance",
                    account_number=acct_num,
                    received_at=ts,
                    cash_balance=_opt_dec(data.get("cash-balance")),
                    net_liquidating_value=_opt_dec(data.get("net-liquidating-value")),
                    derivative_buying_power=_opt_dec(data.get("derivative-buying-power")),
                )
            )
        else:
            events.append(
                AccountStreamerEvent(
                    event_type="other",
                    account_number=acct_num,
                    received_at=ts,
                )
            )
    return events


AccountSessionProvider = Callable[[], Awaitable[AccountStreamSession | None]]
AccountEventCallback = Callable[[AccountStreamerEvent], Awaitable[None]]
AccountStatusCallback = Callable[[bool, tuple[str, ...]], Awaitable[None]]


class PersistentAccountStreamer:
    """Long-lived tastytrade Account Streamer client with OAuth2 token rotation & auto-reconnect."""

    def __init__(
        self,
        session_provider: AccountSessionProvider,
        *,
        connect: WsConnectFn = default_dxlink_connect,
        on_event: AccountEventCallback | None = None,
        on_status: AccountStatusCallback | None = None,
        heartbeat_interval_s: float = 20.0,
        recv_poll_s: float = 0.5,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
    ) -> None:
        self._session_provider = session_provider
        self._connect = connect
        self._on_event = on_event
        self._on_status = on_status
        self._heartbeat_interval_s = max(2.0, heartbeat_interval_s)
        self._recv_poll_s = max(0.05, recv_poll_s)
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s

        self.is_connected = False
        self.subscribed_accounts: tuple[str, ...] = ()
        self.reconnects_count = 0
        self.total_events_received = 0
        self.last_event_at: datetime | None = None
        self.reconcile_wakeup = asyncio.Event()

    async def _emit_status(self, up: bool, accounts: tuple[str, ...]) -> None:
        self.is_connected = up
        self.subscribed_accounts = accounts if up else ()
        if self._on_status is not None:
            try:
                await self._on_status(up, self.subscribed_accounts)
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("options_account_streamer_status_cb_failed", error=str(exc)[:120])

    async def _wait_stop_or_timeout(self, stop_event: asyncio.Event, timeout_s: float) -> bool:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=timeout_s)
            return True
        except TimeoutError:
            return stop_event.is_set()

    async def _stream_single_session(
        self,
        sess: AccountStreamSession,
        stop_event: asyncio.Event,
    ) -> None:
        if not sess.account_numbers:
            return
        bearer = _format_bearer(sess.access_token)
        ws = await self._connect(sess.websocket_url)
        req_id = 1
        handshake_ok = False
        last_heartbeat = time.monotonic()

        rotate_at: float | None = None
        if sess.expires_at is not None:
            ttl = max(30.0, (sess.expires_at - datetime.now(UTC)).total_seconds() - 60.0)
            rotate_at = time.monotonic() + ttl

        try:
            await ws.send(
                json.dumps(
                    {
                        "action": "connect",
                        "value": list(sess.account_numbers),
                        "auth-token": bearer,
                        "request-id": req_id,
                    }
                )
            )
            req_id += 1

            while not stop_event.is_set():
                now_m = time.monotonic()
                if rotate_at is not None and now_m >= rotate_at:
                    log.info("options_account_streamer_rotating_token")
                    break

                if handshake_ok and (now_m - last_heartbeat) >= self._heartbeat_interval_s:
                    await ws.send(
                        json.dumps(
                            {
                                "action": "heartbeat",
                                "auth-token": bearer,
                                "request-id": req_id,
                            }
                        )
                    )
                    req_id += 1
                    last_heartbeat = now_m

                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=self._recv_poll_s)
                except TimeoutError:
                    continue

                text = raw.decode() if isinstance(raw, bytes) else raw
                msg = json.loads(text, parse_float=Decimal)

                if isinstance(msg, dict) and msg.get("action") and "type" not in msg:
                    act = str(msg.get("action") or "")
                    st = str(msg.get("status") or "").lower()
                    if st == "error":
                        err_msg = str(msg.get("message") or "account streamer error")[:160]
                        low = err_msg.lower()
                        if (
                            "auth" in low
                            or "token" in low
                            or "domain" in low
                            or "unauthorized" in low
                        ):
                            raise BrokerAuthError(
                                f"tastytrade account streamer auth rejected: {err_msg}"
                            )
                        raise BrokerUnavailable(f"tastytrade account streamer error: {err_msg}")
                    if act == "connect" and st == "ok":
                        handshake_ok = True
                        last_heartbeat = time.monotonic()
                        await self._emit_status(True, sess.account_numbers)
                        log.info(
                            "options_account_streamer_connected",
                            accounts_count=len(sess.account_numbers),
                        )
                    continue

                events = parse_account_streamer_notifications(msg)
                for ev in events:
                    self.total_events_received += 1
                    self.last_event_at = ev.received_at
                    if ev.event_type in {"Order", "CurrentPosition", "AccountBalance"}:
                        self.reconcile_wakeup.set()
                    if self._on_event is not None:
                        await self._on_event(ev)
        finally:
            await self._emit_status(False, ())
            try:
                await ws.close()
            except Exception:  # noqa: S110 - best-effort close
                pass

    async def run(self, stop_event: asyncio.Event) -> None:
        attempt = 0
        while not stop_event.is_set():
            session_failed = False
            try:
                sess = await self._session_provider()
            except Exception as exc:
                session_failed = True
                delay = min(
                    self._backoff_max_s,
                    max(5.0, self._backoff_base_s) * (2 ** min(attempt, 6)),
                )
                attempt += 1
                log.warning(
                    "options_account_streamer_session_failed",
                    attempt=attempt,
                    backoff_s=round(delay, 2),
                    error=str(exc)[:160],
                )
                sess = None
            else:
                delay = min(self._backoff_max_s, 5.0)

            if sess is None or not sess.account_numbers:
                if not session_failed:
                    attempt = 0
                await self._emit_status(False, ())
                if await self._wait_stop_or_timeout(stop_event, delay):
                    break
                continue

            try:
                await self._stream_single_session(sess, stop_event)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.reconnects_count += 1
                delay = min(self._backoff_max_s, self._backoff_base_s * (2 ** min(attempt, 5)))
                attempt += 1
                log.warning(
                    "options_account_streamer_reconnecting",
                    attempt=attempt,
                    backoff_s=round(delay, 2),
                    error=str(exc)[:160],
                )
                await self._emit_status(False, ())
                if await self._wait_stop_or_timeout(stop_event, delay):
                    break

        await self._emit_status(False, ())
