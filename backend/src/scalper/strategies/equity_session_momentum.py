"""``equity_session_momentum`` v1 - U.S. Equities intraday VWAP & session momentum strategy.

Designed specifically for regular-session U.S. equities (``SPY/USD``, ``QQQ/USD``, ``NVDA/USD``,
``AAPL/USD``) on ``VenueCategory.SECURITIES_BROKER`` venues (Alpaca Markets):
* Strictly enforces U.S. equity regular-session hours (``09:30-16:00 America/New_York`` Mon-Fri)
  including opening/closing auction volatility buffers (default ``09:35-15:55 ET``) and blocks new
  entries inside the end-of-day flatten window.
* Combines intraday rolling VWAP alignment, EMA9/EMA21 uptrend structure, RSI momentum confirmation,
  volume participation surge, Reg-NMS NBBO spread & ATR regime bounds, and net-after-cost viability.
* Automatically flattens open intraday equity positions ``flatten_before_close_minutes`` before the
  ``16:00 ET`` closing bell so bots never carry unapproved overnight gap risk.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from scalper.accounting.fees import Liquidity, round_trip_cost
from scalper.domain.enums import ExitReason, Side
from scalper.instruments.models import TradingHoursSpec, _hhmm_to_minutes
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
DEFAULT_US_EQUITY_HOURS = TradingHoursSpec.us_equities_regular(
    open_buffer_minutes=5, close_buffer_minutes=5
)


def _within_eod_flatten_window(
    ts: datetime,
    hours: TradingHoursSpec,
    flatten_before_close_minutes: int,
) -> bool:
    """Return True when ``ts`` is at/after the pre-close flatten cutoff or outside regular hours."""
    if hours.is_24_7 or flatten_before_close_minutes <= 0:
        return False
    if not hours.is_open(ts, apply_buffers=False):
        return True
    tz = ZoneInfo(hours.timezone)
    local_dt = ts.astimezone(tz)
    minute_of_day = local_dt.hour * 60 + local_dt.minute
    weekday = local_dt.weekday()
    for win in hours.sessions:
        if weekday not in win.days_of_week:
            continue
        start_m = _hhmm_to_minutes(win.open_hhmm)
        end_m = 24 * 60 if win.close_hhmm == "24:00" else _hhmm_to_minutes(win.close_hhmm)
        if (
            start_m <= minute_of_day < end_m
            and minute_of_day >= end_m - flatten_before_close_minutes
        ):
            return True
    return False


class EquitySessionMomentumParams(BaseModel):
    """Validated parameters for U.S. equity regular-session momentum trading."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ema_fast: int = Field(9, ge=2, le=50)
    ema_slow: int = Field(21, ge=4, le=200)
    rsi_period: int = Field(14, ge=2, le=50)
    rsi_entry_min: float = Field(52.0, ge=0, le=100)
    rsi_entry_max: float = Field(74.0, ge=0, le=100)
    rsi_exit_below: float = Field(45.0, ge=10, le=80)
    atr_period: int = Field(14, ge=2, le=100)
    min_atr_pct: float = Field(0.0003, ge=0, le=0.05)
    max_atr_pct: float = Field(0.015, gt=0, le=0.20)
    vwap_window: int = Field(30, ge=5, le=390)
    momentum_lookback: int = Field(5, ge=1, le=120)
    min_momentum: float = Field(0.0005, ge=0.0, le=0.05)
    volume_lookback: int = Field(20, ge=2, le=390)
    min_volume_ratio: float = Field(1.10, ge=0, le=20)
    min_book_imbalance: float = Field(-0.25, ge=-1, le=1)
    max_book_age_seconds: float = Field(10.0, gt=0, le=60)
    min_edge_multiple: float = Field(1.5, ge=1.0, le=10)
    flatten_before_close_minutes: int = Field(10, ge=0, le=60)
    entry_liquidity: Literal["taker", "maker"] = "taker"
    maker_entry_ttl_bars: int = Field(2, ge=1, le=20)

    @model_validator(mode="after")
    def _validate_bounds(self) -> EquitySessionMomentumParams:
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


class EquitySessionMomentumStrategy:
    code = "equity_session_momentum"
    version = 1

    def __init__(self, params: EquitySessionMomentumParams, settings: TradeSettings) -> None:
        self.p = params
        self.s = settings
        self.features_cfg = params.feature_config()

    @property
    def warmup_bars(self) -> int:
        return self.features_cfg.warmup_bars

    def _effective_hours(self) -> TradingHoursSpec:
        return self.s.trading_hours if self.s.trading_hours is not None else DEFAULT_US_EQUITY_HOURS

    def evaluate_entry(self, ctx: MarketContext) -> EntryDecision:
        p, s = self.p, self.s
        reasons: list[NoTradeReason] = []
        features = ctx.features()
        hours = self._effective_hours()

        if not ctx.feed_live:
            reasons.append(R.DATA_NOT_LIVE)
        if not hours.is_open(ctx.ts, apply_buffers=True) or _within_eod_flatten_window(
            ctx.ts, hours, p.flatten_before_close_minutes
        ):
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
        if ctx.imbalance is not None and float(ctx.imbalance) < p.min_book_imbalance:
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
                    "us_equity_regular_session",
                    "vwap_momentum_breakout",
                    "volume_confirmation",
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
        hours = self._effective_hours()
        if _within_eod_flatten_window(now, hours, self.p.flatten_before_close_minutes):
            mins = self.p.flatten_before_close_minutes
            return ExitSignal(
                position.symbol,
                ExitReason.TIMEOUT,
                bid,
                f"eod_session_flatten ({mins}m before 16:00 ET close)",
            )
        if self.s.max_hold is not None and now - position.opened_at >= self.s.max_hold:
            return ExitSignal(position.symbol, ExitReason.TIMEOUT, bid, "max hold time reached")
        if ctx is not None:
            if (
                ctx.ema_fast is not None
                and ctx.ema_slow is not None
                and ctx.ema_fast < ctx.ema_slow
            ):
                return ExitSignal(
                    position.symbol, ExitReason.SIGNAL, bid, "intraday EMA trend broken"
                )
            if ctx.rsi is not None and ctx.rsi <= self.p.rsi_exit_below:
                return ExitSignal(
                    position.symbol,
                    ExitReason.SIGNAL,
                    bid,
                    f"RSI session momentum faded ({ctx.rsi:.1f})",
                )
        return None
