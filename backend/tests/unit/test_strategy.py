from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from scalper.accounting.fees import DEFAULT_TAKER_RATE, FeeModel
from scalper.domain.enums import ExitReason, Side
from scalper.marketdata.models import Candle, CandleSource
from scalper.strategies.base import NoTradeReason as R
from scalper.strategies.base import PositionView
from scalper.strategies.ema_scalper import EmaScalper, EmaScalperParams, TradeSettings
from scalper.strategies.features import FeatureEngine
from scalper.strategies.registry import get_strategy
from tests.trading_helpers import LOW_FEES, NOW, book, good_context

D = Decimal


def strategy(fees: FeeModel = LOW_FEES, **params: Any) -> EmaScalper:
    settings = TradeSettings(
        take_profit_pct=D("0.30"), stop_loss_pct=D("0.20"), max_spread_bps=D("5"),
        expected_slippage_bps=D("1"), fees=fees, max_hold=timedelta(minutes=30),
    )  # fmt: skip
    return EmaScalper(EmaScalperParams(**params), settings)


def test_entry_when_all_conditions_hold() -> None:
    d = strategy().evaluate_entry(good_context())
    assert d.is_entry and d.no_trade == ()
    s = d.signal
    assert s is not None and s.side is Side.BUY and s.price_ref == D("47000.00")
    assert s.stop_price == D("47000.00") * (1 - D("0.002"))
    assert s.take_profit_price == D("47000.00") * (1 + D("0.003"))
    json.dumps(s.features)  # persistable


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"feed_live": False}, R.DATA_NOT_LIVE),
        ({"candle_complete": False}, R.DATA_INCOMPLETE),
        ({"book_age_seconds": 30.0}, R.DATA_INCOMPLETE),
        ({"best_ask": None}, R.DATA_INCOMPLETE),
        ({"spread_bps": D("9")}, R.SPREAD_TOO_WIDE),
        ({"atr": 1.0}, R.VOLATILITY_TOO_LOW),
        ({"atr": 1000.0}, R.VOLATILITY_TOO_HIGH),
        ({"ema_fast": 46900.0}, R.TREND_NOT_UP),
        ({"ema_fast": 47010.0, "ema_slow": 46950.0}, R.PRICE_BELOW_FAST_EMA),
        ({"vwap": 47100.0}, R.BELOW_VWAP),
        ({"rsi": 80.0}, R.RSI_OUT_OF_RANGE),
        ({"rsi": 40.0}, R.RSI_OUT_OF_RANGE),
        ({"momentum": -0.001}, R.MOMENTUM_WEAK),
        ({"momentum": 0.0}, R.MOMENTUM_WEAK),
        ({"volume_ratio": 0.5}, R.VOLUME_WEAK),
        ({"imbalance": D("-0.5")}, R.BOOK_IMBALANCE_WEAK),
    ],
)
def test_each_condition_blocks_entry(overrides: dict[str, Any], reason: R) -> None:
    d = strategy().evaluate_entry(good_context(**overrides))
    assert not d.is_entry and reason in d.no_trade


def test_insufficient_history_short_circuits() -> None:
    d = strategy().evaluate_entry(good_context(bars=10))
    assert d.no_trade == (R.INSUFFICIENT_HISTORY,)
    d = strategy().evaluate_entry(good_context(rsi=None))
    assert R.INSUFFICIENT_HISTORY in d.no_trade


def test_all_failures_reported_not_just_first() -> None:
    d = strategy().evaluate_entry(good_context(vwap=47100.0, rsi=90.0, volume_ratio=0.1))
    assert {R.BELOW_VWAP, R.RSI_OUT_OF_RANGE, R.VOLUME_WEAK} <= set(d.no_trade)


def test_coinbase_entry_tier_fees_make_small_targets_untradable() -> None:
    """0.3 % target vs ~2.4 % round trip at entry-tier fees: the strategy must refuse."""
    d = strategy(fees=FeeModel.from_fee_tier(None)).evaluate_entry(good_context())
    assert d.no_trade == (R.EDGE_BELOW_COSTS,)
    assert D(d.features["expected_cost_pct"]) > DEFAULT_TAKER_RATE * 2 * 100 - D("0.01")


def test_maker_entry_lowers_cost_estimate() -> None:
    fees = FeeModel(D("0.0"), D("0.001"))
    taker = strategy(fees=fees).evaluate_entry(good_context())
    maker = strategy(fees=fees, entry_liquidity="maker").evaluate_entry(good_context())
    assert D(maker.features["expected_cost_pct"]) < D(taker.features["expected_cost_pct"])


def test_atr_stop_mode() -> None:
    d = strategy(stop_mode="atr", tp_atr_mult=3.0, sl_atr_mult=1.0).evaluate_entry(good_context())
    assert d.signal is not None
    assert d.signal.take_profit_price == D("47000.00") + D("47.0") * 3
    assert d.signal.stop_price == D("47000.00") - D("47.0")


@pytest.mark.parametrize(
    "bad",
    [{"ema_fast": 21, "ema_slow": 9}, {"rsi_entry_min": 70, "rsi_entry_max": 60},
     {"min_atr_pct": 0.02, "max_atr_pct": 0.01}, {"unknown_param": 1}, {"ema_fast": 1}],
)  # fmt: skip
def test_param_validation(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        EmaScalperParams(**bad)


# ----------------------------------------------------------------------- exits
POS = PositionView("BTC/USD", D("0.01"), D("47000"), NOW, stop_price=D("46906"),
                   take_profit_price=D("47141"))  # fmt: skip


@pytest.mark.parametrize(
    ("bid", "minutes", "ctx_kw", "expected"),
    [
        (D("46900"), 1, {}, ExitReason.STOP_LOSS),
        (D("47150"), 1, {}, ExitReason.TAKE_PROFIT),
        (D("47000"), 31, {}, ExitReason.TIMEOUT),
        (D("47000"), 2, {"ema_fast": 46900.0}, ExitReason.SIGNAL),
        (D("47000"), 2, {"rsi": 85.0}, ExitReason.SIGNAL),
        (D("47000"), 2, {}, None),
    ],
)
def test_exit_rules(bid: Decimal, minutes: int, ctx_kw: dict[str, Any],
                    expected: ExitReason | None) -> None:  # fmt: skip
    now = NOW + timedelta(minutes=minutes)
    ctx = good_context(ts=now, **ctx_kw)
    ex = strategy().evaluate_exit(ctx, POS, bid, now)
    assert (ex.reason if ex else None) == expected


def test_stop_has_priority_over_timeout() -> None:
    now = NOW + timedelta(hours=2)
    ex = strategy().evaluate_exit(None, POS, D("46000"), now)
    assert ex is not None and ex.reason is ExitReason.STOP_LOSS


def test_signal_exit_ignores_candles_from_before_entry() -> None:
    ctx = good_context(ts=NOW - timedelta(minutes=1), ema_fast=46000.0)
    assert strategy().evaluate_exit(ctx, POS, D("47000"), NOW + timedelta(seconds=10)) is None


# ------------------------------------------------------------- feature engine
def _candle(i: int, close: float) -> Candle:
    p = D(str(close))
    return Candle("BTC/USD", "1m", NOW + timedelta(minutes=i), p, p + 5, p - 5, p, D("10"),
                  CandleSource.WS)  # fmt: skip


def test_feature_engine_warms_up_and_rejects_out_of_order() -> None:
    s = strategy()
    fe = FeatureEngine("BTC/USD", s.features_cfg)
    for i in range(s.warmup_bars):
        fe.update(_candle(i, 47000 + i))
    ctx = fe.context(book(ts=NOW + timedelta(minutes=s.warmup_bars)), feed_live=True,
                     now=NOW + timedelta(minutes=s.warmup_bars))  # fmt: skip
    assert ctx.bars == s.warmup_bars and all(
        v is not None for v in (ctx.ema_fast, ctx.ema_slow, ctx.rsi, ctx.atr, ctx.vwap,
                                ctx.momentum, ctx.volume_ratio))  # fmt: skip
    assert ctx.ts == _candle(s.warmup_bars - 1, 0).close_time  # no look-ahead
    with pytest.raises(ValueError):
        fe.update(_candle(0, 1))


def test_partial_candle_marks_context_incomplete() -> None:
    fe = FeatureEngine("BTC/USD")
    c = replace(_candle(0, 47000), source=CandleSource.WS_PARTIAL)
    fe.update(c)
    assert fe.context(None, feed_live=True, now=NOW).candle_complete is False


def test_registry_creates_validated_strategy() -> None:
    spec = get_strategy("ema_scalper")
    assert "ema_fast" in spec.params_schema()["properties"]
    settings = strategy().s
    assert spec.create({"ema_fast": 5, "ema_slow": 13}, settings).warmup_bars == 60  # vwap window
    with pytest.raises(ValidationError):
        spec.create({"__import__": "os"}, settings)
    with pytest.raises(LookupError):
        get_strategy("user_supplied_code")

    # Reserved Studio deployment metadata keys are stripped before extra='forbid' validation
    studio_params = {
        "ema_fast": 9,
        "studio_registered_model_id": "01a2571c-ae74-70b4-af4d-729db77802fe",
        "studio_strategy_id": "01a25720-63a2-766f-bc58-c21c95260935",
        "inference_frequency": "1m",
    }
    assert spec.create(studio_params, settings, symbol="BTC/USD").warmup_bars == 60
    mom_spec = get_strategy("crypto_momentum")
    assert mom_spec.create(studio_params, settings, symbol="ETH/USD").warmup_bars == 45
