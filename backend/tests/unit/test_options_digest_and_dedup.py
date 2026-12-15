"""Unit tests for Paper-Soak Daily Trade Allowance (`max_paper_trades_per_day`) and
Options Engine Pre-Chain Portfolio Short-Circuit (`_portfolio_entry_block_reason`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsTradingMode,
)
from scalper.options.engine.runtime import _portfolio_entry_block_reason
from scalper.options.marketdata.quotes import OptionQuote
from scalper.options.risk.engine import (
    OptionsOrderProposal,
    OptionsPortfolioState,
    OptionsRiskEngine,
    OptionsRiskLimits,
)


def _base_limits(*, max_paper_trades_per_day: int | None = None) -> OptionsRiskLimits:
    return OptionsRiskLimits(
        account_type="cash",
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
        allowed_rights=frozenset({"call", "put"}),
        min_dte=14,
        max_dte=30,
        allowed_underlyings=frozenset({"F", "SOFI", "SLV", "XLF"}),
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
        max_paper_trades_per_day=max_paper_trades_per_day,
    )


def _base_portfolio(
    *,
    mode: OptionsTradingMode = OptionsTradingMode.PAPER,
    trades_today: int = 0,
) -> OptionsPortfolioState:
    return OptionsPortfolioState(
        trading_mode=mode,
        broker_account_status=OptionsAccountStatus.ACTIVE,
        account_live_enabled=(mode is OptionsTradingMode.LIVE),
        server_live_enabled=(mode is OptionsTradingMode.LIVE),
        cash_balance=Decimal("100"),
        settled_cash=Decimal("100"),
        derivative_buying_power=Decimal("100"),
        daily_realized_pnl=Decimal("0"),
        open_positions_count=0,
        trades_today=trades_today,
        consecutive_losses=0,
    )


def test_paper_trade_cap_allows_extra_paper_trades_but_live_strictly_enforces_base_cap() -> None:
    now = datetime(2026, 12, 15, 15, 30, tzinfo=UTC)  # 10:30 ET Tuesday RTH
    engine = OptionsRiskEngine()
    limits = _base_limits(max_paper_trades_per_day=3)
    proposal = OptionsOrderProposal(
        occ_symbol="F     261231C00011000",
        underlying_symbol="F",
        right=OptionRight.CALL,
        strike=Decimal("11.00"),
        days_to_expiration=16,
        contract_active=True,
        action="buy_to_open",
        order_type="limit",
        quantity=1,
        limit_price=Decimal("0.10"),
        planned_stop_loss_pct=Decimal("30"),
    )
    quote = OptionQuote(
        occ_symbol="F     261231C00011000",
        streamer_symbol=".F261231C11",
        bid=Decimal("0.10"),
        ask=Decimal("0.105"),
        last=Decimal("0.10"),
        quote_ts=now,
    )

    # PAPER mode with trades_today=1 < max_paper_trades_per_day=3 -> APPROVED
    paper_decision = engine.evaluate(
        proposal,
        limits,
        _base_portfolio(mode=OptionsTradingMode.PAPER, trades_today=1),
        quote,
        now=now,
    )
    assert paper_decision.approved is True

    # PAPER mode with trades_today=3 >= max_paper_trades_per_day=3 -> REJECTED
    paper_capped = engine.evaluate(
        proposal,
        limits,
        _base_portfolio(mode=OptionsTradingMode.PAPER, trades_today=3),
        quote,
        now=now,
    )
    assert paper_capped.approved is False
    assert any("trades today 3 >= max 3" in r for r in paper_capped.reasons)

    # LIVE mode with trades_today=1 strictly ignores max_paper_trades_per_day=3 and enforces max=1!
    live_decision = engine.evaluate(
        proposal,
        limits,
        _base_portfolio(mode=OptionsTradingMode.LIVE, trades_today=1),
        quote,
        now=now,
    )
    assert live_decision.approved is False
    assert any("trades today 1 >= max 1" in r for r in live_decision.reasons)


def test_portfolio_entry_block_reason_short_circuits_in_priority_order() -> None:
    limits = _base_limits(max_paper_trades_per_day=3)
    pf = _base_portfolio(mode=OptionsTradingMode.PAPER, trades_today=1)
    assert _portfolio_entry_block_reason(pf, limits) is None

    # Default limits (no paper override): trades_today=1 blocks immediately
    assert _portfolio_entry_block_reason(pf, _base_limits()) == "max_trades_per_day_reached(1/1)"

    # LIVE mode ignores max_paper_trades_per_day=3
    pf_live = _base_portfolio(mode=OptionsTradingMode.LIVE, trades_today=1)
    assert _portfolio_entry_block_reason(pf_live, limits) == "max_trades_per_day_reached(1/1)"

    # Open positions, consecutive losses, daily loss, and kill switch
    assert (
        _portfolio_entry_block_reason(replace(pf, open_positions_count=1), limits)
        == "max_open_positions_reached"
    )
    assert (
        _portfolio_entry_block_reason(replace(pf, consecutive_losses=2), limits)
        == "max_consecutive_losses_reached"
    )
    assert (
        _portfolio_entry_block_reason(replace(pf, daily_realized_pnl=Decimal("-7.00")), limits)
        == "daily_loss_limit_reached"
    )
    assert (
        _portfolio_entry_block_reason(replace(pf, kill_switch_active=True), limits)
        == "kill_switch_active"
    )
