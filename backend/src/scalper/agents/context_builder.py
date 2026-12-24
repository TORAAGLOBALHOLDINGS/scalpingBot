"""Centralized compact market-data & portfolio context builder for AI Trading Agents.

Invariants:
1. All technical indicators and Smart Money Concepts (BOS, CHoCH, liquidity sweeps, S/R zones,
   10-state market regime) are computed deterministically in Python — never invented by an LLM.
2. Multi-timeframe bars across ``1m``, ``3m``, ``5m``, ``15m``, ``30m``, ``1h``, ``4h``, ``1d``
   are loaded from PostgreSQL ``candles`` or deterministically rolled up from lower-timeframe
   closed candles using ``floor_time``.
3. Missing or stale market data and unconfigured economic calendar feeds are surfaced honestly
   (never fabricated).
4. Zero credentials, API tokens, or PII are ever included in an LLM context payload.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from scalper.accounting.fees import FeeModel
from scalper.ai_providers.schemas import (
    MarketContext,
    OptionsContext,
    OptionsContractCandidateContext,
    TradeContext,
    TradeReviewContext,
)
from scalper.core.logging import get_logger
from scalper.core.money import quantize_db
from scalper.db.models import Bot, OrderbookSnapshot, Position, Trade
from scalper.db.models.identity import User
from scalper.db.models.market import Candle as DbCandle
from scalper.domain.enums import (
    ExchangeEnvironment,
    PositionStatus,
    TradeOutcome,
    TradingMode,
)
from scalper.exchanges.base import ExchangeError
from scalper.exchanges.mt5.client import resolve_managed_mt5_credentials
from scalper.exchanges.mt5.market_data import Mt5MarketData
from scalper.indicators.market_structure import (
    GOLD_HOURS,
    SUPPORTED_GOLD_TIMEFRAMES,
    analyze_market_structure,
    classify_gold_session,
    compute_full_indicator_snapshot,
)
from scalper.instruments.registry import get_instrument_registry
from scalper.marketdata import store as md_store
from scalper.marketdata.models import (
    INTERVALS,
    Candle,
    CandleSource,
    floor_time,
)
from scalper.strategies.base import MarketContext as StrategyMarketContext
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureEngine
from scalper.strategies.gold_intraday import (
    GoldIntradayParams,
    GoldIntradayStrategy,
    GoldSetupStyle,
)
from scalper.strategies.gold_velocity_scalper import (
    GoldVelocityScalperParams,
    GoldVelocityScalperStrategy,
)
from scalper.strategies.smc_pro_gold import SmcProGoldParams, SmcProGoldStrategy

log = get_logger("agents.context_builder")

ALL_GOLD_SETUPS: tuple[GoldSetupStyle, ...] = (
    "ema_trend_following",
    "breakout_retest",
    "momentum_scalping",
    "liquidity_sweep_reversal",
    "support_resistance_reversal",
    "vwap_mean_reversion",
    "london_session_breakout",
    "ny_session_breakout",
)


class MarketDataUnavailableError(RuntimeError):
    """Raised when no closed market candles exist for the requested symbol/timeframe."""


@dataclass(frozen=True, slots=True)
class LiveQuoteSnapshot:
    bid: Decimal
    ask: Decimal
    spot: Decimal
    spread_bps: Decimal
    ts: datetime
    freshness_seconds: float
    source: str


def aggregate_candles(candles: Sequence[Candle], target_interval: str) -> list[Candle]:
    """Deterministically roll up closed lower-timeframe candles into ``target_interval`` bars."""
    if target_interval not in INTERVALS:
        raise ValueError(f"Unsupported interval {target_interval!r}")
    if not candles:
        return []
    span = INTERVALS[target_interval]
    ordered = sorted(candles, key=lambda c: c.open_time)
    src_span = INTERVALS.get(ordered[0].interval, INTERVALS["1m"])
    if src_span == span:
        return list(ordered)
    if src_span > span:
        return []

    buckets: dict[datetime, list[Candle]] = {}
    for c in ordered:
        b_open = floor_time(c.open_time, span)
        buckets.setdefault(b_open, []).append(c)

    out: list[Candle] = []
    for b_open in sorted(buckets):
        grp = buckets[b_open]
        out.append(
            Candle(
                symbol=grp[0].symbol,
                interval=target_interval,
                open_time=b_open,
                open=grp[0].open,
                high=max(x.high for x in grp),
                low=min(x.low for x in grp),
                close=grp[-1].close,
                volume=sum((x.volume for x in grp), Decimal(0)),
                source=CandleSource.AGG,
                quote_volume=(
                    sum((x.quote_volume or Decimal(0) for x in grp), Decimal(0))
                    if any(x.quote_volume is not None for x in grp)
                    else None
                ),
                trade_count=(
                    sum((x.trade_count or 0 for x in grp), 0)
                    if any(x.trade_count is not None for x in grp)
                    else None
                ),
            )
        )
    return out


def build_economic_context(
    now: datetime,
    *,
    symbol: str,
    scheduled_events: Sequence[dict[str, Any]] | None = None,
    macro_indicators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble honest macroeconomic & session context without fabricating releases."""
    utc_now = now.astimezone(UTC)
    is_gold = symbol.upper() in {"XAU/USD", "XAUUSD"}
    session = classify_gold_session(utc_now) if is_gold else "regular"
    market_open = GOLD_HOURS.is_open(utc_now, apply_buffers=False) if is_gold else True

    active_blackout = False
    upcoming: list[dict[str, Any]] = []
    if scheduled_events:
        for ev in scheduled_events:
            raw_ts = ev.get("timestamp")
            ev_dt: datetime | None = None
            if isinstance(raw_ts, datetime):
                ev_dt = raw_ts.astimezone(UTC)
            elif isinstance(raw_ts, str) and raw_ts.strip():
                try:
                    ev_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).astimezone(UTC)
                except ValueError:
                    ev_dt = None
            impact = str(ev.get("impact") or "high").lower()
            mins_away: float | None = None
            if ev_dt is not None:
                mins_away = round((ev_dt - utc_now).total_seconds() / 60.0, 1)
                if impact == "high" and -15.0 <= mins_away <= 30.0:
                    active_blackout = True
            upcoming.append(
                {
                    "title": str(ev.get("title") or "scheduled_event")[:80],
                    "category": str(ev.get("category") or "macro")[:32],
                    "impact": impact,
                    "minutes_until": mins_away,
                }
            )

    return {
        "as_of_utc": utc_now.isoformat(),
        "session": session,
        "market_open": market_open,
        "calendar_feed_status": (
            "configured" if scheduled_events is not None else "unconfigured_no_fabricated_events"
        ),
        "high_impact_blackout_active": active_blackout,
        "upcoming_events": upcoming[:8],
        "macro_proxies": dict(macro_indicators)
        if macro_indicators
        else {
            "dxy_status": "unavailable",
            "us10y_yield_status": "unavailable",
        },
    }


def _db_row_to_candle(row: DbCandle) -> Candle:
    src = (
        CandleSource(row.source)
        if row.source in CandleSource._value2member_map_
        else CandleSource.REST
    )
    return Candle(
        symbol=row.symbol,
        interval=row.interval,
        open_time=row.open_time.astimezone(UTC)
        if row.open_time.tzinfo
        else row.open_time.replace(tzinfo=UTC),
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
        source=src,
        quote_volume=row.quote_volume,
        trade_count=row.trade_count,
        taker_buy_volume=row.taker_buy_volume,
    )


class MarketContextBuilder:
    """Assembles deterministic multi-timeframe ``MarketContext`` and ``TradeContext`` payloads."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    def resolve_exchange_for_symbol(
        self, symbol: str, preferred_exchange: str | None = None
    ) -> str:
        norm = symbol.strip().upper()
        if preferred_exchange:
            return preferred_exchange.strip().lower()
        if norm in {"XAU/USD", "XAUUSD"}:
            return "mt5"
        reg = get_instrument_registry()
        for ex in ("coinbase", "alpaca", "mt5"):
            if reg.get_by_symbol(norm, exchange=ex) is not None:
                return ex
        return "coinbase"

    async def _hydrate_mt5_candles_from_bridge(
        self,
        *,
        symbol: str,
        timeframe: str,
        limit: int,
        cutoff: datetime,
    ) -> list[Candle]:
        """Pull closed MT5 bars from the managed MT5 Bridge when local DB history is empty/stale."""
        creds = resolve_managed_mt5_credentials()
        if creds is None:
            return []
        span = INTERVALS[timeframe]
        # Account for weekends / off-hours by requesting a generous calendar window.
        lookback_bars = max(limit + 10, 150)
        window = span * lookback_bars + timedelta(days=3)
        start = cutoff - window
        md = Mt5MarketData(environment=ExchangeEnvironment.SANDBOX, credentials=creds)
        try:
            fetched = await md.fetch_candles(symbol, timeframe, start, cutoff)
        except (ExchangeError, ValueError) as exc:
            log.debug(
                "mt5_context_candle_hydrate_skipped",
                symbol=symbol,
                timeframe=timeframe,
                error=str(exc),
            )
            return []
        finally:
            await md.close()

        if fetched:
            try:
                async with self.db.begin_nested():
                    await md_store.upsert_candles(self.db, "mt5", fetched)
            except Exception as exc:
                log.warning("mt5_context_candle_upsert_failed", error=repr(exc))
        return fetched[-limit:]

    async def load_candles_for_timeframe(
        self,
        *,
        symbol: str,
        timeframe: str,
        exchange: str | None = None,
        limit: int = 120,
        as_of: datetime | None = None,
    ) -> list[Candle]:
        """Load closed candles for ``timeframe`` directly or roll up from lower-TF DB bars."""
        if timeframe not in INTERVALS:
            raise ValueError(f"Unsupported timeframe {timeframe!r}. Supported: {tuple(INTERVALS)}")
        norm_sym = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
        ex = self.resolve_exchange_for_symbol(norm_sym, exchange)
        cutoff = (as_of or datetime.now(UTC)).astimezone(UTC)
        span = INTERVALS[timeframe]

        direct_stmt = (
            select(DbCandle)
            .where(
                DbCandle.exchange == ex,
                DbCandle.symbol == norm_sym,
                DbCandle.interval == timeframe,
                DbCandle.is_closed.is_(True),
                DbCandle.close_time <= cutoff,
            )
            .order_by(desc(DbCandle.open_time))
            .limit(limit)
        )
        direct_rows = list((await self.db.execute(direct_stmt)).scalars())
        min_bars = min(limit, 35)
        is_stale = bool(
            direct_rows
            and GOLD_HOURS.is_open(cutoff, apply_buffers=False)
            and (cutoff - direct_rows[0].close_time.astimezone(UTC)) > (span * 2)
        )
        if ex == "mt5" and (len(direct_rows) < min_bars or is_stale):
            hydrated = await self._hydrate_mt5_candles_from_bridge(
                symbol=norm_sym,
                timeframe=timeframe,
                limit=limit,
                cutoff=cutoff,
            )
            if len(hydrated) >= len(direct_rows) and hydrated:
                return hydrated
        if len(direct_rows) >= 15:
            return [_db_row_to_candle(r) for r in reversed(direct_rows)]

        # Fall back to rolling up lower-timeframe closed candles without fabricating bars.
        target_span = INTERVALS[timeframe]
        for fallback_tf in ("1m", "5m", "15m", "1h"):
            fb_span = INTERVALS[fallback_tf]
            if fb_span >= target_span:
                continue
            ratio = max(1, int(target_span.total_seconds() // fb_span.total_seconds()))
            fetch_n = min(4500, limit * ratio + ratio)
            fb_stmt = (
                select(DbCandle)
                .where(
                    DbCandle.exchange == ex,
                    DbCandle.symbol == norm_sym,
                    DbCandle.interval == fallback_tf,
                    DbCandle.is_closed.is_(True),
                    DbCandle.close_time <= cutoff,
                )
                .order_by(desc(DbCandle.open_time))
                .limit(fetch_n)
            )
            fb_rows = list((await self.db.execute(fb_stmt)).scalars())
            if fb_rows:
                base_candles = [_db_row_to_candle(r) for r in reversed(fb_rows)]
                rolled = aggregate_candles(base_candles, timeframe)
                if rolled:
                    return rolled[-limit:]

        if direct_rows:
            return [_db_row_to_candle(r) for r in reversed(direct_rows)]
        return []

    async def load_latest_quote(
        self,
        *,
        symbol: str,
        exchange: str | None = None,
        latest_candle: Candle | None = None,
        now: datetime | None = None,
    ) -> LiveQuoteSnapshot | None:
        """Resolve latest L1 bid/ask snapshot from ``orderbook_snapshots`` or latest closed bar."""
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        norm_sym = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
        ex = self.resolve_exchange_for_symbol(norm_sym, exchange)

        snap = (
            await self.db.execute(
                select(OrderbookSnapshot)
                .where(
                    OrderbookSnapshot.exchange == ex,
                    OrderbookSnapshot.symbol == norm_sym,
                    OrderbookSnapshot.ts <= ref_now,
                )
                .order_by(desc(OrderbookSnapshot.ts))
                .limit(1)
            )
        ).scalar_one_or_none()

        if snap is not None and snap.best_bid > 0 and snap.best_ask >= snap.best_bid:
            snap_ts = snap.ts.astimezone(UTC) if snap.ts.tzinfo else snap.ts.replace(tzinfo=UTC)
            mid = quantize_db((snap.best_bid + snap.best_ask) / Decimal(2))
            age = max(0.0, (ref_now - snap_ts).total_seconds())
            if ex != "mt5" or age <= 15.0:
                return LiveQuoteSnapshot(
                    bid=snap.best_bid,
                    ask=snap.best_ask,
                    spot=mid,
                    spread_bps=snap.spread_bps,
                    ts=snap_ts,
                    freshness_seconds=round(age, 3),
                    source="orderbook_snapshot",
                )

        # Live MT5 Bridge L1 tick fallback when near real-time and DB snapshot is absent or >15s old
        if ex == "mt5" and abs((datetime.now(UTC) - ref_now).total_seconds()) <= 120.0:
            creds = resolve_managed_mt5_credentials()
            if creds is not None:
                md = Mt5MarketData(environment=ExchangeEnvironment.SANDBOX, credentials=creds)
                try:
                    bid, ask, tick_ts = await md.fetch_quote(norm_sym)
                    mid = quantize_db((bid + ask) / Decimal(2))
                    spread_bps = (
                        quantize_db((ask - bid) / mid * Decimal("10000")) if mid > 0 else Decimal(0)
                    )
                    age = max(0.0, (ref_now - tick_ts.astimezone(UTC)).total_seconds())
                    return LiveQuoteSnapshot(
                        bid=bid,
                        ask=ask,
                        spot=mid,
                        spread_bps=spread_bps,
                        ts=tick_ts.astimezone(UTC),
                        freshness_seconds=round(age, 3),
                        source="mt5_live_tick",
                    )
                except ExchangeError as exc:
                    log.debug("mt5_live_tick_fallback_skipped", symbol=norm_sym, error=str(exc))
                finally:
                    await md.close()

        if snap is not None and snap.best_bid > 0 and snap.best_ask >= snap.best_bid:
            snap_ts = snap.ts.astimezone(UTC) if snap.ts.tzinfo else snap.ts.replace(tzinfo=UTC)
            mid = quantize_db((snap.best_bid + snap.best_ask) / Decimal(2))
            age = max(0.0, (ref_now - snap_ts).total_seconds())
            return LiveQuoteSnapshot(
                bid=snap.best_bid,
                ask=snap.best_ask,
                spot=mid,
                spread_bps=snap.spread_bps,
                ts=snap_ts,
                freshness_seconds=round(age, 3),
                source="orderbook_snapshot",
            )

        if latest_candle is not None and latest_candle.close > 0:
            c_ts = latest_candle.close_time.astimezone(UTC)
            age = max(0.0, (ref_now - c_ts).total_seconds())
            reg_inst = get_instrument_registry().get_by_symbol(norm_sym, exchange=ex)
            half_tick = reg_inst.tick_size if reg_inst is not None else Decimal("0.01")
            bid = max(half_tick, latest_candle.close - half_tick)
            ask = latest_candle.close + half_tick
            spread_bps = quantize_db((ask - bid) / latest_candle.close * Decimal("10000"))
            return LiveQuoteSnapshot(
                bid=bid,
                ask=ask,
                spot=latest_candle.close,
                spread_bps=spread_bps,
                ts=c_ts,
                freshness_seconds=round(age, 3),
                source="candle_close_derived",
            )
        return None

    def _summarize_candles_for_tf(
        self,
        candles: Sequence[Candle],
        *,
        ts: datetime,
        spread_bps: float | None = None,
    ) -> tuple[dict[str, float | None], dict[str, Any]]:
        opens = [float(c.open) for c in candles]
        highs = [float(c.high) for c in candles]
        lows = [float(c.low) for c in candles]
        closes = [float(c.close) for c in candles]
        vols = [float(c.volume) for c in candles]
        ind = compute_full_indicator_snapshot(opens, highs, lows, closes, vols)
        struct = analyze_market_structure(
            opens,
            highs,
            lows,
            closes,
            vols,
            ts=ts,
            spread_bps=spread_bps,
        )
        return ind, struct.to_dict()

    def _evaluate_gold_setups(
        self,
        candles: Sequence[Candle],
        *,
        quote: LiveQuoteSnapshot,
        enabled_setups: Sequence[str],
        htf_ema_trend: float | None,
    ) -> list[dict[str, Any]]:
        if len(candles) < 25:
            return []
        signals: list[dict[str, Any]] = []
        settings = TradeSettings(
            fees=FeeModel(maker_rate=Decimal("0.00005"), taker_rate=Decimal("0.00005")),
            expected_slippage_bps=Decimal("1.0"),
            max_spread_bps=Decimal("35.0"),
            take_profit_pct=Decimal("0.45"),
            stop_loss_pct=Decimal("0.22"),
            max_hold=timedelta(minutes=90),
            trading_hours=GOLD_HOURS,
        )

        active_styles: list[GoldSetupStyle] = [
            s for s in ALL_GOLD_SETUPS if not enabled_setups or s in enabled_setups
        ]
        for style in active_styles:
            params = GoldIntradayParams(setup_style=style, require_macro_uptrend=False)
            strat = GoldIntradayStrategy(params, settings)
            last_c = candles[-1]
            eng = FeatureEngine(symbol=last_c.symbol, cfg=params.feature_config())
            for c in candles:
                eng.update(c)
            ctx = StrategyMarketContext(
                symbol=last_c.symbol,
                ts=last_c.close_time,
                bars=eng.bars,
                close=last_c.close,
                candle_complete=True,
                feed_live=(quote.freshness_seconds <= 120.0),
                ema_fast=eng._ema_fast.value,
                ema_slow=eng._ema_slow.value,
                rsi=eng._rsi.value,
                atr=eng._atr.value,
                vwap=eng._vwap.value,
                momentum=eng._mom.value,
                volume_ratio=eng._vol.value,
                best_bid=quote.bid,
                best_ask=quote.ask,
                spread_bps=quote.spread_bps,
                imbalance=Decimal(0),
                book_age_seconds=min(quote.freshness_seconds, 10.0),
                ema_trend=htf_ema_trend,
                ema_slow_slope=eng._ema_slow_slope,
            )
            dec = strat.evaluate_entry(ctx)
            if dec.signal is not None:
                signals.append(
                    {
                        "strategy": style,
                        "triggered": True,
                        "side": dec.signal.side.value.upper(),
                        "price_ref": str(quantize_db(dec.signal.price_ref)),
                        "stop_price": str(quantize_db(dec.signal.stop_price)),
                        "take_profit_price": str(quantize_db(dec.signal.take_profit_price)),
                        "reasons": list(dec.signal.reasons),
                    }
                )
            else:
                signals.append(
                    {
                        "strategy": style,
                        "triggered": False,
                        "blocked_reasons": [r.value for r in dec.no_trade[:4]],
                    }
                )

        # Also evaluate SMC Pro v3.3 Institutional Confluence Framework on the live Gold bars
        if len(candles) >= 40:
            smc_params = SmcProGoldParams(
                use_sess_flt=False,
                history_bars=max(120, len(candles)),
            )
            smc_strat = SmcProGoldStrategy(smc_params, settings)
            smc_eng = FeatureEngine(symbol=candles[-1].symbol, cfg=smc_params.feature_config())
            for c in candles:
                smc_eng.update(c)
            smc_ctx = smc_eng.context(
                None,
                feed_live=(quote.freshness_seconds <= 120.0),
                now=candles[-1].close_time,
            )
            smc_ctx = StrategyMarketContext(
                symbol=smc_ctx.symbol,
                ts=smc_ctx.ts,
                bars=smc_ctx.bars,
                close=smc_ctx.close,
                candle_complete=True,
                feed_live=smc_ctx.feed_live,
                ema_fast=smc_ctx.ema_fast,
                ema_slow=smc_ctx.ema_slow,
                rsi=smc_ctx.rsi,
                atr=smc_ctx.atr,
                vwap=smc_ctx.vwap,
                momentum=smc_ctx.momentum,
                volume_ratio=smc_ctx.volume_ratio,
                best_bid=quote.bid,
                best_ask=quote.ask,
                spread_bps=quote.spread_bps,
                imbalance=Decimal(0),
                book_age_seconds=min(quote.freshness_seconds, 10.0),
                ema_trend=htf_ema_trend,
                ema_slow_slope=smc_ctx.ema_slow_slope,
                recent_candles=smc_ctx.recent_candles,
            )
            smc_dec = smc_strat.evaluate_entry(smc_ctx)
            grade = smc_dec.features.get("smc_grade", "—")
            conf = smc_dec.features.get("smc_long_conf", 0)
            if smc_dec.signal is not None:
                signals.insert(
                    0,
                    {
                        "strategy": f"smc_pro_v3 [{grade} · {conf}%]",
                        "triggered": True,
                        "side": smc_dec.signal.side.value.upper(),
                        "price_ref": str(quantize_db(smc_dec.signal.price_ref)),
                        "stop_price": str(quantize_db(smc_dec.signal.stop_price)),
                        "take_profit_price": str(quantize_db(smc_dec.signal.take_profit_price)),
                        "reasons": list(smc_dec.signal.reasons),
                    },
                )
            else:
                raw_blocks = smc_dec.features.get("smc_block_reasons") or [
                    r.value for r in smc_dec.no_trade[:3]
                ]
                signals.insert(
                    0,
                    {
                        "strategy": f"smc_pro_v3 [{grade} · {conf}%]",
                        "triggered": False,
                        "blocked_reasons": [str(x) for x in raw_blocks[:4]],
                    },
                )

            # Evaluate Gold Velocity & Squeeze Impulse Scalper on the live Gold bars
            vel_params = GoldVelocityScalperParams(
                session_filter="any_open",
                history_bars=max(120, len(candles)),
            )
            vel_strat = GoldVelocityScalperStrategy(vel_params, settings)
            vel_eng = FeatureEngine(symbol=candles[-1].symbol, cfg=vel_params.feature_config())
            for c in candles:
                vel_eng.update(c)
            vel_ctx = vel_eng.context(
                None,
                feed_live=(quote.freshness_seconds <= 120.0),
                now=candles[-1].close_time,
            )
            vel_ctx = StrategyMarketContext(
                symbol=vel_ctx.symbol,
                ts=vel_ctx.ts,
                bars=vel_ctx.bars,
                close=vel_ctx.close,
                candle_complete=True,
                feed_live=vel_ctx.feed_live,
                ema_fast=vel_ctx.ema_fast,
                ema_slow=vel_ctx.ema_slow,
                rsi=vel_ctx.rsi,
                atr=vel_ctx.atr,
                vwap=vel_ctx.vwap,
                momentum=vel_ctx.momentum,
                volume_ratio=vel_ctx.volume_ratio,
                best_bid=quote.bid,
                best_ask=quote.ask,
                spread_bps=quote.spread_bps,
                imbalance=Decimal(0),
                book_age_seconds=min(quote.freshness_seconds, 10.0),
                ema_trend=htf_ema_trend,
                ema_slow_slope=vel_ctx.ema_slow_slope,
                recent_candles=vel_ctx.recent_candles,
            )
            vel_dec = vel_strat.evaluate_entry(vel_ctx)
            vel_kz = vel_dec.features.get("vel_killzone", "open")
            vel_sq = "SQZ" if vel_dec.features.get("vel_squeeze_active") else "FLOW"
            if vel_dec.signal is not None:
                signals.insert(
                    1,
                    {
                        "strategy": f"gold_velocity_scalper [{vel_sq} · {vel_kz}]",
                        "triggered": True,
                        "side": vel_dec.signal.side.value.upper(),
                        "price_ref": str(quantize_db(vel_dec.signal.price_ref)),
                        "stop_price": str(quantize_db(vel_dec.signal.stop_price)),
                        "take_profit_price": str(quantize_db(vel_dec.signal.take_profit_price)),
                        "reasons": list(vel_dec.signal.reasons),
                    },
                )
            else:
                signals.insert(
                    1,
                    {
                        "strategy": f"gold_velocity_scalper [{vel_sq} · {vel_kz}]",
                        "triggered": False,
                        "blocked_reasons": [r.value for r in vel_dec.no_trade[:4]],
                    },
                )
        return signals

    async def build_market_context(
        self,
        *,
        symbol: str,
        timeframe: str = "5m",
        higher_timeframes: Sequence[str] = ("15m", "1h", "4h"),
        exchange: str | None = None,
        candles_override: Sequence[Candle] | None = None,
        scheduled_events: Sequence[dict[str, Any]] | None = None,
        now: datetime | None = None,
    ) -> MarketContext:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        norm_sym = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()
        if timeframe not in SUPPORTED_GOLD_TIMEFRAMES:
            raise ValueError(
                f"Unsupported timeframe {timeframe!r}. Supported: {SUPPORTED_GOLD_TIMEFRAMES}"
            )

        ltf_candles = (
            list(candles_override)
            if candles_override is not None
            else await self.load_candles_for_timeframe(
                symbol=norm_sym,
                timeframe=timeframe,
                exchange=exchange,
                limit=120,
                as_of=ref_now,
            )
        )
        if not ltf_candles:
            raise MarketDataUnavailableError(
                f"No closed market candles available for {norm_sym} ({timeframe}). "
                "Ingest or backfill candles before running AI market analysis."
            )

        quote = await self.load_latest_quote(
            symbol=norm_sym,
            exchange=exchange,
            latest_candle=ltf_candles[-1],
            now=ref_now,
        )
        assert quote is not None

        ind, structure = self._summarize_candles_for_tf(
            ltf_candles,
            ts=ref_now,
            spread_bps=float(quote.spread_bps),
        )

        mtf_summary: dict[str, Any] = {}
        for htf in higher_timeframes:
            if htf == timeframe or htf not in INTERVALS:
                continue
            htf_bars = (
                aggregate_candles(ltf_candles, htf)
                if candles_override is not None and INTERVALS[timeframe] < INTERVALS[htf]
                else await self.load_candles_for_timeframe(
                    symbol=norm_sym,
                    timeframe=htf,
                    exchange=exchange,
                    limit=80,
                    as_of=ref_now,
                )
            )
            if len(htf_bars) >= 5:
                h_ind, h_struct = self._summarize_candles_for_tf(htf_bars, ts=ref_now)
                mtf_summary[htf] = {
                    "bars": len(htf_bars),
                    "close": float(htf_bars[-1].close),
                    "trend_direction": h_struct["trend_direction"],
                    "market_regime": h_struct["market_regime"],
                    "ema_9": h_ind.get("ema_9"),
                    "ema_21": h_ind.get("ema_21"),
                    "ema_50": h_ind.get("ema_50"),
                    "rsi_14": h_ind.get("rsi_14"),
                    "adx_14": h_ind.get("adx_14"),
                    "nearest_support": h_struct["nearest_support"],
                    "nearest_resistance": h_struct["nearest_resistance"],
                }

        compact_bars = [
            {
                "t": c.open_time.astimezone(UTC).isoformat(),
                "o": float(c.open),
                "h": float(c.high),
                "l": float(c.low),
                "c": float(c.close),
                "v": float(c.volume),
            }
            for c in ltf_candles[-30:]
        ]

        econ = build_economic_context(
            ref_now,
            symbol=norm_sym,
            scheduled_events=scheduled_events,
        )

        return MarketContext(
            symbol=norm_sym,
            timeframe=timeframe,
            as_of=ref_now,
            spot_price=quote.spot,
            bid=quote.bid,
            ask=quote.ask,
            spread_bps=quote.spread_bps,
            session=str(structure.get("session") or econ["session"]),
            recent_candles=compact_bars,
            indicators=ind,
            multi_timeframe_summary=mtf_summary,
            market_structure=structure,
            economic_context=econ,
            data_freshness_seconds=quote.freshness_seconds,
        )

    async def build_trade_context(
        self,
        user: User,
        *,
        agent_identifier: str,
        symbol: str,
        timeframe: str = "5m",
        higher_timeframes: Sequence[str] = ("15m", "1h", "4h"),
        enabled_strategies: Sequence[str] = (),
        risk_limits: dict[str, Any] | None = None,
        operating_mode: str = "paper",
        exchange: str | None = None,
        candles_override: Sequence[Candle] | None = None,
        scheduled_events: Sequence[dict[str, Any]] | None = None,
        now: datetime | None = None,
    ) -> TradeContext:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        norm_sym = "XAU/USD" if symbol.strip().upper() == "XAUUSD" else symbol.strip().upper()

        market = await self.build_market_context(
            symbol=norm_sym,
            timeframe=timeframe,
            higher_timeframes=higher_timeframes,
            exchange=exchange,
            candles_override=candles_override,
            scheduled_events=scheduled_events,
            now=ref_now,
        )

        ltf_candles = (
            list(candles_override)
            if candles_override is not None
            else await self.load_candles_for_timeframe(
                symbol=norm_sym,
                timeframe=timeframe,
                exchange=exchange,
                limit=120,
                as_of=ref_now,
            )
        )
        quote = await self.load_latest_quote(
            symbol=norm_sym,
            exchange=exchange,
            latest_candle=ltf_candles[-1] if ltf_candles else None,
            now=ref_now,
        )

        htf_ema: float | None = None
        for htf_key in ("1h", "4h", "15m"):
            sub = market.multi_timeframe_summary.get(htf_key)
            if isinstance(sub, dict) and sub.get("ema_21") is not None:
                htf_ema = float(sub["ema_21"])
                break

        signals: list[dict[str, Any]] = []
        if norm_sym == "XAU/USD" and quote is not None:
            signals = self._evaluate_gold_setups(
                ltf_candles,
                quote=quote,
                enabled_setups=enabled_strategies,
                htf_ema_trend=htf_ema,
            )

        mode_filter = TradingMode.LIVE if operating_mode == "live" else TradingMode.PAPER
        open_rows = list(
            (
                await self.db.execute(
                    select(Position)
                    .join(Bot, Bot.id == Position.bot_id)
                    .where(
                        Bot.user_id == user.id,
                        Position.mode == mode_filter,
                        Position.status != PositionStatus.CLOSED,
                    )
                    .order_by(desc(Position.opened_at))
                    .limit(10)
                )
            ).scalars()
        )
        open_positions_payload = [
            {
                "position_id": str(p.id),
                "symbol": p.symbol,
                "quantity": str(p.quantity),
                "avg_entry_price": str(p.avg_entry_price) if p.avg_entry_price else None,
                "stop_price": str(p.stop_price) if p.stop_price else None,
                "take_profit_price": str(p.take_profit_price) if p.take_profit_price else None,
                "opened_at": p.opened_at.astimezone(UTC).isoformat(),
            }
            for p in open_rows
        ]

        recent_trades = list(
            (
                await self.db.execute(
                    select(Trade)
                    .join(Bot, Bot.id == Trade.bot_id)
                    .where(
                        Bot.user_id == user.id,
                        Trade.symbol == norm_sym,
                        Trade.mode == mode_filter,
                    )
                    .order_by(desc(Trade.exit_time))
                    .limit(20)
                )
            ).scalars()
        )
        wins = sum(1 for t in recent_trades if t.outcome is TradeOutcome.WIN)
        net_pnl = sum((t.net_pnl for t in recent_trades), Decimal(0))
        perf_summary = {
            "sample_trades": len(recent_trades),
            "wins": wins,
            "win_rate": round(wins / len(recent_trades), 4) if recent_trades else 0.0,
            "net_pnl_usd": str(quantize_db(net_pnl)),
        }

        return TradeContext(
            agent_id=agent_identifier,
            market=market,
            enabled_strategies=list(enabled_strategies) or list(ALL_GOLD_SETUPS),
            strategy_signals=signals,
            open_positions=open_positions_payload,
            risk_limits=dict(risk_limits or {}),
            recent_performance=perf_summary,
        )

    @staticmethod
    def build_options_context_from_candidates(
        *,
        agent_identifier: str,
        underlying: str,
        underlying_price: Decimal,
        underlying_indicators: dict[str, Any],
        strategy_signals: list[dict[str, Any]],
        eligible_contracts: list[OptionsContractCandidateContext],
        available_buying_power_usd: Decimal,
        settled_cash_usd: Decimal,
        open_positions: list[dict[str, Any]],
        risk_limits: dict[str, Any],
        now: datetime | None = None,
    ) -> OptionsContext:
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        return OptionsContext(
            agent_id=agent_identifier,
            underlying=underlying.strip().upper(),
            as_of=ref_now,
            underlying_price=underlying_price,
            underlying_indicators=underlying_indicators,
            strategy_signals=strategy_signals,
            eligible_contracts=eligible_contracts[:25],
            available_buying_power_usd=available_buying_power_usd,
            settled_cash_usd=settled_cash_usd,
            open_positions=open_positions,
            risk_limits=risk_limits,
            economic_context=build_economic_context(ref_now, symbol=underlying),
        )

    @staticmethod
    def build_trade_review_context_from_trade(
        trade: Trade,
        *,
        domain: str = "gold",
        market_regime_at_entry: str = "unknown",
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
        mfe_usd: Decimal | None = None,
        mae_usd: Decimal | None = None,
        slippage_bps: Decimal | None = None,
        entry_reasoning: Sequence[str] = (),
    ) -> TradeReviewContext:
        dom = (
            "gold" if trade.symbol == "XAU/USD" else ("options" if domain == "options" else "spot")
        )
        return TradeReviewContext(
            trade_id=str(trade.id),
            domain=dom,
            symbol=trade.symbol,
            strategy=trade.strategy_code,
            market_regime_at_entry=market_regime_at_entry,
            side_or_action="BUY",
            entry_time=trade.entry_time.astimezone(UTC),
            exit_time=trade.exit_time.astimezone(UTC),
            entry_price=trade.entry_price,
            exit_price=trade.exit_price,
            quantity=trade.quantity,
            stop_loss=stop_loss,
            take_profit=take_profit,
            gross_pnl_usd=trade.gross_pnl,
            fees_usd=trade.fees_quote,
            net_pnl_usd=trade.net_pnl,
            mfe_usd=mfe_usd,
            mae_usd=mae_usd,
            slippage_bps=slippage_bps,
            entry_reasoning=list(entry_reasoning),
            exit_reason=trade.exit_reason.value,
        )
