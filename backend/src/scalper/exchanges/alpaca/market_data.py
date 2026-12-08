"""Alpaca Markets Data API v2 ``MarketDataAdapter``: historical bars + IEX WebSocket stream."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from scalper.core.logging import get_logger
from scalper.core.money import to_decimal
from scalper.domain.enums import ExchangeEnvironment, Side
from scalper.exchanges.alpaca.adapter import from_alpaca_symbol, to_alpaca_symbol
from scalper.exchanges.alpaca.client import (
    DATA_BASE_URL,
    AlpacaCredentials,
    AlpacaRestClient,
    load_alpaca_credentials,
)
from scalper.exchanges.base import ExchangeError
from scalper.exchanges.coinbase.ws import (
    ConnectFn,
    FeedError,
    InvalidMessage,
    WsConnection,
    default_connect,
)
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
    TickerEvent,
    TradeEvent,
)

log = get_logger("alpaca.market_data")

ALPACA_DATA_WS_URL = "wss://stream.data.alpaca.markets/v2/iex"
ALPACA_TIMEFRAMES: dict[str, str] = {
    "1m": "1Min",
    "5m": "5Min",
    "15m": "15Min",
    "1h": "1Hour",
}
MAX_BARS_PER_PAGE = 1000
MAX_PAGINATION_PAGES = 50


def parse_alpaca_ts(value: str) -> datetime:
    """Parse RFC-3339 timestamp with up to nanosecond precision into aware UTC ``datetime``."""
    raw = value.strip()
    if not raw:
        raise InvalidMessage("empty Alpaca timestamp")
    tz_suffix = "+00:00"
    body = raw
    if raw.endswith("Z"):
        body = raw[:-1]
    elif "+" in raw[10:]:
        idx = raw.rfind("+")
        body, tz_suffix = raw[:idx], raw[idx:]
    elif "-" in raw[10:]:
        idx = raw.rfind("-")
        body, tz_suffix = raw[:idx], raw[idx:]

    if "." in body:
        base, frac = body.split(".", 1)
        body = f"{base}.{(frac + '000000')[:6]}"
    try:
        dt = datetime.fromisoformat(f"{body}{tz_suffix}")
    except ValueError as exc:
        raise InvalidMessage(f"bad Alpaca timestamp {value!r}") from exc
    return dt.astimezone(UTC)


def _ws_dec(value: Any, field: str) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise InvalidMessage(f"invalid decimal for {field}") from None
    if not d.is_finite():
        raise InvalidMessage(f"non-finite decimal for {field}")
    return d


def parse_alpaca_bar(symbol: str, interval: str, raw: dict[str, Any]) -> Candle:
    """Convert an Alpaca Data v2 bar object (``t, o, h, l, c, v, n, vw``) into a ``Candle``."""
    canonical = from_alpaca_symbol(to_alpaca_symbol(symbol))
    try:
        open_time = parse_alpaca_ts(str(raw["t"]))
        o = to_decimal(str(raw["o"]))
        h = to_decimal(str(raw["h"]))
        lo = to_decimal(str(raw["l"]))
        c = to_decimal(str(raw["c"]))
        v = to_decimal(str(raw["v"]))
    except (KeyError, ValueError, TypeError, InvalidMessage) as exc:
        raise ExchangeError(f"malformed Alpaca bar: {exc}") from None

    if not (lo <= min(o, c) and h >= max(o, c) and lo > 0 and v >= 0):
        raise ExchangeError(f"Alpaca bar failed OHLC sanity check at {open_time.isoformat()}")

    trade_count: int | None = None
    if raw.get("n") is not None:
        try:
            trade_count = int(raw["n"])
        except (ValueError, TypeError):
            trade_count = None

    quote_vol: Decimal | None = None
    if raw.get("vw") is not None:
        try:
            vw = to_decimal(str(raw["vw"]))
            if vw > 0:
                quote_vol = v * vw
        except (ValueError, TypeError):
            quote_vol = None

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
        quote_volume=quote_vol,
        trade_count=trade_count,
    )


def parse_alpaca_ws_frame(
    payload: Any,
    allowed_tickers: frozenset[str],
) -> list[FeedItem]:
    """Parse one decoded JSON frame (list of Alpaca v2 stream objects) into ``FeedItem``s."""
    items_raw = payload if isinstance(payload, list) else [payload]
    out: list[FeedItem] = []

    for msg in items_raw:
        if not isinstance(msg, dict):
            raise InvalidMessage("Alpaca WS element must be an object")
        kind = str(msg.get("T") or "")
        if kind == "error":
            code = msg.get("code", "")
            err_msg = str(msg.get("msg") or "stream error")[:200]
            raise FeedError(f"alpaca_ws_error_{code}:{err_msg}")
        if kind == "subscription":
            out.append(FeedHealthy(at=datetime.now(UTC)))
            continue
        if kind in {"success", ""}:
            continue

        ticker = str(msg.get("S") or "").strip().upper()
        if ticker and ticker not in allowed_tickers:
            continue
        symbol = from_alpaca_symbol(ticker) if ticker else ""

        if kind == "t":
            ts = parse_alpaca_ts(str(msg["t"]))
            price = _ws_dec(msg.get("p"), "p")
            size = _ws_dec(msg.get("s"), "s")
            if price <= 0 or size <= 0:
                raise InvalidMessage("non-positive Alpaca trade")
            trade_id = str(msg.get("i") or f"{ticker}:{int(ts.timestamp() * 1_000_000)}")
            out.append(ClockTick(ts))
            out.append(
                TradeEvent(
                    symbol=symbol,
                    trade_id=trade_id,
                    price=price,
                    size=size,
                    maker_side=Side.SELL,
                    ts=ts,
                )
            )
        elif kind == "q":
            ts = parse_alpaca_ts(str(msg["t"]))
            bp = _ws_dec(msg.get("bp"), "bp")
            bs = _ws_dec(msg.get("bs"), "bs")
            ap = _ws_dec(msg.get("ap"), "ap")
            asz = _ws_dec(msg.get("as"), "as")
            if bp <= 0 or ap <= 0 or bs < 0 or asz < 0 or ap < bp:
                # Ignore crossed/zero stub quotes emitted outside market hours
                continue
            mid = (bp + ap) / Decimal(2)
            out.append(ClockTick(ts))
            out.append(
                BookEvent(
                    symbol=symbol,
                    is_snapshot=True,
                    levels=(
                        BookLevel(BookSide.BID, bp, bs),
                        BookLevel(BookSide.ASK, ap, asz),
                    ),
                    ts=ts,
                )
            )
            out.append(
                TickerEvent(
                    symbol=symbol,
                    price=mid,
                    best_bid=bp,
                    best_ask=ap,
                    best_bid_qty=bs,
                    best_ask_qty=asz,
                    volume_24h=Decimal(0),
                    ts=ts,
                )
            )

    return out


def _env_alpaca_credentials() -> AlpacaCredentials | None:
    key = os.environ.get("SCALPER_ALPACA_API_KEY", "").strip()
    secret = os.environ.get("SCALPER_ALPACA_API_SECRET", "").strip()
    if not key or not secret:
        return None
    try:
        return load_alpaca_credentials(key, secret)
    except ValueError:
        log.warning("invalid_env_alpaca_credentials_ignored")
        return None


class AlpacaMarketStream:
    """Self-healing Alpaca Data v2 IEX WebSocket stream (trades + NBBO quotes)."""

    def __init__(
        self,
        tickers: Sequence[str],
        *,
        credentials: AlpacaCredentials | None = None,
        url: str = ALPACA_DATA_WS_URL,
        connect: ConnectFn = default_connect,
        idle_timeout: float = 30.0,
        backoff_base: float = 1.0,
        backoff_cap: float = 30.0,
    ) -> None:
        if not tickers:
            raise ValueError("at least one ticker is required")
        self.tickers = tuple(dict.fromkeys(t.upper() for t in tickers))
        self._ticker_set = frozenset(self.tickers)
        self._creds = credentials
        self._url = url
        self._connect = connect
        self._idle_timeout = idle_timeout
        self._backoff_base = backoff_base
        self._backoff_cap = backoff_cap
        self._stopped = False
        self._resync_reason: str | None = None
        self._last_exchange_ts: datetime | None = None

    def request_resync(self, reason: str) -> None:
        self._resync_reason = reason

    def stop(self) -> None:
        self._stopped = True

    async def events(self) -> AsyncIterator[FeedItem]:
        attempt = 0
        while not self._stopped:
            if self._creds is None:
                yield FeedDisconnected(
                    reason="missing_alpaca_credentials",
                    at=self._last_exchange_ts or datetime.now(UTC),
                )
                await asyncio.sleep(min(self._backoff_cap, 10.0))
                continue

            self._resync_reason = None
            connected_since = time.monotonic()
            reason = "eof"
            ws: WsConnection | None = None
            try:
                ws = await self._connect(self._url)
                yield FeedConnected(at=datetime.now(UTC))
                await ws.send(
                    json.dumps(
                        {
                            "action": "auth",
                            "key": self._creds.api_key,
                            "secret": self._creds.api_secret,
                        }
                    )
                )
                await ws.send(
                    json.dumps(
                        {
                            "action": "subscribe",
                            "trades": list(self.tickers),
                            "quotes": list(self.tickers),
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
                        items = parse_alpaca_ws_frame(decoded, self._ticker_set)
                    except InvalidMessage as exc:
                        log.warning("alpaca_ws_invalid_message", detail=str(exc))
                        continue
                    except ValueError:
                        log.warning("alpaca_ws_invalid_json")
                        continue

                    for item in items:
                        if isinstance(item, ClockTick):
                            self._last_exchange_ts = item.ts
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
                    except Exception:  # noqa: S110 - best effort close
                        pass

            if self._stopped:
                break

            yield FeedDisconnected(
                reason=reason,
                at=self._last_exchange_ts or datetime.now(UTC),
            )
            if time.monotonic() - connected_since > 60:
                attempt = 0
            delay = min(self._backoff_cap, self._backoff_base * (2**attempt))
            attempt += 1
            await asyncio.sleep(delay * (0.5 + random.random() * 0.5))  # noqa: S311 - jitter


class AlpacaMarketData:
    """Alpaca Markets Data API v2 ``MarketDataAdapter`` (IEX feed default)."""

    def __init__(
        self,
        *,
        environment: ExchangeEnvironment = ExchangeEnvironment.SANDBOX,
        credentials: AlpacaCredentials | None = None,
        feed: str = "iex",
        transport: httpx.AsyncBaseTransport | None = None,
        connect: ConnectFn = default_connect,
        rest_rate_per_sec: float = 5.0,
    ) -> None:
        resolved_creds = credentials if credentials is not None else _env_alpaca_credentials()
        self._creds = resolved_creds
        self._feed = feed
        self._rest = AlpacaRestClient(
            environment,
            resolved_creds,
            base_url=DATA_BASE_URL,
            transport=transport,
            rate_per_sec=rest_rate_per_sec,
        )
        self._connect = connect
        self._streams: list[AlpacaMarketStream] = []

    def stream(self, symbols: Sequence[str]) -> AlpacaMarketStream:
        s = AlpacaMarketStream(
            tickers=tuple(to_alpaca_symbol(sym) for sym in symbols),
            credentials=self._creds,
            connect=self._connect,
        )
        self._streams.append(s)
        return s

    async def fetch_candles(
        self, symbol: str, interval: str, start: datetime, end: datetime
    ) -> list[Candle]:
        """Fetch closed historical U.S. equity bars with ``start <= open_time < end``."""
        if interval not in ALPACA_TIMEFRAMES or interval not in INTERVALS:
            raise ValueError(f"unsupported Alpaca candle interval {interval!r}")
        if start >= end:
            return []

        ticker = to_alpaca_symbol(symbol)
        canonical = from_alpaca_symbol(ticker)
        step = INTERVALS[interval]
        # Alpaca treats `end` inclusively on bar open timestamps; subtract 1 microsecond so
        # `open_time == end` is excluded, matching CoinbaseMarketData's half-open [start, end).
        inclusive_end = end - (step if end - start >= step else INTERVALS["1m"])
        if inclusive_end < start:
            inclusive_end = start

        out: dict[datetime, Candle] = {}
        page_token: str | None = None
        for _ in range(MAX_PAGINATION_PAGES):
            params: dict[str, Any] = {
                "timeframe": ALPACA_TIMEFRAMES[interval],
                "start": start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "end": end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "limit": MAX_BARS_PER_PAGE,
                "adjustment": "raw",
                "feed": self._feed,
                "sort": "asc",
            }
            if page_token:
                params["page_token"] = page_token
            data = await self._rest.get(f"/v2/stocks/{ticker}/bars", params, auth=True)
            if not isinstance(data, dict):
                raise ExchangeError("unexpected /v2/stocks/bars payload from Alpaca")
            for raw in data.get("bars") or []:
                candle = parse_alpaca_bar(canonical, interval, raw)
                if start <= candle.open_time < end:
                    out[candle.open_time] = candle
            next_tok = data.get("next_page_token")
            page_token = str(next_tok) if next_tok else None
            if not page_token:
                break

        return [out[k] for k in sorted(out)]

    async def close(self) -> None:
        for s in self._streams:
            s.stop()
        await self._rest.close()
