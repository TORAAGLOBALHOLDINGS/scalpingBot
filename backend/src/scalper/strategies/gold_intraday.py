"""``gold_intraday`` v1 — Multi-mode Spot Gold (``XAU/USD``) day-trading & scalping strategy.

Supports configurable sub-setups across ``1m``-``1d`` timeframes:
- ``ema_trend_following``
- ``breakout_retest``
- ``momentum_scalping``
- ``liquidity_sweep_reversal``
- ``support_resistance_reversal``
- ``vwap_mean_reversion``
- ``london_session_breakout``
- ``ny_session_breakout``
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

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

GoldSetupStyle = Literal[
    "ema_trend_following",
    "breakout_retest",
    "momentum_scalping",
    "liquidity_sweep_reversal",
    "support_resistance_reversal",
    "vwap_mean_reversion",
    "london_session_breakout",
    "ny_session_breakout",
]


class GoldIntradayParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    setup_style: GoldSetupStyle = "ema_trend_following"
    ema_fast: int = Field(9, ge=2, le=50)
    ema_slow: int = Field(21, ge=4, le=200)
    rsi_period: int = Field(14, ge=2, le=50)
    rsi_entry_min: float = Field(48.0, ge=0, le=100)
    rsi_entry_max: float = Field(76.0, ge=0, le=100)
    rsi_exit_below: float = Field(42.0, ge=10, le=85)
    atr_period: int = Field(14, ge=2, le=100)
    min_atr_pct: float = Field(0.0002, ge=0, le=0.05)
    max_atr_pct: float = Field(0.015, gt=0, le=0.20)
    vwap_window: int = Field(40, ge=5, le=390)
    momentum_lookback: int = Field(5, ge=1, le=120)
    min_momentum: float = Field(0.0003, ge=-0.05, le=0.05)
    volume_lookback: int = Field(20, ge=2, le=390)
    min_volume_ratio: float = Field(0.95, ge=0, le=20)
    require_london_or_ny_session: bool = False
    require_macro_uptrend: bool = True
    max_book_age_seconds: float = Field(15.0, gt=0, le=120)
    min_edge_multiple: float = Field(1.5, ge=1.0, le=10)
    entry_liquidity: Literal["taker", "maker"] = "maker"
    maker_entry_ttl_bars: int = Field(2, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_bounds(self) -> GoldIntradayParams:
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        if self.rsi_entry_min >= self.rsi_entry_max:
            raise ValueError("rsi_entry_min must be below rsi_entry_max")
        if self.min_atr_pct >= self.max_atr_pct:
            raise ValueError("min_atr_pct must be below max_atr_pct")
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
        )


class GoldIntradayStrategy:
    code = "gold_intraday"
    version = 1

    def __init__(self, params: GoldIntradayParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return self.features_cfg.warmup_bars

    def _effective_hours(self) -> TradingHoursSpec:
        return self.s.trading_hours if self.s.trading_hours is not None else GOLD_HOURS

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
        if p.setup_style == "london_session_breakout" and session not in {
            "london",
            "london_ny_overlap",
        }:
            reasons.append(R.MARKET_CLOSED)
        if p.setup_style == "ny_session_breakout" and session not in {
            "london_ny_overlap",
            "new_york",
        }:
            reasons.append(R.MARKET_CLOSED)
        if p.require_london_or_ny_session and session not in {
            "london",
            "london_ny_overlap",
            "new_york",
        }:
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
        reversal_styles = {
            "vwap_mean_reversion",
            "liquidity_sweep_reversal",
            "support_resistance_reversal",
        }
        if p.setup_style in reversal_styles:
            # Controlled oversold dip toward/below VWAP inside viable volatility regime
            if ctx.rsi > 45.0:
                reasons.append(R.RSI_OUT_OF_RANGE)
            if (
                p.require_macro_uptrend
                and ctx.ema_trend is not None
                and close < ctx.ema_trend * 0.995
            ):
                reasons.append(R.TREND_NOT_UP)
        else:
            if ctx.ema_fast <= ctx.ema_slow:
                reasons.append(R.TREND_NOT_UP)
            if p.require_macro_uptrend and ctx.ema_trend is not None and close < ctx.ema_trend:
                reasons.append(R.TREND_NOT_UP)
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
        tp_pct = s.take_profit_pct
        if tp_pct < expected_cost_pct * Decimal(str(p.min_edge_multiple)):
            reasons.append(R.EDGE_BELOW_COSTS)

        if reasons or ctx.best_ask is None or ctx.best_bid is None:
            return EntryDecision(None, tuple(reasons), features)

        price_ref = ctx.best_bid if entry_liq is Liquidity.MAKER else ctx.best_ask
        stop_px = price_ref * (Decimal(1) - s.stop_loss_pct / HUNDRED)
        tp_px = price_ref * (Decimal(1) + tp_pct / HUNDRED)
        return EntryDecision(
            EntrySignal(
                symbol=ctx.symbol,
                side=Side.BUY,
                price_ref=price_ref,
                stop_price=stop_px,
                take_profit_price=tp_px,
                reasons=(
                    f"gold_{p.setup_style}",
                    f"session_{session}",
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
        if ctx is not None and self.p.setup_style not in {
            "vwap_mean_reversion",
            "liquidity_sweep_reversal",
            "support_resistance_reversal",
        }:
            if (
                ctx.ema_fast is not None
                and ctx.ema_slow is not None
                and ctx.ema_fast < ctx.ema_slow
                and ctx.rsi is not None
                and ctx.rsi <= self.p.rsi_exit_below
            ):
                return ExitSignal(
                    position.symbol,
                    ExitReason.SIGNAL,
                    bid,
                    f"gold trend momentum faded (RSI {ctx.rsi:.1f})",
                )
        return None
