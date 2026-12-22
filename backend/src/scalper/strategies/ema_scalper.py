"""``ema_scalper`` v1 — long-only BTC spot scalper.

Entry (ALL must hold; every failing condition is reported as a no-trade reason):
  * data: feed live, last candle complete, book present and fresh, warm-up done
  * trend: EMA fast > EMA slow, close > EMA fast, close > rolling VWAP
  * momentum: rate of change over N bars >= threshold; RSI inside [min, max]
  * participation: volume ratio >= threshold
  * microstructure: spread <= max, order-book imbalance >= threshold
  * regime: ATR% inside [min, max] (too quiet cannot pay costs; too wild = unpredictable)
  * economics: take-profit >= min_edge_multiple x expected round-trip cost
    (fees on both legs + spread + slippage). With Coinbase entry-tier fees this blocks
    most configurations; that is intended, not a bug.

Exit (first match wins, checked in this order): stop-loss, take-profit, max hold time,
trend reversal (EMA fast < slow), RSI exhaustion.

Not every market move is tradable: when in doubt the strategy does nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from scalper.instruments.models import TradingHoursSpec

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scalper.accounting.fees import FeeModel, Liquidity, round_trip_cost
from scalper.domain.enums import ExitReason, Side
from scalper.strategies.base import (
    EntryDecision,
    EntrySignal,
    ExitSignal,
    MarketContext,
    NoTradeReason,
    PositionView,
)
from scalper.strategies.features import FeatureConfig

R = NoTradeReason


class EmaScalperParams(BaseModel):
    """User-configurable parameters (validated; no arbitrary code)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ema_fast: int = Field(9, ge=2, le=50)
    ema_slow: int = Field(21, ge=3, le=200)
    rsi_period: int = Field(14, ge=2, le=50)
    rsi_entry_min: float = Field(50, ge=0, le=100)
    rsi_entry_max: float = Field(70, ge=0, le=100)
    rsi_exit_above: float = Field(78, ge=50, le=100)
    atr_period: int = Field(14, ge=2, le=100)
    min_atr_pct: float = Field(0.0004, ge=0, le=0.05)
    max_atr_pct: float = Field(0.01, gt=0, le=0.2)
    vwap_window: int = Field(60, ge=5, le=1440)
    momentum_lookback: int = Field(5, ge=1, le=120)
    min_momentum: float = Field(0.0, ge=-0.05, le=0.05)
    volume_lookback: int = Field(20, ge=2, le=500)
    min_volume_ratio: float = Field(1.0, ge=0, le=20)
    min_book_imbalance: float = Field(-0.2, ge=-1, le=1)
    max_book_age_seconds: float = Field(5.0, gt=0, le=60)
    min_edge_multiple: float = Field(1.5, ge=1.0, le=10)
    entry_liquidity: Literal["taker", "maker"] = "taker"
    maker_entry_ttl_bars: int = Field(1, ge=1, le=20)
    stop_mode: Literal["pct", "atr"] = "pct"
    tp_atr_mult: float = Field(2.0, gt=0, le=20)
    sl_atr_mult: float = Field(1.5, gt=0, le=20)
    ema_trend: int = Field(0, ge=0, le=300)
    require_rising_slow_ema: bool = False
    breakeven_trigger_pct: float = Field(0.0, ge=0.0, le=10.0)
    breakeven_offset_pct: float = Field(0.08, ge=0.0, le=5.0)

    @model_validator(mode="after")
    def _consistent(self) -> EmaScalperParams:
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        if self.rsi_entry_min >= self.rsi_entry_max:
            raise ValueError("rsi_entry_min must be below rsi_entry_max")
        if self.min_atr_pct >= self.max_atr_pct:
            raise ValueError("min_atr_pct must be below max_atr_pct")
        return self

    def feature_config(self) -> FeatureConfig:
        return FeatureConfig(
            ema_fast=self.ema_fast, ema_slow=self.ema_slow, rsi_period=self.rsi_period,
            atr_period=self.atr_period, vwap_window=self.vwap_window,
            momentum_lookback=self.momentum_lookback, volume_lookback=self.volume_lookback,
            ema_trend=self.ema_trend,
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class TradeSettings:
    """Per-bot settings that come from the bot configuration & instrument metadata."""

    take_profit_pct: Decimal  # percent, e.g. Decimal("0.6") = 0.6 %
    stop_loss_pct: Decimal
    max_spread_bps: Decimal
    expected_slippage_bps: Decimal
    fees: FeeModel
    max_hold: timedelta | None = None
    trading_hours: TradingHoursSpec | None = None


class EmaScalper:
    code = "ema_scalper"
    version = 1

    def __init__(self, params: EmaScalperParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return self.features_cfg.warmup_bars

    # ----------------------------------------------------------------- entry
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
            reasons.append(R.DATA_INCOMPLETE)  # fmt: skip
        values = (ctx.ema_fast, ctx.ema_slow, ctx.rsi, ctx.atr, ctx.vwap, ctx.momentum,
                  ctx.volume_ratio)  # fmt: skip
        if ctx.bars < self.warmup_bars or any(v is None for v in values):
            reasons.append(R.INSUFFICIENT_HISTORY)
            return EntryDecision(None, tuple(reasons), features)
        assert ctx.ema_fast is not None and ctx.ema_slow is not None and ctx.rsi is not None
        assert ctx.atr is not None and ctx.vwap is not None and ctx.momentum is not None
        assert ctx.volume_ratio is not None

        close = float(ctx.close)
        if ctx.spread_bps is not None and ctx.spread_bps > s.max_spread_bps:
            reasons.append(R.SPREAD_TOO_WIDE)
        atr_pct = ctx.atr_pct or 0.0
        if atr_pct < p.min_atr_pct:
            reasons.append(R.VOLATILITY_TOO_LOW)
        elif atr_pct > p.max_atr_pct:
            reasons.append(R.VOLATILITY_TOO_HIGH)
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
        if ctx.momentum < p.min_momentum or (ctx.momentum <= 0 and p.min_momentum == 0):
            reasons.append(R.MOMENTUM_WEAK)
        if ctx.volume_ratio < p.min_volume_ratio:
            reasons.append(R.VOLUME_WEAK)
        if ctx.imbalance is not None and float(ctx.imbalance) < p.min_book_imbalance:
            reasons.append(R.BOOK_IMBALANCE_WEAK)

        # Economics: can the take-profit pay for the round trip with a safety margin?
        spread = ctx.spread_bps if ctx.spread_bps is not None else s.max_spread_bps
        entry_liq = Liquidity.MAKER if p.entry_liquidity == "maker" else Liquidity.TAKER
        cost = round_trip_cost(s.fees, spread_bps=spread, slippage_bps=s.expected_slippage_bps,
                               entry=entry_liq, exit_=Liquidity.TAKER).total  # fmt: skip
        ref = ctx.best_ask if ctx.best_ask is not None else ctx.close
        stop, tp = self._levels(ref, ctx.atr)
        tp_frac = (tp - ref) / ref
        features["expected_cost_pct"] = str(cost * 100)
        features["tp_pct_effective"] = str(tp_frac * 100)
        if tp_frac < cost * Decimal(str(p.min_edge_multiple)):
            reasons.append(R.EDGE_BELOW_COSTS)

        if reasons:
            return EntryDecision(None, tuple(reasons), features)
        signal = EntrySignal(
            symbol=ctx.symbol, side=Side.BUY, price_ref=ref, stop_price=stop,
            take_profit_price=tp, reasons=("TREND_UP", "ABOVE_VWAP", "MOMENTUM", "VOLUME"),
            features=features, expected_cost_pct=cost * 100,
        )  # fmt: skip
        return EntryDecision(signal, (), features)

    def _levels(self, ref: Decimal, atr: float) -> tuple[Decimal, Decimal]:
        if self.p.stop_mode == "atr":
            a = Decimal(str(atr))
            return (ref - a * Decimal(str(self.p.sl_atr_mult)),
                    ref + a * Decimal(str(self.p.tp_atr_mult)))  # fmt: skip
        hundred = Decimal(100)
        return (ref * (1 - self.s.stop_loss_pct / hundred),
                ref * (1 + self.s.take_profit_pct / hundred))  # fmt: skip

    # ------------------------------------------------------------------ exit
    def evaluate_exit(
        self, ctx: MarketContext | None, position: PositionView, bid: Decimal, now: datetime
    ) -> ExitSignal | None:
        sym = position.symbol
        if bid <= position.stop_price:
            return ExitSignal(
                sym, ExitReason.STOP_LOSS, bid, f"bid {bid} <= stop {position.stop_price}"
            )
        if bid >= position.take_profit_price:
            return ExitSignal(sym, ExitReason.TAKE_PROFIT, bid,
                              f"bid {bid} >= target {position.take_profit_price}")  # fmt: skip
        if self.s.max_hold is not None and now - position.opened_at >= self.s.max_hold:
            return ExitSignal(sym, ExitReason.TIMEOUT, bid, f"held >= {self.s.max_hold}")
        if ctx is not None and ctx.candle_complete and ctx.ema_fast is not None \
                and ctx.ema_slow is not None and ctx.ts > position.opened_at:  # fmt: skip
            if ctx.ema_fast < ctx.ema_slow:
                return ExitSignal(sym, ExitReason.SIGNAL, bid, "trend reversal (EMA fast < slow)")
            if ctx.rsi is not None and ctx.rsi >= self.p.rsi_exit_above:
                return ExitSignal(sym, ExitReason.SIGNAL, bid, f"RSI {ctx.rsi:.1f} exhaustion")
        return None
