"""Unit tests for CoinbaseExecutionAdapter, SandboxPreviewExecutionAdapter, and
CoinbaseUserStream (private ``user`` WebSocket)."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from decimal import Decimal
from typing import Any

import httpx
import pytest

from scalper.accounting.fees import FeeModel
from scalper.domain.enums import (
    ExchangeEnvironment,
    OrderState,
    OrderType,
    Side,
    TimeInForce,
)
from scalper.exchanges.base import (
    ExchangeOrderRequest,
    ExchangeRejected,
    ExchangeUnavailable,
)
from scalper.exchanges.coinbase.auth import load_signer
from scalper.exchanges.coinbase.execution import (
    CoinbaseExecutionAdapter,
    OrderPreview,
    SandboxPreviewExecutionAdapter,
    build_order_configuration,
)
from scalper.exchanges.coinbase.ws_user import (
    CoinbaseUserStream,
    UserOrderEvent,
    UserStreamDisconnected,
    UserStreamResyncRequired,
    parse_user_message,
)
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.exchange import PaperExchange
from scalper.paper.session import PaperWallet
from tests.fakes import coinbase_test_credentials
from tests.trading_helpers import NOW, RULES

D = Decimal


def _signer() -> Any:
    k, s = coinbase_test_credentials()
    return load_signer(k, s)


def test_build_order_configuration_variants_and_step_validation() -> None:
    mkt = ExchangeOrderRequest("sc1", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.015"))
    assert build_order_configuration(mkt, RULES) == {"market_market_ioc": {"base_size": "0.015"}}

    gtc = ExchangeOrderRequest(
        "sc2", "BTC/USD", Side.BUY, OrderType.LIMIT, D("0.01"), D("50000.10"), TimeInForce.GTC
    )
    assert build_order_configuration(gtc, RULES, post_only=True) == {
        "limit_limit_gtc": {
            "base_size": "0.01",
            "limit_price": "50000.1",
            "post_only": True,
        }
    }

    ioc = ExchangeOrderRequest(
        "sc3", "BTC/USD", Side.SELL, OrderType.LIMIT, D("0.02"), D("50100"), TimeInForce.IOC
    )
    assert build_order_configuration(ioc, RULES) == {
        "sor_limit_ioc": {"base_size": "0.02", "limit_price": "50100"}
    }

    fok = ExchangeOrderRequest(
        "sc4", "BTC/USD", Side.BUY, OrderType.LIMIT, D("0.02"), D("49900"), TimeInForce.FOK
    )
    assert build_order_configuration(fok, RULES) == {
        "limit_limit_fok": {"base_size": "0.02", "limit_price": "49900"}
    }

    bad_qty = ExchangeOrderRequest("sc5", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.000000001"))
    with pytest.raises(ExchangeRejected, match="base_increment"):
        build_order_configuration(bad_qty, RULES)


async def test_live_adapter_blocks_production_submit_when_flag_disabled() -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"success": True})

    adapter = CoinbaseExecutionAdapter(
        ExchangeEnvironment.PRODUCTION,
        _signer(),
        RULES,
        live_trading_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(ExchangeRejected, match="SCALPER_LIVE_TRADING_ENABLED=false"):
            await adapter.submit_order(
                ExchangeOrderRequest("sc_blocked", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
            )
        assert calls == 0
    finally:
        await adapter.close()


async def test_preview_submit_never_retries_post_and_duplicate_client_id_recovers() -> None:
    post_calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        assert req.headers.get("authorization", "").startswith("Bearer ")
        path = req.url.path

        if path.endswith("/orders/preview"):
            payload = json.loads(req.content.decode())
            if payload["order_configuration"]["market_market_ioc"]["base_size"] == "99":
                return httpx.Response(200, json={"errs": ["INSUFFICIENT_FUND"]})
            return httpx.Response(
                200,
                json={
                    "commission_total": "1.25",
                    "quote_size": "500.00",
                    "base_size": "0.01",
                    "best_bid": "49999.00",
                    "best_ask": "50000.00",
                    "slippage": "0.0001",
                    "errs": [],
                    "warning": ["LOW_LIQUIDITY_NOTICE"],
                },
            )

        if path.endswith("/orders"):
            post_calls += 1
            payload = json.loads(req.content.decode())
            cid = payload["client_order_id"]
            if cid == "sc_500":
                return httpx.Response(503, json={"error": "UNAVAILABLE", "message": "overload"})
            if cid == "sc_dup":
                return httpx.Response(
                    200,
                    json={
                        "success": False,
                        "error_response": {
                            "error": "INVALID_ARGUMENT",
                            "new_order_failure_reason": "DUPLICATE_CLIENT_ORDER_ID",
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "success_response": {
                        "order_id": "cb-order-1",
                        "client_order_id": cid,
                        "product_id": "BTC-USD",
                        "side": "BUY",
                    },
                },
            )

        if path.endswith("/orders/historical/batch"):
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {
                            "order_id": "cb-dup-99",
                            "client_order_id": "sc_dup",
                            "product_id": "BTC-USD",
                            "status": "FILLED",
                            "filled_size": "0.01",
                            "created_time": "2026-12-07T12:00:00Z",
                        }
                    ]
                },
            )

        if path.endswith("/orders/historical/fills"):
            return httpx.Response(
                200,
                json={
                    "fills": [
                        {
                            "entry_id": "fill-dup-1",
                            "order_id": "cb-dup-99",
                            "price": "50000.00",
                            "size": "500.00",
                            "size_in_quote": True,
                            "commission": "0.50",
                            "liquidity_indicator": "MAKER",
                            "trade_time": "2026-12-07T12:00:01Z",
                        }
                    ],
                    "cursor": "",
                },
            )

        if path.endswith("/orders/batch_cancel"):
            return httpx.Response(
                200,
                json={"results": [{"success": True, "order_id": "cb-order-1"}]},
            )

        if path.endswith("/orders/historical/cb-order-1"):
            return httpx.Response(
                200,
                json={
                    "order": {
                        "order_id": "cb-order-1",
                        "client_order_id": "sc_ok",
                        "status": "CANCELLED",
                        "filled_size": "0",
                        "created_time": "2026-12-07T12:00:02Z",
                    }
                },
            )

        return httpx.Response(404, json={"error": "NOT_FOUND"})

    adapter = CoinbaseExecutionAdapter(
        ExchangeEnvironment.PRODUCTION,
        _signer(),
        RULES,
        live_trading_enabled=True,
        transport=httpx.MockTransport(handler),
    )
    try:
        # 1. Preview ok + preview rejection
        prev = await adapter.preview_order(
            ExchangeOrderRequest("sc_p", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
        )
        assert prev.commission_total == D("1.25") and prev.warnings == ("LOW_LIQUIDITY_NOTICE",)
        with pytest.raises(ExchangeRejected, match="INSUFFICIENT_FUND"):
            await adapter.preview_order(
                ExchangeOrderRequest("sc_p2", "BTC/USD", Side.BUY, OrderType.MARKET, D("99"))
            )

        # 2. HTTP 503 on POST /orders MUST NOT auto-retry (exactly 1 POST call!)
        with pytest.raises(ExchangeUnavailable):
            await adapter.submit_order(
                ExchangeOrderRequest("sc_500", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
            )
        assert post_calls == 1

        # 3. Successful POST /orders returns ACCEPTED with fills=() (never assumes fill!)
        ack = await adapter.submit_order(
            ExchangeOrderRequest("sc_ok", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
        )
        assert ack.state is OrderState.ACCEPTED and ack.fills == ()
        assert ack.exchange_order_id == "cb-order-1"

        # 4. DUPLICATE_CLIENT_ORDER_ID recovers existing order + fills (size_in_quote=True)
        dup = await adapter.submit_order(
            ExchangeOrderRequest("sc_dup", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
        )
        assert dup.state is OrderState.FILLED
        assert dup.exchange_order_id == "cb-dup-99"
        assert len(dup.fills) == 1
        assert dup.fills[0].quantity == D("0.01")
        assert dup.fills[0].quote_quantity == D("500")
        assert dup.fills[0].is_maker is True

        # 5. Cancel order queries authoritative state afterwards
        canceled = await adapter.cancel_order(
            client_order_id="sc_ok", exchange_order_id="cb-order-1"
        )
        assert canceled.state is OrderState.CANCELED
    finally:
        await adapter.close()


async def test_sandbox_preview_adapter_blocks_paper_fill_when_preview_rejects() -> None:
    ob = OrderBook("BTC/USD")
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("49999"), D("1")),
            BookLevel(BookSide.ASK, D("50000"), D("1")),
        ],
        NOW,
    )
    wallet = PaperWallet(available={"USD": D("10000"), "BTC": D("0")})
    paper = PaperExchange(
        rules=RULES,
        fees=FeeModel(D("0.001"), D("0.002")),
        wallet=wallet,
        book_provider=lambda: ob,
    )

    class TogglePreviewer:
        reject = True

        async def preview_order(self, req: ExchangeOrderRequest) -> OrderPreview:
            if self.reject:
                raise ExchangeRejected("preview rejected: insufficient funds on Coinbase")
            return OrderPreview(D("1"), D("500"), req.quantity, None, None, None, ())

    previewer = TogglePreviewer()
    sb = SandboxPreviewExecutionAdapter(previewer, paper)

    req = ExchangeOrderRequest("sc_sb_1", "BTC/USD", Side.BUY, OrderType.MARKET, D("0.01"))
    with pytest.raises(ExchangeRejected, match="preview rejected"):
        await sb.submit_order(req)
    assert wallet.avail("BTC") == D("0") and wallet.avail("USD") == D("10000")

    previewer.reject = False
    upd = await sb.submit_order(req)
    assert upd.state is OrderState.FILLED and wallet.avail("BTC") == D("0.01")


async def test_private_user_ws_jwt_subscribe_parsing_and_sequence_gap_reconnect() -> None:
    sent: list[dict[str, Any]] = []

    conn1_msgs: deque[str] = deque(
        [
            json.dumps(
                {
                    "channel": "user",
                    "timestamp": "2026-12-07T12:00:00.100Z",
                    "sequence_num": 0,
                    "events": [
                        {
                            "type": "snapshot",
                            "orders": [
                                {
                                    "order_id": "cb-1",
                                    "client_order_id": "sc_u1",
                                    "product_id": "BTC-USD",
                                    "status": "OPEN",
                                    "cumulative_quantity": "0",
                                    "leaves_quantity": "0.01",
                                    "total_fees": "0",
                                }
                            ],
                        }
                    ],
                }
            ),
            # Jump from sequence_num 0 -> 5 triggers reconnect + resync!
            json.dumps(
                {
                    "channel": "heartbeats",
                    "timestamp": "2026-12-07T12:00:01.100Z",
                    "sequence_num": 5,
                    "events": [{"heartbeat_counter": 1}],
                }
            ),
        ]
    )
    conn2_msgs: deque[str] = deque(
        [
            json.dumps(
                {
                    "channel": "user",
                    "timestamp": "2026-12-07T12:00:02.100Z",
                    "sequence_num": 0,
                    "events": [
                        {
                            "type": "update",
                            "orders": [
                                {
                                    "order_id": "cb-1",
                                    "client_order_id": "sc_u1",
                                    "product_id": "BTC-USD",
                                    "status": "FILLED",
                                    "cumulative_quantity": "0.01",
                                    "leaves_quantity": "0",
                                    "avg_price": "50010.00",
                                    "total_fees": "0.60",
                                }
                            ],
                        }
                    ],
                }
            )
        ]
    )
    queues = deque([conn1_msgs, conn2_msgs])

    class FakeWs:
        def __init__(self, q: deque[str]) -> None:
            self.q = q

        async def send(self, message: str) -> None:
            sent.append(json.loads(message))

        async def recv(self) -> str:
            if not self.q:
                await asyncio.sleep(10)
            return self.q.popleft()

        async def close(self) -> None:
            return None

    async def fake_connect(_url: str) -> FakeWs:
        return FakeWs(queues.popleft())

    async def no_sleep(_d: float) -> None:
        return None

    stream = CoinbaseUserStream(
        signer=_signer(),
        product_ids=("BTC-USD",),
        connect=fake_connect,
        sleep=no_sleep,
        stale_after=0.05,
    )
    collected = []
    async for item in stream.events():
        collected.append(item)
        if isinstance(item, UserOrderEvent) and item.state is OrderState.FILLED:
            stream.stop()
            break

    # Subscribed to heartbeats and user with JWT on both connections (4 subscribe frames)
    assert len(sent) == 4
    assert all(frame.get("jwt") for frame in sent)

    assert isinstance(collected[0], UserStreamResyncRequired)
    assert collected[0].reason == "initial_connect"
    assert isinstance(collected[1], UserOrderEvent) and collected[1].state is OrderState.ACCEPTED
    assert isinstance(collected[2], UserStreamDisconnected)
    assert "sequence_gap" in collected[2].reason
    assert isinstance(collected[3], UserStreamResyncRequired)
    assert collected[3].reason == "reconnected"
    assert isinstance(collected[4], UserOrderEvent) and collected[4].state is OrderState.FILLED

    # Error message from server raises FeedError cleanly
    from scalper.exchanges.coinbase.ws import FeedError

    with pytest.raises(FeedError):
        parse_user_message({"type": "error", "message": "auth expired"}, frozenset({"BTC-USD"}))
