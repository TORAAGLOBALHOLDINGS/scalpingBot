"""DXLink WebSocket client for tastytrade real-time/delayed option quotes, Greeks, summaries,
and intraday underlying candles.

Protocol flow (DXLink JSON v0.1):
1. ``SETUP`` on channel 0 -> receive ``AUTH_STATE: UNAUTHORIZED``
2. ``AUTH`` with ``QuoteStreamToken.token`` -> receive ``AUTH_STATE: AUTHORIZED``
3. ``CHANNEL_REQUEST`` on channel 1 (``service="FEED"``, ``parameters={"contract": "AUTO"}``)
   -> receive ``CHANNEL_OPENED``
4. ``FEED_SETUP`` with ``acceptDataFormat="FULL"`` and ``acceptEventFields`` for ``Quote``,
   ``Trade``, ``Summary``, ``Greeks``, and ``Candle``
5. ``FEED_SUBSCRIPTION`` subscribing to option streamer symbols, underlying equity symbols,
   and optional candle symbols (``SPY{=5m}`` with ``fromTime`` epoch ms)
6. Parse incoming ``FEED_DATA`` frames into ``OptionsQuoteCache`` while echoing ``KEEPALIVE``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from scalper.core.logging import get_logger
from scalper.options.brokers.base import BrokerAuthError, BrokerUnavailable, QuoteStreamToken
from scalper.options.marketdata.quotes import OptionsQuoteCache, UnderlyingBar

log = get_logger("options.tastytrade.dxlink")

DXLINK_VERSION = "0.1-DXF-JS/0.3.0"
FEED_CHANNEL = 1

ACCEPT_EVENT_FIELDS: dict[str, list[str]] = {
    "Quote": [
        "eventType",
        "eventSymbol",
        "bidPrice",
        "askPrice",
        "bidSize",
        "askSize",
        "bidTime",
        "askTime",
    ],
    "Trade": ["eventType", "eventSymbol", "price", "size", "dayVolume", "time"],
    "Summary": [
        "eventType",
        "eventSymbol",
        "openInterest",
        "prevDayClosePrice",
        "dayOpenPrice",
    ],
    "Greeks": [
        "eventType",
        "eventSymbol",
        "volatility",
        "delta",
        "gamma",
        "theta",
        "vega",
        "time",
    ],
    "Candle": [
        "eventType",
        "eventSymbol",
        "time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "vwap",
    ],
}
COMPACT_EVENT_FIELDS: dict[str, list[str]] = {
    k: [f for f in v if f != "eventType"] for k, v in ACCEPT_EVENT_FIELDS.items()
}


class AsyncWsLike(Protocol):
    async def send(self, data: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


WsConnectFn = Callable[[str], Awaitable[AsyncWsLike]]


async def default_dxlink_connect(url: str) -> AsyncWsLike:
    import websockets

    conn = await websockets.connect(
        url,
        max_size=16 * 1024 * 1024,
        ping_interval=20,
        ping_timeout=20,
        open_timeout=8,
        close_timeout=3,
    )
    return conn


def _opt_finite_dec(val: Any) -> Decimal | None:
    """Convert DXLink numeric field to finite ``Decimal``, returning ``None`` for ``NaN``/null."""
    if val is None or val == "" or val in {"NaN", "Infinity", "-Infinity"}:
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _ms_to_dt(ms_val: Any) -> datetime | None:
    if ms_val is None or ms_val in {"NaN", 0, "0"}:
        return None
    try:
        ms = int(Decimal(str(ms_val)))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


def _split_candle_symbol(event_symbol: str) -> tuple[str, str] | None:
    # e.g. "SPY{=5m}" -> ("SPY", "5m")
    if "{=" not in event_symbol or not event_symbol.endswith("}"):
        return None
    base, rest = event_symbol.split("{=", 1)
    interval = rest[:-1].split(",", 1)[0]
    return base.strip().upper(), interval


def apply_dxlink_feed_data(
    raw_data: Any,
    cache: OptionsQuoteCache,
    *,
    option_streamer_to_occ: dict[str, str],
    candle_collector: dict[tuple[str, str], dict[datetime, UnderlyingBar]] | None = None,
    received_at: datetime | None = None,
) -> int:
    """Apply a ``FEED_DATA`` ``data`` payload (``FULL`` or ``COMPACT``) into ``cache``."""
    now = received_at or datetime.now(UTC)
    if not isinstance(raw_data, list):
        return 0

    events: list[dict[str, Any]] = []
    # FULL format: list of dicts [{"eventType": "Quote", "eventSymbol": "...", ...}, ...]
    if raw_data and isinstance(raw_data[0], dict):
        events = [e for e in raw_data if isinstance(e, dict)]
    # COMPACT format fallback: ["Quote", [field_vals...], "Greeks", [field_vals...]]
    elif len(raw_data) >= 2 and isinstance(raw_data[0], str) and isinstance(raw_data[1], list):
        idx = 0
        while idx + 1 < len(raw_data):
            ev_type = raw_data[idx]
            rows = raw_data[idx + 1]
            idx += 2
            if not isinstance(ev_type, str) or not isinstance(rows, list):
                continue
            fields = COMPACT_EVENT_FIELDS.get(ev_type)
            if not fields:
                continue
            full_fields = ACCEPT_EVENT_FIELDS[ev_type]
            use_fields = (
                full_fields if (len(rows) >= len(full_fields) and rows[0] == ev_type) else fields
            )
            step = len(use_fields)
            for pos in range(0, len(rows), step):
                chunk = rows[pos : pos + step]
                if len(chunk) == step:
                    obj = dict(zip(use_fields, chunk, strict=True))
                    obj["eventType"] = ev_type
                    events.append(obj)

    applied = 0
    for ev in events:
        ev_type = str(ev.get("eventType") or "")
        sym = str(ev.get("eventSymbol") or "").strip()
        if not ev_type or not sym:
            continue

        if ev_type == "Candle":
            parsed_sym = _split_candle_symbol(sym)
            if parsed_sym is None:
                continue
            base_sym, interval = parsed_sym
            ts = _ms_to_dt(ev.get("time"))
            o = _opt_finite_dec(ev.get("open"))
            h = _opt_finite_dec(ev.get("high"))
            lo = _opt_finite_dec(ev.get("low"))
            c = _opt_finite_dec(ev.get("close"))
            v = _opt_finite_dec(ev.get("volume")) or Decimal(0)
            vw = _opt_finite_dec(ev.get("vwap"))
            if ts is None or o is None or h is None or lo is None or c is None or lo <= 0:
                continue
            bar = UnderlyingBar(base_sym, ts, o, h, lo, c, max(Decimal(0), v), vw)
            if candle_collector is not None:
                bucket = candle_collector.setdefault((base_sym, interval), {})
                bucket[ts] = bar
            else:
                cache.upsert_bar(bar, interval)
            applied += 1
            continue

        is_option = sym.startswith(".") or sym in option_streamer_to_occ
        if is_option:
            occ = option_streamer_to_occ.get(sym) or cache.resolve_occ(sym)
            cache.bind_streamer_symbol(occ, sym)
            if ev_type == "Quote":
                bid = _opt_finite_dec(ev.get("bidPrice"))
                ask = _opt_finite_dec(ev.get("askPrice"))
                q_ts = _ms_to_dt(ev.get("askTime")) or _ms_to_dt(ev.get("bidTime")) or now
                cache.upsert_option_quote(
                    occ,
                    streamer_symbol=sym,
                    bid=bid,
                    ask=ask,
                    bid_size=_opt_finite_dec(ev.get("bidSize")),
                    ask_size=_opt_finite_dec(ev.get("askSize")),
                    quote_ts=q_ts,
                    source="dxlink",
                )
                applied += 1
            elif ev_type == "Trade":
                cache.upsert_option_quote(
                    occ,
                    streamer_symbol=sym,
                    last=_opt_finite_dec(ev.get("price")),
                    volume=_opt_finite_dec(ev.get("dayVolume")) or _opt_finite_dec(ev.get("size")),
                    source="dxlink",
                )
                applied += 1
            elif ev_type == "Summary":
                cache.upsert_option_quote(
                    occ,
                    streamer_symbol=sym,
                    open_interest=_opt_finite_dec(ev.get("openInterest")),
                    source="dxlink",
                )
                applied += 1
            elif ev_type == "Greeks":
                cache.upsert_option_quote(
                    occ,
                    streamer_symbol=sym,
                    implied_volatility=_opt_finite_dec(ev.get("volatility")),
                    delta=_opt_finite_dec(ev.get("delta")),
                    gamma=_opt_finite_dec(ev.get("gamma")),
                    theta=_opt_finite_dec(ev.get("theta")),
                    vega=_opt_finite_dec(ev.get("vega")),
                    greeks_ts=_ms_to_dt(ev.get("time")) or now,
                    source="dxlink",
                )
                applied += 1
        else:
            if ev_type == "Quote":
                cache.upsert_underlying_quote(
                    sym,
                    bid=_opt_finite_dec(ev.get("bidPrice")),
                    ask=_opt_finite_dec(ev.get("askPrice")),
                    ts=now,
                    source="dxlink",
                )
                applied += 1
            elif ev_type == "Trade":
                cache.upsert_underlying_quote(
                    sym,
                    last=_opt_finite_dec(ev.get("price")),
                    day_volume=_opt_finite_dec(ev.get("dayVolume")),
                    ts=now,
                    source="dxlink",
                )
                applied += 1
            elif ev_type == "Summary":
                cache.upsert_underlying_quote(
                    sym,
                    prev_close=_opt_finite_dec(ev.get("prevDayClosePrice")),
                    source="dxlink",
                )
                applied += 1

    return applied


async def collect_dxlink_snapshot(
    quote_token: QuoteStreamToken,
    cache: OptionsQuoteCache,
    *,
    underlying_symbols: Sequence[str] = (),
    option_streamer_to_occ: dict[str, str] | None = None,
    candle_symbols: Sequence[tuple[str, str, int]] = (),
    collect_timeout_s: float = 2.5,
    connect: WsConnectFn = default_dxlink_connect,
) -> int:
    """Connect to DXLink, authenticate, subscribe to requested symbols/candles, and collect
    events into ``cache`` until initial snapshots arrive or ``collect_timeout_s`` elapses.

    ``candle_symbols`` entries are ``(underlying, interval, from_time_epoch_ms)``.
    """
    opt_map = dict(option_streamer_to_occ or {})
    for streamer, occ in opt_map.items():
        cache.bind_streamer_symbol(occ, streamer)

    subs: list[dict[str, Any]] = []
    for u in dict.fromkeys(s.upper() for s in underlying_symbols if s):
        subs.extend(
            [
                {"type": "Quote", "symbol": u},
                {"type": "Trade", "symbol": u},
                {"type": "Summary", "symbol": u},
            ]
        )
    for streamer in opt_map:
        subs.extend(
            [
                {"type": "Quote", "symbol": streamer},
                {"type": "Trade", "symbol": streamer},
                {"type": "Summary", "symbol": streamer},
                {"type": "Greeks", "symbol": streamer},
            ]
        )
    for u_sym, interval, from_ms in candle_symbols:
        subs.append(
            {
                "type": "Candle",
                "symbol": f"{u_sym.upper()}{{={interval}}}",
                "fromTime": int(from_ms),
            }
        )

    if not subs:
        return 0

    candle_collector: dict[tuple[str, str], dict[datetime, UnderlyingBar]] = {}
    total_applied = 0
    ws: AsyncWsLike | None = None
    try:
        try:
            ws = await connect(quote_token.websocket_url)
        except Exception as exc:
            raise BrokerUnavailable(f"DXLink connect failed: {type(exc).__name__}") from None

        await ws.send(
            json.dumps(
                {
                    "type": "SETUP",
                    "channel": 0,
                    "version": DXLINK_VERSION,
                    "keepaliveTimeout": 60,
                    "acceptKeepaliveTimeout": 60,
                }
            )
        )

        deadline = time.monotonic() + max(1.0, collect_timeout_s + 3.0)
        subscribed = False
        sub_sent_at: float | None = None

        while time.monotonic() < deadline:
            remaining = max(0.15, deadline - time.monotonic())
            if subscribed and sub_sent_at is not None:
                # Once subscribed, stop after collect_timeout_s or short idle window
                sub_left = collect_timeout_s - (time.monotonic() - sub_sent_at)
                if sub_left <= 0:
                    break
                remaining = min(remaining, sub_left, 1.35)

            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError:
                if subscribed:
                    break
                raise BrokerUnavailable("DXLink handshake timed out") from None

            text = raw.decode() if isinstance(raw, bytes) else raw
            msg = json.loads(text, parse_float=Decimal)
            if not isinstance(msg, dict):
                continue
            mtype = str(msg.get("type") or "")

            if mtype == "KEEPALIVE":
                await ws.send(json.dumps({"type": "KEEPALIVE", "channel": 0}))
            elif mtype == "ERROR":
                err = str(msg.get("error") or "")
                if "AUTH" in err.upper() or "UNAUTHORIZED" in err.upper():
                    raise BrokerAuthError("DXLink rejected quote token")
                log.warning("options_dxlink_error_frame", error=err[:120])
                break
            elif mtype == "AUTH_STATE":
                state = str(msg.get("state") or "").upper()
                if state == "UNAUTHORIZED":
                    await ws.send(
                        json.dumps({"type": "AUTH", "channel": 0, "token": quote_token.token})
                    )
                elif state == "AUTHORIZED":
                    await ws.send(
                        json.dumps(
                            {
                                "type": "CHANNEL_REQUEST",
                                "channel": FEED_CHANNEL,
                                "service": "FEED",
                                "parameters": {"contract": "AUTO"},
                            }
                        )
                    )
            elif mtype == "CHANNEL_OPENED" and int(msg.get("channel") or 0) == FEED_CHANNEL:
                await ws.send(
                    json.dumps(
                        {
                            "type": "FEED_SETUP",
                            "channel": FEED_CHANNEL,
                            "acceptDataFormat": "FULL",
                            "acceptAggregationPeriod": 0.05,
                            "acceptEventFields": ACCEPT_EVENT_FIELDS,
                        }
                    )
                )
                # Chunk large subscriptions (e.g. 200+ option strikes) into safe frames
                for start_i in range(0, len(subs), 120):
                    await ws.send(
                        json.dumps(
                            {
                                "type": "FEED_SUBSCRIPTION",
                                "channel": FEED_CHANNEL,
                                "reset": start_i == 0,
                                "add": subs[start_i : start_i + 120],
                            }
                        )
                    )
                subscribed = True
                sub_sent_at = time.monotonic()
            elif mtype == "FEED_DATA":
                total_applied += apply_dxlink_feed_data(
                    msg.get("data"),
                    cache,
                    option_streamer_to_occ=opt_map,
                    candle_collector=candle_collector,
                )
    finally:
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: S110 - best-effort socket close
                pass

    for (base_sym, interval), by_ts in candle_collector.items():
        cache.put_bars(base_sym, interval, list(by_ts.values()))

    return total_applied


TokenProviderFn = Callable[[], Awaitable[QuoteStreamToken | None]]
FlushCallbackFn = Callable[[bool, int, int], Awaitable[None]]


def _build_subscription_items(
    underlyings: Sequence[str],
    option_streamers: Sequence[str],
    candles: Sequence[tuple[str, str, int]],
) -> list[dict[str, Any]]:
    subs: list[dict[str, Any]] = []
    for u in dict.fromkeys(s.upper() for s in underlyings if s):
        subs.extend(
            [
                {"type": "Quote", "symbol": u},
                {"type": "Trade", "symbol": u},
                {"type": "Summary", "symbol": u},
            ]
        )
    for streamer in dict.fromkeys(s for s in option_streamers if s):
        subs.extend(
            [
                {"type": "Quote", "symbol": streamer},
                {"type": "Trade", "symbol": streamer},
                {"type": "Summary", "symbol": streamer},
                {"type": "Greeks", "symbol": streamer},
            ]
        )
    for u_sym, interval, from_ms in candles:
        subs.append(
            {
                "type": "Candle",
                "symbol": f"{u_sym.upper()}{{={interval}}}",
                "fromTime": int(from_ms),
            }
        )
    return subs


class PersistentDxlinkStreamer:
    """Auto-reconnecting persistent DXLink WebSocket feed with incremental symbol subscriptions
    and periodic Redis quote-bus flushing."""

    def __init__(
        self,
        token_provider: TokenProviderFn,
        cache: OptionsQuoteCache,
        *,
        connect: WsConnectFn = default_dxlink_connect,
        on_flush: FlushCallbackFn | None = None,
        flush_interval_s: float = 1.0,
        recv_poll_s: float = 0.75,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
    ) -> None:
        self._token_provider = token_provider
        self._cache = cache
        self._connect = connect
        self._on_flush = on_flush
        self._flush_interval_s = max(0.1, flush_interval_s)
        self._recv_poll_s = max(0.05, recv_poll_s)
        self._backoff_base_s = max(0.01, backoff_base_s)
        self._backoff_max_s = max(self._backoff_base_s, backoff_max_s)

        self._desired_underlyings: set[str] = set()
        self._desired_options: dict[str, str] = {}  # streamer_symbol -> occ_symbol
        self._desired_candles: dict[tuple[str, str], int] = {}  # (SYM, interval) -> from_ms
        self._subs_event = asyncio.Event()

        self.is_streaming: bool = False
        self.total_events_applied: int = 0
        self.reconnects_count: int = 0

    @property
    def subscribed_underlyings_count(self) -> int:
        return len(self._desired_underlyings)

    @property
    def subscribed_options_count(self) -> int:
        return len(self._desired_options)

    def set_subscriptions(
        self,
        *,
        underlying_symbols: Sequence[str] = (),
        option_streamer_to_occ: Mapping[str, str] | None = None,
        candle_symbols: Sequence[tuple[str, str, int]] = (),
        merge_options: bool = True,
    ) -> None:
        changed = False
        new_u = {s.upper() for s in underlying_symbols if s}
        if not new_u.issubset(self._desired_underlyings):
            self._desired_underlyings |= new_u
            changed = True

        if option_streamer_to_occ is not None:
            if not merge_options:
                if dict(option_streamer_to_occ) != self._desired_options:
                    self._desired_options = dict(option_streamer_to_occ)
                    changed = True
            else:
                for st_sym, occ in option_streamer_to_occ.items():
                    if not (st_sym and occ):
                        continue
                    prev = self._desired_options.pop(st_sym, None)
                    self._desired_options[st_sym] = occ
                    if prev != occ:
                        changed = True
                # Bound total tracked option streamer contracts (FIFO eviction above 640 legs)
                while len(self._desired_options) > 640:
                    oldest_key = next(iter(self._desired_options))
                    self._desired_options.pop(oldest_key, None)
                    changed = True
            for st_sym, occ in self._desired_options.items():
                self._cache.bind_streamer_symbol(occ, st_sym)

        for u_sym, interval, from_ms in candle_symbols:
            key = (u_sym.upper(), interval)
            if key not in self._desired_candles:
                self._desired_candles[key] = int(from_ms)
                changed = True

        if changed:
            self._subs_event.set()

    async def _flush(self, up: bool) -> None:
        if self._on_flush is not None:
            await self._on_flush(
                up,
                len(self._desired_underlyings),
                len(self._desired_options),
            )

    async def _wait_stop_or_timeout(self, stop_event: asyncio.Event, timeout_s: float) -> bool:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=timeout_s)
            return True
        except TimeoutError:
            return stop_event.is_set()

    async def _stream_single_connection(
        self,
        quote_token: QuoteStreamToken,
        stop_event: asyncio.Event,
    ) -> None:
        ws = await self._connect(quote_token.websocket_url)
        active_u: set[str] = set()
        active_opts: set[str] = set()
        active_candles: set[tuple[str, str]] = set()
        channel_opened = False
        last_flush = 0.0
        last_keepalive_sent = time.monotonic()

        token_rotate_at: float | None = None
        if quote_token.expires_at is not None:
            ttl = max(30.0, (quote_token.expires_at - datetime.now(UTC)).total_seconds() - 60.0)
            token_rotate_at = time.monotonic() + ttl

        async def _push_pending_subs(*, reset: bool) -> None:
            nonlocal active_u, active_opts, active_candles
            if reset:
                add_u = sorted(self._desired_underlyings)
                add_opts = sorted(self._desired_options.keys())
                add_candles = [
                    (sym, iv, ms) for (sym, iv), ms in sorted(self._desired_candles.items())
                ]
                active_u = set(add_u)
                active_opts = set(add_opts)
                active_candles = set(self._desired_candles.keys())
            else:
                add_u = sorted(self._desired_underlyings - active_u)
                add_opts = sorted(set(self._desired_options.keys()) - active_opts)
                add_candles = [
                    (sym, iv, ms)
                    for (sym, iv), ms in sorted(self._desired_candles.items())
                    if (sym, iv) not in active_candles
                ]
                active_u |= set(add_u)
                active_opts |= set(add_opts)
                active_candles |= {(s, iv) for s, iv, _ in add_candles}

            items = _build_subscription_items(add_u, add_opts, add_candles)
            if not items:
                return
            for start_i in range(0, len(items), 120):
                await ws.send(
                    json.dumps(
                        {
                            "type": "FEED_SUBSCRIPTION",
                            "channel": FEED_CHANNEL,
                            "reset": bool(reset and start_i == 0),
                            "add": items[start_i : start_i + 120],
                        }
                    )
                )

        try:
            await ws.send(
                json.dumps(
                    {
                        "type": "SETUP",
                        "channel": 0,
                        "version": DXLINK_VERSION,
                        "keepaliveTimeout": 60,
                        "acceptKeepaliveTimeout": 60,
                    }
                )
            )

            while not stop_event.is_set():
                now_m = time.monotonic()
                if token_rotate_at is not None and now_m >= token_rotate_at:
                    log.info("options_dxlink_rotating_expiring_token")
                    break

                if channel_opened and self._subs_event.is_set():
                    self._subs_event.clear()
                    await _push_pending_subs(reset=False)

                if channel_opened and now_m - last_keepalive_sent >= 25.0:
                    await ws.send(json.dumps({"type": "KEEPALIVE", "channel": 0}))
                    last_keepalive_sent = now_m

                if channel_opened and now_m - last_flush >= self._flush_interval_s:
                    await self._flush(True)
                    last_flush = now_m

                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=self._recv_poll_s)
                except TimeoutError:
                    continue

                text = raw.decode() if isinstance(raw, bytes) else raw
                msg = json.loads(text, parse_float=Decimal)
                if not isinstance(msg, dict):
                    continue
                mtype = str(msg.get("type") or "")

                if mtype == "KEEPALIVE":
                    await ws.send(json.dumps({"type": "KEEPALIVE", "channel": 0}))
                    last_keepalive_sent = time.monotonic()
                elif mtype == "ERROR":
                    err = str(msg.get("error") or "")
                    if "AUTH" in err.upper() or "UNAUTHORIZED" in err.upper():
                        raise BrokerAuthError("DXLink rejected quote token")
                    raise BrokerUnavailable(f"DXLink error frame: {err[:120]}")
                elif mtype == "AUTH_STATE":
                    state = str(msg.get("state") or "").upper()
                    if state == "UNAUTHORIZED":
                        await ws.send(
                            json.dumps({"type": "AUTH", "channel": 0, "token": quote_token.token})
                        )
                    elif state == "AUTHORIZED":
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "CHANNEL_REQUEST",
                                    "channel": FEED_CHANNEL,
                                    "service": "FEED",
                                    "parameters": {"contract": "AUTO"},
                                }
                            )
                        )
                elif mtype == "CHANNEL_OPENED" and int(msg.get("channel") or 0) == FEED_CHANNEL:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "FEED_SETUP",
                                "channel": FEED_CHANNEL,
                                "acceptDataFormat": "FULL",
                                "acceptAggregationPeriod": 0.05,
                                "acceptEventFields": ACCEPT_EVENT_FIELDS,
                            }
                        )
                    )
                    self._subs_event.clear()
                    await _push_pending_subs(reset=True)
                    channel_opened = True
                    self.is_streaming = True
                    await self._flush(True)
                    last_flush = time.monotonic()
                elif mtype == "FEED_DATA":
                    applied = apply_dxlink_feed_data(
                        msg.get("data"),
                        self._cache,
                        option_streamer_to_occ=self._desired_options,
                        candle_collector=None,
                    )
                    self.total_events_applied += applied
        finally:
            self.is_streaming = False
            try:
                await ws.close()
            except Exception:  # noqa: S110 - best-effort socket close
                pass

    async def run(self, stop_event: asyncio.Event) -> None:
        attempt = 0
        while not stop_event.is_set():
            has_subs = bool(
                self._desired_underlyings or self._desired_options or self._desired_candles
            )
            if not has_subs:
                await self._flush(False)
                if await self._wait_stop_or_timeout(stop_event, 2.0):
                    break
                continue

            token_failed = False
            try:
                qtok = await self._token_provider()
            except Exception as exc:
                token_failed = True
                delay = min(
                    self._backoff_max_s,
                    max(5.0, self._backoff_base_s) * (2 ** min(attempt, 6)),
                )
                attempt += 1
                log.warning(
                    "options_dxlink_token_fetch_failed",
                    attempt=attempt,
                    backoff_s=round(delay, 2),
                    error=str(exc)[:160],
                )
                qtok = None
            else:
                delay = min(self._backoff_max_s, 5.0)

            if qtok is None:
                if not token_failed:
                    attempt = 0
                await self._flush(False)
                if await self._wait_stop_or_timeout(stop_event, delay):
                    break
                continue

            try:
                await self._stream_single_connection(qtok, stop_event)
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.reconnects_count += 1
                delay = min(self._backoff_max_s, self._backoff_base_s * (2 ** min(attempt, 6)))
                attempt += 1
                log.warning(
                    "options_dxlink_stream_reconnecting",
                    attempt=attempt,
                    backoff_s=round(delay, 2),
                    error=str(exc)[:160],
                )
                await self._flush(False)
                if await self._wait_stop_or_timeout(stop_event, delay):
                    break

        self.is_streaming = False
        await self._flush(False)
