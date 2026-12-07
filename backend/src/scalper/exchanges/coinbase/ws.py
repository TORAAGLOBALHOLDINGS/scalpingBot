"""Coinbase Advanced Trade public WebSocket client.

Verified against live traffic (2026-12-07):
* ``sequence_num`` is per connection, contiguous across ALL channels, starting at 0.
  Any jump means a dropped message, so we reconnect for fresh snapshots.
* ``level2`` → channel ``l2_data``: one ``snapshot`` event (full depth, ~37k levels for
  BTC-USD), then ``update`` events with absolute ``new_quantity`` (0 = remove);
  sides are ``bid`` / ``offer``.
* ``market_trades``: an initial ``snapshot`` of the last 100 trades, then ``update``
  batches. Trades are newest-first. ``side`` is the MAKER side.
* ``heartbeats``: one per second with an incrementing ``heartbeat_counter``.
* The server disconnects clients that do not subscribe within 5 seconds.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from prometheus_client import Counter, Gauge

from scalper.core.logging import get_logger
from scalper.domain.enums import Side
from scalper.marketdata.models import (
    BookEvent,
    BookLevel,
    BookSide,
    ClockTick,
    FeedConnected,
    FeedDisconnected,
    FeedHealthy,
    FeedItem,
    HeartbeatEvent,
    MarketEvent,
    TickerEvent,
    TradeEvent,
)

log = get_logger("coinbase.ws")

PUBLIC_WS_URL = "wss://advanced-trade-ws.coinbase.com"
DEFAULT_CHANNELS = ("heartbeats", "level2", "market_trades", "ticker")
MAX_MESSAGE_BYTES = 64 * 1024 * 1024

WS_MESSAGES = Counter("scalper_md_ws_messages_total", "WS messages received", ["channel"])
WS_RECONNECTS = Counter("scalper_md_ws_reconnects_total", "WS reconnects", ["reason"])
WS_INVALID = Counter("scalper_md_ws_invalid_total", "Invalid WS payloads dropped", ["kind"])
WS_CONNECTED = Gauge("scalper_md_ws_connected", "1 if the market-data WS is connected")
WS_LAG = Gauge("scalper_md_ws_lag_seconds", "Local receive time minus exchange timestamp")


class InvalidMessage(ValueError):
    pass


class FeedError(Exception):
    """Connection-level problem that requires a reconnect."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------- parsing


def parse_ts(value: str) -> datetime:
    """RFC 3339 with up to nanosecond precision ('...22.26271449Z') -> aware datetime (µs)."""
    if not value.endswith("Z"):
        raise InvalidMessage(f"unexpected timestamp format: {value!r}")
    body = value[:-1]
    if "." in body:
        base, frac = body.split(".", 1)
        body = f"{base}.{(frac + '000000')[:6]}"
    try:
        return datetime.fromisoformat(body).replace(tzinfo=UTC)
    except ValueError as exc:
        raise InvalidMessage(f"bad timestamp {value!r}") from exc


def _dec(value: Any, name: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise InvalidMessage(f"bad decimal for {name}") from None
    if not d.is_finite():
        raise InvalidMessage(f"non-finite {name}")
    return d


def to_symbol(product_id: str) -> str:
    base, _, quote = product_id.partition("-")
    return f"{base}/{quote}"


@dataclass(frozen=True, slots=True)
class ParsedMessage:
    channel: str
    sequence: int
    ts: datetime
    events: list[MarketEvent]
    snapshot_kinds: frozenset[str]  # {"l2", "trades"} snapshots contained in this message


def parse_message(msg: dict[str, Any], products: frozenset[str]) -> ParsedMessage:
    if msg.get("type") == "error":
        raise FeedError(f"server_error: {str(msg.get('message'))[:200]}")
    try:
        channel = str(msg["channel"])
        seq = int(msg["sequence_num"])
        ts = parse_ts(str(msg["timestamp"]))
        raw_events = msg.get("events") or []
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidMessage(f"bad envelope: {exc}") from None

    events: list[MarketEvent] = [ClockTick(ts)]
    snapshots: set[str] = set()
    for ev in raw_events:
        if channel == "l2_data":
            pid = str(ev.get("product_id"))
            if pid not in products:
                raise InvalidMessage(f"unexpected product {pid}")
            levels = []
            for u in ev.get("updates", []):
                side = u.get("side")
                if side not in ("bid", "offer"):
                    raise InvalidMessage(f"bad book side {side!r}")
                qty = _dec(u.get("new_quantity"), "new_quantity")
                price = _dec(u.get("price_level"), "price_level")
                if price <= 0 or qty < 0:
                    raise InvalidMessage("non-positive book level")
                levels.append(
                    BookLevel(BookSide.BID if side == "bid" else BookSide.ASK, price, qty)
                )
            is_snap = ev.get("type") == "snapshot"
            if is_snap:
                snapshots.add("l2")
            events.append(BookEvent(to_symbol(pid), is_snap, tuple(levels), ts))
        elif channel == "market_trades":
            if ev.get("type") == "snapshot":
                snapshots.add("trades")
            trades = []
            for t in ev.get("trades", []):
                pid = str(t.get("product_id"))
                if pid not in products:
                    raise InvalidMessage(f"unexpected product {pid}")
                price, size = _dec(t.get("price"), "price"), _dec(t.get("size"), "size")
                if price <= 0 or size <= 0:
                    raise InvalidMessage("non-positive trade")
                side = str(t.get("side", "")).upper()
                if side not in ("BUY", "SELL"):
                    raise InvalidMessage(f"bad trade side {side!r}")
                trades.append(
                    TradeEvent(
                        symbol=to_symbol(pid), trade_id=str(t["trade_id"]), price=price,
                        size=size, maker_side=Side.BUY if side == "BUY" else Side.SELL,
                        ts=parse_ts(str(t["time"])),
                    )
                )  # fmt: skip
            # Coinbase sends newest first; emit oldest first.
            trades.sort(key=lambda x: (x.ts, int(x.trade_id) if x.trade_id.isdigit() else 0))
            events.extend(trades)
        elif channel == "ticker":
            for tk in ev.get("tickers", []):
                pid = str(tk.get("product_id"))
                if pid not in products:
                    raise InvalidMessage(f"unexpected product {pid}")
                events.append(
                    TickerEvent(
                        symbol=to_symbol(pid), price=_dec(tk.get("price"), "price"),
                        best_bid=_dec(tk.get("best_bid"), "best_bid"),
                        best_ask=_dec(tk.get("best_ask"), "best_ask"),
                        best_bid_qty=_dec(tk.get("best_bid_quantity"), "best_bid_quantity"),
                        best_ask_qty=_dec(tk.get("best_ask_quantity"), "best_ask_quantity"),
                        volume_24h=_dec(tk.get("volume_24_h"), "volume_24_h"), ts=ts,
                    )
                )  # fmt: skip
        elif channel == "heartbeats":
            events.append(HeartbeatEvent(int(ev.get("heartbeat_counter", -1)), ts))
        # "subscriptions" confirmations carry no market data.
    return ParsedMessage(channel, seq, ts, events, frozenset(snapshots))


# ---------------------------------------------------------------------- transport


class WsConnection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


ConnectFn = Callable[[str], Awaitable[WsConnection]]


async def default_connect(url: str) -> WsConnection:
    import websockets

    conn = await websockets.connect(
        url, max_size=MAX_MESSAGE_BYTES, ping_interval=20, ping_timeout=20, open_timeout=10,
        close_timeout=5,
    )  # fmt: skip
    return conn


@dataclass
class Backoff:
    base: float = 0.5
    factor: float = 2.0
    maximum: float = 30.0
    stable_after: float = 60.0  # reset attempts after a connection lasted this long
    attempt: int = 0

    def next_delay(self) -> float:
        cap = min(self.maximum, self.base * (self.factor**self.attempt))
        self.attempt += 1
        return random.uniform(cap / 2, cap)  # noqa: S311 - jitter, not crypto

    def connection_lasted(self, seconds: float) -> None:
        if seconds >= self.stable_after:
            self.attempt = 0


@dataclass
class CoinbaseMarketStream:
    """Infinite, self-healing stream of normalized market events + feed status."""

    product_ids: tuple[str, ...]
    channels: tuple[str, ...] = DEFAULT_CHANNELS
    url: str = PUBLIC_WS_URL
    connect: ConnectFn = default_connect
    stale_after: float = 5.0  # seconds without any message (heartbeats arrive every 1 s)
    max_invalid: int = 5
    backoff: Backoff = field(default_factory=Backoff)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    _stopped: bool = False
    _resync_reason: str | None = None

    def stop(self) -> None:
        self._stopped = True

    def request_resync(self, reason: str) -> None:
        """Force a reconnect (fresh snapshots), e.g. after a local book integrity failure."""
        self._resync_reason = reason

    async def events(self) -> AsyncIterator[FeedItem]:
        products = frozenset(self.product_ids)
        last_exchange_ts: datetime | None = None
        while not self._stopped:
            started = time.monotonic()
            conn: WsConnection | None = None
            reason = "closed"
            try:
                conn = await self.connect(self.url)
                WS_CONNECTED.set(1)
                yield FeedConnected(datetime.now(UTC))
                for ch in self.channels:
                    await conn.send(
                        json.dumps({"type": "subscribe", "product_ids": list(self.product_ids),
                                    "channel": ch})
                    )  # fmt: skip
                async for item in self._read(conn, products):
                    if isinstance(item, ClockTick):
                        last_exchange_ts = item.ts
                    yield item
                    if self._stopped:
                        break
            except FeedError as exc:
                reason = exc.reason
            except (TimeoutError, OSError) as exc:
                reason = f"network:{type(exc).__name__}"
            except Exception as exc:  # websockets.ConnectionClosed etc.
                reason = f"error:{type(exc).__name__}"
            finally:
                WS_CONNECTED.set(0)
                if conn is not None:
                    try:
                        await conn.close()
                    except Exception:  # noqa: S110 - best effort close
                        pass
            if self._stopped:
                return
            WS_RECONNECTS.labels(reason.split(":")[0]).inc()
            log.warning("md_ws_disconnected", reason=reason)
            yield FeedDisconnected(reason, last_exchange_ts or datetime.now(UTC))
            self.backoff.connection_lasted(time.monotonic() - started)
            await self.sleep(self.backoff.next_delay())

    async def _read(self, conn: WsConnection, products: frozenset[str]) -> AsyncIterator[FeedItem]:
        expected_seq: int | None = None
        invalid = 0
        pending_snapshots = {"l2", "trades"} & {
            {"level2": "l2", "market_trades": "trades"}.get(c, "") for c in self.channels
        }
        healthy_sent = False
        self._resync_reason = None
        while True:
            if self._resync_reason:
                raise FeedError(f"resync:{self._resync_reason}")
            try:
                raw = await asyncio.wait_for(conn.recv(), timeout=self.stale_after)
            except TimeoutError:
                raise FeedError("stale") from None
            try:
                msg = json.loads(raw)
                parsed = parse_message(msg, products)
            except (ValueError, InvalidMessage) as exc:
                invalid += 1
                WS_INVALID.labels("message").inc()
                log.warning("md_ws_invalid_message", error=str(exc)[:200], count=invalid)
                if invalid >= self.max_invalid:
                    raise FeedError("too_many_invalid") from None
                continue
            WS_MESSAGES.labels(parsed.channel).inc()
            if expected_seq is not None and parsed.sequence != expected_seq:
                raise FeedError(f"sequence_gap:{expected_seq}->{parsed.sequence}")
            expected_seq = parsed.sequence + 1
            WS_LAG.set((datetime.now(UTC) - parsed.ts).total_seconds())
            for ev in parsed.events:
                yield ev
            pending_snapshots -= parsed.snapshot_kinds
            if not healthy_sent and not pending_snapshots:
                healthy_sent = True
                yield FeedHealthy(parsed.ts)
