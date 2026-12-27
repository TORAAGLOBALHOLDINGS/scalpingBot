"""MetaTrader 5 Bridge ``MarketDataAdapter``: multi-timeframe historical bars (``1m``-``1d``)
and real-time tick WebSocket stream for Spot Gold (``XAU/USD``).

Never fabricates quotes or candles when unconfigured or disconnected.
"""

from __future__ import annotations

import asyncio
import json
import random
import ssl
import time
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from scalper.core.logging import get_logger
from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment, Side
from scalper.exchanges.alpaca.market_data import parse_alpaca_ts
from scalper.exchanges.base import ExchangeError
from scalper.exchanges.coinbase.ws import (
    MAX_MESSAGE_BYTES,
    ConnectFn,
    FeedError,
    InvalidMessage,
    WsConnection,
    default_connect,
)
from scalper.exchanges.mt5.adapter import from_mt5_symbol, to_mt5_symbol
from scalper.exchanges.mt5.client import (
    Mt5BridgeClient,
    Mt5Credentials,
    build_mt5_ssl_context,
    resolve_managed_mt5_credentials,
)
from scalper.indicators.market_structure import GOLD_HOURS
from scalper.marketdata.models import (
    INTERVALS,
    BookEvent,
    BookLevel,
    BookSide,
    Candle,
    CandleSource,
    ClockTick,
    FeedConnected,
    FeedDisconnected,
    FeedHealthy,
    FeedItem,
    HeartbeatEvent,
    TickerEvent,
    TradeEvent,
)

log = get_logger("mt5.market_data")

MT5_TIMEFRAMES: dict[str, str] = {
    "1m": "M1",
    "3m": "M3",
    "5m": "M5",
    "15m": "M15",
    "30m": "M30",
    "1h": "H1",
    "4h": "H4",
    "1d": "D1",
}


def parse_mt5_candle(symbol: str, interval: str, raw: dict[str, Any]) -> Candle:
    """Validate and convert an MT5 Bridge candle object into a domain ``Candle``."""
    canonical = from_mt5_symbol(to_mt5_symbol(symbol))
    try:
        raw_t = raw.get("t") or raw.get("open_time") or raw.get("time")
        open_time = parse_alpaca_ts(str(raw_t))
        o = to_decimal(str(raw["o"] if "o" in raw else raw["open"]))
        h = to_decimal(str(raw["h"] if "h" in raw else raw["high"]))
        lo = to_decimal(str(raw["l"] if "l" in raw else raw["low"]))
        c = to_decimal(str(raw["c"] if "c" in raw else raw["close"]))
        v_raw = raw.get("v", raw.get("tick_volume", raw.get("volume", "0")))
        v = to_decimal(str(v_raw))
    except (KeyError, ValueError, TypeError, InvalidMessage) as exc:
        raise ExchangeError(f"malformed MT5 candle: {exc}") from None

    if not (lo <= min(o, c) and h >= max(o, c) and lo > 0 and v >= 0):
        raise ExchangeError(f"MT5 candle failed OHLC sanity check at {open_time.isoformat()}")

    return Candle(
        symbol=canonical,
        interval=interval,
        open_time=open_time,
        open=o,
        high=h,
        low=lo,
        close=c,
        volume=v,
        source=CandleSource.REST,
    )


def parse_mt5_ws_frame(payload: Any, allowed_symbols: frozenset[str]) -> list[FeedItem]:
    """Parse one decoded MT5 Bridge WebSocket tick message into normalized ``FeedItem``s."""
    items_raw = payload if isinstance(payload, list) else [payload]
    out: list[FeedItem] = []

    for msg in items_raw:
        if not isinstance(msg, dict):
            raise InvalidMessage("MT5 WS frame must be a JSON object")
        kind = str(msg.get("type") or msg.get("T") or "")
        if kind == "error":
            err_msg = str(msg.get("message") or "mt5 stream error")[:200]
            raise FeedError(f"mt5_ws_error:{err_msg}")
        if kind == "subscribed":
            out.append(FeedHealthy(at=datetime.now(UTC)))
            continue
        if kind == "heartbeat":
            raw_hb_ts = str(msg.get("ts") or "")
            hb_ts = parse_alpaca_ts(raw_hb_ts) if raw_hb_ts else datetime.now(UTC)
            hb_seq = int(msg.get("seq") or 0)
            out.append(HeartbeatEvent(counter=hb_seq, ts=hb_ts))
            if GOLD_HOURS.is_open(hb_ts, apply_buffers=False):
                out.append(ClockTick(hb_ts))
            continue
        if kind != "tick":
            continue

        mt5_sym = str(msg.get("symbol") or "").strip().upper()
        if mt5_sym not in allowed_symbols:
            continue
        canonical = from_mt5_symbol(mt5_sym)
        raw_ts = parse_alpaca_ts(str(msg.get("ts") or msg.get("t") or ""))
        now_utc = datetime.now(UTC)
        ts = now_utc if raw_ts > now_utc + timedelta(milliseconds=500) else raw_ts
        bid = to_decimal(str(msg.get("bid") or "0"))
        ask = to_decimal(str(msg.get("ask") or "0"))
        last = to_decimal(str(msg.get("last") or "0"))
        vol = to_decimal(str(msg.get("volume") or "1"))
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / Decimal(2)
        trade_px = last if last > 0 else mid

        is_mkt_open = (
            GOLD_HOURS.is_open(ts, apply_buffers=False) if canonical == "XAU/USD" else True
        )
        if is_mkt_open:
            out.append(ClockTick(ts))
        out.append(
            BookEvent(
                symbol=canonical,
                is_snapshot=True,
                levels=(
                    BookLevel(BookSide.BID, bid, max(Decimal("1"), vol)),
                    BookLevel(BookSide.ASK, ask, max(Decimal("1"), vol)),
                ),
                ts=ts,
            )
        )
        out.append(
            TickerEvent(
                symbol=canonical,
                price=trade_px,
                best_bid=bid,
                best_ask=ask,
                best_bid_qty=max(Decimal("1"), vol),
                best_ask_qty=max(Decimal("1"), vol),
                volume_24h=Decimal(0),
                ts=ts,
            )
        )
        if vol > 0 and is_mkt_open:
            out.append(
                TradeEvent(
                    symbol=canonical,
                    trade_id=f"{mt5_sym}:{int(ts.timestamp() * 1_000_000)}",
                    price=trade_px,
                    size=vol,
                    maker_side=Side.SELL,
                    ts=ts,
                )
            )
    return out


def _env_mt5_credentials() -> Mt5Credentials | None:
    return resolve_managed_mt5_credentials()


class Mt5MarketStream:
    """Self-healing MT5 Bridge WebSocket stream emitting ``BookEvent`` and ``TickerEvent``."""

    def __init__(
        self,
        symbols: Sequence[str],
        *,
        ws_url: str,
        credentials: Mt5Credentials | None = None,
        connect: ConnectFn = default_connect,
        idle_timeout: float = 65.0,
        backoff_base: float = 1.0,
        backoff_cap: float = 30.0,
    ) -> None:
        if not symbols:
            raise ValueError("at least one symbol is required")
        self.mt5_symbols = tuple(dict.fromkeys(to_mt5_symbol(s) for s in symbols))
        self._allowed = frozenset(self.mt5_symbols)
        self._ws_url = ws_url
        self._creds = credentials
        self._connect = connect
        self._idle_timeout = idle_timeout
        self._backoff_base = backoff_base
        self._backoff_cap = backoff_cap
        self._stopped = False
        self._resync_reason: str | None = None
        self._last_ts: datetime | None = None

    def request_resync(self, reason: str) -> None:
        self._resync_reason = reason

    def stop(self) -> None:
        self._stopped = True

    async def events(self) -> AsyncIterator[FeedItem]:
        attempt = 0
        while not self._stopped:
            if self._creds is None:
                yield FeedDisconnected(
                    reason="missing_mt5_bridge_credentials",
                    at=self._last_ts or datetime.now(UTC),
                )
                await asyncio.sleep(min(self._backoff_cap, 10.0))
                continue

            self._resync_reason = None
            connected_since = time.monotonic()
            reason = "eof"
            ws: WsConnection | None = None
            try:
                ws = await self._connect(self._ws_url)
                yield FeedConnected(at=datetime.now(UTC))
                await ws.send(
                    json.dumps(
                        {
                            "action": "auth",
                            "account": self._creds.account_login,
                            "token": self._creds.bridge_token,
                        }
                    )
                )
                await ws.send(
                    json.dumps(
                        {
                            "action": "subscribe",
                            "symbols": list(self.mt5_symbols),
                        }
                    )
                )
                while not self._stopped:
                    if self._resync_reason is not None:
                        raise FeedError(f"resync:{self._resync_reason}")
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=self._idle_timeout)
                    except TimeoutError:
                        raise FeedError("idle_timeout") from None
                    text = raw.decode() if isinstance(raw, bytes) else raw
                    try:
                        decoded = json.loads(text, parse_float=Decimal)
                        items = parse_mt5_ws_frame(decoded, self._allowed)
                    except (InvalidMessage, ValueError) as exc:
                        log.warning("mt5_ws_invalid_frame", detail=str(exc))
                        continue
                    for item in items:
                        if isinstance(item, ClockTick):
                            self._last_ts = item.ts
                        yield item
            except FeedError as exc:
                reason = exc.reason
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                reason = f"transport:{type(exc).__name__}"
            finally:
                if ws is not None:
                    try:
                        await ws.close()
                    except Exception:  # noqa: S110
                        pass

            if self._stopped:
                break
            yield FeedDisconnected(reason=reason, at=self._last_ts or datetime.now(UTC))
            if time.monotonic() - connected_since > 60:
                attempt = 0
            delay = min(self._backoff_cap, self._backoff_base * (2**attempt))
            attempt += 1
            await asyncio.sleep(delay * (0.5 + random.random() * 0.5))  # noqa: S311


class Mt5MarketData:
    """MetaTrader 5 Bridge ``MarketDataAdapter`` supporting ``1m`` through ``1d`` bars."""

    def __init__(
        self,
        *,
        environment: ExchangeEnvironment = ExchangeEnvironment.SANDBOX,
        credentials: Mt5Credentials | None = None,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        connect: ConnectFn = default_connect,
        rest_rate_per_sec: float = 10.0,
    ) -> None:
        resolved = credentials if credentials is not None else _env_mt5_credentials()
        self._creds = resolved
        self._rest = Mt5BridgeClient(
            environment,
            resolved,
            base_url=base_url,
            transport=transport,
            rate_per_sec=rest_rate_per_sec,
        )
        ws_scheme = "wss://" if self._rest.base_url.startswith("https://") else "ws://"
        host_part = self._rest.base_url.split("://", 1)[-1]
        self._ws_url = f"{ws_scheme}{host_part}/v1/stream"
        ssl_opt = build_mt5_ssl_context()
        if (
            connect is default_connect
            and ws_scheme == "wss://"
            and isinstance(ssl_opt, ssl.SSLContext)
        ):
            ssl_ctx = ssl_opt

            async def _tls_connect(url: str) -> WsConnection:
                import websockets

                return await websockets.connect(
                    url,
                    ssl=ssl_ctx,
                    max_size=MAX_MESSAGE_BYTES,
                    ping_interval=20,
                    ping_timeout=20,
                    open_timeout=10,
                    close_timeout=5,
                )

            self._connect: ConnectFn = _tls_connect
        else:
            self._connect = connect
        self._streams: list[Mt5MarketStream] = []

    def stream(self, symbols: Sequence[str]) -> Mt5MarketStream:
        s = Mt5MarketStream(
            symbols,
            ws_url=self._ws_url,
            credentials=self._creds,
            connect=self._connect,
        )
        self._streams.append(s)
        return s

    async def fetch_quote(self, symbol: str) -> tuple[Decimal, Decimal, datetime]:
        """Fetch current ``(bid, ask, timestamp)`` from ``GET /v1/symbols/{mt5_sym}/tick``."""
        mt5_sym = to_mt5_symbol(symbol)
        data = await self._rest.get(f"/v1/symbols/{mt5_sym}/tick", auth=True)
        if not isinstance(data, dict):
            raise ExchangeError(f"unexpected /v1/symbols/{mt5_sym}/tick payload from MT5 Bridge")
        bid = to_decimal(str(data.get("bid") or "0"))
        ask = to_decimal(str(data.get("ask") or "0"))
        if bid <= 0 or ask <= 0 or ask < bid:
            raise ExchangeError(f"invalid bid/ask quote from MT5 Bridge for {mt5_sym}")
        ts = parse_alpaca_ts(str(data.get("ts") or datetime.now(UTC).isoformat()))
        return bid, ask, ts

    async def fetch_candles(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]:
        """Fetch closed historical MT5 bars with ``start <= open_time < end``."""
        if interval not in MT5_TIMEFRAMES or interval not in INTERVALS:
            raise ValueError(f"unsupported MT5 candle interval {interval!r}")
        if start >= end:
            return []

        mt5_sym = to_mt5_symbol(symbol)
        canonical = from_mt5_symbol(mt5_sym)
        params: dict[str, Any] = {
            "timeframe": MT5_TIMEFRAMES[interval],
            "start": start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "end": end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "limit": 1500,
        }
        data = await self._rest.get(f"/v1/symbols/{mt5_sym}/candles", params, auth=True)
        if not isinstance(data, dict):
            raise ExchangeError("unexpected /v1/symbols/candles payload from MT5 Bridge")
        out: dict[datetime, Candle] = {}
        for raw in data.get("candles") or data.get("bars") or []:
            candle = parse_mt5_candle(canonical, interval, raw)
            if start <= candle.open_time < end and candle.close_time <= end:
                out[candle.open_time] = candle
        return [out[k] for k in sorted(out)]

    async def close(self) -> None:
        for s in self._streams:
            s.stop()
        await self._rest.close()
