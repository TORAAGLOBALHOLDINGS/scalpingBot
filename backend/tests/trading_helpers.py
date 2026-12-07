"""Shared fixtures for strategy / risk unit tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from scalper.accounting.fees import FeeModel
from scalper.exchanges.base import ProductRules
from scalper.marketdata.orderbook import BookTop
from scalper.risk.models import AccountState, MarketState, RiskLimits
from scalper.strategies.base import MarketContext

D = Decimal
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
LOW_FEES = FeeModel(D("0.0000"), D("0.0005"))  # 5 bps taker: lets the edge check pass

RULES = ProductRules(
    symbol="BTC/USD", exchange_symbol="BTC-USD", base_asset="BTC", quote_asset="USD",
    base_increment=D("0.00000001"), price_increment=D("0.01"), base_min_size=D("0.00000001"),
    base_max_size=D("3400"), quote_min_size=D("1"), quote_max_size=D("150000000"),
    trading_enabled=True,
)  # fmt: skip


def good_context(**overrides: Any) -> MarketContext:
    """A context in which every ema_scalper entry condition is satisfied."""
    base = MarketContext(
        symbol="BTC/USD", ts=NOW, bars=500, close=D("47000"), candle_complete=True,
        feed_live=True, ema_fast=46990.0, ema_slow=46950.0, rsi=60.0, atr=47.0,  # 0.1 % ATR
        vwap=46980.0, momentum=0.001, volume_ratio=1.5, best_bid=D("46999.99"),
        best_ask=D("47000.00"), spread_bps=D("0.2"), imbalance=D("0.1"), book_age_seconds=0.5,
    )  # fmt: skip
    return replace(base, **overrides)


def book(
    bid: str = "46999.99", ask: str = "47000.00", spread_bps: str = "0.2", ts: datetime = NOW
) -> BookTop:
    b, a = D(bid), D(ask)
    return BookTop(best_bid=b, best_ask=a, best_bid_qty=D(1), best_ask_qty=D(1),
                   mid=(a + b) / 2, spread=a - b, spread_bps=D(spread_bps),
                   bid_depth_quote=D(1_000_000), ask_depth_quote=D(1_000_000),
                   imbalance=D(0), depth_levels=10, ts=ts)  # fmt: skip


def limits(**kw: Any) -> RiskLimits:
    base = RiskLimits(
        capital_per_trade_pct=D("10"), max_position_quote=D("2000"), max_open_positions=1,
        max_daily_loss_quote=D("100"), max_drawdown_pct=D("10"), max_spread_bps=D("5"),
        max_slippage_bps=D("5"), min_ai_confidence=D("0.55"), use_ai_filter=False,
        max_trades_per_day=20, loss_streak_cooldown_n=3, cooldown=timedelta(minutes=30),
    )  # fmt: skip
    return replace(base, **kw)


def account(**kw: Any) -> AccountState:
    base = AccountState(
        available_quote=D("10000"), available_base=D("0"), equity_quote=D("10000"),
        peak_equity_quote=D("10000"), open_positions=0, exposure_quote=D("0"),
        realized_pnl_today=D("0"), unrealized_pnl=D("0"), trades_today=0, consecutive_losses=0,
        last_loss_at=None, unresolved_orders=0,
    )  # fmt: skip
    return replace(base, **kw)


def market(**kw: Any) -> MarketState:
    asks = [(D("47000.00"), D("0.5")), (D("47001.00"), D("1")), (D("47010.00"), D("5"))]
    bids = [(D("46999.99"), D("0.5")), (D("46999.00"), D("1")), (D("46990.00"), D("5"))]
    base = MarketState(feed_live=True, book=book(), asks=asks, bids=bids, rules=RULES, now=NOW)
    return replace(base, **kw)
