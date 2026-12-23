"""Regression tests for Options OMS & Engine exit resilience:
1. Sandbox `SELL_TO_CLOSE` and `BUY_TO_OPEN` `dry_run_order` `TimeoutError` handling.
2. `submit_order` rollback safety when an unexpected exception occurs after `PENDING_SUBMIT` flush.
3. Self-healing of orphaned `PENDING_SUBMIT` paper orders in `evaluate_working_orders`.
4. Suppression of post-close (`session_state != "open"`) exit spam and immediate next-open
   liquidation of prior-session positions when `allow_overnight=False`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from scalper.core.config import get_settings
from scalper.db.models import User
from scalper.options.defaults import PAPER_SOAK_PROFILE_TUNING
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsOrderType,
    OptionsPositionStatus,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.engine.runtime import run_options_engine_cycle
from scalper.options.marketdata.quotes import OptionsQuoteCache
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.oms.reconciler import BrokerDryRunResult, BrokerOrderSnapshot
from scalper.options.persistence.models import (
    OptionsBrokerageAccount,
    OptionsOrder,
    OptionsOrderEvent,
    OptionsPosition,
    OptionsRiskEvent,
    OptionsTrade,
)
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


def _occ_put(base_ts: datetime, root: str = "SOFI", strike_int: int = 13, dte: int = 17) -> str:
    exp = base_ts.astimezone(NY).date() + timedelta(days=dte)
    return f"{root:<6}{exp:%y%m%d}P{strike_int * 1000:08d}"


class _TimeoutOnCloseDryRunExecutor:
    """Fake sandbox broker executor whose `dry_run_order` raises `TimeoutError` on close."""

    def __init__(self, *, fail_open_dry_run_timeout: bool = False) -> None:
        self.fail_open_dry_run_timeout = fail_open_dry_run_timeout
        self.crash_unexpected = False

    async def dry_run_order(
        self,
        account_number: str,
        *,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerDryRunResult:
        if self.crash_unexpected:
            raise RuntimeError("unexpected transport crash after pending_submit flush")
        if action is OptionsOrderAction.SELL_TO_CLOSE:
            raise TimeoutError("tastytrade cert dry-run timed out on SELL_TO_CLOSE")
        if self.fail_open_dry_run_timeout:
            raise TimeoutError("tastytrade cert dry-run timed out on BUY_TO_OPEN")
        return BrokerDryRunResult(approved=True, estimated_fees=Decimal("1.15"))

    async def submit_order(
        self,
        account_number: str,
        *,
        client_order_id: str,
        occ_symbol: str,
        action: OptionsOrderAction,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot:
        return BrokerOrderSnapshot(
            broker_order_id="2543008",
            client_order_id=client_order_id,
            occ_symbol=occ_symbol,
            action=action,
            status=OptionsOrderStatus.ACCEPTED,
            quantity=quantity,
            filled_quantity=0,
            limit_price=limit_price,
            raw={"sandbox": True, "account_number": account_number},
        )

    async def replace_order(
        self,
        account_number: str,
        broker_order_id: str,
        *,
        quantity: int,
        limit_price: Decimal,
        time_in_force: OptionsTimeInForce,
    ) -> BrokerOrderSnapshot:
        raise TimeoutError("replace timed out")

    async def cancel_order(self, account_number: str, broker_order_id: str) -> BrokerOrderSnapshot:
        raise TimeoutError("cancel timed out")

    async def list_orders(self, account_number: str) -> list[BrokerOrderSnapshot]:
        return []


async def test_sandbox_dry_run_timeouts_and_rollback_never_strand_pending_submit(
    api: ApiHarness,
) -> None:
    await api.signup_verified("exit-resilience@example.com")
    db = api.session
    user = (await db.execute(select(User).limit(1))).scalar_one()

    day_ts = datetime(2026, 12, 22, 16, 51, tzinfo=UTC)  # Tue 11:51 ET
    occ = _occ_put(day_ts, "SOFI", 13, dte=17)
    cache = OptionsQuoteCache()

    cfg = OptionsConfigService(db)
    await cfg.update_default_profile(
        user,
        {
            "starting_capital": Decimal("2000"),
            "max_premium_per_trade": Decimal("300"),
            "preferred_premium_min": Decimal("50"),
            "preferred_premium_max": Decimal("180"),
            "max_loss_per_trade": Decimal("95"),
            "max_daily_loss": Decimal("140"),
            **PAPER_SOAK_PROFILE_TUNING,
        },
    )

    sandbox_acct = OptionsBrokerageAccount(
        user_id=user.id,
        broker="tastytrade",
        environment=OptionsEnvironment.SANDBOX,
        label="default",
        broker_account_number="5WP82027",
        account_type=OptionsAccountType.CASH,
        trading_mode=OptionsTradingMode.PAPER,
        status=OptionsAccountStatus.ACTIVE,
        live_enabled=False,
    )
    db.add(sandbox_acct)
    await db.commit()

    brok = OptionsBrokerageService(db, api.keyring, lambda *_: None)  # type: ignore[arg-type]
    fake_exec = _TimeoutOnCloseDryRunExecutor()
    oms = OptionsOrderManager(
        db,
        brok,
        cfg,
        preview_secret=derive_preview_secret("unit-secret"),
        quote_cache=cache,
        live_executor=fake_exec,
        server_live_enabled=False,
    )
    await oms.reset_paper_account(
        user, starting_capital=Decimal("2000"), slippage_bps=Decimal("0"), now=day_ts
    )

    # 1. BUY_TO_OPEN succeeds and routes to sandbox account 5WP82027
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.53"),
        ask=Decimal("0.55"),
        bid_size=Decimal("40"),
        ask_size=Decimal("40"),
        quote_ts=day_ts,
    )
    prev = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        now=day_ts,
    )
    assert prev.decision.approved is True, prev.decision.reasons
    assert prev.preview_token is not None
    entry_order, _ = await oms.submit_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        idempotency_key="sofi-bto-1",
        preview_token=prev.preview_token,
        confirmed=True,
        now=day_ts,
    )
    assert entry_order.status is OptionsOrderStatus.FILLED
    assert entry_order.broker_order_id == "2543008"

    open_pos = (
        await db.execute(
            select(OptionsPosition).where(
                OptionsPosition.user_id == user.id,
                OptionsPosition.status == OptionsPositionStatus.OPEN,
            )
        )
    ).scalar_one()

    # 2. SELL_TO_CLOSE dry_run_order raises TimeoutError -> paper exit still fills cleanly!
    exit_ts = day_ts + timedelta(minutes=90)
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.57"),
        ask=Decimal("0.59"),
        bid_size=Decimal("40"),
        ask_size=Decimal("40"),
        quote_ts=exit_ts,
    )
    close_order = await oms.close_position(
        user,
        open_pos.id,
        limit_price=Decimal("0.57"),
        close_reason="time_exit",
        now=exit_ts,
    )
    assert close_order.status is OptionsOrderStatus.FILLED
    await db.refresh(open_pos)
    assert open_pos.status is OptionsPositionStatus.CLOSED
    assert open_pos.close_reason == "time_exit"

    pending_cnt = (
        await db.execute(
            select(func.count(OptionsOrder.id)).where(
                OptionsOrder.user_id == user.id,
                OptionsOrder.status == OptionsOrderStatus.PENDING_SUBMIT,
            )
        )
    ).scalar_one()
    assert pending_cnt == 0

    # 3. BUY_TO_OPEN dry_run_order TimeoutError marks order REJECTED instead of crashing
    fake_exec.fail_open_dry_run_timeout = True
    retry_ts = exit_ts + timedelta(minutes=5)
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.54"),
        ask=Decimal("0.55"),
        quote_ts=retry_ts,
    )
    prev2 = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        now=retry_ts,
    )
    assert prev2.preview_token is not None
    rej_order, _ = await oms.submit_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        idempotency_key="sofi-bto-timeout",
        preview_token=prev2.preview_token,
        confirmed=True,
        now=retry_ts,
    )
    assert rej_order.status is OptionsOrderStatus.REJECTED
    assert "sandbox_dry_run_failed" in (rej_order.rejection_reason or "")

    # 4. Unexpected RuntimeError during submit_order rolls back flushed PENDING_SUBMIT row
    fake_exec.fail_open_dry_run_timeout = False
    fake_exec.crash_unexpected = True
    crash_ts = retry_ts + timedelta(minutes=5)
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.54"),
        ask=Decimal("0.55"),
        quote_ts=crash_ts,
    )
    prev3 = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        now=crash_ts,
    )
    assert prev3.preview_token is not None
    with pytest.raises(RuntimeError, match="unexpected transport crash"):
        await oms.submit_order(
            user,
            occ_symbol=occ,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("0.55"),
            idempotency_key="sofi-bto-crash",
            preview_token=prev3.preview_token,
            confirmed=True,
            now=crash_ts,
        )
    # Outer caller commits later in cycle -> rolled-back PENDING_SUBMIT row must NOT persist!
    await db.commit()
    pending_after_crash = (
        await db.execute(
            select(func.count(OptionsOrder.id)).where(
                OptionsOrder.user_id == user.id,
                OptionsOrder.status == OptionsOrderStatus.PENDING_SUBMIT,
            )
        )
    ).scalar_one()
    assert pending_after_crash == 0


async def test_engine_heals_orphaned_pending_submit_skips_post_close_spam_and_liquidates_next_open(
    api: ApiHarness,
) -> None:
    await api.signup_verified("orphan-heal@example.com")
    db = api.session
    user = (await db.execute(select(User).limit(1))).scalar_one()

    day1_entry = datetime(2026, 12, 22, 16, 51, tzinfo=UTC)  # Tue 11:51 ET
    day1_orphan = datetime(2026, 12, 22, 18, 20, 55, tzinfo=UTC)  # Tue 13:20:55 ET
    day1_after_close = datetime(2026, 12, 22, 22, 0, tzinfo=UTC)  # Tue 17:00 ET (closed)
    day2_open = datetime(2026, 12, 23, 14, 35, tzinfo=UTC)  # Wed 09:35 ET (open)
    occ = _occ_put(day1_entry, "SOFI", 13, dte=17)
    exp_date = day1_entry.astimezone(NY).date() + timedelta(days=17)

    cache = OptionsQuoteCache()
    cfg = OptionsConfigService(db)
    await cfg.update_default_profile(
        user,
        {
            "starting_capital": Decimal("2000"),
            "max_premium_per_trade": Decimal("300"),
            "preferred_premium_min": Decimal("50"),
            "preferred_premium_max": Decimal("180"),
            "max_loss_per_trade": Decimal("95"),
            "max_daily_loss": Decimal("140"),
            "allow_overnight": False,
            **PAPER_SOAK_PROFILE_TUNING,
        },
    )
    brok = OptionsBrokerageService(db, api.keyring, lambda *_: None)  # type: ignore[arg-type]
    oms = OptionsOrderManager(
        db,
        brok,
        cfg,
        preview_secret=derive_preview_secret("unit-secret"),
        quote_cache=cache,
        server_live_enabled=False,
    )
    paper_acct = await oms.reset_paper_account(
        user, starting_capital=Decimal("2000"), slippage_bps=Decimal("0"), now=day1_entry
    )

    # Open 1x SOFI put @ $0.55 on Day 1
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.53"),
        ask=Decimal("0.55"),
        bid_size=Decimal("40"),
        ask_size=Decimal("40"),
        quote_ts=day1_entry,
    )
    prev = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        now=day1_entry,
    )
    assert prev.preview_token is not None
    await oms.submit_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("0.55"),
        idempotency_key="sofi-day1-open",
        preview_token=prev.preview_token,
        confirmed=True,
        max_hold_minutes=90,
        now=day1_entry,
    )

    # Seed an orphaned PENDING_SUBMIT SELL_TO_CLOSE order (exact Dec 22 regression state)
    orphaned_order = OptionsOrder(
        user_id=user.id,
        trading_mode=OptionsTradingMode.PAPER,
        paper_account_id=paper_acct.account.id,
        client_order_id=f"orphan-{uuid.uuid4().hex[:16]}",
        occ_symbol=occ,
        underlying_symbol="SOFI",
        option_right=OptionRight.PUT,
        strike=Decimal("13"),
        expiration_date=exp_date,
        multiplier=100,
        action=OptionsOrderAction.SELL_TO_CLOSE,
        order_type=OptionsOrderType.LIMIT,
        time_in_force=OptionsTimeInForce.DAY,
        quantity=1,
        filled_quantity=0,
        limit_price=Decimal("0.57"),
        estimated_fees=Decimal("0.15"),
        realized_fees=Decimal("0"),
        status=OptionsOrderStatus.PENDING_SUBMIT,
        submitted_at=day1_orphan,
        raw_broker={"close_reason": "time_exit"},
    )
    db.add(orphaned_order)
    await db.commit()

    risk_events_before = (
        await db.execute(
            select(func.count(OptionsRiskEvent.id)).where(OptionsRiskEvent.user_id == user.id)
        )
    ).scalar_one()

    # 1. After-hours cycle (17:00 ET): heals orphaned PENDING_SUBMIT -> CANCELED and does NOT spam
    # futile exit orders while exchange session is closed!
    after_stats = await run_options_engine_cycle(
        db,
        get_settings(),
        cache,
        refresh_live_quotes=False,
        now=day1_after_close,
    )
    assert after_stats["exits_submitted"] == 0
    assert after_stats.get("working_orders_progressed", 0) == 1

    await db.refresh(orphaned_order)
    assert orphaned_order.status is OptionsOrderStatus.CANCELED
    heal_ev = (
        await db.execute(
            select(OptionsOrderEvent).where(
                OptionsOrderEvent.order_id == orphaned_order.id,
                OptionsOrderEvent.event_type == "paper_orphaned_pending_canceled",
            )
        )
    ).scalar_one_or_none()
    assert heal_ev is not None

    risk_events_after_close = (
        await db.execute(
            select(func.count(OptionsRiskEvent.id)).where(OptionsRiskEvent.user_id == user.id)
        )
    ).scalar_one()
    assert risk_events_after_close == risk_events_before

    # 2. Next RTH open (Wed 09:35 ET): prior-session overnight position is immediately liquidated!
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SOFI270108P13",
        bid=Decimal("0.56"),
        ask=Decimal("0.58"),
        bid_size=Decimal("40"),
        ask_size=Decimal("40"),
        quote_ts=day2_open,
    )
    open_stats = await run_options_engine_cycle(
        db,
        get_settings(),
        cache,
        refresh_live_quotes=False,
        now=day2_open,
    )
    assert open_stats["exits_submitted"] == 1

    pos_row = (
        await db.execute(select(OptionsPosition).where(OptionsPosition.user_id == user.id))
    ).scalar_one()
    assert pos_row.status is OptionsPositionStatus.CLOSED
    assert pos_row.close_reason == "eod_liquidation"

    trade_row = (
        await db.execute(select(OptionsTrade).where(OptionsTrade.user_id == user.id))
    ).scalar_one()
    assert trade_row.exit_reason == "eod_liquidation"
    assert trade_row.exit_price == Decimal("0.56")
