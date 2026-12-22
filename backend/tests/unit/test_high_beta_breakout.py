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


def test_macro_trend_filter_and_crypto_momentum_completed_candle_exit_guard() -> None:
    from scalper.strategies.crypto_momentum import CryptoMomentumParams, CryptoMomentumStrategy
    from scalper.strategies.ema_scalper import EmaScalper, EmaScalperParams

    # 1. Macro trend filter blocks counter-trend bounce below EMA(100) or falling EMA(21)
    strat_hb = _strategy(ema_trend=100, require_rising_slow_ema=True)
    blocked_below_macro = strat_hb.evaluate_entry(
        _ctx(bars=120, ema_trend=60.80, ema_slow_slope=0.0002)
    )
    assert not blocked_below_macro.is_entry
    assert NoTradeReason.TREND_NOT_UP in blocked_below_macro.no_trade

    blocked_falling_slow = strat_hb.evaluate_entry(
        _ctx(bars=120, ema_trend=59.10, ema_slow_slope=-0.0004)
    )
    assert not blocked_falling_slow.is_entry
    assert NoTradeReason.TREND_NOT_UP in blocked_falling_slow.no_trade

    approved_aligned = strat_hb.evaluate_entry(
        _ctx(bars=120, ema_trend=59.10, ema_slow_slope=0.0004)
    )
    assert approved_aligned.is_entry

    # Also verify EmaScalper & CryptoMomentumStrategy honor ema_trend & require_rising_slow_ema
    cm = CryptoMomentumStrategy(
        CryptoMomentumParams(ema_trend=80, require_rising_slow_ema=True),
        _strategy().s,
    )
    assert (
        NoTradeReason.TREND_NOT_UP
        in cm.evaluate_entry(_ctx(bars=100, ema_trend=61.0, ema_slow_slope=0.0001)).no_trade
    )

    es = EmaScalper(
        EmaScalperParams(ema_trend=80, require_rising_slow_ema=True, entry_liquidity="maker"),
        _strategy().s,
    )
    assert (
        NoTradeReason.TREND_NOT_UP
        in es.evaluate_entry(_ctx(bars=100, ema_trend=59.0, ema_slow_slope=-0.0002)).no_trade
    )

    # 2. CryptoMomentumStrategy.evaluate_exit ignores incomplete or entry-bar candles
    pos = PositionView(
        symbol="SOL/USD",
        quantity=D("3.0"),
        entry_price=D("60.00"),
        opened_at=NOW,
        stop_price=D("59.50"),
        take_profit_price=D("61.00"),
    )
    # Same timestamp as entry -> ignored even if RSI < rsi_exit_below
    assert cm.evaluate_exit(_ctx(ts=NOW, rsi=35.0), pos, D("59.95"), NOW) is None
    # Incomplete candle -> ignored
    assert (
        cm.evaluate_exit(
            _ctx(ts=NOW + timedelta(minutes=5), candle_complete=False, rsi=35.0),
            pos,
            D("59.95"),
            NOW + timedelta(minutes=5),
        )
        is None
    )
    # Completed post-entry candle -> fires signal exit
    ex = cm.evaluate_exit(
        _ctx(ts=NOW + timedelta(minutes=5), candle_complete=True, rsi=35.0),
        pos,
        D("59.95"),
        NOW + timedelta(minutes=5),
    )
    assert ex is not None and ex.reason is ExitReason.SIGNAL


def test_backtest_breakeven_ratchet_protects_winning_trade_from_full_stop_out() -> None:
    from scalper.backtest.engine import BacktestConfig, run_backtest
    from scalper.marketdata.models import Candle, CandleSource

    t0 = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    candles: list[Candle] = []
    # 35 warmup bars oscillating mildly upward (~59.0 -> 59.7) so RSI stays in [58, 70]
    px = D("59.00")
    for i in range(35):
        px = px + (D("0.06") if i % 2 == 0 else D("-0.03"))
        candles.append(
            Candle(
                symbol="SOL/USD",
                interval="5m",
                open_time=t0 + timedelta(minutes=5 * i),
                open=px - D("0.02"),
                high=px + D("0.08"),
                low=px - D("0.08"),
                close=px,
                volume=D("1000"),
                trade_count=100,
                source=CandleSource.WS,
            )
        )
    # Bar 35: strong breakout signal bar closing at 60.20 with high volume
    candles.append(
        Candle(
            symbol="SOL/USD",
            interval="5m",
            open_time=t0 + timedelta(minutes=5 * 35),
            open=px,
            high=D("60.25"),
            low=px - D("0.03"),
            close=D("60.20"),
            volume=D("3500"),
            trade_count=300,
            source=CandleSource.WS,
        )
    )
    # Bar 36: fills at open ~60.20, rallies +0.75% to 60.68 (> +0.50% BE trigger)
    candles.append(
        Candle(
            symbol="SOL/USD",
            interval="5m",
            open_time=t0 + timedelta(minutes=5 * 36),
            open=D("60.20"),
            high=D("60.68"),
            low=D("60.15"),
            close=D("60.55"),
            volume=D("2000"),
            trade_count=200,
            source=CandleSource.WS,
        )
    )
    # Bar 37: sharp reversal down to 59.50 (-0.80% SL vs +0.15% ratcheted BE stop)
    candles.append(
        Candle(
            symbol="SOL/USD",
            interval="5m",
            open_time=t0 + timedelta(minutes=5 * 37),
            open=D("60.52"),
            high=D("60.55"),
            low=D("59.50"),
            close=D("59.55"),
            volume=D("2200"),
            trade_count=200,
            source=CandleSource.WS,
        )
    )

    base_kwargs = dict(
        symbol="SOL/USD",
        candle_interval="5m",
        strategy_code="high_beta_breakout",
        initial_equity=D("1000"),
        maker_fee_rate=D("0.0000"),
        taker_fee_rate=D("0.0005"),
        assumed_spread_bps=D("1"),
        slippage_bps=D("1"),
        capital_per_trade_pct=D("50"),
        max_position_quote=D("600"),
        take_profit_pct=D("2.50"),
        stop_loss_pct=D("0.80"),
        max_hold_minutes=90,
    )
    no_be = run_backtest(
        candles,
        BacktestConfig(
            **base_kwargs,  # type: ignore[arg-type]
            strategy_params={
                "entry_liquidity": "taker",
                "stop_mode": "pct",
                "rsi_entry_max": 95.0,
                "profit_lock_trigger_pct": 5.0,
                "breakeven_trigger_pct": 0.0,
            },
        ),
    )
    with_be = run_backtest(
        candles,
        BacktestConfig(
            **base_kwargs,  # type: ignore[arg-type]
            strategy_params={
                "entry_liquidity": "taker",
                "stop_mode": "pct",
                "rsi_entry_max": 95.0,
                "profit_lock_trigger_pct": 5.0,
                "breakeven_trigger_pct": 0.50,
                "breakeven_offset_pct": 0.15,
            },
        ),
    )
    assert no_be.metrics.trade_count >= 1
    assert with_be.metrics.trade_count >= 1
    assert with_be.trades[0].exit_price > no_be.trades[0].exit_price
    assert with_be.metrics.net_pnl > no_be.metrics.net_pnl
