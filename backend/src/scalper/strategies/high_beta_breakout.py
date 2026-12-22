"""``high_beta_breakout`` v1 — aggressive high-beta volatility-expansion & asymmetric R:R scalper.

Designed for high-volatility crypto spot instruments (primarily ``SOL/USD`` and ``ETH/USD``)
on small compounding allocations:
  * Fast impulse entry: 5/18 EMA expansion above 30-bar rolling VWAP, 3-bar momentum surge,
    volume breakout (``volume_ratio >= min_volume_ratio``), bounded high-energy ATR regime,
    and positive/neutral L2 order-book pressure.
  * Asymmetric reward-to-risk: dynamic ATR-floored stop-loss and expansion take-profit
    (default ~3.1:1 R:R) gated by ``min_edge_multiple`` x full round-trip fees + spread + slippage.
  * Profit-protection runner lock: once unrealized gain exceeds ``profit_lock_trigger_pct``
    and short-term momentum turns negative below fast EMA, banks the winning runner rather
    than round-tripping back to stop-loss.

Important risk note: high-frequency compounding amplifies both upside variance and fee/whipsaw
drawdown. Always pair with hard daily-loss, max-drawdown, and loss-streak cooldown limits.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scalper.accounting.fees import Liquidity, round_trip_cost
from scalper.domain.enums import ExitReason, Side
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


class HighBetaBreakoutParams(BaseModel):
    """Validated parameters for high-beta volatility-expansion breakout scalping."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ema_fast: int = Field(5, ge=2, le=30)
    ema_slow: int = Field(18, ge=4, le=120)
    rsi_period: int = Field(14, ge=2, le=50)
    rsi_entry_min: float = Field(55.0, ge=0, le=100)
    rsi_entry_max: float = Field(82.0, ge=0, le=100)
    rsi_exit_below: float = Field(45.0, ge=10, le=80)
    atr_period: int = Field(14, ge=2, le=100)
    min_atr_pct: float = Field(0.0010, ge=0, le=0.05)
    max_atr_pct: float = Field(0.0350, gt=0, le=0.30)
    vwap_window: int = Field(30, ge=5, le=720)
    momentum_lookback: int = Field(3, ge=1, le=60)
    min_momentum: float = Field(0.0015, ge=0.0, le=0.10)
    volume_lookback: int = Field(20, ge=2, le=500)
    min_volume_ratio: float = Field(1.30, ge=0, le=20)
    min_book_imbalance: float = Field(-0.05, ge=-1, le=1)
    max_book_age_seconds: float = Field(5.0, gt=0, le=60)
    min_edge_multiple: float = Field(2.0, ge=1.2, le=10)
    entry_liquidity: Literal["taker", "maker"] = "maker"
    maker_entry_ttl_bars: int = Field(1, ge=1, le=10)
    stop_mode: Literal["atr_floored", "pct"] = "atr_floored"
    sl_atr_mult: float = Field(1.2, gt=0, le=10)
    tp_atr_mult: float = Field(3.8, gt=0, le=25)
    profit_lock_trigger_pct: float = Field(0.65, gt=0.1, le=10.0)
    ema_trend: int = Field(0, ge=0, le=300)
    require_rising_slow_ema: bool = False
    breakeven_trigger_pct: float = Field(0.0, ge=0.0, le=10.0)
    breakeven_offset_pct: float = Field(0.08, ge=0.0, le=5.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> HighBetaBreakoutParams:
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        if self.rsi_entry_min >= self.rsi_entry_max:
            raise ValueError("rsi_entry_min must be below rsi_entry_max")
        if self.min_atr_pct >= self.max_atr_pct:
            raise ValueError("min_atr_pct must be below max_atr_pct")
        if self.tp_atr_mult <= self.sl_atr_mult:
            raise ValueError("tp_atr_mult must exceed sl_atr_mult for positive asymmetry")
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
        )


class HighBetaBreakoutStrategy:
    code = "high_beta_breakout"
    version = 1

    def __init__(self, params: HighBetaBreakoutParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return self.features_cfg.warmup_bars

    def _compute_levels(
        self, price_ref: Decimal, atr_val: float
    ) -> tuple[Decimal, Decimal, Decimal]:
        """Return ``(stop_price, take_profit_price, effective_tp_pct)``."""
        pct_sl_dist = price_ref * (self.s.stop_loss_pct / HUNDRED)
        pct_tp_dist = price_ref * (self.s.take_profit_pct / HUNDRED)
        if self.p.stop_mode == "atr_floored" and atr_val > 0:
            atr_dec = Decimal(str(atr_val))
            sl_dist = max(pct_sl_dist, atr_dec * Decimal(str(self.p.sl_atr_mult)))
            tp_dist = max(pct_tp_dist, atr_dec * Decimal(str(self.p.tp_atr_mult)))
        else:
            sl_dist = pct_sl_dist
            tp_dist = pct_tp_dist
        # Cap stop distance at 5% of price so flash wicks never create invalid stops
        sl_dist = min(sl_dist, price_ref * Decimal("0.05"))
        eff_tp_pct = (tp_dist / price_ref) * HUNDRED
        return price_ref - sl_dist, price_ref + tp_dist, eff_tp_pct

    def evaluate_entry(self, ctx: MarketContext) -> EntryDecision:
        p, s = self.p, self.s
        reasons: list[NoTradeReason] = []
        features = ctx.features()

        if not ctx.feed_live:
            reasons.append(R.DATA_NOT_LIVE)
        if s.trading_hours is not None and not s.trading_hours.is_open(ctx.ts, apply_buffers=True):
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
        if ctx.bars < self.warmup_bars or any(v is None for v in vals):
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)

        assert ctx.ema_fast is not None and ctx.ema_slow is not None and ctx.rsi is not None
        assert ctx.atr is not None and ctx.vwap is not None and ctx.momentum is not None
        assert ctx.volume_ratio is not None

        close = float(ctx.close)
        if ctx.ema_fast <= ctx.ema_slow:
            reasons.append(R.TREND_NOT_UP)
        elif p.ema_trend > 0 and ctx.ema_trend is not None and close <= ctx.ema_trend:
            reasons.append(R.TREND_NOT_UP)
        elif (
            p.require_rising_slow_ema and ctx.ema_slow_slope is not None and ctx.ema_slow_slope < 0
        ):
            reasons.append(R.TREND_NOT_UP)
        if close <= ctx.ema_fast:
            reasons.append(R.PRICE_BELOW_FAST_EMA)
        if close <= ctx.vwap:
            reasons.append(R.BELOW_VWAP)
        if not (p.rsi_entry_min <= ctx.rsi <= p.rsi_entry_max):
            reasons.append(R.RSI_OUT_OF_RANGE)
        if ctx.momentum < p.min_momentum:
            reasons.append(R.MOMENTUM_WEAK)
        if ctx.volume_ratio < p.min_volume_ratio:
            reasons.append(R.VOLUME_WEAK)
        if ctx.spread_bps is None or ctx.spread_bps > s.max_spread_bps:
            reasons.append(R.SPREAD_TOO_WIDE)
        if ctx.imbalance is None or float(ctx.imbalance) < p.min_book_imbalance:
            reasons.append(R.BOOK_IMBALANCE_WEAK)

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

        ref_candidate = (
            ctx.best_bid
            if (entry_liq is Liquidity.MAKER and ctx.best_bid is not None)
            else (ctx.best_ask if ctx.best_ask is not None else ctx.close)
        )
        stop_px, tp_px, eff_tp_pct = self._compute_levels(ref_candidate, ctx.atr)
        features["expected_cost_pct"] = str(expected_cost_pct)
        features["tp_pct_effective"] = str(eff_tp_pct)

        if eff_tp_pct < expected_cost_pct * Decimal(str(p.min_edge_multiple)):
            reasons.append(R.EDGE_BELOW_COSTS)

        if reasons or ctx.best_ask is None or ctx.best_bid is None:
            return EntryDecision(None, tuple(reasons), features)

        return EntryDecision(
            EntrySignal(
                symbol=ctx.symbol,
                side=Side.BUY,
                price_ref=ref_candidate,
                stop_price=stop_px,
                take_profit_price=tp_px,
                reasons=(
                    "high_beta_impulse",
                    "volume_expansion",
                    "asymmetric_rr",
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
        sym = position.symbol
        if bid <= position.stop_price:
            return ExitSignal(
                sym,
                ExitReason.STOP_LOSS,
                bid,
                f"bid {bid} <= stop {position.stop_price}",
            )
        if bid >= position.take_profit_price:
            return ExitSignal(
                sym,
                ExitReason.TAKE_PROFIT,
                bid,
                f"bid {bid} >= asymmetric target {position.take_profit_price}",
            )
        if self.s.max_hold is not None and now - position.opened_at >= self.s.max_hold:
            return ExitSignal(sym, ExitReason.TIMEOUT, bid, "stagnant breakout max hold reached")

        if (
            ctx is not None
            and ctx.candle_complete
            and ctx.ts > position.opened_at
            and position.entry_price > 0
        ):
            gain_pct = float((bid - position.entry_price) / position.entry_price * HUNDRED)
            # Runner profit protection: bank gain > profit_lock_trigger_pct on impulse stall
            if (
                gain_pct >= self.p.profit_lock_trigger_pct
                and ctx.ema_fast is not None
                and ctx.momentum is not None
                and (float(bid) < ctx.ema_fast or ctx.momentum < 0)
            ):
                return ExitSignal(
                    sym,
                    ExitReason.SIGNAL,
                    bid,
                    f"profit lock banked (+{gain_pct:.2f}%) on impulse stall",
                )
            if (
                ctx.ema_fast is not None
                and ctx.ema_slow is not None
                and ctx.ema_fast < ctx.ema_slow
            ):
                return ExitSignal(sym, ExitReason.SIGNAL, bid, "fast/slow EMA trend invalidated")
            if ctx.rsi is not None and ctx.rsi <= self.p.rsi_exit_below:
                return ExitSignal(
                    sym,
                    ExitReason.SIGNAL,
                    bid,
                    f"RSI impulse collapsed ({ctx.rsi:.1f})",
                )
        return None
