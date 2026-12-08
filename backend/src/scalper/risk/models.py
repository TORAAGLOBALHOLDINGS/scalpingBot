"""Risk inputs: limits (from bot config), account state, market state, order intent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from scalper.domain.enums import OrderType, Side
from scalper.exchanges.base import ProductRules
from scalper.marketdata.orderbook import BookTop

if TYPE_CHECKING:
    from scalper.instruments.models import Instrument


@dataclass(frozen=True, slots=True)
class RiskLimits:
    capital_per_trade_pct: Decimal  # percent of equity per trade
    max_position_quote: Decimal
    max_open_positions: int
    max_daily_loss_quote: Decimal
    max_drawdown_pct: Decimal
    max_spread_bps: Decimal
    max_slippage_bps: Decimal
    min_ai_confidence: Decimal
    use_ai_filter: bool
    max_trades_per_day: int
    loss_streak_cooldown_n: int
    cooldown: timedelta
    max_book_age_seconds: float = 5.0

    @classmethod
    def from_bot_config(cls, cfg: Any) -> RiskLimits:
        return cls(
            capital_per_trade_pct=cfg.capital_per_trade_pct,
            max_position_quote=cfg.max_position_quote,
            max_open_positions=cfg.max_open_positions,
            max_daily_loss_quote=cfg.max_daily_loss_quote,
            max_drawdown_pct=cfg.max_drawdown_pct,
            max_spread_bps=cfg.max_spread_bps,
            max_slippage_bps=cfg.max_slippage_bps,
            min_ai_confidence=cfg.min_ai_confidence,
            use_ai_filter=cfg.use_ai_filter,
            max_trades_per_day=cfg.max_trades_per_day,
            loss_streak_cooldown_n=cfg.loss_streak_cooldown_n,
            cooldown=timedelta(minutes=cfg.cooldown_minutes),
        )


@dataclass(frozen=True, slots=True)
class AccountState:
    """Balances come from the exchange (live/sandbox) or the paper session; ledger stats
    (P&L, trade counts, streaks) from the local trade ledger."""

    available_quote: Decimal
    available_base: Decimal
    equity_quote: Decimal
    peak_equity_quote: Decimal
    open_positions: int
    exposure_quote: Decimal
    realized_pnl_today: Decimal
    unrealized_pnl: Decimal
    trades_today: int
    consecutive_losses: int
    last_loss_at: datetime | None
    unresolved_orders: int  # orders in UNKNOWN / PENDING_SUBMIT / SUBMITTED


@dataclass(frozen=True, slots=True)
class MarketState:
    feed_live: bool
    book: BookTop | None
    asks: list[tuple[Decimal, Decimal]]  # best first; used to estimate slippage
    bids: list[tuple[Decimal, Decimal]]
    rules: ProductRules
    now: datetime
    instrument: Instrument | None = None
    atr_pct: Decimal | None = None
    swap_bps_per_day: Decimal | None = None
    option_delta: Decimal | None = None
    option_theta: Decimal | None = None
    underlying_price: Decimal | None = None


class IntentPurpose(StrEnum):
    ENTRY = "entry"  # increases exposure
    EXIT = "exit"  # reduce-only


@dataclass(frozen=True, slots=True)
class OrderIntent:
    purpose: IntentPurpose
    side: Side
    quantity: Decimal
    price_ref: Decimal
    order_type: OrderType = OrderType.MARKET
    post_only: bool = False
    signal_present: bool = True
    ai_probability: Decimal | None = None
    ai_model_available: bool = False
    contract_multiplier: Decimal = Decimal("1")
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price_ref * self.contract_multiplier
