"""Unit tests for tastytrade Account Streamer WebSocket (`account_streamer.py`)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from scalper.options.brokers.base import BrokerAuthError
from scalper.options.brokers.tastytrade.account_streamer import (
    AccountStreamerEvent,
    AccountStreamSession,
    PersistentAccountStreamer,
    _format_bearer,
    parse_account_streamer_notifications,
)
from scalper.options.domain.enums import OptionsOrderAction, OptionsOrderStatus


def test_format_bearer_prefixes_oauth_access_token_and_rejects_empty() -> None:
    assert _format_bearer("tok-abc-123") == "Bearer tok-abc-123"
    assert _format_bearer("Bearer tok-abc-123") == "Bearer tok-abc-123"
    assert _format_bearer("bearer   tok-abc-123  ") == "Bearer tok-abc-123"
    with pytest.raises(BrokerAuthError):
        _format_bearer("   ")


def test_parse_account_streamer_order_position_and_balance_notifications() -> None:
    now = datetime(2026, 12, 15, 15, 30, tzinfo=UTC)

    # Control ack returns empty list
    assert (
        parse_account_streamer_notifications(
            {"status": "ok", "action": "connect", "value": ["5WP82027"], "request-id": 1},
            received_at=now,
        )
        == []
    )

    batch = {
        "results": [
            {
                "type": "Order",
                "data": {
                    "account-number": "5WP82027",
                    "id": "77001",
                    "status": "Filled",
                    "price": "0.10",
                    "source": "opt-c100",
                    "legs": [
                        {
                            "instrument-type": "Equity Option",
                            "symbol": "F     261231C00011000",
                            "quantity": 1,
                            "action": "Buy to Open",
                            "fills": [{"quantity": "1", "fill-price": "0.10"}],
                        }
                    ],
                },
            },
            {
                "type": "CurrentPosition",
                "data": {
                    "account-number": "5WP82027",
                    "symbol": "F     261231C00011000",
                    "instrument-type": "Equity Option",
                    "quantity": "1",
                    "quantity-direction": "Long",
                },
            },
            {
                "type": "AccountBalance",
                "data": {
                    "account-number": "5WP82027",
                    "cash-balance": "98.85",
                    "net-liquidating-value": "108.85",
                    "derivative-buying-power": "98.85",
                },
            },
        ]
    }
    events = parse_account_streamer_notifications(batch, received_at=now)
    assert [e.event_type for e in events] == ["Order", "CurrentPosition", "AccountBalance"]
    assert events[0].account_number == "5WP82027"
    assert events[0].order is not None
    assert events[0].order.broker_order_id == "77001"
    assert events[0].order.status is OptionsOrderStatus.FILLED
    assert events[0].order.action is OptionsOrderAction.BUY_TO_OPEN
    assert events[0].order.filled_quantity == 1
    assert events[1].direction == "long"
    assert events[1].quantity == Decimal("1")
    assert events[2].cash_balance == Decimal("98.85")
    assert events[2].net_liquidating_value == Decimal("108.85")

    # Multi-leg / equity order on account does not crash parser; still emits Order wakeup event
    non_opt = parse_account_streamer_notifications(
        {
            "type": "Order",
            "data": {
                "account-number": "5WP82027",
                "id": "77002",
                "status": "Live",
                "price": "11.20",
                "legs": [{"instrument-type": "Equity", "symbol": "F", "quantity": 10}],
            },
        },
        received_at=now,
    )
    assert len(non_opt) == 1
    assert non_opt[0].event_type == "Order"
    assert non_opt[0].order is None


class _ScriptedAccountSocket:
    def __init__(self, stop_event: asyncio.Event) -> None:
        self.sent: list[dict[str, Any]] = []
        self._inbox: asyncio.Queue[str] = asyncio.Queue()
        self._stop = stop_event
        self.closed = False

    async def send(self, data: str) -> None:
        msg = json.loads(data)
        self.sent.append(msg)
        if msg.get("action") == "connect":
            await self._inbox.put(
                json.dumps(
                    {
                        "status": "ok",
                        "action": "connect",
                        "value": msg.get("value"),
                        "request-id": msg.get("request-id"),
                    }
                )
            )
            await self._inbox.put(
                json.dumps(
                    {
                        "type": "Order",
                        "data": {
                            "account-number": "5WP82027",
                            "id": "88101",
                            "status": "Live",
                            "price": "0.02",
                            "source": "opt-stream-1",
                            "legs": [
                                {
                                    "instrument-type": "Equity Option",
                                    "symbol": "F     261231C00011000",
                                    "quantity": 1,
                                    "action": "Buy to Open",
                                    "fills": [],
                                }
                            ],
                        },
                    }
                )
            )
        elif msg.get("action") == "heartbeat":
            await self._inbox.put(
                json.dumps(
                    {
                        "status": "ok",
                        "action": "heartbeat",
                        "request-id": msg.get("request-id"),
                    }
                )
            )
            self._stop.set()

    async def recv(self) -> str:
        return await self._inbox.get()

    async def close(self) -> None:
        self.closed = True


async def test_persistent_account_streamer_connects_heartbeats_and_wakes_reconciler() -> None:
    stop = asyncio.Event()
    sock = _ScriptedAccountSocket(stop)
    received: list[AccountStreamerEvent] = []
    statuses: list[tuple[bool, tuple[str, ...]]] = []

    async def _provider() -> AccountStreamSession:
        return AccountStreamSession(
            websocket_url="wss://streamer.cert.tastyworks.com",
            access_token="secret-oauth-token-xyz",
            account_numbers=("5WP82027",),
            expires_at=datetime.now(UTC) + timedelta(minutes=14),
        )

    async def _connect(_url: str) -> _ScriptedAccountSocket:
        return sock

    async def _on_ev(ev: AccountStreamerEvent) -> None:
        received.append(ev)

    async def _on_st(up: bool, accts: tuple[str, ...]) -> None:
        statuses.append((up, accts))

    streamer = PersistentAccountStreamer(
        _provider,
        connect=_connect,
        on_event=_on_ev,
        on_status=_on_st,
        heartbeat_interval_s=2.0,
        recv_poll_s=0.05,
    )
    # Shorten internal heartbeat threshold for fast unit test
    streamer._heartbeat_interval_s = 0.08

    await asyncio.wait_for(streamer.run(stop), timeout=3.0)

    assert sock.sent[0]["action"] == "connect"
    assert sock.sent[0]["value"] == ["5WP82027"]
    assert sock.sent[0]["auth-token"] == "Bearer secret-oauth-token-xyz"
    assert any(m.get("action") == "heartbeat" for m in sock.sent)
    assert streamer.reconcile_wakeup.is_set() is True
    assert len(received) == 1
    assert received[0].event_type == "Order"
    assert received[0].order is not None and received[0].order.broker_order_id == "88101"
    assert (True, ("5WP82027",)) in statuses
    assert statuses[-1] == (False, ())
    assert sock.closed is True


async def test_account_streamer_and_dxlink_apply_exponential_backoff_on_token_failures() -> None:
    """Consecutive session/token fetch failures must back off exponentially rather than
    spinning at a fixed 5s interval."""
    from scalper.options.brokers.tastytrade.dxlink import PersistentDxlinkStreamer
    from scalper.options.marketdata.quotes import OptionsQuoteCache

    acct_delays: list[float] = []
    acct_stop = asyncio.Event()

    async def _failing_session() -> AccountStreamSession:
        raise RuntimeError("HTTP 503 (Sandbox disabled)")

    acct_streamer = PersistentAccountStreamer(_failing_session)
    acct_streamer._backoff_max_s = 60.0

    async def _record_acct_wait(_ev: asyncio.Event, timeout_s: float) -> bool:
        acct_delays.append(timeout_s)
        if len(acct_delays) >= 4:
            acct_stop.set()
            return True
        return False

    acct_streamer._wait_stop_or_timeout = _record_acct_wait  # type: ignore[method-assign]
    await acct_streamer.run(acct_stop)
    assert acct_delays == [5.0, 10.0, 20.0, 40.0]

    dx_delays: list[float] = []
    dx_stop = asyncio.Event()

    async def _failing_qtok() -> None:
        raise RuntimeError("HTTP 503 (Sandbox disabled)")

    dx_streamer = PersistentDxlinkStreamer(OptionsQuoteCache(), _failing_qtok)
    dx_streamer._backoff_max_s = 60.0
    dx_streamer.set_subscriptions(underlying_symbols=["SPY"])

    async def _record_dx_wait(_ev: asyncio.Event, timeout_s: float) -> bool:
        dx_delays.append(timeout_s)
        if len(dx_delays) >= 4:
            dx_stop.set()
            return True
        return False

    dx_streamer._wait_stop_or_timeout = _record_dx_wait  # type: ignore[method-assign]
    await dx_streamer.run(dx_stop)
    assert dx_delays == [5.0, 10.0, 20.0, 40.0]
