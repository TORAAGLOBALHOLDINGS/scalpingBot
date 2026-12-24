"""PostgreSQL integration & simulation tests for Phase 8:
- Sandbox mode (Coinbase orders/preview validation + simulated fills + real account fee tier)
- Triple-gated live trading (env flag OFF by default, exact confirmation phrase, live preflight
  catching transfer-capable keys / low balances / kill switch)
- LiveBotRunner + ExchangeReconciler: ack-without-fill, private user WS fill ingestion,
  API timeout -> UNKNOWN -> grace period -> reconcile, exchange downtime resilience,
  and external balance-drift HALT protection.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from scalper.accounting.fees import FeeModel
from scalper.core.config import AppEnv, get_settings
from scalper.db.models import (
    Bot,
    ExchangeAccount,
    ExchangeBalanceSnapshot,
    Order,
    Position,
    RiskEvent,
)
from scalper.domain.enums import (
    BotStatus,
    ExchangeAccountStatus,
    OrderState,
    OrderType,
    PositionStatus,
    RiskResult,
    Side,
    TradingMode,
)
from scalper.exchanges.base import (
    Balance,
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeRejected,
    ExchangeUnavailable,
    FeeTier,
    KeyPermissions,
)
from scalper.exchanges.coinbase.execution import OrderPreview
from scalper.exchanges.coinbase.ws_user import UserOrderEvent
from scalper.execution.live_runner import LiveBotRunner
from scalper.execution.order_manager import OrderSubmission
from scalper.execution.preflight import LIVE_CONFIRMATION_PHRASE
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.runner import PaperBotRunner
from scalper.risk.models import IntentPurpose
from tests.fakes import SAFE_PERMS, FakeAccountAdapter, coinbase_test_credentials
from tests.integration.conftest import ApiHarness
from tests.trading_helpers import NOW, RULES
from tests.unit.test_backtest import synthetic_trend_series

pytestmark = pytest.mark.integration
D = Decimal


async def _connect_account(api: ApiHarness, label: str = "cb-main") -> uuid.UUID:
    k, s = coinbase_test_credentials()
    r = await api.client.post(
        "/api/exchanges/connect",
        json={
            "exchange": "coinbase",
            "environment": "production",
            "label": label,
            "api_key": k,
            "api_secret": s,
        },
    )
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["account"]["id"])


class FakeLiveExecutionAdapter:
    """Simulates real Coinbase order lifecycle: ack without fill, WS/REST fill lookup,
    timeouts, and downtime."""

    def __init__(self) -> None:
        self.orders: dict[str, ExchangeOrderUpdate] = {}
        self.next_error: Exception | None = None
        self.get_error: Exception | None = None
        self._seq = 0

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        if self.next_error is not None:
            err = self.next_error
            self.next_error = None
            raise err
        self._seq += 1
        upd = ExchangeOrderUpdate(
            client_order_id=req.client_order_id,
            exchange_order_id=f"cb-live-{self._seq}",
            state=OrderState.ACCEPTED,
            ts=NOW,
            fills=(),  # real Coinbase POST /orders ack carries zero fills
        )
        self.orders[req.client_order_id] = upd
        return upd

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        upd = ExchangeOrderUpdate(
            client_order_id=client_order_id,
            exchange_order_id=exchange_order_id or "cb-cancel",
            state=OrderState.CANCELED,
            ts=NOW,
            fills=(),
        )
        self.orders[client_order_id] = upd
        return upd

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        if self.get_error is not None:
            raise self.get_error
        return self.orders.get(client_order_id)


async def test_sandbox_mode_preflight_and_order_preview_simulation(api: ApiHarness) -> None:
    await api.signup_verified("sandbox@example.com")
    acct_id = await _connect_account(api)

    # Set a low fee tier on FakeAdapterFactory so sandbox preflight picks it up
    from scalper.exchanges.base import FeeTier

    api.exchange.fee = FeeTier(D("0.0000"), D("0.0004"), "VIP")

    r_create = await api.client.post(
        "/api/bots",
        json={
            "name": "sandbox-bot",
            "mode": "sandbox",
            "exchange_account_id": str(acct_id),
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "use_ai_filter": False,
        },
    )
    assert r_create.status_code == 201, r_create.text
    bot_id = uuid.UUID(r_create.json()["id"])

    # Preflight succeeds and reports available USD balance + VIP fee tier
    r_pf = await api.client.post(f"/api/bots/{bot_id}/preflight")
    assert r_pf.status_code == 200, r_pf.text
    assert r_pf.json()["ready"] is True
    assert r_pf.json()["available_quote"] == "10000"

    # Start sandbox bot -> creates PaperSession using live account's VIP fee tier
    r_start = await api.client.post(f"/api/bots/{bot_id}/start")
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["status"] == "running"
    assert r_start.json()["hypothetical"] is True
    assert r_start.json()["paper_session"]["fee_model"]["taker_rate"] == "0.0004"

    # Drive PaperBotRunner in SANDBOX mode with a recorded previewer
    preview_calls: list[ExchangeOrderRequest] = []

    class RecordingPreviewer:
        reject_next = False

        async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
            preview_calls.append(req)
            if self.reject_next:
                self.reject_next = False
                raise ExchangeRejected("Coinbase preview rejected size")
            return OrderPreview(D("0.20"), D("500"), req.quantity, None, None, None, ())

    previewer = RecordingPreviewer()
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    runner = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        mode=TradingMode.SANDBOX,
        exchange_account_id=acct_id,
        previewer=previewer,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    bars = synthetic_trend_series(80)
    await runner.recover(api.session, warmup_candles=bars[:60])

    # First actionable candle: force Coinbase preview rejection -> Order is REJECTED, no position!
    previewer.reject_next = True
    opened = None
    for idx in range(60, len(bars)):
        b = bars[idx]
        ts = b.open_time + timedelta(minutes=1)
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, b.close - D("0.50"), D("5.0")),
                BookLevel(BookSide.ASK, b.close + D("0.50"), D("5.0")),
            ],
            ts,
        )
        health.on_connected(ts)
        health.on_live(ts)
        health.on_message(ts, ts)
        health.last_book_update_at = ts
        health.last_trade_at = ts
        res = await runner.on_candle(api.session, b, now=ts)
        if res is not None and res.order.state is OrderState.REJECTED:
            assert res.position is None
            continue
        if res is not None and res.position is not None:
            opened = res
            break

    assert len(preview_calls) >= 2
    assert opened is not None and opened.position is not None
    assert opened.order.mode is TradingMode.SANDBOX


async def test_triple_gated_live_trading_enforcement(
    api: ApiHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    await api.signup_verified("livegate@example.com")
    acct_id = await _connect_account(api, "cb-live")

    r_bot = await api.client.post(
        "/api/bots",
        json={
            "name": "canary-bot",
            "mode": "sandbox",
            "exchange_account_id": str(acct_id),
            "use_ai_filter": False,
        },
    )
    assert r_bot.status_code == 201
    bot_id = uuid.UUID(r_bot.json()["id"])

    # Gate 1: Default SCALPER_LIVE_TRADING_ENABLED=false blocks live confirmation -> 403
    assert settings.live_trading_enabled is False
    r_blocked = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={
            "confirmation_phrase": LIVE_CONFIRMATION_PHRASE,
            "acknowledge_loss_risk": True,
        },
    )
    assert r_blocked.status_code == 403

    # LiveBotRunner also refuses to construct when live_trading_enabled=False
    with pytest.raises(PermissionError):
        LiveBotRunner(
            bot_id=bot_id,
            user_id=uuid.uuid4(),
            exchange_account_id=acct_id,
            symbol="BTC/USD",
            rules=RULES,
            book=OrderBook("BTC/USD"),
            health=FeedHealth("BTC/USD"),
            execution_adapter=FakeLiveExecutionAdapter(),
            account_adapter=FakeAccountAdapter(SAFE_PERMS, [], None),
            fees=FeeModel(D("0.004"), D("0.006")),
            live_trading_enabled=False,
        )

    # Enable deployment flag (simulating opted-in production server) to test Gates 2 & 3
    monkeypatch.setattr(settings, "app_env", AppEnv.PRODUCTION)
    monkeypatch.setattr(settings, "live_trading_enabled", True)

    # Gate 2: Wrong confirmation phrase rejected -> 422
    r_bad_phrase = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": "yes go live", "acknowledge_loss_risk": True},
    )
    assert r_bad_phrase.status_code == 422

    # Gate 3a: Preflight catches key that gained transfer permission -> 409 & invalidates!
    api.exchange.perms = KeyPermissions(
        can_view=True, can_trade=True, can_transfer=True, portfolio_id="pf-123"
    )
    r_unsafe = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
    )
    assert r_unsafe.status_code == 409
    api.session.expire_all()
    acct_row = await api.session.get(ExchangeAccount, acct_id)
    assert acct_row is not None and acct_row.status is ExchangeAccountStatus.INVALID

    # Re-activate safe permissions via revalidate endpoint, then test low-balance rejection
    api.exchange.perms = SAFE_PERMS
    assert (await api.client.post(f"/api/exchanges/{acct_id}/validate")).status_code == 200

    api.exchange.balances = [Balance("USD", D("2.00"), D("0"))]
    r_low_bal = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
    )
    assert r_low_bal.status_code == 409

    # Restore $5,000 USD balance: retail fee tier (0.40% maker / 0.60% taker = 1.03% cost) vs
    # 0.60% TP is caught by Gate 3c (fee_edge_viability) before wasting capital on blocked trades!
    api.exchange.balances = [Balance("USD", D("5000.00"), D("0")), Balance("BTC", D("0"), D("0"))]
    r_fee_blocked = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
    )
    assert r_fee_blocked.status_code == 409
    assert "fee_edge_viability" in r_fee_blocked.text

    # Viable fee tier for 0.60% TP -> all 3 gates pass!
    api.exchange.fee = FeeTier(D("0.0000"), D("0.0004"), "VIP")
    r_ok = await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["mode"] == "live"
    assert r_ok.json()["hypothetical"] is False
    assert r_ok.json()["live_confirmed_at"] is not None

    # Starting the confirmed live bot re-runs preflight and transitions to RUNNING
    r_live_start = await api.client.post(f"/api/bots/{bot_id}/start")
    assert r_live_start.status_code == 200, r_live_start.text
    assert r_live_start.json()["status"] == "running"


async def test_live_runner_user_ws_fills_timeout_grace_reconcile_and_balance_drift_halt(
    api: ApiHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", AppEnv.PRODUCTION)
    monkeypatch.setattr(settings, "live_trading_enabled", True)

    await api.signup_verified("liveexec@example.com")
    api.exchange.fee = FeeTier(D("0.0000"), D("0.0004"), "VIP")
    acct_id = await _connect_account(api, "cb-exec")
    r_bot = await api.client.post(
        "/api/bots",
        json={
            "name": "live-canary",
            "mode": "sandbox",
            "exchange_account_id": str(acct_id),
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "capital_per_trade_pct": "10",
            "max_position_quote": "1000",
            "use_ai_filter": False,
        },
    )
    bot_id = uuid.UUID(r_bot.json()["id"])
    await api.client.post(
        f"/api/bots/{bot_id}/confirm-live",
        json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
    )
    await api.client.post(f"/api/bots/{bot_id}/start")
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])

    exec_adapter = FakeLiveExecutionAdapter()
    acct_adapter = FakeAccountAdapter(
        SAFE_PERMS,
        [Balance("USD", D("5000"), D("0")), Balance("BTC", D("0"), D("0"))],
        None,
    )
    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    runner = LiveBotRunner(
        bot_id=bot_id,
        user_id=uid,
        exchange_account_id=acct_id,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        execution_adapter=exec_adapter,
        account_adapter=acct_adapter,
        fees=FeeModel(D("0.0000"), D("0.0004")),
        live_trading_enabled=True,
        unknown_grace=timedelta(seconds=10),
    )

    bars = synthetic_trend_series(80)
    rep0 = await runner.recover(api.session, warmup_candles=bars[:60])
    assert rep0.exchange_reachable is True

    # 1. Entry candle submits live order -> Coinbase acks ACCEPTED with 0 fills -> NO Position yet!
    submitted = None
    for idx in range(60, len(bars)):
        b = bars[idx]
        ts = b.open_time + timedelta(minutes=1)
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, b.close - D("0.50"), D("5.0")),
                BookLevel(BookSide.ASK, b.close + D("0.50"), D("5.0")),
            ],
            ts,
        )
        health.on_connected(ts)
        health.on_live(ts)
        health.on_message(ts, ts)
        health.last_book_update_at = ts
        health.last_trade_at = ts
        submitted = await runner.on_candle(api.session, b, now=ts)
        if submitted is not None:
            break

    assert submitted is not None
    assert submitted.order.state is OrderState.ACCEPTED
    assert submitted.position is None
    cid = submitted.order.client_order_id
    ex_oid = submitted.order.exchange_order_id
    assert ex_oid is not None
    qty = submitted.order.quantity

    # 2. Private `user` WS delivers FILLED update -> reconciler fetches REST fills & opens Position!
    fill_px = D("50250")
    exec_adapter.orders[cid] = ExchangeOrderUpdate(
        client_order_id=cid,
        exchange_order_id=ex_oid,
        state=OrderState.FILLED,
        ts=NOW + timedelta(seconds=1),
        fills=(
            ExchangeFill(
                exchange_trade_id="cb-fill-101",
                price=fill_px,
                quantity=qty,
                quote_quantity=fill_px * qty,
                fee=D("0.20"),
                fee_asset="USD",
                fee_quote_equiv=D("0.20"),
                is_maker=False,
                ts=NOW + timedelta(seconds=1),
            ),
        ),
    )
    acct_adapter.balances = [
        Balance("USD", D("5000") - fill_px * qty - D("0.20"), D("0")),
        Balance("BTC", qty, D("0")),
    ]
    ws_res = await runner.on_user_ws_item(
        api.session,
        UserOrderEvent(
            order_id=ex_oid,
            client_order_id=cid,
            symbol="BTC/USD",
            state=OrderState.FILLED,
            cumulative_qty=qty,
            leaves_qty=D("0"),
            avg_price=fill_px,
            total_fees=D("0.20"),
            reason=None,
            ts=NOW + timedelta(seconds=1),
            is_snapshot=False,
        ),
    )
    assert ws_res is not None and ws_res.order.state is OrderState.FILLED
    assert ws_res.position is not None and ws_res.position.status is PositionStatus.OPEN
    pos_id = ws_res.position.id

    # Verify balance snapshots were persisted
    snaps = list((await api.session.execute(select(ExchangeBalanceSnapshot))).scalars())
    assert len(snaps) >= 2

    # 3. Simulate API timeout on an exit submission -> UNKNOWN -> grace period -> downtime -> reject
    exec_adapter.next_error = ExchangeUnavailable("POST /orders timed out")
    timeout_res = await runner.orders.submit(
        api.session,
        OrderSubmission(
            bot_id=bot_id,
            mode=TradingMode.LIVE,
            symbol="BTC/USD",
            side=Side.SELL,
            order_type=OrderType.MARKET,
            quantity=qty,
            expected_price=fill_px,
            purpose=IntentPurpose.EXIT,
            strategy_code="ema_scalper",
            position_id=pos_id,
            exchange_account_id=acct_id,
        ),
    )
    unk_id = timeout_res.order.id
    assert timeout_res.order.state is OrderState.UNKNOWN
    submitted_at = timeout_res.order.submitted_at
    assert submitted_at is not None

    # Within 10s grace period (+3s): absent on exchange, MUST remain UNKNOWN (not rejected!)
    await runner.periodic_reconcile(api.session, now=submitted_at + timedelta(seconds=3))
    api.session.expire_all()
    still_unk = await api.session.get(Order, unk_id)
    assert still_unk is not None and still_unk.state is OrderState.UNKNOWN

    # During exchange downtime: get_order & fetch_balances raise ExchangeUnavailable -> safe no-op
    exec_adapter.get_error = ExchangeUnavailable("Coinbase 503 maintenance")
    acct_adapter.raise_on_balances = ExchangeUnavailable("Coinbase 503 maintenance")
    down_rep = await runner.periodic_reconcile(
        api.session, now=submitted_at + timedelta(seconds=20)
    )
    assert down_rep.exchange_reachable is False
    api.session.expire_all()
    assert (await api.session.get(Order, unk_id)).state is OrderState.UNKNOWN  # type: ignore[union-attr]

    # Exchange recovers and confirms order never arrived (+25s > 10s grace) -> UNKNOWN -> REJECTED,
    # and position reverts CLOSING -> OPEN!
    exec_adapter.get_error = None
    acct_adapter.raise_on_balances = None
    await runner.periodic_reconcile(api.session, now=submitted_at + timedelta(seconds=25))
    api.session.expire_all()
    resolved_ord = await api.session.get(Order, unk_id)
    reopened_pos = await api.session.get(Position, pos_id)
    assert resolved_ord is not None and resolved_ord.state is OrderState.REJECTED
    assert reopened_pos is not None and reopened_pos.status is PositionStatus.OPEN

    # 4. External balance drift: user sells the BTC manually on Coinbase UI (BTC balance -> 0)
    #    Reconciler detects exchange BTC < ledger open position and HALTs the live bot!
    acct_adapter.balances = [Balance("USD", D("5010"), D("0")), Balance("BTC", D("0"), D("0"))]
    drift_rep = await runner.periodic_reconcile(
        api.session, now=submitted_at + timedelta(seconds=40)
    )
    assert drift_rep.balance_drift_halted is True
    api.session.expire_all()
    halted_bot = await api.session.get(Bot, bot_id)
    assert halted_bot is not None and halted_bot.status is BotStatus.HALTED
    drift_events = list(
        (
            await api.session.execute(
                select(RiskEvent).where(
                    RiskEvent.bot_id == bot_id,
                    RiskEvent.check_name == "balance_reconciliation",
                )
            )
        ).scalars()
    )
    assert len(drift_events) == 1 and drift_events[0].result is RiskResult.HALT


async def test_live_stop_cancels_exchange_orders_persists_peak_equity_and_blocks_shared_account(
    api: ApiHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scalper.api.routers.bots import get_live_execution_adapter_factory

    settings = get_settings()
    monkeypatch.setattr(settings, "app_env", AppEnv.PRODUCTION)
    monkeypatch.setattr(settings, "live_trading_enabled", True)

    await api.signup_verified("livesafety@example.com")
    api.exchange.fee = FeeTier(D("0.0000"), D("0.0004"), "VIP")
    acct_id = await _connect_account(api, "cb-safety")

    exec_adapter = FakeLiveExecutionAdapter()
    assert hasattr(api.app, "dependency_overrides")
    api.app.dependency_overrides[get_live_execution_adapter_factory] = lambda: (  # type: ignore[attr-defined]
        lambda env, k, s, rules, live_on: exec_adapter
    )
    try:
        r_b1 = await api.client.post(
            "/api/bots",
            json={
                "name": "live-bot-1",
                "mode": "sandbox",
                "exchange_account_id": str(acct_id),
                "take_profit_pct": "0.30",
                "stop_loss_pct": "0.20",
                "use_ai_filter": False,
            },
        )
        b1_id = uuid.UUID(r_b1.json()["id"])
        await api.client.post(
            f"/api/bots/{b1_id}/confirm-live",
            json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
        )
        assert (await api.client.post(f"/api/bots/{b1_id}/start")).status_code == 200

        # Second LIVE bot sharing the same exchange_account_id is blocked with 409!
        r_b2 = await api.client.post(
            "/api/bots",
            json={
                "name": "live-bot-2",
                "mode": "sandbox",
                "exchange_account_id": str(acct_id),
                "use_ai_filter": False,
            },
        )
        b2_id = uuid.UUID(r_b2.json()["id"])
        await api.client.post(
            f"/api/bots/{b2_id}/confirm-live",
            json={"confirmation_phrase": LIVE_CONFIRMATION_PHRASE, "acknowledge_loss_risk": True},
        )
        r_dup_start = await api.client.post(f"/api/bots/{b2_id}/start")
        assert r_dup_start.status_code == 409
        assert r_dup_start.json()["error"]["code"] == "exchange_account_in_use"

        # Submit a resting GTC maker entry on live-bot-1 and verify peak_equity_quote persistence
        uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
        acct_adapter = FakeAccountAdapter(
            SAFE_PERMS,
            [Balance("USD", D("6200"), D("0")), Balance("BTC", D("0"), D("0"))],
            None,
        )
        ob = OrderBook("BTC/USD")
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, D("49999"), D("5")),
                BookLevel(BookSide.ASK, D("50000"), D("5")),
            ],
            NOW,
        )
        health = FeedHealth("BTC/USD")
        health.on_connected(NOW)
        health.on_live(NOW)
        health.on_message(NOW, NOW)
        health.last_book_update_at = NOW
        runner = LiveBotRunner(
            bot_id=b1_id,
            user_id=uid,
            exchange_account_id=acct_id,
            symbol="BTC/USD",
            rules=RULES,
            book=ob,
            health=health,
            execution_adapter=exec_adapter,
            account_adapter=acct_adapter,
            fees=FeeModel(D("0.0000"), D("0.0004")),
            live_trading_enabled=True,
        )
        await runner.recover(api.session)
        await runner._build_account_state(api.session, mark_price=D("50000"), now=NOW)
        await api.session.commit()

        # Simulate engine restart with lower equity ($6,000) -> peak_equity_quote ($6,200) survives!
        acct_adapter.balances = [Balance("USD", D("6000"), D("0")), Balance("BTC", D("0"), D("0"))]
        runner_restarted = LiveBotRunner(
            bot_id=b1_id,
            user_id=uid,
            exchange_account_id=acct_id,
            symbol="BTC/USD",
            rules=RULES,
            book=ob,
            health=health,
            execution_adapter=exec_adapter,
            account_adapter=acct_adapter,
            fees=FeeModel(D("0.0000"), D("0.0004")),
            live_trading_enabled=True,
        )
        await runner_restarted.recover(api.session)
        acc_after = await runner_restarted._build_account_state(
            api.session, mark_price=D("50000"), now=NOW
        )
        assert acc_after.peak_equity_quote == D("6200")

        # Place resting GTC entry order -> stop_bot cancels it on the live exchange adapter!
        sub_res = await runner_restarted.orders.submit(
            api.session,
            OrderSubmission(
                bot_id=b1_id,
                mode=TradingMode.LIVE,
                symbol="BTC/USD",
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                quantity=D("0.01"),
                price=D("49999"),
                time_in_force=None,
                post_only=True,
                expected_price=D("49999"),
                purpose=IntentPurpose.ENTRY,
                strategy_code="ema_scalper",
                exchange_account_id=acct_id,
            ),
        )
        assert sub_res.order.state is OrderState.ACCEPTED
        ord_id = sub_res.order.id
        r_stop = await api.client.post(f"/api/bots/{b1_id}/stop", json={})
        assert r_stop.status_code == 200
        api.session.expire_all()
        stopped_ord = await api.session.get(Order, ord_id)
        assert stopped_ord is not None and stopped_ord.state is OrderState.CANCELED
    finally:
        api.app.dependency_overrides.pop(get_live_execution_adapter_factory, None)  # type: ignore[attr-defined]


async def test_halted_bot_continues_protective_reduce_only_stop_loss_monitoring(
    api: ApiHarness,
) -> None:
    await api.signup_verified("haltprotect@example.com")
    r_bot = await api.client.post(
        "/api/bots",
        json={
            "name": "halt-protect-paper",
            "mode": "paper",
            "take_profit_pct": "1.50",
            "stop_loss_pct": "0.50",
            "use_ai_filter": False,
        },
    )
    assert r_bot.status_code == 201
    bot_id = uuid.UUID(r_bot.json()["id"])
    assert (
        await api.client.post(
            f"/api/bots/{bot_id}/start",
            json={"maker_fee_rate": "0.0000", "taker_fee_rate": "0.0004"},
        )
    ).status_code == 200
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])

    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    runner = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    bars = synthetic_trend_series(80)
    await runner.recover(api.session, warmup_candles=bars[:60])

    # Open a position during normal RUNNING operation
    opened = None
    last_ts = NOW
    for idx in range(60, len(bars)):
        b = bars[idx]
        last_ts = b.open_time + timedelta(minutes=1)
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, b.close - D("0.50"), D("5.0")),
                BookLevel(BookSide.ASK, b.close + D("0.50"), D("5.0")),
            ],
            last_ts,
        )
        health.on_connected(last_ts)
        health.on_live(last_ts)
        health.on_message(last_ts, last_ts)
        health.last_book_update_at = last_ts
        health.last_trade_at = last_ts
        res = await runner.on_candle(api.session, b, now=last_ts)
        if res is not None and res.position is not None:
            opened = res
            break

    assert opened is not None and opened.position is not None
    stop_px = opened.position.stop_price
    assert stop_px is not None

    # Engage Emergency Kill Switch -> bot transitions to HALTED while position is still OPEN!
    r_ks = await api.client.post(
        "/api/risk/kill-switch",
        json={"action": "activate", "scope": "user", "reason": "volatility spike"},
    )
    assert r_ks.status_code == 200
    api.session.expire_all()
    bot_row = await api.session.get(Bot, bot_id)
    assert bot_row is not None and bot_row.status is BotStatus.HALTED

    # Price drops below stop_price while HALTED -> protective reduce-only stop-loss STILL executes!
    crash_ts = last_ts + timedelta(seconds=10)
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, stop_px - D("50"), D("5.0")),
            BookLevel(BookSide.ASK, stop_px - D("49"), D("5.0")),
        ],
        crash_ts,
    )
    health.on_message(crash_ts, crash_ts)
    health.last_book_update_at = crash_ts
    exit_res = await runner.on_book(api.session, now=crash_ts)
    assert exit_res is not None
    assert exit_res.order.state is OrderState.FILLED
    assert exit_res.position is not None and exit_res.position.status is PositionStatus.CLOSED
    assert exit_res.trade is not None


async def test_shared_account_reconcilers_upsert_identical_timestamp_without_conflict(
    api: ApiHarness,
) -> None:
    """Two bots (e.g., 1m Velocity + 5m SMC Pro) sharing one exchange_account_id must reconcile
    at the exact same 5-minute boundary timestamp without UniqueViolationError."""
    from scalper.execution.order_manager import OrderManager
    from scalper.execution.reconciler import ExchangeReconciler

    await api.signup_verified("multi-mt5@example.com")
    acct_id = await _connect_account(api, label="shared-mt5")

    r1 = await api.client.post(
        "/api/bots",
        json={"name": "Velocity 1m", "symbol": "BTC/USD", "mode": "paper"},
    )
    r2 = await api.client.post(
        "/api/bots",
        json={"name": "SMC 5m", "symbol": "BTC/USD", "mode": "paper"},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    b1_id = uuid.UUID(r1.json()["id"])
    b2_id = uuid.UUID(r2.json()["id"])
    bot1 = await api.session.get(Bot, b1_id)
    assert bot1 is not None

    exec_adapter = FakeLiveExecutionAdapter()
    acct1 = FakeAccountAdapter(
        SAFE_PERMS,
        [Balance("USD", D("500.00"), D("0")), Balance("BTC", D("0"), D("0"))],
        None,
    )
    acct2 = FakeAccountAdapter(
        SAFE_PERMS,
        [Balance("USD", D("495.00"), D("5.00")), Balance("BTC", D("0.01"), D("0"))],
        None,
    )
    rec1 = ExchangeReconciler(
        bot_id=b1_id,
        user_id=bot1.user_id,
        exchange_account_id=acct_id,
        rules=RULES,
        order_manager=OrderManager(exec_adapter, RULES),
        account_adapter=acct1,
        mode=TradingMode.SANDBOX,
    )
    rec2 = ExchangeReconciler(
        bot_id=b2_id,
        user_id=bot1.user_id,
        exchange_account_id=acct_id,
        rules=RULES,
        order_manager=OrderManager(exec_adapter, RULES),
        account_adapter=acct2,
        mode=TradingMode.SANDBOX,
    )

    shared_ts = NOW + timedelta(minutes=15)
    rep1 = await rec1.reconcile(api.session, now=shared_ts)
    rep2 = await rec2.reconcile(api.session, now=shared_ts)
    assert rep1.exchange_reachable and rep2.exchange_reachable

    snaps = {
        s.asset: s
        for s in (
            await api.session.execute(
                select(ExchangeBalanceSnapshot).where(
                    ExchangeBalanceSnapshot.exchange_account_id == acct_id,
                    ExchangeBalanceSnapshot.fetched_at == shared_ts,
                )
            )
        ).scalars()
    }
    assert snaps["USD"].available == D("495.00")
    assert snaps["USD"].hold == D("5.00")
    assert snaps["BTC"].available == D("0.01")
