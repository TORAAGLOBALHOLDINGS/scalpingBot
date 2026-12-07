from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from scalper.accounting.fees import (
    DEFAULT_TAKER_RATE,
    FeeModel,
    Liquidity,
    round_trip_cost,
)
from scalper.accounting.pnl import Fill, long_round_trip, unrealized_long
from scalper.domain.enums import Side, TradeOutcome
from scalper.exchanges.base import ProductRules
from scalper.exchanges.rules import round_limit_price, round_quantity, validate_order

D = Decimal
FEES = FeeModel(D("0.004"), D("0.006"))


# --------------------------------------------------------------------------- fees
def test_fee_calculation() -> None:
    assert FEES.fee(D("1000"), Liquidity.TAKER) == D("6.000")
    assert FEES.fee(D("1000"), Liquidity.MAKER) == D("4.000")
    with pytest.raises(ValueError):
        FEES.fee(D("-1"), Liquidity.TAKER)
    with pytest.raises(ValueError):
        FeeModel(D("1.5"), D("0.1"))


def test_fee_model_from_tier_and_conservative_default() -> None:
    assert FeeModel.from_fee_tier({"maker_rate": "0.0025", "taker_rate": "0.004"}).taker_rate == D(
        "0.004"
    )
    assert FeeModel.from_fee_tier({}).taker_rate == DEFAULT_TAKER_RATE
    assert FeeModel.from_fee_tier(None).taker_rate == DEFAULT_TAKER_RATE


def test_round_trip_cost() -> None:
    c = round_trip_cost(FEES, spread_bps=D("2"), slippage_bps=D("1"))
    assert c.total == D("0.006") * 2 + D("0.0002") + D("0.0002")
    maker = round_trip_cost(FEES, spread_bps=D(0), slippage_bps=D(0), entry=Liquidity.MAKER)
    assert maker.total == D("0.010")


# --------------------------------------------------------------------------- P&L
def test_long_round_trip_win_with_fees() -> None:
    entry = [Fill(D("50000"), D("0.01"), D("3.00"))]
    exit_ = [Fill(D("51000"), D("0.01"), D("3.06"))]
    pnl = long_round_trip(entry, exit_)
    assert pnl.gross == D("10.00") and pnl.fees == D("6.06") and pnl.net == D("3.94")
    assert pnl.outcome is TradeOutcome.WIN
    assert pnl.return_pct == D("3.94") / D("503.00") * 100


def test_gross_win_can_be_net_loss() -> None:
    pnl = long_round_trip(
        [Fill(D("50000"), D("0.01"), D("3"))], [Fill(D("50100"), D("0.01"), D("3"))]
    )
    assert pnl.gross == D("1.00") and pnl.net == D("-5.00") and pnl.outcome is TradeOutcome.LOSS


def test_partial_fills_vwap() -> None:
    entries = [Fill(D("100"), D("1"), D("0")), Fill(D("102"), D("3"), D("0"))]
    exits = [Fill(D("103"), D("4"), D("0"))]
    pnl = long_round_trip(entries, exits)
    assert pnl.avg_entry == D("101.5") and pnl.gross == D("6")


def test_unclosed_position_rejected() -> None:
    with pytest.raises(ValueError, match="not fully closed"):
        long_round_trip([Fill(D("1"), D("2"), D("0"))], [Fill(D("1"), D("1"), D("0"))])


def test_unrealized_includes_exit_fee() -> None:
    assert unrealized_long(D("0.01"), D("50000"), D("51000"), D("0.006")) == D("10") - D("3.06")
    assert unrealized_long(D("0"), D("1"), D("2"), D("0.1")) == 0


# ------------------------------------------------------------------- order rules
RULES = ProductRules(
    symbol="BTC/USD", exchange_symbol="BTC-USD", base_asset="BTC", quote_asset="USD",
    base_increment=D("0.00000001"), price_increment=D("0.01"), base_min_size=D("0.00000001"),
    base_max_size=D("3400"), quote_min_size=D("1"), quote_max_size=D("150000000"),
    trading_enabled=True,
)  # fmt: skip


def test_quantity_rounds_down() -> None:
    assert round_quantity(D("0.123456789"), RULES) == D("0.12345678")


def test_price_rounds_passively() -> None:
    assert round_limit_price(D("47000.017"), Side.BUY, RULES) == D("47000.01")
    assert round_limit_price(D("47000.011"), Side.SELL, RULES) == D("47000.02")


def test_validate_order() -> None:
    assert validate_order(D("0.001"), D("47000"), RULES) == []
    codes = {v.code for v in validate_order(D("0.000000015"), D("47000"), RULES)}
    assert "QTY_STEP" in codes and "NOTIONAL_BELOW_MIN" in codes
    codes = {
        v.code for v in validate_order(D("0.001"), D("47000"), replace(RULES, cancel_only=True))
    }
    assert codes == {"PRODUCT_NOT_TRADABLE"}
    assert {v.code for v in validate_order(D("0"), D("1"), RULES)} == {"QTY_NOT_POSITIVE"}
