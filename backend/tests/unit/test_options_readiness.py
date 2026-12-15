"""Unit tests for the 8-Gate Micro-Live Readiness Scorecard (`readiness.py`)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from scalper.db.models.identity import User
from scalper.domain.enums import UserRole
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsTradingMode,
)
from scalper.options.persistence.models import (
    OptionsAccountSnapshot,
    OptionsBrokerageAccount,
    OptionsKillSwitch,
    OptionsRiskProfile,
    OptionsTrade,
)
from scalper.options.services.readiness import evaluate_options_live_readiness


class _FakeResult:
    def __init__(self, rows: list[Any], scalar: Any = None) -> None:
        self._rows = rows
        self._scalar = scalar

    def scalars(self) -> list[Any]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class _ScriptedReadinessSession:
    """Deterministic fake AsyncSession returning scripted query results in execution order:
    1. paper_trades (OptionsTrade)
    2. active_kill_switches (OptionsKillSwitch)
    3. unknown_count (func.count OptionsOrder)
    4. prod_accts (OptionsBrokerageAccount)
    5. latest snapshot (OptionsAccountSnapshot) [only if prod_acct exists]
    """

    def __init__(
        self,
        *,
        trades: list[OptionsTrade],
        kill_switches: list[OptionsKillSwitch] | None = None,
        unknown_orders: int = 0,
        prod_accounts: list[OptionsBrokerageAccount] | None = None,
        prod_snapshot: OptionsAccountSnapshot | None = None,
    ) -> None:
        self._queue: list[_FakeResult] = [
            _FakeResult(trades),
            _FakeResult(kill_switches or []),
            _FakeResult([], scalar=unknown_orders),
            _FakeResult(prod_accounts or []),
        ]
        if prod_accounts:
            self._queue.append(_FakeResult([prod_snapshot] if prod_snapshot else []))

    async def execute(self, _stmt: Any) -> _FakeResult:
        return self._queue.pop(0)


def _make_profile(user_id: uuid.UUID) -> OptionsRiskProfile:
    return OptionsRiskProfile(
        id=uuid.uuid4(),
        user_id=user_id,
        account_id=None,
        name="Default",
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


def _make_user(*, mfa: bool, calibrated: bool) -> User:
    prefs: dict[str, Any] = {}
    if calibrated:
        prefs["options_scoring_weights"] = {"empirically_validated": True}
    return User(
        id=uuid.uuid4(),
        email="trader@example.com",
        password_hash="h",
        role=UserRole.ADMIN,
        is_active=True,
        mfa_enabled=mfa,
        preferences=prefs,
    )


def _make_trade(user_id: uuid.UUID, day_offset: int, gross: str, fees: str) -> OptionsTrade:
    g = Decimal(gross)
    f = Decimal(fees)
    net = g - f
    ts = datetime(2026, 12, 1, 15, 0, tzinfo=UTC) + timedelta(days=day_offset)
    return OptionsTrade(
        id=uuid.uuid4(),
        user_id=user_id,
        trading_mode=OptionsTradingMode.PAPER,
        occ_symbol="F     261231C00011000",
        underlying_symbol="F",
        option_right=OptionRight.CALL,
        strike=Decimal("11"),
        expiration_date=date(2026, 12, 31),
        multiplier=100,
        quantity=1,
        entry_price=Decimal("0.10"),
        exit_price=Decimal("0.14"),
        gross_pnl=g,
        total_fees=f,
        net_pnl=net,
        return_pct=Decimal("20"),
        opened_at=ts - timedelta(minutes=25),
        closed_at=ts,
        exit_reason="profit_target",
    )


async def test_readiness_incomplete_paper_soak_and_sandbox_only() -> None:
    user = _make_user(mfa=False, calibrated=False)
    prof = _make_profile(user.id)
    trades = [_make_trade(user.id, 0, "4.00", "1.15")]
    db = _ScriptedReadinessSession(trades=trades)

    rep = await evaluate_options_live_readiness(
        db,  # type: ignore[arg-type]
        user,
        prof,
        server_live_enabled=False,
    )
    assert rep.ready_for_live is False
    assert rep.soak_ready is False
    assert rep.total_count == 8
    assert rep.completed_paper_trades == 1
    by_name = {g.name: g for g in rep.gates}
    assert by_name["paper_trade_sample"].passed is False
    assert by_name["empirical_weights_calibrated"].passed is False
    assert by_name["mfa_enabled"].passed is False
    assert by_name["production_broker_validated"].passed is False
    assert by_name["server_live_flag"].passed is False
    assert by_name["reconciliation_clean"].passed is True
    assert by_name["daily_loss_discipline"].passed is True


async def test_readiness_all_eight_gates_pass_and_daily_loss_or_unknown_blocks() -> None:
    user = _make_user(mfa=True, calibrated=True)
    prof = _make_profile(user.id)

    # 20 trades across 20 separate days: 15 wins (+$4.00 gross - $1.15 fee = +$2.85) and
    # 5 controlled losses (-$2.00 gross - $1.15 fee = -$3.15, well within -$7.00 daily limit!)
    trades: list[OptionsTrade] = []
    for idx in range(20):
        if idx % 4 == 3:
            trades.append(_make_trade(user.id, idx, "-2.00", "1.15"))
        else:
            trades.append(_make_trade(user.id, idx, "4.00", "1.15"))

    prod_acct = OptionsBrokerageAccount(
        id=uuid.uuid4(),
        user_id=user.id,
        broker="tastytrade",
        environment=OptionsEnvironment.PRODUCTION,
        label="tasty-prod",
        status=OptionsAccountStatus.ACTIVE,
        broker_account_number="5WT99001",
        account_type=OptionsAccountType.CASH,
        trading_mode=OptionsTradingMode.PAPER,
        live_enabled=False,
    )
    snap = OptionsAccountSnapshot(
        id=uuid.uuid4(),
        account_id=prod_acct.id,
        broker_account_number="5WT99001",
        cash_balance=Decimal("100.00"),
        net_liquidating_value=Decimal("100.00"),
        derivative_buying_power=Decimal("100.00"),
        equity_buying_power=Decimal("100.00"),
        cash_available_to_withdraw=Decimal("100.00"),
        settled_cash_estimate=Decimal("100.00"),
    )

    db_ok = _ScriptedReadinessSession(
        trades=trades,
        prod_accounts=[prod_acct],
        prod_snapshot=snap,
    )
    rep_ok = await evaluate_options_live_readiness(
        db_ok,  # type: ignore[arg-type]
        user,
        prof,
        server_live_enabled=True,
    )
    assert rep_ok.soak_ready is True
    assert rep_ok.ready_for_live is True
    assert rep_ok.passed_count == 8
    assert rep_ok.blocking_reasons == ()

    # Add a -$8.15 daily loss breach (< -$7.00 max_daily_loss) and 1 UNKNOWN order -> blocked!
    breach_trades = [*trades, _make_trade(user.id, 25, "-7.00", "1.15")]
    db_breach = _ScriptedReadinessSession(
        trades=breach_trades,
        unknown_orders=1,
        prod_accounts=[prod_acct],
        prod_snapshot=snap,
    )
    rep_breach = await evaluate_options_live_readiness(
        db_breach,  # type: ignore[arg-type]
        user,
        prof,
        server_live_enabled=True,
    )
    assert rep_breach.soak_ready is False
    assert rep_breach.ready_for_live is False
    by_name = {g.name: g for g in rep_breach.gates}
    assert by_name["daily_loss_discipline"].passed is False
    assert by_name["reconciliation_clean"].passed is False
