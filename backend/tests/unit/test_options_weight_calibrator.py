"""Unit tests for the empirical 6-factor contract-scoring weight calibrator (§6)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from scalper.options.domain.enums import OptionsAccountType
from scalper.options.persistence.models import OptionsMarketQuote, OptionsRiskProfile
from scalper.options.selection.calibrator import (
    CANDIDATE_WEIGHT_GRID,
    _build_snapshots_from_quotes,
    calibrate_contract_scoring_weights,
)


class _FakeScalarResult:
    def __init__(self, items: list[OptionsMarketQuote]) -> None:
        self._items = items

    def scalars(self) -> list[OptionsMarketQuote]:
        return self._items


class _FakeAsyncSession:
    def __init__(self, rows: list[OptionsMarketQuote]) -> None:
        self._rows = rows

    async def execute(self, _stmt: Any) -> _FakeScalarResult:
        return _FakeScalarResult(self._rows)


def _make_profile() -> OptionsRiskProfile:
    return OptionsRiskProfile(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        account_id=None,
        name="Test Profile",
        account_type=OptionsAccountType.CASH,
        starting_capital=Decimal("100"),
        max_premium_per_trade=Decimal("15"),
        preferred_premium_min=Decimal("5"),
        preferred_premium_max=Decimal("10"),
        max_contracts=1,
        max_loss_per_trade=Decimal("5"),
        max_daily_loss=Decimal("7"),
        max_trades_per_day=1,
        max_open_positions=1,
        max_consecutive_losses=2,
        allow_overnight=False,
        allow_0dte=False,
        settled_cash_only=True,
        allowed_rights=["call", "put"],
        min_dte=14,
        max_dte=30,
        allowed_underlyings=["F", "SPY"],
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
        version=1,
    )


def test_candidate_grid_enforces_sum_100_and_anti_lottery_bounds() -> None:
    for w in CANDIDATE_WEIGHT_GRID:
        assert len(w) == 6
        assert sum(w) == 100
        # Anti-lottery invariant: delta_suitability >= 10% and affordability <= 25%
        assert w[3] >= 10
        assert w[4] <= 25


async def test_calibrator_returns_unvalidated_baseline_when_snapshots_insufficient() -> None:
    profile = _make_profile()
    base_ts = datetime.now(UTC) - timedelta(hours=1)
    # Only 2 snapshots -> below min_snapshots=4
    rows: list[OptionsMarketQuote] = []
    for i in range(2):
        ts = base_ts + timedelta(minutes=5 * i)
        rows.append(
            OptionsMarketQuote(
                occ_symbol="F     261231C00011000",
                ts=ts,
                bid=Decimal("0.10"),
                ask=Decimal("0.11"),
                delta=Decimal("0.52"),
                implied_volatility=Decimal("0.32"),
                volume=Decimal("900"),
                open_interest=Decimal("5000"),
                underlying_price=Decimal("11.10"),
            )
        )
        rows.append(
            OptionsMarketQuote(
                occ_symbol="F     261231C00013000",
                ts=ts,
                bid=Decimal("0.04"),
                ask=Decimal("0.07"),
                delta=Decimal("0.14"),
                implied_volatility=Decimal("0.48"),
                volume=Decimal("40"),
                open_interest=Decimal("200"),
                underlying_price=Decimal("11.10"),
            )
        )

    res = await calibrate_contract_scoring_weights(
        _FakeAsyncSession(rows),  # type: ignore[arg-type]
        profile,
        min_snapshots=4,
    )
    assert res.empirically_validated is False
    assert res.weights.empirically_validated is False
    assert res.snapshots_evaluated == 2
    assert (
        int(res.weights.liquidity),
        int(res.weights.spread),
        int(res.weights.strategy_alignment),
        int(res.weights.delta_suitability),
        int(res.weights.affordability),
        int(res.weights.iv_suitability),
    ) == (20, 20, 20, 15, 15, 10)
    assert "Insufficient multi-contract historical chain snapshots" in res.validation_note


async def test_calibrator_selects_and_validates_weights_on_multi_strike_chains() -> None:
    profile = _make_profile()
    base_ts = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=3)
    rows: list[OptionsMarketQuote] = []

    # 10 chronological 5m snapshots across 3 CALL strikes:
    # - Strike 11 (tight spread, ATM delta ~0.52, high liquidity): steadily appreciates so
    #   forward exit bid beats entry ask + fees.
    # - Strike 12 (medium spread, cheaper $7 debit so higher affordability score, lower delta 0.28):
    #   drifts sideways/downward after spread + fees.
    # - Strike 14 (cheap lottery $5 debit, wide spread, delta 0.10): loses heavily round-trip.
    for i in range(10):
        ts = base_ts + timedelta(minutes=5 * i)
        spot = Decimal("11.00") + Decimal(i) * Decimal("0.05")
        atm_bid = Decimal("0.12") + Decimal(i) * Decimal("0.02")
        rows.append(
            OptionsMarketQuote(
                occ_symbol="F     261231C00011000",
                ts=ts,
                bid=atm_bid,
                ask=atm_bid + Decimal("0.01"),
                delta=Decimal("0.53"),
                theta=Decimal("-0.004"),
                implied_volatility=Decimal("0.28"),
                volume=Decimal("2400"),
                open_interest=Decimal("14000"),
                underlying_price=spot,
            )
        )
        rows.append(
            OptionsMarketQuote(
                occ_symbol="F     261231C00012000",
                ts=ts,
                bid=Decimal("0.06"),
                ask=Decimal("0.07"),
                delta=Decimal("0.27"),
                theta=Decimal("-0.006"),
                implied_volatility=Decimal("0.38"),
                volume=Decimal("450"),
                open_interest=Decimal("1800"),
                underlying_price=spot,
            )
        )
        rows.append(
            OptionsMarketQuote(
                occ_symbol="F     261231C00014000",
                ts=ts,
                bid=Decimal("0.03"),
                ask=Decimal("0.05"),
                delta=Decimal("0.10"),
                theta=Decimal("-0.007"),
                implied_volatility=Decimal("0.55"),
                volume=Decimal("50"),
                open_interest=Decimal("220"),
                underlying_price=spot,
            )
        )

    snaps, n_contracts = _build_snapshots_from_quotes(rows, profile)
    assert len(snaps) == 10
    assert n_contracts == 3

    res = await calibrate_contract_scoring_weights(
        _FakeAsyncSession(rows),  # type: ignore[arg-type]
        profile,
        underlyings=["F"],
        min_snapshots=4,
    )
    assert res.empirically_validated is True
    assert res.weights.empirically_validated is True
    res.weights.validate()
    assert res.snapshots_evaluated == 10
    assert res.contracts_evaluated == 3
    assert res.train_snapshots == 7
    assert res.oos_snapshots == 3
    assert res.calibrated_oos_edge_pct >= res.baseline_oos_edge_pct - Decimal("0.05")
    assert res.weights.delta_suitability >= Decimal("10")
    assert res.weights.affordability <= Decimal("25")
    assert (
        "Empirically calibrated on 10 historical multi-strike chain snapshots"
        in res.validation_note
    )
