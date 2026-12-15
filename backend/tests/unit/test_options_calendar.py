"""Unit tests for the NYSE / OPRA U.S. Equity Options holiday & 13:00 ET early-close calendar,
plus risk-engine entry blocking and EOD early-close exit enforcement."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsOrderAction,
    OptionsTradingMode,
)
from scalper.options.marketdata.calendar import (
    describe_us_options_session,
    is_us_options_early_close,
    is_us_options_holiday,
    us_options_holidays_for_year,
)
from scalper.options.marketdata.quotes import OptionQuote
from scalper.options.risk.engine import (
    OptionsOrderProposal,
    OptionsPortfolioState,
    OptionsRiskEngine,
    OptionsRiskLimits,
)
from scalper.options.risk.exits import (
    OpenOptionPositionView,
    OptionsExitReason,
    evaluate_option_exit,
)

NY = ZoneInfo("America/New_York")


def _ny_to_utc(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=NY).astimezone(UTC)


def test_2026_nyse_opra_holidays_and_weekend_observances() -> None:
    hols = us_options_holidays_for_year(2026)
    assert hols[date(2026, 1, 1)] == "new_years_day"
    assert hols[date(2026, 1, 19)] == "martin_luther_king_jr_day"
    assert hols[date(2026, 2, 16)] == "washingtons_birthday"
    assert hols[date(2026, 4, 3)] == "good_friday"
    assert hols[date(2026, 5, 25)] == "memorial_day"
    assert hols[date(2026, 6, 19)] == "juneteenth"
    # July 4, 2026 is Saturday -> observed Friday July 3, 2026
    assert hols[date(2026, 7, 3)] == "independence_day"
    assert date(2026, 7, 4) not in hols
    assert hols[date(2026, 9, 7)] == "labor_day"
    assert hols[date(2026, 11, 26)] == "thanksgiving_day"
    assert hols[date(2026, 12, 25)] == "christmas_day"


def test_early_close_sessions_1300_et() -> None:
    is_hol, _ = is_us_options_holiday(date(2026, 7, 3))
    assert is_hol is True
    early_jul3_2026, _ = is_us_options_early_close(date(2026, 7, 3))
    assert early_jul3_2026 is False

    early_jul3_2025, reason_jul3 = is_us_options_early_close(date(2025, 7, 3))
    assert early_jul3_2025 is True
    assert reason_jul3 == "july_3_early_close"

    early_bf, reason_bf = is_us_options_early_close(date(2026, 11, 27))
    assert early_bf is True
    assert reason_bf == "black_friday_early_close"

    early_xmas_eve, reason_xe = is_us_options_early_close(date(2026, 12, 24))
    assert early_xmas_eve is True
    assert reason_xe == "christmas_eve_early_close"

    open_1230 = describe_us_options_session(_ny_to_utc(2026, 11, 27, 12, 30))
    assert open_1230.status == "open"
    assert open_1230.is_early_close is True
    assert open_1230.close_hhmm == "13:00"

    closed_1305 = describe_us_options_session(_ny_to_utc(2026, 11, 27, 13, 5))
    assert closed_1305.status == "after_hours"
    assert closed_1305.is_open is False

    hol_sess = describe_us_options_session(_ny_to_utc(2026, 4, 3, 11, 0))
    assert hol_sess.status == "closed_holiday"
    assert hol_sess.reason == "good_friday"


def _sample_risk_inputs(
    now: datetime, action: OptionsOrderAction = OptionsOrderAction.BUY_TO_OPEN
) -> tuple[OptionsOrderProposal, OptionsRiskLimits, OptionsPortfolioState, OptionQuote]:
    limits = OptionsRiskLimits(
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
        allowed_underlyings=frozenset({"F", "IWM", "SPY", "QQQ"}),
        trading_start="09:35",
        trading_end="15:45",
        force_exit_time="15:50",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("12"),
        max_quote_age_seconds=30,
    )
    portfolio = OptionsPortfolioState(
        trading_mode=OptionsTradingMode.PAPER,
        broker_account_status=OptionsAccountStatus.ACTIVE,
        account_live_enabled=False,
        server_live_enabled=False,
        cash_balance=Decimal("100"),
        settled_cash=Decimal("100"),
        derivative_buying_power=Decimal("100"),
        held_contracts_for_symbol=1 if action is OptionsOrderAction.SELL_TO_CLOSE else 0,
    )
    quote = OptionQuote(
        occ_symbol="F     261218C00011000",
        streamer_symbol=".F261218C11",
        bid=Decimal("0.10"),
        ask=Decimal("0.11"),
        last=Decimal("0.10"),
        quote_ts=now,
    )
    proposal = OptionsOrderProposal(
        occ_symbol="F     261218C00011000",
        underlying_symbol="F",
        right=OptionRight.CALL,
        strike=Decimal("11"),
        days_to_expiration=21,
        contract_active=True,
        action=action.value,
        order_type="limit",
        quantity=1,
        limit_price=Decimal("0.10")
        if action is OptionsOrderAction.SELL_TO_CLOSE
        else Decimal("0.11"),
        planned_stop_loss_pct=Decimal("30"),
    )
    return proposal, limits, portfolio, quote


def test_risk_engine_blocks_entries_on_holiday_and_early_close_cutoff() -> None:
    eng = OptionsRiskEngine()

    # 1. Good Friday Apr 3, 2026 at 10:30 ET -> BUY_TO_OPEN blocked by Check #13 session window
    hol_ts = _ny_to_utc(2026, 4, 3, 10, 30)
    prop, lim, port, qt = _sample_risk_inputs(hol_ts)
    dec_hol = eng.evaluate(prop, lim, port, qt, now=hol_ts)
    assert dec_hol.approved is False
    assert any(
        c.name == "position_trade_limits_and_session" and "good_friday" in c.message
        for c in dec_hol.failures
    )

    # 2. Black Friday Nov 27, 2026 at 10:30 ET -> BUY_TO_OPEN approved
    bf_open = _ny_to_utc(2026, 11, 27, 10, 30)
    prop2, lim2, port2, qt2 = _sample_risk_inputs(bf_open)
    dec_bf_ok = eng.evaluate(prop2, lim2, port2, qt2, now=bf_open)
    assert dec_bf_ok.approved is True, dec_bf_ok.reasons

    # 3. Black Friday Nov 27, 2026 at 12:50 ET (past 12:45 ET early-close cutoff) -> blocked!
    bf_late = _ny_to_utc(2026, 11, 27, 12, 50)
    prop3, lim3, port3, qt3 = _sample_risk_inputs(bf_late)
    dec_bf_late = eng.evaluate(prop3, lim3, port3, qt3, now=bf_late)
    assert dec_bf_late.approved is False
    assert any(
        c.name == "position_trade_limits_and_session" and "early_close_cutoff" in c.message
        for c in dec_bf_late.failures
    )

    # 4. SELL_TO_CLOSE exit at 12:50 ET on Black Friday remains permitted!
    prop4, lim4, port4, qt4 = _sample_risk_inputs(bf_late, action=OptionsOrderAction.SELL_TO_CLOSE)
    dec_close = eng.evaluate(prop4, lim4, port4, qt4, now=bf_late)
    assert dec_close.approved is True, dec_close.reasons


def test_early_close_triggers_1245_et_eod_liquidation() -> None:
    pos = OpenOptionPositionView(
        occ_symbol="F     261218C00011000",
        underlying_symbol="F",
        right=OptionRight.CALL,
        quantity=1,
        entry_price=Decimal("0.10"),
        opened_at=_ny_to_utc(2026, 11, 27, 11, 30),
        profit_target_pct=Decimal("50"),
        stop_threshold_pct=Decimal("40"),
        max_hold_minutes=None,
    )
    no_exit = evaluate_option_exit(
        pos,
        current_bid=Decimal("0.10"),
        underlying_price=Decimal("11.05"),
        now=_ny_to_utc(2026, 11, 27, 12, 30),
        allow_overnight=False,
        force_exit_time="15:50",
        timezone="America/New_York",
    )
    assert no_exit is None

    early_exit = evaluate_option_exit(
        pos,
        current_bid=Decimal("0.10"),
        underlying_price=Decimal("11.05"),
        now=_ny_to_utc(2026, 11, 27, 12, 46),
        allow_overnight=False,
        force_exit_time="15:50",
        timezone="America/New_York",
    )
    assert early_exit is not None
    assert early_exit.reason is OptionsExitReason.EOD_LIQUIDATION
