"""Regression unit tests for Batch 1 critical security, trading safety, financial ledger
integrity, and execution reliability fixes."""

from __future__ import annotations

import json
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import jwt
import pytest

from scalper.accounting.fees import FeeModel
from scalper.api.deps import sanitize_client_ip
from scalper.core.ids import uuid7
from scalper.db.models import Order, OrderFill, Position, Trade
from scalper.domain.enums import (
    ExchangeEnvironment,
    OrderEventSource,
    OrderState,
    OrderType,
    PositionStatus,
    Side,
    TimeInForce,
    TradingMode,
)
from scalper.exchanges.base import (
    ExchangeAuthError,
    ExchangeError,
    ExchangeOrderRequest,
    ExchangeRejected,
    ProductRules,
)
from scalper.exchanges.coinbase.auth import (
    JWT_NBF_LEEWAY_SECONDS,
    JWT_TTL_SECONDS,
    load_signer,
)
from scalper.exchanges.coinbase.execution import (
    CoinbaseExecutionAdapter,
    OrderPreview,
    SandboxPreviewExecutionAdapter,
)
from scalper.execution.ledger import (
    apply_fill_to_position,
    is_untradable_dust,
    reconcile_position_on_order_close,
)
from scalper.execution.order_manager import OrderManager, OrderSubmission
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.exchange import PaperExchange
from scalper.paper.session import PaperWallet
from scalper.risk.engine import KillSwitchState, RiskEngine
from scalper.risk.models import (
    AccountState,
    IntentPurpose,
    MarketState,
    OrderIntent,
    RiskLimits,
)
from tests.fakes import coinbase_test_credentials
from tests.trading_helpers import NOW, RULES

D = Decimal


def test_sanitize_client_ip_prevents_spoofed_garbage_and_varchar45_overflow() -> None:
    assert sanitize_client_ip("203.0.113.42") == "203.0.113.42"
    assert sanitize_client_ip(" 2001:0db8:0000:0000:0000:0000:0000:0001 ") == "2001:db8::1"
    assert sanitize_client_ip("fe80::1%eth0") == "fe80::1"
    assert sanitize_client_ip("testclient") == "127.0.0.1"
    assert sanitize_client_ip("") is None
    assert sanitize_client_ip(None) is None
    # Spoofed >45-char header string or comma-injected list must never reach VARCHAR(45)
    assert sanitize_client_ip("A" * 80) is None
    assert sanitize_client_ip("1.2.3.4, 5.6.7.8") is None


def test_coinbase_jwt_applies_negative_nbf_leeway_for_clock_skew() -> None:
    name, pem = coinbase_test_credentials()
    signer = load_signer(name, pem)
    before = int(time.time())
    tok = signer.rest_jwt("GET", "api.coinbase.com", "/api/v3/brokerage/accounts")
    after = int(time.time())
    claims = jwt.decode(
        tok,
        signer.private_key.public_key(),
        algorithms=["ES256"],
        options={"verify_exp": False, "verify_nbf": False},
    )
    assert (before - JWT_NBF_LEEWAY_SECONDS) <= claims["nbf"] <= (after - JWT_NBF_LEEWAY_SECONDS)
    assert claims["exp"] - claims["nbf"] == JWT_TTL_SECONDS
    # Verify token validates even when verifier clock is 4 seconds behind host clock
    jwt.decode(
        tok,
        signer.private_key.public_key(),
        algorithms=["ES256"],
        leeway=0,
    )


async def test_coinbase_get_order_paginates_beyond_100_orders_and_honors_req_post_only() -> None:
    name, pem = coinbase_test_credentials()
    signer = load_signer(name, pem)
    submitted_bodies: list[dict[str, Any]] = []
    batch_pages = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal batch_pages
        if req.url.path.endswith("/orders/preview"):
            submitted_bodies.append(json.loads(req.content))
            return httpx.Response(
                200,
                json={"commission_total": "0.20", "quote_size": "500", "base_size": "0.01"},
            )
        if req.url.path.endswith("/orders") and req.method == "POST":
            submitted_bodies.append(json.loads(req.content))
            return httpx.Response(
                200,
                json={"success": True, "success_response": {"order_id": "cb-maker-1"}},
            )
        if req.url.path.endswith("/orders/historical/batch"):
            batch_pages += 1
            cursor = req.url.params.get("cursor")
            if cursor is None:
                return httpx.Response(
                    200,
                    json={
                        "orders": [
                            {"order_id": f"o-{i}", "client_order_id": f"c-{i}"} for i in range(100)
                        ],
                        "cursor": "page-2",
                        "has_next": True,
                    },
                )
            if cursor == "page-2":
                return httpx.Response(
                    200,
                    json={
                        "orders": [
                            {"order_id": f"o-{i}", "client_order_id": f"c-{i}"}
                            for i in range(100, 200)
                        ],
                        "cursor": "page-3",
                        "has_next": True,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {
                            "order_id": "cb-found-205",
                            "client_order_id": "sc_target_205",
                            "status": "OPEN",
                            "filled_size": "0",
                            "created_time": "2026-12-07T12:00:00Z",
                        }
                    ],
                    "has_next": False,
                },
            )
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    adapter = CoinbaseExecutionAdapter(
        ExchangeEnvironment.PRODUCTION,
        signer,
        RULES,
        live_trading_enabled=True,
        post_only_limits=False,  # per-request post_only=True must override
        transport=httpx.MockTransport(handler),
    )
    try:
        maker_req = ExchangeOrderRequest(
            client_order_id="sc_postonly_1",
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=D("0.01"),
            price=D("49999"),
            time_in_force=TimeInForce.GTC,
            post_only=True,
        )
        await adapter.preview_order(maker_req)
        await adapter.submit_order(maker_req)
        assert len(submitted_bodies) == 2
        for body in submitted_bodies:
            assert body["order_configuration"]["limit_limit_gtc"]["post_only"] is True

        found = await adapter.get_order(client_order_id="sc_target_205")
        assert found is not None
        assert found.exchange_order_id == "cb-found-205"
        assert found.state is OrderState.ACCEPTED
        assert batch_pages == 3
    finally:
        await adapter.close()


async def test_sandbox_preview_adapter_completes_sell_exit_with_zero_real_coinbase_btc() -> None:
    ob = OrderBook("BTC/USD")
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("50100"), D("2")),
            BookLevel(BookSide.ASK, D("50101"), D("2")),
        ],
        NOW,
    )
    wallet = PaperWallet(available={"USD": D("1000"), "BTC": D("0")})
    paper = PaperExchange(
        rules=RULES,
        fees=FeeModel(D("0.001"), D("0.002")),
        wallet=wallet,
        book_provider=lambda: ob,
    )

    class ZeroRealBtcPreviewer:
        sell_reject_msg = "Coinbase order preview rejected: PREVIEW_INSUFFICIENT_FUND"

        async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
            if req.side is Side.SELL:
                raise ExchangeRejected(self.sell_reject_msg)
            return OrderPreview(D("1"), D("501"), req.quantity, None, None, None, ())

    previewer = ZeroRealBtcPreviewer()
    sb = SandboxPreviewExecutionAdapter(previewer, paper)

    buy_upd = await sb.submit_order(
        ExchangeOrderRequest("sc_sb_buy", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
    )
    assert buy_upd.state is OrderState.FILLED
    assert wallet.avail("BTC") == D("0.01")

    # SELL exit succeeds despite real Coinbase holding 0 BTC (PREVIEW_INSUFFICIENT_FUND)
    sell_upd = await sb.submit_order(
        ExchangeOrderRequest("sc_sb_sell", "BTC/USD", Side.SELL, OrderType.MARKET, D("0.01"))
    )
    assert sell_upd.state is OrderState.FILLED
    assert wallet.avail("BTC") == D("0")

    # Non-balance preview rejection on SELL still raises ExchangeRejected!
    wallet.available["BTC"] = D("0.01")
    previewer.sell_reject_msg = "Coinbase order preview rejected: PREVIEW_INVALID_BASE_SIZE"
    with pytest.raises(ExchangeRejected, match="INVALID_BASE_SIZE"):
        await sb.submit_order(
            ExchangeOrderRequest(
                "sc_sb_bad_sell", "BTC/USD", Side.SELL, OrderType.MARKET, D("0.01")
            )
        )


async def test_paper_exchange_rejects_crossing_post_only_and_risk_aligns_maker_fees() -> None:
    ob = OrderBook("BTC/USD")
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("49999"), D("5")),
            BookLevel(BookSide.ASK, D("50000"), D("5")),
        ],
        NOW,
    )
    wallet = PaperWallet(available={"USD": D("1000"), "BTC": D("0")})
    paper = PaperExchange(
        rules=RULES,
        fees=FeeModel(D("0.002"), D("0.010")),
        wallet=wallet,
        book_provider=lambda: ob,
    )

    # BUY post-only at 50000 crosses ask 50000 -> rejected without locking holds
    with pytest.raises(ExchangeRejected, match="post-only"):
        await paper.submit_order(
            ExchangeOrderRequest(
                "sc_cross",
                "BTC/USD",
                Side.BUY,
                OrderType.LIMIT,
                D("0.01"),
                D("50000"),
                TimeInForce.GTC,
                post_only=True,
            )
        )
    assert wallet.held("USD") == D("0")

    # RiskEngine: notional = $500, maker_fee (0.2%) = $1.00, taker_fee (1.0%) = $5.00.
    # Available cash = $502.00 covers maker ($501) but NOT taker ($505).
    risk = RiskEngine()
    fees = FeeModel(D("0.002"), D("0.010"))
    limits = RiskLimits(
        capital_per_trade_pct=D("100"),
        max_position_quote=D("1000"),
        max_open_positions=1,
        max_daily_loss_quote=D("100"),
        max_drawdown_pct=D("10"),
        max_spread_bps=D("10"),
        max_slippage_bps=D("10"),
        min_ai_confidence=D("0.5"),
        use_ai_filter=False,
        max_trades_per_day=10,
        loss_streak_cooldown_n=3,
        cooldown=timedelta(minutes=30),
    )
    acc = AccountState(
        available_quote=D("502"),
        available_base=D("0"),
        equity_quote=D("502"),
        peak_equity_quote=D("502"),
        open_positions=0,
        exposure_quote=D("0"),
        realized_pnl_today=D("0"),
        unrealized_pnl=D("0"),
        trades_today=0,
        consecutive_losses=0,
        last_loss_at=None,
        unresolved_orders=0,
    )
    mkt = MarketState(
        feed_live=True,
        book=ob.top(),
        asks=ob.asks(10),
        bids=ob.bids(10),
        rules=RULES,
        now=NOW,
    )
    maker_intent = OrderIntent(
        purpose=IntentPurpose.ENTRY,
        side=Side.BUY,
        quantity=D("0.01"),
        price_ref=D("50000"),
        order_type=OrderType.LIMIT,
        post_only=True,
    )
    assert risk.evaluate(maker_intent, limits, acc, mkt, fees, KillSwitchState(False)).approved

    # Venue post_only rule rejects MARKET orders
    post_only_rules = ProductRules(
        symbol=RULES.symbol,
        exchange_symbol=RULES.exchange_symbol,
        base_asset=RULES.base_asset,
        quote_asset=RULES.quote_asset,
        base_increment=RULES.base_increment,
        price_increment=RULES.price_increment,
        base_min_size=RULES.base_min_size,
        base_max_size=RULES.base_max_size,
        quote_min_size=RULES.quote_min_size,
        quote_max_size=RULES.quote_max_size,
        trading_enabled=True,
        post_only=True,
    )
    mkt_po = MarketState(
        feed_live=True,
        book=ob.top(),
        asks=ob.asks(10),
        bids=ob.bids(10),
        rules=post_only_rules,
        now=NOW,
    )
    mkt_order = OrderIntent(
        purpose=IntentPurpose.ENTRY,
        side=Side.BUY,
        quantity=D("0.01"),
        price_ref=D("50000"),
        order_type=OrderType.MARKET,
    )
    dec_po = risk.evaluate(mkt_order, limits, acc, mkt_po, fees, KillSwitchState(False))
    assert not dec_po.approved
    assert any(c.name == "product_status" for c in dec_po.failures)


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalar_one_or_none(self) -> Any:
        return self._items[0] if self._items else None

    def scalar_one(self) -> Any:
        return self._items[0]

    def scalars(self) -> list[Any]:
        return list(self._items)

    def all(self) -> list[Any]:
        return list(self._items)


class _InMemoryLedgerSession:
    """Minimal AsyncSession double for pure unit testing of ledger & OrderManager edge cases."""

    def __init__(self) -> None:
        self.positions: dict[uuid.UUID, Position] = {}
        self.orders: dict[uuid.UUID, Order] = {}
        self.fills: list[OrderFill] = []
        self.trades: list[Trade] = []
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None and isinstance(
            obj, (Position, Order, OrderFill, Trade)
        ):
            obj.id = uuid7()
        self.added.append(obj)
        if isinstance(obj, Position):
            self.positions[obj.id] = obj
        elif isinstance(obj, Order):
            self.orders[obj.id] = obj
        elif isinstance(obj, OrderFill):
            self.fills.append(obj)
        elif isinstance(obj, Trade):
            self.trades.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def get(self, model: Any, ident: Any) -> Any:
        if model is Position:
            return self.positions.get(ident)
        if model is Order:
            return self.orders.get(ident)
        return None

    async def execute(self, stmt: Any) -> Any:
        sql = str(stmt)
        if "FROM positions" in sql:
            open_p = [p for p in self.positions.values() if p.status is not PositionStatus.CLOSED]
            return _FakeScalarResult(open_p)
        if "FROM trades" in sql:
            return _FakeScalarResult([])
        if "count(orders.id)" in sql:
            return _FakeScalarResult([0])
        if "FROM orders JOIN order_fills" in sql or "JOIN order_fills" in sql:
            # Pair orders and fills attached to the most recent closed position
            target_pids = {
                p.id for p in self.positions.values() if p.status is PositionStatus.CLOSED
            }
            pairs = []
            for f in self.fills:
                o = self.orders.get(f.order_id)
                if o is not None and o.position_id in target_pids:
                    pos = self.positions[o.position_id]
                    if f.ts >= pos.opened_at:
                        pairs.append((o, f))
            return _FakeScalarResult(pairs)
        if "FROM order_fills" in sql:
            return _FakeScalarResult([])
        if "FROM orders" in sql:
            open_o = [
                o
                for o in self.orders.values()
                if o.state
                not in {
                    OrderState.FILLED,
                    OrderState.CANCELED,
                    OrderState.REJECTED,
                    OrderState.EXPIRED,
                }
            ]
            return _FakeScalarResult(open_o)
        return _FakeScalarResult([])


async def test_ledger_rescales_sl_tp_never_mutates_closed_position_and_quarantines_dust() -> None:
    db = _InMemoryLedgerSession()
    bot_id = uuid7()

    # 1. Entry expected $50,000 (SL $49,500 = -1%, TP $51,000 = +2%), fills maker at $49,000 (-2%)
    buy_ord = Order(
        id=uuid7(),
        client_order_id="sc_buy_1",
        bot_id=bot_id,
        mode=TradingMode.LIVE,
        symbol="BTC/USD",
        side=Side.BUY,
        type=OrderType.LIMIT,
        purpose="entry",
        price=D("49000"),
        quantity=D("0.02"),
        filled_qty=D("0.005"),
        filled_quote=D("245"),
        fee_total=D("0.10"),
        expected_price=D("50000"),
        state=OrderState.PARTIALLY_FILLED,
    )
    db.add(buy_ord)
    fill1 = OrderFill(
        id=uuid7(),
        order_id=buy_ord.id,
        exchange_trade_id="t1",
        price=D("49000"),
        quantity=D("0.005"),
        quote_quantity=D("245"),
        fee=D("0.10"),
        fee_asset="USD",
        fee_quote_equiv=D("0.10"),
        is_maker=True,
        ts=NOW,
    )
    db.add(fill1)
    pos1, _ = await apply_fill_to_position(
        db,  # type: ignore[arg-type]
        order=buy_ord,
        fill=fill1,
        strategy_code="ema_scalper",
        stop_price=D("49500"),
        take_profit_price=D("51000"),
        rules=RULES,
    )
    # SL & TP rescaled proportionally to $49,000 / $50,000 = 0.98
    assert pos1.stop_price == D("48510")
    assert pos1.take_profit_price == D("49980")

    # 2. Exit fills 0.004995 BTC leaving 0.000005 BTC (~$0.25 < $1.00) untradable dust
    sell_ord = Order(
        id=uuid7(),
        client_order_id="sc_sell_1",
        bot_id=bot_id,
        position_id=pos1.id,
        mode=TradingMode.LIVE,
        symbol="BTC/USD",
        side=Side.SELL,
        type=OrderType.MARKET,
        purpose="exit:take_profit",
        quantity=D("0.005"),
        filled_qty=D("0.004995"),
        filled_quote=D("249.75"),
        fee_total=D("0.10"),
        expected_price=D("50000"),
        state=OrderState.CANCELED,
    )
    db.add(sell_ord)
    sell_fill = OrderFill(
        id=uuid7(),
        order_id=sell_ord.id,
        exchange_trade_id="t2",
        price=D("50000"),
        quantity=D("0.004995"),
        quote_quantity=D("249.75"),
        fee=D("0.10"),
        fee_asset="USD",
        fee_quote_equiv=D("0.10"),
        is_maker=False,
        ts=NOW + timedelta(seconds=10),
    )
    db.add(sell_fill)
    assert is_untradable_dust(D("0.000005"), D("50000"), RULES) is True

    closed_pos, trade1 = await apply_fill_to_position(
        db,  # type: ignore[arg-type]
        order=sell_ord,
        fill=sell_fill,
        strategy_code="ema_scalper",
        rules=RULES,
    )
    assert closed_pos.status is PositionStatus.CLOSED
    assert closed_pos.quantity == D("0")
    assert trade1 is not None and trade1.quantity == D("0.004995")

    # 3. Late residual fill on original buy_ord (whose position_id points to closed_pos!)
    # MUST NOT mutate closed_pos; must open a brand-new OPEN Position!
    late_fill = OrderFill(
        id=uuid7(),
        order_id=buy_ord.id,
        exchange_trade_id="t3",
        price=D("49000"),
        quantity=D("0.015"),
        quote_quantity=D("735"),
        fee=D("0.30"),
        fee_asset="USD",
        fee_quote_equiv=D("0.30"),
        is_maker=True,
        ts=NOW + timedelta(seconds=20),
    )
    db.add(late_fill)
    pos2, _ = await apply_fill_to_position(
        db,  # type: ignore[arg-type]
        order=buy_ord,
        fill=late_fill,
        strategy_code="ema_scalper",
        stop_price=D("49500"),
        take_profit_price=D("51000"),
        rules=RULES,
    )
    assert pos2.id != closed_pos.id
    assert closed_pos.status is PositionStatus.CLOSED and closed_pos.quantity == D("0")
    assert pos2.status is PositionStatus.OPEN and pos2.quantity == D("0.015")

    # 4. Entry dust quarantine when a partial BUY fills $0.30 dust and cancels
    dust_buy = Order(
        id=uuid7(),
        client_order_id="sc_dust_buy",
        bot_id=uuid7(),
        mode=TradingMode.LIVE,
        symbol="BTC/USD",
        side=Side.BUY,
        type=OrderType.LIMIT,
        purpose="entry",
        price=D("50000"),
        quantity=D("0.01"),
        filled_qty=D("0.000006"),
        filled_quote=D("0.30"),
        fee_total=D("0"),
        expected_price=D("50000"),
        state=OrderState.CANCELED,
        closed_at=NOW + timedelta(seconds=30),
    )
    db2 = _InMemoryLedgerSession()
    db2.add(dust_buy)
    dust_fill = OrderFill(
        id=uuid7(),
        order_id=dust_buy.id,
        exchange_trade_id="tdust",
        price=D("50000"),
        quantity=D("0.000006"),
        quote_quantity=D("0.30"),
        fee=D("0"),
        fee_asset="USD",
        fee_quote_equiv=D("0"),
        is_maker=True,
        ts=NOW + timedelta(seconds=25),
    )
    db2.add(dust_fill)
    dust_pos, _ = await apply_fill_to_position(
        db2,  # type: ignore[arg-type]
        order=dust_buy,
        fill=dust_fill,
        strategy_code="ema_scalper",
        rules=RULES,
    )
    assert dust_pos.status is PositionStatus.OPEN
    await reconcile_position_on_order_close(db2, dust_buy, rules=RULES)  # type: ignore[arg-type]
    assert dust_pos.status is PositionStatus.CLOSED


async def test_order_manager_handles_exchange_auth_error_and_generic_exchange_error() -> None:
    class FaultyAdapter:
        err: Exception = ExchangeAuthError("401 clock skew or revoked key")

        async def submit_order(self, req: ExchangeOrderRequest) -> Any:
            raise self.err

        async def cancel_order(
            self, *, client_order_id: str, exchange_order_id: str | None = None
        ) -> Any:
            raise NotImplementedError

        async def get_order(
            self, *, client_order_id: str, exchange_order_id: str | None = None
        ) -> Any:
            return None

    db = _InMemoryLedgerSession()
    bot_id = uuid7()
    pos = Position(
        id=uuid7(),
        bot_id=bot_id,
        mode=TradingMode.LIVE,
        symbol="BTC/USD",
        status=PositionStatus.OPEN,
        quantity=D("0.01"),
        avg_entry_price=D("50000"),
        cost_basis_quote=D("500"),
        entry_fees_quote=D("0.20"),
        opened_at=NOW,
    )
    db.add(pos)

    adapter = FaultyAdapter()
    om = OrderManager(adapter, RULES, event_source=OrderEventSource.EXCHANGE_REST)

    # 1. ExchangeAuthError on exit -> REJECTED and restores Position CLOSING -> OPEN
    res_auth = await om.submit(
        db,  # type: ignore[arg-type]
        OrderSubmission(
            bot_id=bot_id,
            mode=TradingMode.LIVE,
            symbol="BTC/USD",
            side=Side.SELL,
            order_type=OrderType.MARKET,
            quantity=D("0.01"),
            expected_price=D("50000"),
            purpose=IntentPurpose.EXIT,
            strategy_code="ema_scalper",
            position_id=pos.id,
        ),
    )
    assert res_auth.order.state is OrderState.REJECTED
    assert pos.status is PositionStatus.OPEN

    # 2. Generic ExchangeError transitions order -> UNKNOWN (never wedged in SUBMITTED)
    adapter.err = ExchangeError("malformed upstream payload")
    db_entry = _InMemoryLedgerSession()
    res_err = await om.submit(
        db_entry,  # type: ignore[arg-type]
        OrderSubmission(
            bot_id=uuid7(),
            mode=TradingMode.LIVE,
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.MARKET,
            quantity=D("0.01"),
            expected_price=D("50000"),
            purpose=IntentPurpose.ENTRY,
            strategy_code="ema_scalper",
        ),
    )
    assert res_err.order.state is OrderState.UNKNOWN
