"""Unit tests for ``high_beta_breakout`` strategy (entry gating, asymmetric ATR levels,
profit-lock runner protection, and registry compatibility).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from scalper.accounting.fees import FeeModel
from scalper.domain.enums import AssetClass, ExitReason, InstrumentType, OrderType, Side
from scalper.instruments.models import Instrument, TradingHoursSpec
from scalper.strategies.base import MarketContext, NoTradeReason, PositionView
from scalper.strategies.ema_scalper import TradeSettings
from scalper.strategies.high_beta_breakout import HighBetaBreakoutParams, HighBetaBreakoutStrategy
from scalper.strategies.registry import get_strategy

D = Decimal
NOW = datetime(2026, 12, 16, 1, 0, tzinfo=UTC)
PAPER_FEES = FeeModel(D("0.0000"), D("0.0005"))


def _ctx(**overrides: object) -> MarketContext:
    base: dict[str, object] = {
        "symbol": "SOL/USD",
        "ts": NOW,
        "bars": 40,
        "close": D("60.00"),
        "candle_complete": True,
        "feed_live": True,
        "ema_fast": 59.85,
        "ema_slow": 59.50,
        "rsi": 66.0,
        "atr": 0.25,  # ~0.416% ATR
        "vwap": 59.60,
        "momentum": 0.0035,
        "volume_ratio": 1.85,
        "best_bid": D("59.99"),
        "best_ask": D("60.01"),
        "spread_bps": D("3.33"),
        "imbalance": D("0.15"),
        "book_age_seconds": 1.0,
    }
    base.update(overrides)
    return MarketContext(**base)  # type: ignore[arg-type]


def _strategy(**params: object) -> HighBetaBreakoutStrategy:
    settings = TradeSettings(
        take_profit_pct=D("1.40"),
        stop_loss_pct=D("0.45"),
        max_spread_bps=D("10"),
        expected_slippage_bps=D("4"),
        fees=PAPER_FEES,
        max_hold=timedelta(minutes=20),
    )
    return HighBetaBreakoutStrategy(HighBetaBreakoutParams(**params), settings)


def test_high_beta_breakout_entry_and_asymmetric_rr_levels() -> None:
    strat = _strategy()
    dec = strat.evaluate_entry(_ctx())
    assert dec.is_entry and dec.signal is not None
    sig = dec.signal
    assert sig.side is Side.BUY
    assert sig.price_ref == D("59.99")  # maker bid entry
    reward = sig.take_profit_price - sig.price_ref
    risk = sig.price_ref - sig.stop_price
    assert risk > D(0)
    assert reward / risk >= D("3.0")


def test_high_beta_breakout_blocks_weak_impulse_or_high_fees() -> None:
    strat = _strategy()
    weak = strat.evaluate_entry(_ctx(momentum=0.0005, volume_ratio=0.8))
    assert not weak.is_entry
    assert {NoTradeReason.MOMENTUM_WEAK, NoTradeReason.VOLUME_WEAK} <= set(weak.no_trade)

    retail_fees = FeeModel(D("0.006"), D("0.012"))
    expensive = HighBetaBreakoutStrategy(
        HighBetaBreakoutParams(),
        TradeSettings(
            take_profit_pct=D("1.40"),
            stop_loss_pct=D("0.45"),
            max_spread_bps=D("10"),
            expected_slippage_bps=D("4"),
            fees=retail_fees,
        ),
    )
    blocked = expensive.evaluate_entry(_ctx())
    assert not blocked.is_entry
    assert NoTradeReason.EDGE_BELOW_COSTS in blocked.no_trade


def test_high_beta_breakout_profit_lock_and_param_validation() -> None:
    with pytest.raises(ValidationError):
        HighBetaBreakoutParams(sl_atr_mult=3.0, tp_atr_mult=2.0)

    strat = _strategy(profit_lock_trigger_pct=0.65)
    pos = PositionView(
        symbol="SOL/USD",
        quantity=D("3.1"),
        entry_price=D("60.00"),
        opened_at=NOW,
        stop_price=D("59.70"),
        take_profit_price=D("60.95"),
    )
    # +0.83% unrealized gain (60.50 vs 60.00) + negative momentum -> banks runner immediately
    stall_ctx = _ctx(ts=NOW + timedelta(minutes=3), ema_fast=60.55, momentum=-0.0008)
    ex = strat.evaluate_exit(stall_ctx, pos, D("60.50"), NOW + timedelta(minutes=3))
    assert ex is not None
    assert ex.reason is ExitReason.SIGNAL
    assert "profit lock banked" in ex.detail


def test_registry_registers_high_beta_breakout_for_crypto_only() -> None:
    spec = get_strategy("high_beta_breakout")
    created = spec.create({}, _strategy().s, symbol="SOL/USD")
    assert created.warmup_bars == 30

    equity_inst = Instrument(
        instrument_id="alpaca:SPY/USD",
        symbol="SPY/USD",
        exchange_symbol="SPY",
        display_name="SPDR S&P 500 ETF",
        asset_class=AssetClass.EQUITY,
        instrument_type=InstrumentType.EQUITY_SPOT,
        exchange="alpaca",
        base_currency="SPY",
        quote_currency="USD",
        contract_multiplier=D(1),
        min_order_size=D(1),
        max_order_size=D(100000),
        min_notional=D(1),
        max_notional=D(10000000),
        quantity_precision=0,
        price_precision=2,
        tick_size=D("0.01"),
        lot_size=D(1),
        trading_hours=TradingHoursSpec.us_equities_regular(),
        supported_order_types=frozenset({OrderType.MARKET, OrderType.LIMIT}),
    )
    ok, _ = spec.is_compatible(equity_inst)
    assert ok is False
