"""``gold_velocity_scalper`` v1 — High-Frequency Spot Gold (``XAU/USD``) Velocity,
Bollinger-Keltner Squeeze & VWAP Micro-Pullback Scalper for MT5 (``1m`` / ``5m``).

Designed as a fast, high-frequency companion to ``smc_pro_v3`` and ``gold_intraday`` for
active Spot Gold scalping on connected MetaTrader 5 accounts (``0.01`` lot = ``1`` troy oz):

1. **Three Causal Micro-Scalp Triggers** (selectable individually or combined in ``"hybrid"``):
   - ``squeeze_breakout``: Bollinger Band (``20, 2.0``) compression inside/near Keltner Channel
     (``20, 1.5 ATR``) followed by an upward high-volume expansion bar breaking the prior high.
   - ``vwap_pullback``: Intraday liquidity wick / pullback test into the ``EMA_fast`` / ``VWAP``
     support pocket during an aligned uptrend that rejects upward and closes back above both
     ``EMA_fast`` and ``VWAP`` with strong close location.
   - ``range_box_breakout``: Compressed ``N``-bar micro-consolidation box (width capped by
     ``max_box_atr_mult * ATR``) followed by a clean bullish displacement close above box high.

2. **MT5 Small-Account Calibrated ATR Stops & Asymmetric R:R**:
   - Dynamic ``sl_atr_mult * ATR`` stop distance bounded within ``[min_sl_usd, max_sl_usd]``
     per troy ounce (default ``$1.80``-``$9.50`` -> ``$1.80``-``$9.50`` risk on ``0.01`` lot),
     paired with ``>= rr_ratio`` (default ``2.2R``) take-profit target.

3. **Active Scalp Profit Protection (Zero Look-Ahead)**:
   - **Fast Breakeven Shield** (``+0.85R`` trigger -> locks stop at ``entry + 0.12R``).
   - **Velocity Chandelier Trail** (``+1.35R`` trigger -> trails peak high minus ``0.85 * ATR``).
   - **Momentum Snap Exit** if trend structure flips bearish (``EMA_fast < EMA_slow`` and
     ``RSI <= rsi_exit_below``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scalper.accounting.fees import Liquidity, round_trip_cost
from scalper.domain.enums import ExitReason, Side
from scalper.indicators.market_structure import GOLD_HOURS, classify_gold_session
from scalper.instruments.models import TradingHoursSpec
from scalper.strategies.base import (
    EntryDecision,
    EntrySignal,
    ExitSignal,
    MarketContext,
    NoTradeReason,
    PositionView,
)
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.features import FeatureConfig

R = NoTradeReason
HUNDRED = Decimal(100)
_NY_TZ = ZoneInfo("America/New_York")

GoldVelocityMode = Literal[
    "hybrid",
    "squeeze_breakout",
    "vwap_pullback",
    "range_box_breakout",
]

GoldSessionFilter = Literal[
    "any_open",
    "london_ny",
    "killzones_only",
]


class GoldVelocityScalperParams(BaseModel):
    """Validated parameters for ``gold_velocity_scalper`` v1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Core Mode & Session Discipline
    scalp_mode: GoldVelocityMode = "hybrid"
    session_filter: GoldSessionFilter = "london_ny"

    # Fast Micro-Trend & Momentum Indicators
    ema_fast: int = Field(8, ge=2, le=40)
    ema_slow: int = Field(21, ge=5, le=120)
    ema_trend: int = Field(50, ge=0, le=250)
    require_rising_slow_ema: bool = True
    rsi_period: int = Field(14, ge=2, le=50)
    rsi_entry_min: float = Field(46.0, ge=10.0, le=90.0)
    rsi_entry_max: float = Field(84.0, ge=20.0, le=95.0)
    rsi_exit_below: float = Field(38.0, ge=10.0, le=75.0)
    atr_period: int = Field(14, ge=2, le=100)
    vwap_window: int = Field(36, ge=5, le=390)
    momentum_lookback: int = Field(3, ge=1, le=60)
    min_momentum: float = Field(0.00020, ge=-0.02, le=0.05)
    volume_lookback: int = Field(20, ge=3, le=300)
    min_volume_ratio: float = Field(1.02, ge=0.0, le=20.0)

    # Bollinger-Keltner Squeeze & Micro-Box Parameters
    bb_period: int = Field(20, ge=8, le=80)
    bb_std_mult: float = Field(2.0, ge=1.0, le=4.0)
    kc_atr_mult: float = Field(1.5, ge=0.5, le=4.0)
    squeeze_memory_bars: int = Field(5, ge=1, le=20)
    pullback_band_atr: float = Field(0.35, ge=0.05, le=1.5)
    box_lookback_bars: int = Field(18, ge=5, le=120)
    max_box_atr_mult: float = Field(4.0, ge=1.0, le=15.0)
    box_breakout_atr: float = Field(0.08, ge=0.0, le=1.0)
    min_body_ratio: float = Field(0.42, ge=0.10, le=0.95)
    min_close_location: float = Field(0.55, ge=0.20, le=0.98)

    # ATR Dollar-Bounded Stop, Asymmetric R:R, & Active Profit Protection
    sl_atr_mult: float = Field(1.10, ge=0.3, le=5.0)
    tp_atr_mult: float = Field(2.40, ge=0.6, le=15.0)
    rr_ratio: float = Field(2.15, ge=1.1, le=10.0)
    min_sl_usd: float = Field(1.80, ge=0.20, le=50.0)
    max_sl_usd: float = Field(9.50, ge=0.50, le=100.0)
    use_breakeven: bool = True
    breakeven_trigger_r: float = Field(0.85, ge=0.3, le=5.0)
    breakeven_offset_r: float = Field(0.12, ge=0.0, le=1.0)
    use_velocity_trail: bool = True
    trail_activate_r: float = Field(1.35, ge=0.5, le=8.0)
    trail_atr_mult: float = Field(0.85, ge=0.2, le=5.0)

    # Volatility, Quote Freshness, & Fee-Edge Guards
    min_atr_pct: float = Field(0.00012, ge=0.0, le=0.05)
    max_atr_pct: float = Field(0.018, gt=0.0, le=0.20)
    max_book_age_seconds: float = Field(15.0, gt=0.0, le=120.0)
    min_edge_multiple: float = Field(1.5, ge=1.0, le=10.0)
    entry_liquidity: Literal["taker", "maker"] = "taker"
    maker_entry_ttl_bars: int = Field(2, ge=1, le=20)
    history_bars: int = Field(120, ge=40, le=500)

    @model_validator(mode="after")
    def _validate_bounds(self) -> GoldVelocityScalperParams:
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        if self.rsi_entry_min >= self.rsi_entry_max:
            raise ValueError("rsi_entry_min must be below rsi_entry_max")
        if self.min_atr_pct >= self.max_atr_pct:
            raise ValueError("min_atr_pct must be below max_atr_pct")
        if self.min_sl_usd >= self.max_sl_usd:
            raise ValueError("min_sl_usd must be below max_sl_usd")
        if self.tp_atr_mult <= self.sl_atr_mult:
            raise ValueError("tp_atr_mult must exceed sl_atr_mult")
        return self

    def feature_config(self) -> FeatureConfig:
        return FeatureConfig(
            ema_fast=self.ema_fast,
            ema_slow=self.ema_slow,
            rsi_period=self.rsi_period,
            atr_period=self.atr_period,
            vwap_window=self.vwap_window,
            momentum_lookback=self.momentum_lookback,
            volume_lookback=self.volume_lookback,
            ema_trend=self.ema_trend,
            history_window=self.history_bars,
        )


@dataclass(frozen=True, slots=True)
class VelocityTriggerSnapshot:
    squeeze_active: bool
    squeeze_recent: bool
    squeeze_breakout: bool
    vwap_pullback: bool
    range_box_breakout: bool
    active_trigger: str | None
    bb_width_pct: float
    box_width_atr: float
    body_ratio: float
    close_location: float
    killzone_label: str
    session_allowed: bool


def _classify_killzone(ts: datetime, mode: GoldSessionFilter) -> tuple[str, bool]:
    """Return ``(killzone_label, session_allowed)`` in ``America/New_York`` time."""
    ny = ts.astimezone(_NY_TZ)
    mins = ny.hour * 60 + ny.minute

    if 120 <= mins < 300:
        kz = "london_open_kz"
    elif 480 <= mins < 690:
        kz = "ny_comex_open_kz"
    elif 810 <= mins < 930:
        kz = "ny_pm_kz"
    elif 120 <= mins < 960:
        kz = "london_ny_core"
    else:
        kz = "asian_off_peak"

    if mode == "any_open":
        return kz, True
    if mode == "london_ny":
        return kz, 120 <= mins < 960
    # killzones_only
    return kz, kz in {"london_open_kz", "ny_comex_open_kz", "ny_pm_kz"}


def _evaluate_velocity_triggers(
    candles: Sequence[Any],
    *,
    ema_fast: float,
    ema_slow: float,
    vwap: float,
    atr: float,
    rsi: float,
    momentum: float,
    volume_ratio: float,
    ts: datetime,
    params: GoldVelocityScalperParams,
) -> VelocityTriggerSnapshot:
    kz_label, sess_ok = _classify_killzone(ts, params.session_filter)
    if len(candles) < max(params.bb_period + 2, params.box_lookback_bars + 2) or atr <= 0:
        return VelocityTriggerSnapshot(
            squeeze_active=False,
            squeeze_recent=False,
            squeeze_breakout=False,
            vwap_pullback=False,
            range_box_breakout=False,
            active_trigger=None,
            bb_width_pct=0.0,
            box_width_atr=0.0,
            body_ratio=0.0,
            close_location=0.5,
            killzone_label=kz_label,
            session_allowed=sess_ok,
        )

    cur = candles[-1]
    prev = candles[-2]
    o_now = float(cur.open)
    h_now = float(cur.high)
    l_now = float(cur.low)
    c_now = float(cur.close)
    rng = max(1e-9, h_now - l_now)
    body_ratio = abs(c_now - o_now) / rng
    close_loc = (c_now - l_now) / rng
    bull_bar = c_now > o_now

    # 1. Causal Bollinger-Keltner Squeeze across recent bars
    bb_n = params.bb_period
    closes = [float(c.close) for c in candles]
    highs = [float(c.high) for c in candles]
    lows = [float(c.low) for c in candles]

    def _bb_kc_squeezed_at(end_idx: int) -> tuple[bool, float]:
        if end_idx + 1 < bb_n:
            return False, 0.0
        win = closes[end_idx + 1 - bb_n : end_idx + 1]
        mean = sum(win) / bb_n
        var = sum((x - mean) ** 2 for x in win) / bb_n
        sd = math.sqrt(max(0.0, var))
        bb_up = mean + params.bb_std_mult * sd
        bb_lo = mean - params.bb_std_mult * sd
        kc_up = mean + params.kc_atr_mult * atr
        kc_lo = mean - params.kc_atr_mult * atr
        width_pct = ((bb_up - bb_lo) / mean * 100.0) if mean > 0 else 0.0
        # Classic TTM squeeze OR tight compression (< 1.15x Keltner width)
        inside_kc = (bb_up <= kc_up) and (bb_lo >= kc_lo)
        tight_kc = (bb_up - bb_lo) <= 1.15 * (kc_up - kc_lo)
        return (inside_kc or tight_kc), width_pct

    n_bars = len(candles)
    sq_now, bb_width_pct = _bb_kc_squeezed_at(n_bars - 1)
    mem_start = max(bb_n - 1, n_bars - 1 - params.squeeze_memory_bars)
    sq_recent = any(_bb_kc_squeezed_at(i)[0] for i in range(mem_start, n_bars - 1))

    trend_up = ema_fast > ema_slow and c_now > vwap
    rsi_ok_breakout = params.rsi_entry_min <= rsi <= params.rsi_entry_max
    rsi_ok_pullback = params.rsi_entry_min <= rsi <= min(params.rsi_entry_max, 76.0)

    squeeze_breakout = (
        trend_up
        and rsi_ok_breakout
        and sq_recent
        and bull_bar
        and c_now > float(prev.high)
        and body_ratio >= params.min_body_ratio
        and close_loc >= params.min_close_location
        and volume_ratio >= params.min_volume_ratio
        and momentum >= params.min_momentum
    )

    # 2. Trend-Aligned Fast-EMA / VWAP Micro-Pullback Rejection
    support_pocket_top = max(ema_fast, vwap) + params.pullback_band_atr * atr
    support_pocket_floor = min(ema_slow, vwap) - 0.55 * atr
    dipped_into_pocket = support_pocket_floor <= l_now <= support_pocket_top
    reclaimed_ribbon = c_now > ema_fast and c_now > vwap
    vwap_pullback = (
        trend_up
        and rsi_ok_pullback
        and bull_bar
        and dipped_into_pocket
        and reclaimed_ribbon
        and close_loc >= params.min_close_location
        and volume_ratio >= max(0.85, params.min_volume_ratio * 0.88)
        and momentum >= min(0.0, params.min_momentum * 0.5)
    )

    # 3. Compressed N-Bar Micro-Box Range Breakout
    box_slice_start = n_bars - 1 - params.box_lookback_bars
    box_high = max(highs[box_slice_start : n_bars - 1])
    box_low = min(lows[box_slice_start : n_bars - 1])
    box_width = max(0.0, box_high - box_low)
    box_width_atr = box_width / atr if atr > 0 else 999.0
    range_box_breakout = (
        trend_up
        and rsi_ok_breakout
        and bull_bar
        and box_width_atr <= params.max_box_atr_mult
        and c_now > (box_high + params.box_breakout_atr * atr)
        and body_ratio >= params.min_body_ratio
        and close_loc >= params.min_close_location
        and volume_ratio >= params.min_volume_ratio
    )

    chosen: str | None = None
    if params.scalp_mode == "squeeze_breakout":
        chosen = "squeeze_breakout" if squeeze_breakout else None
    elif params.scalp_mode == "vwap_pullback":
        chosen = "vwap_pullback" if vwap_pullback else None
    elif params.scalp_mode == "range_box_breakout":
        chosen = "range_box_breakout" if range_box_breakout else None
    else:
        # hybrid priority: squeeze_breakout -> range_box_breakout -> vwap_pullback
        if squeeze_breakout:
            chosen = "squeeze_breakout"
        elif range_box_breakout:
            chosen = "range_box_breakout"
        elif vwap_pullback:
            chosen = "vwap_pullback"

    return VelocityTriggerSnapshot(
        squeeze_active=sq_now,
        squeeze_recent=sq_recent,
        squeeze_breakout=squeeze_breakout,
        vwap_pullback=vwap_pullback,
        range_box_breakout=range_box_breakout,
        active_trigger=chosen,
        bb_width_pct=round(bb_width_pct, 4),
        box_width_atr=round(box_width_atr, 3),
        body_ratio=round(body_ratio, 3),
        close_location=round(close_loc, 3),
        killzone_label=kz_label,
        session_allowed=sess_ok,
    )


class GoldVelocityScalperStrategy:
    """High-Frequency Spot Gold (``XAU/USD``) Velocity & Squeeze Impulse Scalper."""

    code = "gold_velocity_scalper"
    version = 1

    def __init__(self, params: GoldVelocityScalperParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return max(
            self.features_cfg.warmup_bars,
            self.p.bb_period + self.p.squeeze_memory_bars + 2,
            self.p.box_lookback_bars + 3,
        )

    def _effective_hours(self) -> TradingHoursSpec:
        return self.s.trading_hours if self.s.trading_hours is not None else GOLD_HOURS

    def _compute_sl_tp(
        self, price_ref: Decimal, atr_val: float
    ) -> tuple[Decimal, Decimal, Decimal]:
        """Return ``(stop_price, take_profit_price, effective_tp_pct)``."""
        raw_sl = Decimal(str(max(0.01, atr_val))) * Decimal(str(self.p.sl_atr_mult))
        min_sl = Decimal(str(self.p.min_sl_usd))
        max_sl = min(Decimal(str(self.p.max_sl_usd)), price_ref * Decimal("0.025"))
        if min_sl > max_sl:
            min_sl = max_sl
        sl_dist = min(max(raw_sl, min_sl), max_sl)

        tp_from_rr = sl_dist * Decimal(str(self.p.rr_ratio))
        tp_from_atr = Decimal(str(max(0.01, atr_val))) * Decimal(str(self.p.tp_atr_mult))
        tp_dist = max(tp_from_rr, tp_from_atr)
        eff_tp_pct = (tp_dist / price_ref) * HUNDRED if price_ref > 0 else Decimal(0)
        return price_ref - sl_dist, price_ref + tp_dist, eff_tp_pct

    def evaluate_entry(self, ctx: MarketContext) -> EntryDecision:
        p, s = self.p, self.s
        reasons: list[NoTradeReason] = []
        features = ctx.features()
        hours = self._effective_hours()
        session = classify_gold_session(ctx.ts)

        if not ctx.feed_live:
            reasons.append(R.DATA_NOT_LIVE)
        if not hours.is_open(ctx.ts, apply_buffers=False) or session == "weekend_closed":
            reasons.append(R.MARKET_CLOSED)

        if (
            not ctx.candle_complete
            or ctx.best_ask is None
            or ctx.best_bid is None
            or ctx.book_age_seconds is None
            or ctx.book_age_seconds > p.max_book_age_seconds
        ):
            reasons.append(R.DATA_INCOMPLETE)

        vals = (
            ctx.ema_fast,
            ctx.ema_slow,
            ctx.rsi,
            ctx.atr,
            ctx.vwap,
            ctx.momentum,
            ctx.volume_ratio,
        )
        if (
            ctx.bars < self.warmup_bars
            or any(v is None for v in vals)
            or len(ctx.recent_candles) < max(p.bb_period + 2, p.box_lookback_bars + 2)
        ):
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)

        assert ctx.ema_fast is not None and ctx.ema_slow is not None and ctx.rsi is not None
        assert ctx.atr is not None and ctx.vwap is not None and ctx.momentum is not None
        assert ctx.volume_ratio is not None

        snap = _evaluate_velocity_triggers(
            ctx.recent_candles,
            ema_fast=ctx.ema_fast,
            ema_slow=ctx.ema_slow,
            vwap=ctx.vwap,
            atr=ctx.atr,
            rsi=ctx.rsi,
            momentum=ctx.momentum,
            volume_ratio=ctx.volume_ratio,
            ts=ctx.ts,
            params=p,
        )
        features.update(
            {
                "vel_mode": p.scalp_mode,
                "vel_killzone": snap.killzone_label,
                "vel_squeeze_active": snap.squeeze_active,
                "vel_squeeze_recent": snap.squeeze_recent,
                "vel_trigger": snap.active_trigger,
                "vel_bb_width_pct": snap.bb_width_pct,
                "vel_box_width_atr": snap.box_width_atr,
                "vel_body_ratio": snap.body_ratio,
                "vel_close_location": snap.close_location,
            }
        )

        if not snap.session_allowed and R.MARKET_CLOSED not in reasons:
            reasons.append(R.MARKET_CLOSED)

        close = float(ctx.close)
        if ctx.ema_fast <= ctx.ema_slow:
            reasons.append(R.TREND_NOT_UP)
        elif p.ema_trend > 0 and ctx.ema_trend is not None and close < ctx.ema_trend * 0.9985:
            reasons.append(R.TREND_NOT_UP)
        elif (
            p.require_rising_slow_ema
            and ctx.ema_slow_slope is not None
            and ctx.ema_slow_slope < -1e-6
        ):
            reasons.append(R.TREND_NOT_UP)

        if close <= ctx.vwap:
            reasons.append(R.BELOW_VWAP)
        if not (p.rsi_entry_min <= ctx.rsi <= p.rsi_entry_max):
            reasons.append(R.RSI_OUT_OF_RANGE)

        if snap.active_trigger is None:
            if ctx.volume_ratio < p.min_volume_ratio:
                reasons.append(R.VOLUME_WEAK)
            else:
                reasons.append(R.MOMENTUM_WEAK)

        if ctx.spread_bps is None or ctx.spread_bps > s.max_spread_bps:
            reasons.append(R.SPREAD_TOO_WIDE)

        atr_pct = ctx.atr_pct
        if atr_pct is None or atr_pct < p.min_atr_pct:
            reasons.append(R.VOLATILITY_TOO_LOW)
        elif atr_pct > p.max_atr_pct:
            reasons.append(R.VOLATILITY_TOO_HIGH)

        entry_liq = Liquidity.MAKER if p.entry_liquidity == "maker" else Liquidity.TAKER
        spread_used = Decimal(0) if entry_liq is Liquidity.MAKER else (ctx.spread_bps or Decimal(0))
        rt_cost = round_trip_cost(
            s.fees,
            spread_bps=spread_used,
            slippage_bps=s.expected_slippage_bps,
            entry=entry_liq,
            exit_=Liquidity.TAKER,
        )
        expected_cost_pct = rt_cost.total * HUNDRED
        ref_px = (
            ctx.best_bid
            if (entry_liq is Liquidity.MAKER and ctx.best_bid is not None)
            else (ctx.best_ask if ctx.best_ask is not None else ctx.close)
        )
        stop_px, tp_px, eff_tp_pct = self._compute_sl_tp(ref_px, ctx.atr)
        features["expected_cost_pct"] = str(expected_cost_pct)
        features["tp_pct_effective"] = str(eff_tp_pct)

        if eff_tp_pct < expected_cost_pct * Decimal(str(p.min_edge_multiple)):
            reasons.append(R.EDGE_BELOW_COSTS)

        if reasons or snap.active_trigger is None or ctx.best_ask is None or ctx.best_bid is None:
            return EntryDecision(None, tuple(reasons), features)

        return EntryDecision(
            EntrySignal(
                symbol=ctx.symbol,
                side=Side.BUY,
                price_ref=ref_px,
                stop_price=stop_px,
                take_profit_price=tp_px,
                reasons=(
                    f"gold_velocity_{snap.active_trigger}",
                    f"kz_{snap.killzone_label}",
                    "atr_dollar_bounded_sl",
                    "cost_viable",
                ),
                features=features,
                expected_cost_pct=expected_cost_pct,
            ),
            (),
            features,
        )

    def evaluate_exit(
        self, ctx: MarketContext | None, position: PositionView, bid: Decimal, now: datetime
    ) -> ExitSignal | None:
        # 1. Hard initial stop-loss and take-profit
        if bid <= position.stop_price:
            return ExitSignal(
                position.symbol,
                ExitReason.STOP_LOSS,
                bid,
                f"bid {bid} <= stop {position.stop_price}",
            )
        if bid >= position.take_profit_price:
            return ExitSignal(
                position.symbol,
                ExitReason.TAKE_PROFIT,
                bid,
                f"bid {bid} >= tp {position.take_profit_price}",
            )
        if self.s.max_hold is not None and now - position.opened_at >= self.s.max_hold:
            return ExitSignal(position.symbol, ExitReason.TIMEOUT, bid, "max hold time reached")

        entry_px = position.entry_price
        init_risk = entry_px - position.stop_price
        if init_risk > Decimal(0):
            opened_utc = (
                position.opened_at.astimezone(UTC)
                if position.opened_at.tzinfo
                else position.opened_at.replace(tzinfo=UTC)
            )
            peak_px = max(bid, entry_px)
            if ctx is not None and ctx.recent_candles:
                for bar in ctx.recent_candles:
                    b_close_ts = getattr(bar, "close_time", None) or getattr(bar, "open_time", None)
                    if isinstance(b_close_ts, datetime):
                        b_utc = (
                            b_close_ts.astimezone(UTC)
                            if b_close_ts.tzinfo
                            else b_close_ts.replace(tzinfo=UTC)
                        )
                        if b_utc >= opened_utc:
                            b_high = Decimal(str(bar.high))
                            if b_high > peak_px:
                                peak_px = b_high

            # 2. Velocity Chandelier Trailing Stop once peak gain >= trail_activate_r
            if self.p.use_velocity_trail:
                trail_trigger = entry_px + init_risk * Decimal(str(self.p.trail_activate_r))
                if peak_px >= trail_trigger:
                    atr_dec = (
                        Decimal(str(ctx.atr))
                        if (ctx is not None and ctx.atr is not None and ctx.atr > 0)
                        else init_risk
                    )
                    trail_dist = atr_dec * Decimal(str(self.p.trail_atr_mult))
                    trail_stop = max(
                        entry_px + init_risk * Decimal(str(self.p.breakeven_offset_r)),
                        peak_px - trail_dist,
                    )
                    if bid <= trail_stop:
                        return ExitSignal(
                            position.symbol,
                            ExitReason.SIGNAL,
                            bid,
                            f"velocity chandelier trail locked profit at {bid} "
                            f"(peak {peak_px}, trail {trail_stop})",
                        )

            # 3. Fast Breakeven + Fee Shield once peak gain >= breakeven_trigger_r
            if self.p.use_breakeven:
                be_trigger = entry_px + init_risk * Decimal(str(self.p.breakeven_trigger_r))
                if peak_px >= be_trigger:
                    be_stop = entry_px + init_risk * Decimal(str(self.p.breakeven_offset_r))
                    if bid <= be_stop:
                        return ExitSignal(
                            position.symbol,
                            ExitReason.STOP_LOSS,
                            bid,
                            f"velocity breakeven shield hit at {bid} (be_stop {be_stop})",
                        )

        # 4. Momentum snap reversal guard
        if (
            ctx is not None
            and ctx.ema_fast is not None
            and ctx.ema_slow is not None
            and ctx.rsi is not None
            and ctx.ema_fast < ctx.ema_slow
            and float(ctx.close) < ctx.ema_fast
            and ctx.rsi <= self.p.rsi_exit_below
        ):
            return ExitSignal(
                position.symbol,
                ExitReason.SIGNAL,
                bid,
                f"gold velocity momentum reversed (RSI {ctx.rsi:.1f} <= {self.p.rsi_exit_below})",
            )

        return None
