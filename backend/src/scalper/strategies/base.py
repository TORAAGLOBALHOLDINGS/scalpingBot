"""Strategy contract: inputs (MarketContext, PositionView) and outputs (decisions)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from scalper.domain.enums import ExitReason, Side


class NoTradeReason(StrEnum):
    DATA_NOT_LIVE = "DATA_NOT_LIVE"
    DATA_INCOMPLETE = "DATA_INCOMPLETE"  # last candle partial / book missing or stale
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    SPREAD_TOO_WIDE = "SPREAD_TOO_WIDE"
    VOLATILITY_TOO_LOW = "VOLATILITY_TOO_LOW"
    VOLATILITY_TOO_HIGH = "VOLATILITY_TOO_HIGH"
    TREND_NOT_UP = "TREND_NOT_UP"
    PRICE_BELOW_FAST_EMA = "PRICE_BELOW_FAST_EMA"
    BELOW_VWAP = "BELOW_VWAP"
    RSI_OUT_OF_RANGE = "RSI_OUT_OF_RANGE"
    MOMENTUM_WEAK = "MOMENTUM_WEAK"
    VOLUME_WEAK = "VOLUME_WEAK"
    BOOK_IMBALANCE_WEAK = "BOOK_IMBALANCE_WEAK"
    EDGE_BELOW_COSTS = "EDGE_BELOW_COSTS"  # take-profit cannot cover fees + spread + slippage
    MARKET_CLOSED = "MARKET_CLOSED"  # outside instrument trading schedule / session window
    POSITION_OPEN = "POSITION_OPEN"


@dataclass(frozen=True, slots=True)
class MarketContext:
    """Everything a strategy may look at. Built only from data available at ``ts``."""

    symbol: str
    ts: datetime  # close time of the last closed candle (no look-ahead beyond this)
    bars: int
    close: Decimal
    candle_complete: bool
    feed_live: bool
    ema_fast: float | None
    ema_slow: float | None
    rsi: float | None
    atr: float | None
    vwap: float | None
    momentum: float | None
    volume_ratio: float | None
    best_bid: Decimal | None
    best_ask: Decimal | None
    spread_bps: Decimal | None
    imbalance: Decimal | None
    book_age_seconds: float | None
    ema_trend: float | None = None
    ema_slow_slope: float | None = None
    recent_candles: tuple[Any, ...] = ()

    @property
    def atr_pct(self) -> float | None:
        return self.atr / float(self.close) if self.atr is not None and self.close > 0 else None

    def features(self) -> dict[str, Any]:
        """JSON-safe snapshot persisted with every signal (strategy_signals.features_snapshot)."""

        def f(v: Any) -> Any:
            return str(v) if isinstance(v, Decimal) else v

        base = {k: f(getattr(self, k)) for k in (
            "close", "ema_fast", "ema_slow", "rsi", "atr", "vwap", "momentum", "volume_ratio",
            "best_bid", "best_ask", "spread_bps", "imbalance", "book_age_seconds", "bars",
            "candle_complete", "feed_live",
        )} | {"atr_pct": self.atr_pct, "ts": self.ts.isoformat()}  # fmt: skip
        if self.ema_trend is not None:
            base["ema_trend"] = self.ema_trend
        if self.ema_slow_slope is not None:
            base["ema_slow_slope"] = self.ema_slow_slope
        return base


@dataclass(frozen=True, slots=True)
class PositionView:
    symbol: str
    quantity: Decimal
    entry_price: Decimal
    opened_at: datetime
    stop_price: Decimal
    take_profit_price: Decimal


@dataclass(frozen=True, slots=True)
class EntrySignal:
    symbol: str
    side: Side
    price_ref: Decimal  # price the decision was made against (best ask for a buy)
    stop_price: Decimal
    take_profit_price: Decimal
    reasons: tuple[str, ...]
    features: dict[str, Any]
    expected_cost_pct: Decimal  # round-trip cost estimate used in the edge check


@dataclass(frozen=True, slots=True)
class ExitSignal:
    symbol: str
    reason: ExitReason
    price_ref: Decimal
    detail: str


@dataclass(frozen=True, slots=True)
class EntryDecision:
    signal: EntrySignal | None
    no_trade: tuple[NoTradeReason, ...] = field(default=())
    features: dict[str, Any] = field(default_factory=dict)

    @property
    def is_entry(self) -> bool:
        return self.signal is not None


class Strategy(Protocol):
    code: str
    version: int

    @property
    def warmup_bars(self) -> int: ...
    def evaluate_entry(self, ctx: MarketContext) -> EntryDecision: ...
    def evaluate_exit(
        self, ctx: MarketContext | None, position: PositionView, bid: Decimal, now: datetime
    ) -> ExitSignal | None: ...
