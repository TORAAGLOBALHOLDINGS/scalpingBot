"""Authenticated Coinbase Advanced Trade private ``user`` WebSocket client.

Connects to ``wss://advanced-trade-ws-user.coinbase.com`` and subscribes to ``heartbeats``
and ``user`` with a freshly minted short-lived CDP JWT on every connection attempt.

Because Coinbase's ``user`` channel streams order-level cumulative states rather than full
per-fill trade IDs on every tick, ``UserOrderEvent`` triggers authoritative fill fetching
when ``cumulative_qty`` advances or an order enters a terminal state, and
``UserStreamResyncRequired`` triggers full REST reconciliation on connect/reconnect.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from scalper.core.logging import get_logger
from scalper.domain.enums import OrderState
from scalper.exchanges.coinbase.adapter import from_exchange_symbol
from scalper.exchanges.coinbase.auth import CoinbaseSigner
from scalper.exchanges.coinbase.execution import map_coinbase_status
from scalper.exchanges.coinbase.ws import (
    Backoff,
    ConnectFn,
    FeedError,
    InvalidMessage,
    WsConnection,
    _dec,
    default_connect,
    parse_ts,
)

log = get_logger("coinbase.ws_user")

USER_WS_URL = "wss://advanced-trade-ws-user.coinbase.com"


@dataclass(frozen=True, slots=True)
class UserOrderEvent:
    order_id: str
    client_order_id: str
    symbol: str
    state: OrderState
    cumulative_qty: Decimal
    leaves_qty: Decimal
    avg_price: Decimal | None
    total_fees: Decimal
    reason: str | None
    ts: datetime
    is_snapshot: bool


@dataclass(frozen=True, slots=True)
class UserStreamResyncRequired:
    reason: str
    at: datetime


@dataclass(frozen=True, slots=True)
class UserStreamDisconnected:
    reason: str
    at: datetime


UserFeedItem = UserOrderEvent | UserStreamResyncRequired | UserStreamDisconnected


def parse_user_message(
    msg: dict[str, Any], products: frozenset[str]
) -> tuple[str, int, datetime, list[UserOrderEvent]]:
    if msg.get("type") == "error":
        raise FeedError(f"server_error: {str(msg.get('message'))[:200]}")
    try:
        channel = str(msg["channel"])
        seq = int(msg["sequence_num"])
        ts = parse_ts(str(msg["timestamp"]))
        raw_events = msg.get("events") or []
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidMessage(f"bad user ws envelope: {exc}") from None

    out: list[UserOrderEvent] = []
    if channel != "user":
        return channel, seq, ts, out

    for ev in raw_events:
        is_snap = ev.get("type") == "snapshot"
        for o in ev.get("orders") or []:
            pid = str(o.get("product_id") or "")
            if products and pid not in products:
                continue
            oid = str(o.get("order_id") or "")
            cid = str(o.get("client_order_id") or "")
            if not oid and not cid:
                raise InvalidMessage("user order event missing both order_id and client_order_id")
            cum_qty = _dec(o.get("cumulative_quantity", "0"), "cumulative_quantity")
            leaves = _dec(o.get("leaves_quantity", "0"), "leaves_quantity")
            avg_raw = o.get("avg_price")
            avg_px = _dec(avg_raw, "avg_price") if avg_raw not in (None, "", "0", 0) else None
            fees = _dec(o.get("total_fees", "0"), "total_fees")
            state = map_coinbase_status(str(o.get("status") or ""), cum_qty)
            reason = (
                str(
                    o.get("cancel_reason") or o.get("reject_Reason") or o.get("reject_reason") or ""
                )
                or None
            )
            ev_ts_raw = o.get("creation_time")
            ev_ts = parse_ts(str(ev_ts_raw)) if ev_ts_raw else ts
            out.append(
                UserOrderEvent(
                    order_id=oid,
                    client_order_id=cid,
                    symbol=from_exchange_symbol(pid) if "-" in pid else pid,
                    state=state,
                    cumulative_qty=cum_qty,
                    leaves_qty=leaves,
                    avg_price=avg_px,
                    total_fees=fees,
                    reason=reason,
                    ts=ev_ts,
                    is_snapshot=is_snap,
                )
            )
    return channel, seq, ts, out


@dataclass
class CoinbaseUserStream:
    """Self-healing authenticated private ``user`` WebSocket stream."""

    signer: CoinbaseSigner
    product_ids: tuple[str, ...]
    url: str = USER_WS_URL
    connect: ConnectFn = default_connect
    stale_after: float = 10.0
    max_invalid: int = 5
    backoff: Backoff = field(default_factory=Backoff)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    _stopped: bool = False

    def stop(self) -> None:
        self._stopped = True

    async def events(self) -> AsyncIterator[UserFeedItem]:
        products = frozenset(self.product_ids)
        first_connect = True
        while not self._stopped:
            started = time.monotonic()
            conn: WsConnection | None = None
            reason = "closed"
            try:
                conn = await self.connect(self.url)
                # Mint a fresh 120s JWT on every (re)connect.
                token = self.signer.websocket_jwt()
                for ch in ("heartbeats", "user"):
                    await conn.send(
                        json.dumps(
                            {
                                "type": "subscribe",
                                "product_ids": list(self.product_ids),
                                "channel": ch,
                                "jwt": token,
                            }
                        )
                    )
                yield UserStreamResyncRequired(
                    "initial_connect" if first_connect else "reconnected",
                    datetime.now(UTC),
                )
                first_connect = False

                expected_seq: int | None = None
                invalid = 0
                while not self._stopped:
                    try:
                        raw = await asyncio.wait_for(conn.recv(), timeout=self.stale_after)
                    except TimeoutError:
                        raise FeedError("stale") from None
                    try:
                        msg = json.loads(raw)
                        _, seq, _, order_events = parse_user_message(msg, products)
                    except (ValueError, InvalidMessage) as exc:
                        invalid += 1
                        log.warning("user_ws_invalid_message", error=str(exc)[:200], count=invalid)
                        if invalid >= self.max_invalid:
                            raise FeedError("too_many_invalid") from None
                        continue

                    if expected_seq is not None and seq != expected_seq:
                        raise FeedError(f"sequence_gap:{expected_seq}->{seq}")
                    expected_seq = seq + 1

                    for uev in order_events:
                        yield uev
            except FeedError as exc:
                reason = exc.reason
            except (TimeoutError, OSError) as exc:
                reason = f"network:{type(exc).__name__}"
            except Exception as exc:
                reason = f"error:{type(exc).__name__}"
            finally:
                if conn is not None:
                    try:
                        await conn.close()
                    except Exception:  # noqa: S110 - best-effort close
                        pass
            if self._stopped:
                return
            log.warning("user_ws_disconnected", reason=reason)
            yield UserStreamDisconnected(reason, datetime.now(UTC))
            self.backoff.connection_lasted(time.monotonic() - started)
            await self.sleep(self.backoff.next_delay())
