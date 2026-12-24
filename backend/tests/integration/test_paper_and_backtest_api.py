"""PostgreSQL integration & simulation tests for Phase 6:
- OrderManager write-ahead lifecycle, ack-without-fill safety, duplicate prevention,
  timeout -> UNKNOWN -> reconciliation, and multi-fill position/trade ledger
- PaperBotRunner live simulation, mid-position crash & restart recovery, and kill-switch halt
- /api/bots, /api/orders, /api/positions, /api/trades, /api/performance, /api/backtests + authz
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from scalper.accounting.fees import FeeModel
from scalper.backtest.service import process_backtest_run
from scalper.db.models import Bot, Order, OrderEvent, Position
from scalper.domain.enums import (
    BotStatus,
    ExitReason,
    OrderEventSource,
    OrderState,
    OrderType,
    PositionStatus,
    Side,
    TradeOutcome,
    TradingMode,
)
from scalper.exchanges.base import (
    ExchangeFill,
    ExchangeOrderRequest,
    ExchangeOrderUpdate,
    ExchangeUnavailable,
)
from scalper.execution.order_manager import DuplicateOrderError, OrderManager, OrderSubmission
from scalper.marketdata import store
from scalper.marketdata.health import FeedHealth
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.runner import PaperBotRunner
from scalper.risk.models import IntentPurpose
from tests.integration.conftest import STRATEGY_ID, ApiHarness
from tests.trading_helpers import NOW, RULES
from tests.unit.test_backtest import synthetic_trend_series

pytestmark = pytest.mark.integration
D = Decimal


class ScriptedAdapter:
    """Controllable ExecutionAdapter used to simulate acks, partial fills, and network timeouts."""

    def __init__(self) -> None:
        self.next_submit: ExchangeOrderUpdate | Exception | None = None
        self.orders: dict[str, ExchangeOrderUpdate] = {}
        self.submit_calls = 0

    async def submit_order(self, req: ExchangeOrderRequest) -> ExchangeOrderUpdate:
        self.submit_calls += 1
        if isinstance(self.next_submit, Exception):
            exc = self.next_submit
            self.next_submit = None
            raise exc
        if self.next_submit is not None:
            upd = self.next_submit
            self.next_submit = None
            self.orders[req.client_order_id] = upd
            return upd
        upd = ExchangeOrderUpdate(
            client_order_id=req.client_order_id,
            exchange_order_id=f"ex-{self.submit_calls}",
            state=OrderState.ACCEPTED,
            ts=NOW,
            fills=(),
        )
        self.orders[req.client_order_id] = upd
        return upd

    async def cancel_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate:
        upd = ExchangeOrderUpdate(
            client_order_id=client_order_id,
            exchange_order_id=exchange_order_id or "ex-cancel",
            state=OrderState.CANCELED,
            ts=NOW + timedelta(seconds=5),
            fills=(),
        )
        self.orders[client_order_id] = upd
        return upd

    async def get_order(
        self, *, client_order_id: str, exchange_order_id: str | None = None
    ) -> ExchangeOrderUpdate | None:
        return self.orders.get(client_order_id)


async def _user_and_bot(
    api: ApiHarness, email: str = "trader@example.com"
) -> tuple[uuid.UUID, Bot]:
    await api.signup_verified(email)
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
    bot = Bot(
        user_id=uid,
        strategy_id=uuid.UUID(STRATEGY_ID),
        name="paper-1",
        mode=TradingMode.PAPER,
        status=BotStatus.RUNNING,
    )
    api.session.add(bot)
    await api.session.commit()
    return uid, bot


def _fill(tid: str, px: str, qty: str, fee: str, ts: datetime = NOW) -> ExchangeFill:
    p, q, f = D(px), D(qty), D(fee)
    return ExchangeFill(
        exchange_trade_id=tid,
        price=p,
        quantity=q,
        quote_quantity=p * q,
        fee=f,
        fee_asset="USD",
        fee_quote_equiv=f,
        is_maker=False,
        ts=ts,
    )


async def test_order_manager_never_assumes_fill_from_ack_and_handles_partial_fills(
    api: ApiHarness,
) -> None:
    _, bot = await _user_and_bot(api)
    adapter = ScriptedAdapter()
    mgr = OrderManager(adapter, RULES, event_source=OrderEventSource.PAPER)

    # Even if a buggy adapter claims FILLED with 0 fills, OrderManager downgrades to ACCEPTED
    # and creates ZERO Position rows!
    adapter.next_submit = ExchangeOrderUpdate(
        client_order_id="ignored",
        exchange_order_id="ex-ack-only",
        state=OrderState.FILLED,
        ts=NOW,
        fills=(),
    )
    res = await mgr.submit(
        api.session,
        OrderSubmission(
            bot_id=bot.id,
            mode=TradingMode.PAPER,
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            price=D("50000"),
            quantity=D("0.02"),
            expected_price=D("50000"),
            purpose=IntentPurpose.ENTRY,
            strategy_code="ema_scalper",
            stop_price=D("49800"),
            take_profit_price=D("50300"),
        ),
    )
    assert res.order.state is OrderState.ACCEPTED
    assert res.position is None
    assert (await api.session.execute(select(Position))).scalars().all() == []

    # Duplicate entry while order is open must be blocked
    with pytest.raises(DuplicateOrderError):
        await mgr.submit(
            api.session,
            OrderSubmission(
                bot_id=bot.id,
                mode=TradingMode.PAPER,
                symbol="BTC/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=D("0.02"),
                expected_price=D("50000"),
                purpose=IntentPurpose.ENTRY,
                strategy_code="ema_scalper",
            ),
        )

    # Apply 2 partial entry fills (+ duplicate replay of fill 1 -> idempotently ignored!)
    f1 = _fill("t1", "50000", "0.01", "0.50", NOW + timedelta(seconds=1))
    f2 = _fill("t2", "50020", "0.01", "0.50", NOW + timedelta(seconds=2))
    r1 = await mgr.apply_update(
        api.session,
        res.order,
        ExchangeOrderUpdate(
            client_order_id=res.order.client_order_id,
            exchange_order_id="ex-ack-only",
            state=OrderState.PARTIALLY_FILLED,
            ts=NOW + timedelta(seconds=1),
            fills=(f1, f1),  # duplicate fill id in same batch
        ),
        strategy_code="ema_scalper",
    )
    assert r1.order.state is OrderState.PARTIALLY_FILLED
    assert r1.order.filled_qty == D("0.01")
    assert r1.position is not None and r1.position.quantity == D("0.01")

    r2 = await mgr.apply_update(
        api.session,
        res.order,
        ExchangeOrderUpdate(
            client_order_id=res.order.client_order_id,
            exchange_order_id="ex-ack-only",
            state=OrderState.FILLED,
            ts=NOW + timedelta(seconds=2),
            fills=(f1, f2),  # f1 re-sent, f2 new
        ),
        strategy_code="ema_scalper",
    )
    assert r2.order.state is OrderState.FILLED
    assert r2.position is not None
    assert r2.position.quantity == D("0.02")
    assert r2.position.avg_entry_price == D("50010")

    # Partial exit (0.005 filled, then canceled) -> position returns CLOSING -> OPEN (0.015 left)
    adapter.next_submit = ExchangeOrderUpdate(
        client_order_id="ignored",
        exchange_order_id="ex-exit-1",
        state=OrderState.PARTIALLY_FILLED,
        ts=NOW + timedelta(seconds=10),
        fills=(_fill("t3", "50200", "0.005", "0.25", NOW + timedelta(seconds=10)),),
    )
    ex1 = await mgr.submit(
        api.session,
        OrderSubmission(
            bot_id=bot.id,
            mode=TradingMode.PAPER,
            symbol="BTC/USD",
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            price=D("50200"),
            quantity=D("0.02"),
            expected_price=D("50200"),
            purpose=IntentPurpose.EXIT,
            exit_reason=ExitReason.TAKE_PROFIT,
            strategy_code="ema_scalper",
            position_id=r2.position.id,
        ),
    )
    assert ex1.position is not None and ex1.position.status is PositionStatus.CLOSING
    assert ex1.position.quantity == D("0.015")
    c_res = await mgr.cancel(api.session, ex1.order)
    assert c_res.order.state is OrderState.CANCELED
    assert c_res.position is not None and c_res.position.status is PositionStatus.OPEN

    # Final exit for remaining 0.015 @ 50220 -> closes position and records exact Decimal Trade!
    adapter.next_submit = ExchangeOrderUpdate(
        client_order_id="ignored",
        exchange_order_id="ex-exit-2",
        state=OrderState.FILLED,
        ts=NOW + timedelta(seconds=20),
        fills=(_fill("t4", "50220", "0.015", "0.75", NOW + timedelta(seconds=20)),),
    )
    ex2 = await mgr.submit(
        api.session,
        OrderSubmission(
            bot_id=bot.id,
            mode=TradingMode.PAPER,
            symbol="BTC/USD",
            side=Side.SELL,
            order_type=OrderType.MARKET,
            quantity=D("0.015"),
            expected_price=D("50220"),
            purpose=IntentPurpose.EXIT,
            exit_reason=ExitReason.TAKE_PROFIT,
            strategy_code="ema_scalper",
            position_id=r2.position.id,
        ),
    )
    assert ex2.position is not None and ex2.position.status is PositionStatus.CLOSED
    assert ex2.trade is not None
    # Hand-verified P&L:
    # Cost: 0.01*50000 + 0.01*50020 = 500 + 500.20 = 1000.20
    # Proceeds: 0.005*50200 + 0.015*50220 = 251 + 753.30 = 1004.30
    # Gross = +4.10; Fees = 0.50 + 0.50 + 0.25 + 0.75 = 2.00; Net = +2.10
    assert ex2.trade.gross_pnl == D("4.10")
    assert ex2.trade.fees_quote == D("2.00")
    assert ex2.trade.net_pnl == D("2.10")
    assert ex2.trade.outcome is TradeOutcome.WIN
    assert ex2.trade.exit_reason is ExitReason.TAKE_PROFIT


async def test_api_timeout_transitions_to_unknown_and_reconciles_safely(
    api: ApiHarness,
) -> None:
    _, bot = await _user_and_bot(api)
    adapter = ScriptedAdapter()
    mgr = OrderManager(adapter, RULES, event_source=OrderEventSource.PAPER)

    # 1. Simulate network timeout during submit -> order enters UNKNOWN
    adapter.next_submit = ExchangeUnavailable("connection timed out")
    res = await mgr.submit(
        api.session,
        OrderSubmission(
            bot_id=bot.id,
            mode=TradingMode.PAPER,
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.MARKET,
            quantity=D("0.01"),
            expected_price=D("50000"),
            purpose=IntentPurpose.ENTRY,
            strategy_code="ema_scalper",
        ),
    )
    assert res.order.state is OrderState.UNKNOWN

    # While UNKNOWN is unresolved, placing another order is strictly blocked
    with pytest.raises(DuplicateOrderError, match="unresolved"):
        await mgr.submit(
            api.session,
            OrderSubmission(
                bot_id=bot.id,
                mode=TradingMode.PAPER,
                symbol="BTC/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=D("0.01"),
                expected_price=D("50000"),
                purpose=IntentPurpose.ENTRY,
                strategy_code="ema_scalper",
            ),
        )

    # 2. Exchange actually processed it! Populate adapter lookup by deterministic client_order_id
    cid = res.order.client_order_id
    adapter.orders[cid] = ExchangeOrderUpdate(
        client_order_id=cid,
        exchange_order_id="ex-recovered",
        state=OrderState.FILLED,
        ts=NOW + timedelta(seconds=3),
        fills=(_fill("t-rec-1", "50005", "0.01", "0.50", NOW + timedelta(seconds=3)),),
    )
    rec = await mgr.reconcile_open_orders(api.session, bot_id=bot.id)
    assert len(rec) == 1
    assert rec[0].order.state is OrderState.FILLED
    assert rec[0].position is not None and rec[0].position.quantity == D("0.01")

    events = list(
        (
            await api.session.execute(
                select(OrderEvent)
                .where(OrderEvent.order_id == res.order.id)
                .order_by(OrderEvent.created_at)
            )
        ).scalars()
    )
    assert [e.to_state for e in events] == [
        OrderState.PENDING_SUBMIT,
        OrderState.SUBMITTED,
        OrderState.UNKNOWN,
        OrderState.FILLED,
    ]


async def test_paper_runner_e2e_crash_restart_recovery_and_kill_switch(
    api: ApiHarness,
) -> None:
    await api.signup_verified("runner@example.com")

    # Live mode creation rejected while live trading disabled
    bad_live = await api.client.post("/api/bots", json={"name": "live-bot", "mode": "live"})
    assert bad_live.status_code == 403

    # Create paper bot with low-fee tier via API
    r_create = await api.client.post(
        "/api/bots",
        json={
            "name": "scalp-paper",
            "mode": "paper",
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
            "capital_per_trade_pct": "10",
            "max_position_quote": "1500",
            "use_ai_filter": False,
        },
    )
    assert r_create.status_code == 201, r_create.text
    bot_id = uuid.UUID(r_create.json()["id"])

    r_start = await api.client.post(
        f"/api/bots/{bot_id}/start",
        json={
            "initial_quote_balance": "10000",
            "maker_fee_rate": "0.0000",
            "taker_fee_rate": "0.0004",
            "extra_slippage_bps": "1",
        },
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["status"] == "running"
    assert r_start.json()["hypothetical"] is True

    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])
    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    bars = synthetic_trend_series(80)

    def sync_book_to_bar(px: Decimal, ts: datetime) -> None:
        ob.apply_snapshot(
            [
                BookLevel(BookSide.BID, px - D("0.50"), D("5.0")),
                BookLevel(BookSide.ASK, px + D("0.50"), D("5.0")),
            ],
            ts,
        )
        health.on_connected(ts)
        health.on_live(ts)
        health.on_message(ts, ts)
        health.last_book_update_at = ts
        health.last_trade_at = ts

    runner1 = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    await runner1.recover(api.session, warmup_candles=bars[:60])

    opened = None
    last_idx = 60
    for idx in range(60, len(bars)):
        b = bars[idx]
        ts = b.open_time + timedelta(minutes=1)
        sync_book_to_bar(b.close, ts)
        opened = await runner1.on_candle(api.session, b, now=ts)
        last_idx = idx
        if opened is not None and opened.position is not None:
            break

    assert opened is not None and opened.position is not None
    assert opened.position.status is PositionStatus.OPEN
    opened_pos_id = opened.position.id
    opened_qty = opened.position.quantity
    entry_px = opened.position.avg_entry_price
    assert entry_px is not None

    # Simulate an abrupt process crash that also left an uncommitted/orphaned PENDING_SUBMIT order
    orphan = Order(
        client_order_id="sc_orphan_crash_order",
        bot_id=bot_id,
        mode=TradingMode.PAPER,
        symbol="BTC/USD",
        side=Side.SELL,
        type=OrderType.MARKET,
        purpose="exit:signal",
        quantity=opened_qty,
        expected_price=entry_px,
        state=OrderState.PENDING_SUBMIT,
    )
    api.session.add(orphan)
    await api.session.commit()
    orphan_id = orphan.id

    # Construct a fresh runner (simulating container restart) and recover state from PostgreSQL
    runner2 = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    await runner2.recover(api.session, warmup_candles=bars[: last_idx + 1])

    api.session.expire_all()
    recovered_orphan = await api.session.get(Order, orphan_id)
    assert recovered_orphan is not None and recovered_orphan.state is OrderState.CANCELED
    still_open = await api.session.get(Position, opened_pos_id)
    assert still_open is not None and still_open.status is PositionStatus.OPEN
    assert runner2.wallet.avail("BTC") == still_open.quantity

    # Push live book above take-profit -> runner2 closes position on tick!
    tp_ts = bars[last_idx].open_time + timedelta(minutes=1, seconds=15)
    tp_px = (still_open.take_profit_price or (entry_px * D("1.005"))) + D("50")
    sync_book_to_bar(tp_px, tp_ts)
    closed_res = await runner2.on_book(api.session, tp_ts)
    assert closed_res is not None and closed_res.trade is not None
    assert closed_res.trade.outcome is TradeOutcome.WIN
    assert runner2.wallet.avail("BTC") == D("0")
    assert runner2.wallet.avail("USD") > D("10000")

    # Verify trading & performance endpoints return hypothetical results and enforce isolation
    trades_r = await api.client.get(f"/api/trades?bot_id={bot_id}")
    assert trades_r.status_code == 200 and len(trades_r.json()) == 1
    assert trades_r.json()[0]["hypothetical"] is True

    orders_r = await api.client.get(f"/api/orders?bot_id={bot_id}")
    assert orders_r.status_code == 200 and len(orders_r.json()) >= 2

    pos_r = await api.client.get(f"/api/positions?bot_id={bot_id}")
    assert pos_r.status_code == 200 and pos_r.json()[0]["status"] == "closed"

    perf_r = await api.client.get(f"/api/performance?bot_id={bot_id}")
    assert perf_r.status_code == 200
    perf = perf_r.json()
    assert perf["hypothetical"] is True and perf["trade_count"] == 1
    assert D(perf["net_pnl"]) > 0
    assert len(perf["daily_series"]) == 1

    # Patch bot configuration -> creates immutable version 2
    patch_r = await api.client.patch(
        f"/api/bots/{bot_id}",
        json={"name": "scalp-paper-v2", "strategy_params": {"ema_fast": 8, "ema_slow": 21}},
    )
    assert patch_r.status_code == 200 and patch_r.json()["active_config_version"] == 2

    # Activate kill switch mid-run -> halts bot and prevents restart while active
    ks_r = await api.client.post(
        "/api/risk/kill-switch", json={"action": "activate", "reason": "drill"}
    )
    assert ks_r.status_code == 200
    bot_r = await api.client.get(f"/api/bots/{bot_id}")
    assert bot_r.json()["status"] == "halted"
    assert (await api.client.post(f"/api/bots/{bot_id}/start")).status_code == 409

    # Stop bot cleanly
    stop_r = await api.client.post(f"/api/bots/{bot_id}/stop")
    assert stop_r.status_code == 200 and stop_r.json()["status"] == "stopped"

    # Second user (Bob) cannot view Alice's bot, trades, orders, or performance
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("bob@example.com")
    assert (await api.client.get(f"/api/bots/{bot_id}")).status_code == 404
    assert (await api.client.get(f"/api/trades?bot_id={bot_id}")).status_code == 404
    assert (await api.client.get("/api/trades")).json() == []


async def test_backtests_api_execution_persistence_and_isolation(api: ApiHarness) -> None:
    await api.signup_verified("quant@example.com")
    bars = synthetic_trend_series(120)
    await store.upsert_candles(api.session, "coinbase", bars)
    await api.session.commit()

    # Empty date range without enough candles returns 422
    too_short = await api.client.post(
        "/api/backtests",
        json={
            "data_start": bars[0].open_time.isoformat(),
            "data_end": bars[10].open_time.isoformat(),
        },
    )
    assert too_short.status_code == 422

    # >366-day range rejected upfront -> 422 range_too_large
    too_wide = await api.client.post(
        "/api/backtests",
        json={
            "data_start": bars[0].open_time.isoformat(),
            "data_end": (bars[0].open_time + timedelta(days=370)).isoformat(),
        },
    )
    assert too_wide.status_code == 422
    assert too_wide.json()["error"]["code"] == "range_too_large"

    # Full window enqueues async worker job (202 Accepted), keeping /health/live non-blocking!
    r = await api.client.post(
        "/api/backtests",
        json={
            "symbol": "BTC/USD",
            "candle_interval": "1m",
            "data_start": bars[0].open_time.isoformat(),
            "data_end": (bars[-1].open_time + timedelta(minutes=1)).isoformat(),
            "initial_equity": "10000",
            "maker_fee_rate": "0.0000",
            "taker_fee_rate": "0.0004",
            "assumed_spread_bps": "1",
            "slippage_bps": "1",
            "take_profit_pct": "0.30",
            "stop_loss_pct": "0.20",
        },
    )
    assert r.status_code == 202, r.text
    queued = r.json()
    run_id = queued["id"]
    assert queued["status"] == "pending"
    assert queued["hypothetical"] is True

    # /health/live responds cleanly while job is queued/processed by worker
    assert (await api.client.get("/health/live")).status_code == 200
    await process_backtest_run(api.session, uuid.UUID(run_id))

    fetched = await api.client.get(f"/api/backtests/{run_id}")
    assert fetched.status_code == 200
    bt = fetched.json()
    assert bt["hypothetical"] is True
    assert "HYPOTHETICAL" in bt["disclaimer"]
    assert bt["status"] == "completed"
    assert bt["metrics"]["trade_count"] == len(bt["trades"]) >= 1
    assert len(bt["equity_curve"]) >= 10

    listed = (await api.client.get("/api/backtests")).json()
    assert len(listed) == 1 and listed[0]["id"] == run_id

    # Another user gets 404 on quant's backtest
    api.client.cookies.clear()
    await api.csrf()
    await api.signup_verified("intruder@example.com")
    assert (await api.client.get(f"/api/backtests/{run_id}")).status_code == 404
    assert (await api.client.get("/api/backtests")).json() == []


async def test_paper_runner_maker_entry_repegs_on_mid_await_book_shift_and_guards_stop_breach(
    api: ApiHarness,
) -> None:
    from scalper.db.models import RiskEvent, StrategySignal
    from scalper.domain.enums import SignalOutcome

    await api.signup_verified("maker-repeg@example.com")
    r_create = await api.client.post(
        "/api/bots",
        json={
            "name": "maker-repeg-paper",
            "mode": "paper",
            "take_profit_pct": "0.60",
            "stop_loss_pct": "0.25",
            "capital_per_trade_pct": "10",
            "max_position_quote": "1500",
            "use_ai_filter": False,
            "strategy_params": {"entry_liquidity": "maker", "maker_entry_ttl_bars": 2},
        },
    )
    assert r_create.status_code == 201, r_create.text
    bot_id = uuid.UUID(r_create.json()["id"])

    r_start = await api.client.post(
        f"/api/bots/{bot_id}/start",
        json={
            "initial_quote_balance": "10000",
            "maker_fee_rate": "0.0000",
            "taker_fee_rate": "0.0004",
            "extra_slippage_bps": "0",
        },
    )
    assert r_start.status_code == 200, r_start.text
    uid = uuid.UUID((await api.client.get("/api/users/me")).json()["id"])

    ob = OrderBook("BTC/USD")
    health = FeedHealth("BTC/USD")
    bars = synthetic_trend_series(80)

    runner = PaperBotRunner(
        bot_id=bot_id,
        user_id=uid,
        symbol="BTC/USD",
        rules=RULES,
        book=ob,
        health=health,
        fees=FeeModel(D("0.0000"), D("0.0004")),
    )
    await runner.recover(api.session, warmup_candles=bars[:60])

    orig_refresh = runner._refresh_predictor

    # 1. Simulate L2 best_ask dropping onto initial best_bid during pre-submit async DB await
    shifted_target_ask: Decimal | None = None

    async def _shift_book_down_1_tick(db_sess: object) -> None:
        nonlocal shifted_target_ask
        await orig_refresh(db_sess)  # type: ignore[arg-type]
        cur_top = ob.top()
        if cur_top is not None and cur_top.best_bid is not None:
            shifted_target_ask = cur_top.best_bid
            ob.apply_snapshot(
                [
                    BookLevel(BookSide.BID, cur_top.best_bid - D("0.50"), D("5.0")),
                    BookLevel(BookSide.ASK, cur_top.best_bid, D("5.0")),
                ],
                ob.last_update or NOW,
            )

    runner._refresh_predictor = _shift_book_down_1_tick  # type: ignore[method-assign]

    submitted = None
    next_idx = 60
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
        next_idx = idx + 1
        if submitted is not None:
            break

    assert submitted is not None
    assert submitted.order.state is OrderState.ACCEPTED
    assert submitted.order.price is not None and shifted_target_ask is not None
    assert submitted.order.price < shifted_target_ask

    # Cancel resting order so we can test the flash-crash-below-stop safety guard on next signal
    await runner.cancel_all_open_orders(api.session, reason="reset for crash guard check")

    async def _crash_book_below_stop(db_sess: object) -> None:
        await orig_refresh(db_sess)  # type: ignore[arg-type]
        cur_top = ob.top()
        if cur_top is not None and cur_top.best_bid is not None:
            crashed = cur_top.best_bid * D("0.95")
            ob.apply_snapshot(
                [
                    BookLevel(BookSide.BID, crashed - D("1.00"), D("5.0")),
                    BookLevel(BookSide.ASK, crashed, D("5.0")),
                ],
                ob.last_update or NOW,
            )

    runner._refresh_predictor = _crash_book_below_stop  # type: ignore[method-assign]
    for idx in range(next_idx, len(bars)):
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
        res_crash = await runner.on_candle(api.session, b, now=ts)
        guard_ev = (
            await api.session.execute(
                select(RiskEvent).where(
                    RiskEvent.bot_id == bot_id,
                    RiskEvent.check_name == "post_only_repeg_below_stop",
                )
            )
        ).scalar_one_or_none()
        if guard_ev is not None:
            assert res_crash is None
            sig_chk = await api.session.get(StrategySignal, guard_ev.signal_id)
            assert sig_chk is not None and sig_chk.outcome is SignalOutcome.RISK_REJECTED
            break
    else:
        pytest.fail("Expected post_only_repeg_below_stop guard to fire on flash book crash")
