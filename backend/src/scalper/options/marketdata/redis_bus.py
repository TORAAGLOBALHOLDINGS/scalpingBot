"""Cross-container Redis market-data bus for the Options Trading domain (`options:md:*`).

Allows the dedicated `options-engine` container's persistent DXLink WebSocket feed to publish
sub-second option quotes, Greeks, underlying quotes, and intraday 5m bars into Redis so the
`api` container (`/api/options/stream`, `/api/options/scanner`, `/api/options/chains`, and OMS
previews) reads live quotes without opening duplicate broker WebSocket connections.

Strictly isolated from scalping Redis keys (`md:*` / `sse:*`) under the `options:md:*` prefix.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from scalper.options.marketdata.quotes import (
    OptionQuote,
    OptionsQuoteCache,
    UnderlyingBar,
    UnderlyingQuote,
)

OPTIONS_MD_HEALTH_KEY = "options:md:health"
OPTIONS_RECONCILE_STATUS_KEY = "options:md:reconcile"
OPTIONS_ML_HEALTH_KEY = "options:md:ml_health"
OPTIONS_MD_UNDERLYING_PREFIX = "options:md:underlying:"
OPTIONS_MD_OPTION_PREFIX = "options:md:option:"
OPTIONS_MD_BARS_PREFIX = "options:md:bars:"
OPTIONS_MD_ALL_UNDERLYINGS_KEY = "options:md:index:underlyings"
OPTIONS_MD_ALL_OPTIONS_KEY = "options:md:index:options"

HEALTH_TTL_S = 45
RECONCILE_TTL_S = 180
QUOTE_TTL_S = 300
BARS_TTL_S = 1800
MAX_PUBLISHED_BARS = 360


def _dec_str(v: Decimal | None) -> str | None:
    return str(v) if v is not None else None


def _opt_dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    return Decimal(str(v))


def _dt_str(v: datetime | None) -> str | None:
    return v.isoformat() if v is not None else None


def _opt_dt(v: Any) -> datetime | None:
    if not v or not isinstance(v, str):
        return None
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def serialize_underlying_quote(q: UnderlyingQuote) -> str:
    return json.dumps(
        {
            "symbol": q.symbol,
            "bid": _dec_str(q.bid),
            "ask": _dec_str(q.ask),
            "last": _dec_str(q.last),
            "prev_close": _dec_str(q.prev_close),
            "day_volume": _dec_str(q.day_volume),
            "ts": _dt_str(q.ts),
            "source": q.source,
        }
    )


def deserialize_underlying_quote(raw: str) -> UnderlyingQuote:
    d = json.loads(raw)
    return UnderlyingQuote(
        symbol=str(d["symbol"]).upper(),
        bid=_opt_dec(d.get("bid")),
        ask=_opt_dec(d.get("ask")),
        last=_opt_dec(d.get("last")),
        prev_close=_opt_dec(d.get("prev_close")),
        day_volume=_opt_dec(d.get("day_volume")),
        ts=_opt_dt(d.get("ts")),
        source=str(d.get("source") or "dxlink_redis"),
    )


def serialize_option_quote(q: OptionQuote) -> str:
    return json.dumps(
        {
            "occ_symbol": q.occ_symbol,
            "streamer_symbol": q.streamer_symbol,
            "bid": _dec_str(q.bid),
            "ask": _dec_str(q.ask),
            "bid_size": _dec_str(q.bid_size),
            "ask_size": _dec_str(q.ask_size),
            "last": _dec_str(q.last),
            "volume": _dec_str(q.volume),
            "open_interest": _dec_str(q.open_interest),
            "implied_volatility": _dec_str(q.implied_volatility),
            "delta": _dec_str(q.delta),
            "gamma": _dec_str(q.gamma),
            "theta": _dec_str(q.theta),
            "vega": _dec_str(q.vega),
            "quote_ts": _dt_str(q.quote_ts),
            "greeks_ts": _dt_str(q.greeks_ts),
            "source": q.source,
        }
    )


def deserialize_option_quote(raw: str) -> OptionQuote:
    d = json.loads(raw)
    return OptionQuote(
        occ_symbol=str(d["occ_symbol"]),
        streamer_symbol=d.get("streamer_symbol"),
        bid=_opt_dec(d.get("bid")),
        ask=_opt_dec(d.get("ask")),
        bid_size=_opt_dec(d.get("bid_size")),
        ask_size=_opt_dec(d.get("ask_size")),
        last=_opt_dec(d.get("last")),
        volume=_opt_dec(d.get("volume")),
        open_interest=_opt_dec(d.get("open_interest")),
        implied_volatility=_opt_dec(d.get("implied_volatility")),
        delta=_opt_dec(d.get("delta")),
        gamma=_opt_dec(d.get("gamma")),
        theta=_opt_dec(d.get("theta")),
        vega=_opt_dec(d.get("vega")),
        quote_ts=_opt_dt(d.get("quote_ts")),
        greeks_ts=_opt_dt(d.get("greeks_ts")),
        source=str(d.get("source") or "dxlink_redis"),
    )


def serialize_bars(bars: Sequence[UnderlyingBar]) -> str:
    tail = list(bars)[-MAX_PUBLISHED_BARS:]
    return json.dumps(
        [
            {
                "symbol": b.symbol,
                "ts": b.ts.isoformat(),
                "open": str(b.open),
                "high": str(b.high),
                "low": str(b.low),
                "close": str(b.close),
                "volume": str(b.volume),
                "vwap": _dec_str(b.vwap),
            }
            for b in tail
        ]
    )


def deserialize_bars(raw: str) -> list[UnderlyingBar]:
    rows = json.loads(raw)
    out: list[UnderlyingBar] = []
    for r in rows:
        ts = _opt_dt(r.get("ts"))
        if ts is None:
            continue
        out.append(
            UnderlyingBar(
                symbol=str(r["symbol"]).upper(),
                ts=ts,
                open=Decimal(str(r["open"])),
                high=Decimal(str(r["high"])),
                low=Decimal(str(r["low"])),
                close=Decimal(str(r["close"])),
                volume=Decimal(str(r["volume"])),
                vwap=_opt_dec(r.get("vwap")),
            )
        )
    return out


async def publish_options_quotes_to_redis(
    redis: Redis | None,
    cache: OptionsQuoteCache,
    *,
    streamer_up: bool = True,
    subscribed_underlyings: int = 0,
    subscribed_options: int = 0,
    include_bars: bool = True,
) -> int:
    """Batch-publish current `OptionsQuoteCache` state into `options:md:*` Redis keys."""
    if redis is None:
        return 0
    underlyings, options, bars_map, last_ev = cache.snapshot_all()
    now_iso = datetime.now(UTC).isoformat()
    health_payload = json.dumps(
        {
            "streamer_up": streamer_up,
            "published_at": now_iso,
            "last_event_at": _dt_str(last_ev),
            "cached_option_quotes": len(options),
            "cached_underlyings": len(underlyings),
            "subscribed_underlyings": subscribed_underlyings,
            "subscribed_options": subscribed_options,
        }
    )
    written = 0
    try:
        pipe = redis.pipeline(transaction=False)
        pipe.set(OPTIONS_MD_HEALTH_KEY, health_payload, ex=HEALTH_TTL_S)
        written += 1
        if underlyings:
            u_syms: list[str] = []
            for uq in underlyings:
                pipe.set(
                    f"{OPTIONS_MD_UNDERLYING_PREFIX}{uq.symbol.upper()}",
                    serialize_underlying_quote(uq),
                    ex=QUOTE_TTL_S,
                )
                u_syms.append(uq.symbol.upper())
                written += 1
            pipe.set(OPTIONS_MD_ALL_UNDERLYINGS_KEY, json.dumps(u_syms), ex=QUOTE_TTL_S)
        if options:
            occ_list: list[str] = []
            for oq in options:
                pipe.set(
                    f"{OPTIONS_MD_OPTION_PREFIX}{oq.occ_symbol}",
                    serialize_option_quote(oq),
                    ex=QUOTE_TTL_S,
                )
                occ_list.append(oq.occ_symbol)
                written += 1
            pipe.set(OPTIONS_MD_ALL_OPTIONS_KEY, json.dumps(occ_list), ex=QUOTE_TTL_S)
        if include_bars and bars_map:
            for (sym, interval), bars in bars_map.items():
                if not bars:
                    continue
                pipe.set(
                    f"{OPTIONS_MD_BARS_PREFIX}{sym.upper()}:{interval}",
                    serialize_bars(bars),
                    ex=BARS_TTL_S,
                )
                written += 1
        await pipe.execute()
        return written
    except (RedisError, OSError):
        return 0


def _as_str(raw: bytes | str) -> str:
    return raw.decode() if isinstance(raw, bytes) else raw


async def hydrate_options_cache_from_redis(
    redis: Redis | None,
    cache: OptionsQuoteCache,
    *,
    underlying_symbols: Sequence[str] = (),
    occ_symbols: Sequence[str] = (),
    include_bars: bool = True,
) -> dict[str, Any] | None:
    """Hydrate `cache` from `options:md:*` keys when newer quotes exist in Redis.

    Returns the parsed `options:md:health` dict if present, else `None`.
    """
    if redis is None:
        return None
    try:
        raw_health = await redis.get(OPTIONS_MD_HEALTH_KEY)
        health: dict[str, Any] | None = json.loads(raw_health) if raw_health else None

        u_targets = [s.upper() for s in underlying_symbols if s]
        if not u_targets:
            raw_u_idx = await redis.get(OPTIONS_MD_ALL_UNDERLYINGS_KEY)
            if raw_u_idx:
                u_targets = [str(s).upper() for s in json.loads(raw_u_idx)]

        occ_targets = [s for s in occ_symbols if s]
        if not occ_targets:
            raw_o_idx = await redis.get(OPTIONS_MD_ALL_OPTIONS_KEY)
            if raw_o_idx:
                occ_targets = [str(s) for s in json.loads(raw_o_idx)[:400]]

        if u_targets:
            u_keys = [f"{OPTIONS_MD_UNDERLYING_PREFIX}{s}" for s in u_targets]
            u_vals = await redis.mget(u_keys)
            for raw_u in u_vals:
                if not raw_u:
                    continue
                uq = deserialize_underlying_quote(_as_str(raw_u))
                cur_u = cache.get_underlying_quote(uq.symbol)
                if cur_u is None or cur_u.ts is None or (uq.ts is not None and uq.ts >= cur_u.ts):
                    cache.upsert_underlying_quote(
                        uq.symbol,
                        bid=uq.bid,
                        ask=uq.ask,
                        last=uq.last,
                        prev_close=uq.prev_close,
                        day_volume=uq.day_volume,
                        ts=uq.ts,
                        source=uq.source,
                    )

        if include_bars and u_targets:
            b_keys = [f"{OPTIONS_MD_BARS_PREFIX}{s}:5m" for s in u_targets]
            b_vals = await redis.mget(b_keys)
            for sym, raw_b in zip(u_targets, b_vals, strict=True):
                if not raw_b:
                    continue
                bars = deserialize_bars(_as_str(raw_b))
                if not bars:
                    continue
                cur_bars = cache.get_bars(sym, "5m")
                if not cur_bars or bars[-1].ts >= cur_bars[-1].ts:
                    cache.put_bars(sym, "5m", bars)

        if occ_targets:
            o_keys = [f"{OPTIONS_MD_OPTION_PREFIX}{occ}" for occ in occ_targets]
            o_vals = await redis.mget(o_keys)
            for raw_o in o_vals:
                if not raw_o:
                    continue
                oq = deserialize_option_quote(_as_str(raw_o))
                cur_o = cache.get_option_quote(oq.occ_symbol)
                should_apply = (
                    cur_o is None
                    or cur_o.quote_ts is None
                    or (oq.quote_ts is not None and oq.quote_ts >= cur_o.quote_ts)
                )
                if should_apply:
                    cache.upsert_option_quote(
                        oq.occ_symbol,
                        streamer_symbol=oq.streamer_symbol,
                        bid=oq.bid,
                        ask=oq.ask,
                        bid_size=oq.bid_size,
                        ask_size=oq.ask_size,
                        last=oq.last,
                        volume=oq.volume,
                        open_interest=oq.open_interest,
                        implied_volatility=oq.implied_volatility,
                        delta=oq.delta,
                        gamma=oq.gamma,
                        theta=oq.theta,
                        vega=oq.vega,
                        quote_ts=oq.quote_ts,
                        greeks_ts=oq.greeks_ts,
                        source=oq.source,
                    )

        if health and health.get("last_event_at"):
            ev_dt = _opt_dt(health.get("last_event_at"))
            if ev_dt is not None and (
                cache.last_stream_event_at is None or ev_dt > cache.last_stream_event_at
            ):
                cache.last_stream_event_at = ev_dt

        return health
    except (RedisError, OSError, ValueError):
        return None


async def publish_options_reconcile_status_to_redis(
    redis: Redis | None,
    *,
    account_streamer_up: bool,
    subscribed_accounts: Sequence[str] = (),
    last_account_event_at: datetime | None = None,
    last_reconciled_at: datetime | None = None,
    orders_checked: int = 0,
    unknown_orders_resolved: int = 0,
    orders_updated: int = 0,
    unresolved_unknown_count: int = 0,
    positions_matched: int = 0,
    position_discrepancies_count: int = 0,
) -> bool:
    """Publish live Account Streamer + automated broker reconciliation telemetry to Redis."""
    if redis is None:
        return False
    payload = json.dumps(
        {
            "account_streamer_up": account_streamer_up,
            "subscribed_accounts": list(subscribed_accounts),
            "last_account_event_at": _dt_str(last_account_event_at),
            "last_reconciled_at": _dt_str(last_reconciled_at),
            "orders_checked": orders_checked,
            "unknown_orders_resolved": unknown_orders_resolved,
            "orders_updated": orders_updated,
            "unresolved_unknown_count": unresolved_unknown_count,
            "positions_matched": positions_matched,
            "position_discrepancies_count": position_discrepancies_count,
            "published_at": datetime.now(UTC).isoformat(),
        }
    )
    try:
        await redis.set(OPTIONS_RECONCILE_STATUS_KEY, payload, ex=RECONCILE_TTL_S)
        return True
    except (RedisError, OSError):
        return False


async def read_options_reconcile_status_from_redis(
    redis: Redis | None,
) -> dict[str, Any] | None:
    """Read the latest Account Streamer & broker reconciliation status from Redis."""
    if redis is None:
        return None
    try:
        raw = await redis.get(OPTIONS_RECONCILE_STATUS_KEY)
        if not raw:
            return None
        parsed = json.loads(_as_str(raw))
        return parsed if isinstance(parsed, dict) else None
    except (RedisError, OSError, ValueError):
        return None


async def publish_options_ml_health_to_redis(
    redis: Redis | None,
    reports: Sequence[dict[str, Any]],
) -> bool:
    """Publish latest Options ML drift, Brier calibration & rule-only fallback reports to Redis."""
    if redis is None:
        return False
    payload = json.dumps(
        {
            "published_at": datetime.now(UTC).isoformat(),
            "reports": list(reports),
        }
    )
    try:
        await redis.set(OPTIONS_ML_HEALTH_KEY, payload, ex=RECONCILE_TTL_S)
        return True
    except (RedisError, OSError):
        return False


async def read_options_ml_health_from_redis(
    redis: Redis | None,
) -> dict[str, Any] | None:
    """Read the latest Options ML drift & fallback telemetry from Redis."""
    if redis is None:
        return None
    try:
        raw = await redis.get(OPTIONS_ML_HEALTH_KEY)
        if not raw:
            return None
        parsed = json.loads(_as_str(raw))
        return parsed if isinstance(parsed, dict) else None
    except (RedisError, OSError, ValueError):
        return None
