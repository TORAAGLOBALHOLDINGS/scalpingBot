"""Integration tests for Options M5 OMS, Paper Trading, T+1 settlement, partial fills,
idempotency, kill-switch reduce-only exit allowance, live timeout -> UNKNOWN safety, and
broker reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from scalper.db.models import Order, Position, User
from scalper.options.brokers.base import BrokerPosition, BrokerUnavailable
from scalper.options.domain.enums import (
    OptionsAccountStatus,
    OptionsAccountType,
    OptionsEnvironment,
    OptionsOrderAction,
    OptionsOrderStatus,
    OptionsTimeInForce,
    OptionsTradingMode,
)
from scalper.options.marketdata.quotes import OptionsQuoteCache, get_options_quote_cache
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.oms.reconciler import BrokerDryRunResult, BrokerOrderSnapshot
from scalper.options.persistence.models import (
    OptionsBrokerageAccount,
    OptionsOrder,
)
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


def _session_open_utc() -> datetime:
    """Return a weekday 10:30 ET timestamp relative to today for deterministic session tests."""
    now = datetime.now(NY)
    days_ahead = 0
    cand = now
    while cand.weekday() >= 5:
        days_ahead += 1
        cand = now + timedelta(days=days_ahead)
    open_et = cand.replace(hour=10, minute=30, second=0, microsecond=0)
    return open_et.astimezone(UTC)


def _occ_20_dte(base_ts: datetime, root: str = "F", strike_int: int = 11) -> str:
    exp = (base_ts.astimezone(NY).date()) + timedelta(days=20)
    return f"{root:<6}{exp:%y%m%d}C{strike_int * 1000:08d}"


async def test_m5_paper_preview_confirm_idempotency_close_and_kill_switch_exit(
    api: ApiHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import scalper.options.risk.engine as opt_risk_eng

    # Keep wall-clock HTTP paper order lifecycle test deterministic on weekends & exchange holidays
    monkeypatch.setattr(opt_risk_eng, "_in_entry_window", lambda _now, _lim: (True, "ok"))

    await api.signup_verified()
    qcache = get_options_quote_cache()

    # Expand trading window to 00:00-23:58<=23:59 so HTTP endpoints (which use real wall-clock)
    # and raise max_loss_per_trade to $15 / max_trades_per_day to 5 for multi-step paper lifecycle.
    prof_r = await api.client.get("/api/options/risk-profile")
    assert prof_r.status_code == 200
    prof = prof_r.json()
    upd = await api.client.put(
        "/api/options/risk-profile",
        json={
            "starting_capital": "200",
            "max_premium_per_trade": "40",
            "preferred_premium_min": "5",
            "preferred_premium_max": "25",
            "max_loss_per_trade": "45",
            "max_daily_loss": "50",
            "max_trades_per_day": 5,
            "max_open_positions": 3,
            "max_contracts": 2,
            "allowed_underlyings": ["F", "SPY"],
            "trading_start": "00:00",
            "trading_end": "23:58",
            "force_exit_time": "23:59",
            "max_quote_age_seconds": 60,
            "max_spread_pct": "20",
        },
    )
    assert upd.status_code == 200, upd.text
    _ = prof

    # Reset paper account to $200 with 0 slippage for exact deterministic assertions
    rst = await api.client.post(
        "/api/options/paper/reset",
        json={"starting_capital": "200", "slippage_bps": "0"},
    )
    assert rst.status_code == 200, rst.text
    assert rst.json()["available_settled_cash"] == "200"

    now = datetime.now(UTC)
    occ = _occ_20_dte(now, "F", 11)
    qcache.upsert_option_quote(
        occ,
        streamer_symbol=".F_TEST",
        bid=Decimal("0.09"),
        ask=Decimal("0.10"),
        bid_size=Decimal("10"),
        ask_size=Decimal("10"),
        quote_ts=now,
    )

    # Prohibited naked short is rejected with 422 before any order row is created
    bad = await api.client.post(
        "/api/options/orders/preview",
        json={
            "occ_symbol": occ,
            "action": "sell_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
        },
    )
    assert bad.status_code == 422

    # 1. Preview valid BTO 1x @ $0.10 ($10 debit + $1.15 open fees = $11.15)
    prev = await api.client.post(
        "/api/options/orders/preview",
        json={
            "occ_symbol": occ,
            "action": "buy_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
        },
    )
    assert prev.status_code == 200, prev.text
    pdata = prev.json()
    assert pdata["risk_validation"]["approved"] is True
    token = pdata["preview_token"]
    assert token

    # Submitting with confirmed=False must fail (400)
    no_conf = await api.client.post(
        "/api/options/orders",
        json={
            "occ_symbol": occ,
            "action": "buy_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
            "idempotency_key": "idem-unconfirmed",
            "preview_token": token,
            "confirmed": False,
        },
    )
    assert no_conf.status_code == 400

    # 2. Submit confirmed order -> fills @ $0.10 in PAPER mode
    sub1 = await api.client.post(
        "/api/options/orders",
        json={
            "occ_symbol": occ,
            "action": "buy_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
            "idempotency_key": "idem-bto-001",
            "preview_token": token,
            "confirmed": True,
        },
    )
    assert sub1.status_code == 201, sub1.text
    ord1 = sub1.json()
    assert ord1["status"] == "filled"
    assert ord1["filled_quantity"] == 1
    assert ord1["avg_fill_price"] == "0.1"
    assert ord1["idempotent_replay"] is False

    # 3. Duplicate submission with same idempotency_key returns existing order without double fill
    sub_dup = await api.client.post(
        "/api/options/orders",
        json={
            "occ_symbol": occ,
            "action": "buy_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
            "idempotency_key": "idem-bto-001",
            "preview_token": token,
            "confirmed": True,
        },
    )
    assert sub_dup.status_code == 201
    assert sub_dup.json()["id"] == ord1["id"]
    assert sub_dup.json()["idempotent_replay"] is True

    # Verify paper account deducted exactly $11.15 ($200 - $11.15 = $188.85)
    pa = (await api.client.get("/api/options/paper/account")).json()
    assert pa["cash_balance"] == "188.85"
    assert pa["settled_cash"] == "188.85"
    assert pa["open_positions_count"] == 1

    # 4. Activate Options Kill Switch: new BTO is blocked, but Sell-to-Close exit is ALLOWED!
    ks = await api.client.post("/api/options/kill-switch", json={"reason": "test emergency stop"})
    assert ks.status_code == 200

    prev_blocked = await api.client.post(
        "/api/options/orders/preview",
        json={
            "occ_symbol": occ,
            "action": "buy_to_open",
            "order_type": "limit",
            "quantity": 1,
            "limit_price": "0.10",
        },
    )
    assert prev_blocked.status_code == 200
    assert prev_blocked.json()["risk_validation"]["approved"] is False
    assert prev_blocked.json()["preview_token"] is None

    # Update quote to profitable exit (bid $0.14 / ask $0.15) and close position while halted!
    qcache.upsert_option_quote(
        occ,
        streamer_symbol=".F_TEST",
        bid=Decimal("0.14"),
        ask=Decimal("0.15"),
        bid_size=Decimal("10"),
        ask_size=Decimal("10"),
        quote_ts=datetime.now(UTC),
    )
    positions = (await api.client.get("/api/options/positions")).json()
    assert len(positions) == 1
    pos_id = positions[0]["id"]

    close_res = await api.client.post(
        f"/api/options/positions/{pos_id}/close",
        json={"limit_price": "0.14"},
    )
    assert close_res.status_code == 200, close_res.text
    assert close_res.json()["status"] == "filled"

    # Gross proceeds $14.00, close fee $0.15 -> net $13.85 enters unsettled_proceeds (T+1)!
    pa_after = (await api.client.get("/api/options/paper/account")).json()
    assert pa_after["open_positions_count"] == 0
    assert Decimal(pa_after["unsettled_proceeds"]) == Decimal("13.85")
    assert Decimal(pa_after["settled_cash"]) == Decimal("188.85")
    assert Decimal(pa_after["cash_balance"]) == Decimal("202.70")
    # Realized net P&L = ($14.00 - $10.00) - ($1.15 + $0.15) = +$2.70
    assert Decimal(pa_after["realized_pnl_total"]) == Decimal("2.70")

    # Scalping orders & positions tables remain 100% empty/untouched
    db = api.session
    sc_orders = (await db.execute(select(func.count()).select_from(Order))).scalar_one()
    sc_pos = (await db.execute(select(func.count()).select_from(Position))).scalar_one()
    assert sc_orders == 0
    assert sc_pos == 0


async def test_m5_partial_fills_modify_cancel_and_live_timeout_to_unknown_reconciliation(
    api: ApiHarness,
) -> None:
    await api.signup_verified()
    ts = _session_open_utc()
    occ = _occ_20_dte(ts, "F", 12)
    cache = OptionsQuoteCache()

    db = api.session
    if True:
        user = (await db.execute(select(User).limit(1))).scalar_one()
        cfg = OptionsConfigService(db)
        await cfg.update_default_profile(
            user,
            {
                "starting_capital": Decimal("300"),
                "max_premium_per_trade": Decimal("50"),
                "preferred_premium_min": Decimal("5"),
                "preferred_premium_max": Decimal("30"),
                "max_loss_per_trade": Decimal("55"),
                "max_daily_loss": Decimal("60"),
                "max_contracts": 2,
                "max_trades_per_day": 5,
                "max_open_positions": 3,
                "max_spread_pct": Decimal("20"),
                "allowed_underlyings": ["F", "SPY"],
            },
        )
        brok = OptionsBrokerageService(
            db,
            api.keyring,
            lambda *_: None,  # type: ignore[arg-type,return-value]
        )
        oms = OptionsOrderManager(
            db,
            brok,
            cfg,
            preview_secret=derive_preview_secret("unit-secret"),
            quote_cache=cache,
            server_live_enabled=False,
        )
        await oms.reset_paper_account(
            user, starting_capital=Decimal("300"), slippage_bps=Decimal("0"), now=ts
        )

        # Quote has ask_size=1 so a 2-contract marketable BTO partially fills 1/2!
        cache.upsert_option_quote(
            occ,
            streamer_symbol=".F12",
            bid=Decimal("0.09"),
            ask=Decimal("0.10"),
            bid_size=Decimal("5"),
            ask_size=Decimal("1"),
            quote_ts=ts,
        )
        prev = await oms.preview_order(
            user,
            occ_symbol=occ,
            action="buy_to_open",
            quantity=2,
            limit_price=Decimal("0.10"),
            now=ts,
        )
        assert prev.decision.approved
        assert prev.preview_token is not None

        ord_partial, _ = await oms.submit_order(
            user,
            occ_symbol=occ,
            action="buy_to_open",
            quantity=2,
            limit_price=Decimal("0.10"),
            idempotency_key="partial-001",
            preview_token=prev.preview_token,
            confirmed=True,
            now=ts,
        )
        assert ord_partial.status is OptionsOrderStatus.PARTIALLY_FILLED
        assert ord_partial.filled_quantity == 1

        # Market moves up to $0.10 / $0.11 (ask_size=5); modifying limit to $0.11 fills remainder!
        cache.upsert_option_quote(
            occ,
            streamer_symbol=".F12",
            bid=Decimal("0.10"),
            ask=Decimal("0.11"),
            bid_size=Decimal("5"),
            ask_size=Decimal("5"),
            quote_ts=ts + timedelta(seconds=1),
        )
        modified = await oms.modify_order(
            user, ord_partial.id, new_limit_price=Decimal("0.11"), now=ts + timedelta(seconds=1)
        )
        assert modified.status is OptionsOrderStatus.FILLED
        assert modified.filled_quantity == 2

        # Resting below-ask order stays ACCEPTED and can be canceled cleanly
        occ2 = _occ_20_dte(ts, "F", 13)
        cache.upsert_option_quote(
            occ2,
            streamer_symbol=".F13",
            bid=Decimal("0.09"),
            ask=Decimal("0.10"),
            bid_size=Decimal("5"),
            ask_size=Decimal("5"),
            quote_ts=ts + timedelta(seconds=2),
        )
        prev2 = await oms.preview_order(
            user,
            occ_symbol=occ2,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("0.09"),
            now=ts + timedelta(seconds=2),
        )
        assert prev2.preview_token is not None
        resting, _ = await oms.submit_order(
            user,
            occ_symbol=occ2,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("0.09"),
            idempotency_key="resting-001",
            preview_token=prev2.preview_token,
            confirmed=True,
            now=ts + timedelta(seconds=2),
        )
        assert resting.status is OptionsOrderStatus.ACCEPTED
        canceled = await oms.cancel_order(user, resting.id, now=ts + timedelta(seconds=3))
        assert canceled.status is OptionsOrderStatus.CANCELED

        # --- Live timeout -> UNKNOWN safety (never blindly retried; resolved via reconciliation)
        live_acct = OptionsBrokerageAccount(
            user_id=user.id,
            broker="tastytrade",
            environment=OptionsEnvironment.SANDBOX,
            label="live-timeout-test",
            status=OptionsAccountStatus.ACTIVE,
            broker_account_number="5WP82027",
            account_type=OptionsAccountType.CASH,
            trading_mode=OptionsTradingMode.LIVE,
            live_enabled=True,
        )
        db.add(live_acct)
        await db.commit()

        from scalper.options.persistence.models import OptionsAccountSnapshot

        db.add(
            OptionsAccountSnapshot(
                account_id=live_acct.id,
                broker_account_number="5WP82027",
                cash_balance=Decimal("500"),
                net_liquidating_value=Decimal("500"),
                derivative_buying_power=Decimal("500"),
                equity_buying_power=Decimal("500"),
                cash_available_to_withdraw=Decimal("500"),
                settled_cash_estimate=Decimal("500"),
                raw={},
            )
        )
        await db.commit()

        submit_calls = 0

        class TimeoutThenReconcileExecutor:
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
                _ = (account_number, occ_symbol, action, quantity, limit_price, time_in_force)
                return BrokerDryRunResult(approved=True, estimated_fees=Decimal("1.14"))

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
                nonlocal submit_calls
                _ = (
                    account_number,
                    client_order_id,
                    occ_symbol,
                    action,
                    quantity,
                    limit_price,
                    time_in_force,
                )
                submit_calls += 1
                raise BrokerUnavailable("simulated network timeout after POST /orders")

            async def replace_order(self, *args: object, **kwargs: object) -> BrokerOrderSnapshot:
                raise AssertionError("must not replace UNKNOWN order")

            async def cancel_order(self, *args: object, **kwargs: object) -> BrokerOrderSnapshot:
                raise AssertionError("must not cancel UNKNOWN order before reconcile")

            async def list_orders(self, account_number: str) -> list[BrokerOrderSnapshot]:
                _ = account_number
                # Broker received the timed-out order under our deterministic client_order_id!
                unk = (
                    await db.execute(
                        select(OptionsOrder).where(
                            OptionsOrder.status == OptionsOrderStatus.UNKNOWN
                        )
                    )
                ).scalar_one()
                return [
                    BrokerOrderSnapshot(
                        broker_order_id="tt-ord-9901",
                        client_order_id=unk.client_order_id,
                        occ_symbol=unk.occ_symbol,
                        action=unk.action,
                        status=OptionsOrderStatus.ACCEPTED,
                        quantity=unk.quantity,
                        filled_quantity=0,
                        limit_price=unk.limit_price,
                    )
                ]

        live_oms = OptionsOrderManager(
            db,
            brok,
            cfg,
            preview_secret=derive_preview_secret("unit-secret"),
            quote_cache=cache,
            live_executor=TimeoutThenReconcileExecutor(),
            server_live_enabled=True,
        )

        occ_live = _occ_20_dte(ts, "F", 14)
        cache.upsert_option_quote(
            occ_live,
            streamer_symbol=".F14",
            bid=Decimal("0.09"),
            ask=Decimal("0.10"),
            quote_ts=ts + timedelta(seconds=3),
        )
        p_live = await live_oms.preview_order(
            user,
            occ_symbol=occ_live,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("0.10"),
            now=ts + timedelta(seconds=3),
        )
        assert p_live.trading_mode is OptionsTradingMode.LIVE
        assert p_live.preview_token is not None

        unk_order, _ = await live_oms.submit_order(
            user,
            occ_symbol=occ_live,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("0.10"),
            idempotency_key="live-timeout-001",
            preview_token=p_live.preview_token,
            confirmed=True,
            now=ts + timedelta(seconds=3),
        )
        # Crucially: submit_order was called ONCE (never blindly retried!) and marked UNKNOWN
        assert submit_calls == 1
        assert unk_order.status is OptionsOrderStatus.UNKNOWN

        # Reconciler resolves UNKNOWN -> ACCEPTED and detects broker-only position discrepancies
        checked, resolved, updated, unresolved = await live_oms.reconciler.reconcile_live_orders(
            db,
            user.id,
            await live_oms.live_executor.list_orders("5WP82027"),
            now=ts,  # type: ignore[union-attr]
        )
        assert checked == 1
        assert resolved == 1
        assert updated == 1
        assert unresolved == ()
        await db.refresh(unk_order)
        assert unk_order.status is OptionsOrderStatus.ACCEPTED
        assert unk_order.broker_order_id == "tt-ord-9901"

        matched, disc = await live_oms.reconciler.reconcile_live_positions(
            db,
            user.id,
            live_acct.id,
            [
                BrokerPosition(
                    symbol=occ_live,
                    instrument_type="Equity Option",
                    underlying_symbol="F",
                    quantity=Decimal("1"),
                    direction="Long",
                    average_open_price=Decimal("0.10"),
                    close_price=Decimal("0.10"),
                    multiplier=Decimal("100"),
                    expires_at=None,
                )
            ],
        )
        assert matched == 0
        assert len(disc) == 1
        assert disc[0].discrepancy_type == "broker_only"


async def test_same_day_consecutive_losses_reset_next_session_and_close_reason_persisted(
    api: ApiHarness,
) -> None:
    """Prior-day consecutive losses must NOT deadlock future sessions (`today_local` scoping),
    whereas 2 losses on the SAME session trigger `max_consecutive_losses`, and `close_reason`
    propagates into `OptionsPosition.close_reason` & `OptionsTrade.exit_reason`."""
    from scalper.options.persistence.models import OptionsPosition, OptionsTrade
    from scalper.options.services.market_and_risk import OptionsMarketAndRiskService

    await api.signup_verified()
    day1_ts = datetime(2026, 12, 16, 15, 30, tzinfo=UTC)  # Wed 10:30 ET
    day2_ts = datetime(2026, 12, 17, 15, 30, tzinfo=UTC)  # Thu 10:30 ET
    occ = _occ_20_dte(day1_ts, "SPY", 600)
    cache = OptionsQuoteCache()
    db = api.session

    user = (await db.execute(select(User).limit(1))).scalar_one()
    cfg = OptionsConfigService(db)
    prof = await cfg.update_default_profile(
        user,
        {
            "starting_capital": Decimal("2000"),
            "max_premium_per_trade": Decimal("300"),
            "preferred_premium_min": Decimal("40"),
            "preferred_premium_max": Decimal("220"),
            "max_loss_per_trade": Decimal("110"),
            "max_daily_loss": Decimal("140"),
            "max_contracts": 1,
            "max_trades_per_day": 5,
            "max_open_positions": 1,
            "max_consecutive_losses": 2,
            "max_spread_pct": Decimal("15"),
            "allowed_underlyings": ["SPY"],
        },
    )
    brok = OptionsBrokerageService(
        db,
        api.keyring,
        lambda *_: None,  # type: ignore[arg-type]
    )
    oms = OptionsOrderManager(
        db,
        brok,
        cfg,
        preview_secret=derive_preview_secret("unit-secret"),
        quote_cache=cache,
        server_live_enabled=False,
    )
    mr = OptionsMarketAndRiskService(
        db,
        brok,
        cfg,
        quote_cache=cache,
        server_live_enabled=False,
    )
    await oms.reset_paper_account(
        user, starting_capital=Decimal("2000"), slippage_bps=Decimal("0"), now=day1_ts
    )

    # Helper to open @ $1.00 and close @ $0.90 (net loss) at a given timestamp with close_reason
    async def _execute_losing_roundtrip(base_ts: datetime, idx: int, reason: str) -> None:
        cache.upsert_option_quote(
            occ,
            streamer_symbol=".SPY600",
            bid=Decimal("0.98"),
            ask=Decimal("1.00"),
            bid_size=Decimal("50"),
            ask_size=Decimal("50"),
            quote_ts=base_ts,
        )
        prev = await oms.preview_order(
            user,
            occ_symbol=occ,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("1.00"),
            now=base_ts,
        )
        assert prev.decision.approved is True, prev.decision.reasons
        assert prev.preview_token is not None
        await oms.submit_order(
            user,
            occ_symbol=occ,
            action="buy_to_open",
            quantity=1,
            limit_price=Decimal("1.00"),
            idempotency_key=f"loss-bto-{idx}",
            preview_token=prev.preview_token,
            confirmed=True,
            now=base_ts,
        )
        open_pos = (
            await db.execute(
                select(OptionsPosition).where(
                    OptionsPosition.user_id == user.id,
                    OptionsPosition.closed_at.is_(None),
                )
            )
        ).scalar_one()

        close_ts = base_ts + timedelta(minutes=10)
        cache.upsert_option_quote(
            occ,
            streamer_symbol=".SPY600",
            bid=Decimal("0.90"),
            ask=Decimal("0.92"),
            bid_size=Decimal("50"),
            ask_size=Decimal("50"),
            quote_ts=close_ts,
        )
        await oms.close_position(
            user,
            position_id=open_pos.id,
            limit_price=Decimal("0.90"),
            close_reason=reason,
            now=close_ts,
        )

    # Day 1: 2 consecutive losing trades -> consecutive_losses == 2 on Day 1
    await _execute_losing_roundtrip(day1_ts, 1, "underlying_invalidation")
    await _execute_losing_roundtrip(day1_ts + timedelta(minutes=25), 2, "stop_threshold")

    # Verify close_reason & exit_reason attribution on the first closed position/trade
    closed_trades = list(
        (
            await db.execute(
                select(OptionsTrade)
                .where(OptionsTrade.user_id == user.id)
                .order_by(OptionsTrade.closed_at.asc())
            )
        ).scalars()
    )
    assert len(closed_trades) == 2
    assert closed_trades[0].exit_reason == "underlying_invalidation"
    assert closed_trades[1].exit_reason == "stop_threshold"

    closed_positions = list(
        (
            await db.execute(
                select(OptionsPosition)
                .where(OptionsPosition.user_id == user.id)
                .order_by(OptionsPosition.closed_at.asc())
            )
        ).scalars()
    )
    assert closed_positions[0].close_reason == "underlying_invalidation"
    assert closed_positions[1].close_reason == "stop_threshold"

    # Still on Day 1 (+50m): consecutive_losses == 2 blocks a 3rd entry on Day 1
    day1_late = day1_ts + timedelta(minutes=50)
    pf_day1_mr, _ = await mr.build_portfolio_state(user, prof, now=day1_late)
    assert pf_day1_mr.consecutive_losses == 2
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SPY600",
        bid=Decimal("0.98"),
        ask=Decimal("1.00"),
        quote_ts=day1_late,
    )
    prev_day1_blocked = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("1.00"),
        now=day1_late,
    )
    assert prev_day1_blocked.decision.approved is False
    assert any(
        "daily_loss_and_streak" in r and "losses in a row" in r
        for r in prev_day1_blocked.decision.reasons
    )

    # Day 2 (next RTH session): consecutive_losses resets to 0 — NO cross-day deadlock!
    pf_day2_mr, _ = await mr.build_portfolio_state(user, prof, now=day2_ts)
    assert pf_day2_mr.consecutive_losses == 0
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SPY600",
        bid=Decimal("0.98"),
        ask=Decimal("1.00"),
        quote_ts=day2_ts,
    )
    prev_day2_ok = await oms.preview_order(
        user,
        occ_symbol=occ,
        action="buy_to_open",
        quantity=1,
        limit_price=Decimal("1.00"),
        now=day2_ts,
    )
    assert prev_day2_ok.decision.approved is True, prev_day2_ok.decision.reasons
