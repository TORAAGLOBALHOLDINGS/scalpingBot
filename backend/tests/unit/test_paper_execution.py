"""Unit & simulation tests for order state machine, PaperWallet, and PaperExchange."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from scalper.accounting.fees import FeeModel
from scalper.domain.enums import (
    ExitReason,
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
from scalper.execution.state_machine import (
    InvalidOrderTransition,
    can_transition,
    decode_exit_reason,
    encode_purpose,
    validate_transition,
)
from scalper.marketdata.models import BookLevel, BookSide
from scalper.marketdata.orderbook import OrderBook
from scalper.paper.exchange import PaperExchange, PaperSlippageConfig
from scalper.paper.session import PaperWallet
from scalper.risk.models import IntentPurpose
from tests.trading_helpers import NOW, RULES

D = Decimal
FEES = FeeModel(D("0.001"), D("0.002"))  # 10 bps maker, 20 bps taker


def make_book(
    bids: list[tuple[str, str]],
    asks: list[tuple[str, str]],
    ts: datetime = NOW,
) -> OrderBook:
    ob = OrderBook("BTC/USD")
    levels = [BookLevel(BookSide.BID, D(p), D(q)) for p, q in bids] + [
        BookLevel(BookSide.ASK, D(p), D(q)) for p, q in asks
    ]
    ob.apply_snapshot(levels, ts)
    return ob


def test_state_machine_transitions_and_purpose_roundtrip() -> None:
    assert can_transition(None, OrderState.PENDING_SUBMIT)
    assert can_transition(OrderState.PENDING_SUBMIT, OrderState.SUBMITTED)
    assert can_transition(OrderState.SUBMITTED, OrderState.UNKNOWN)
    assert can_transition(OrderState.UNKNOWN, OrderState.FILLED)
    assert can_transition(OrderState.PARTIALLY_FILLED, OrderState.CANCELED)
    assert not can_transition(None, OrderState.FILLED)
    assert not can_transition(OrderState.FILLED, OrderState.CANCELED)
    with pytest.raises(InvalidOrderTransition):
        validate_transition(OrderState.CANCELED, OrderState.FILLED)

    assert encode_purpose(IntentPurpose.ENTRY) == "entry"
    p = encode_purpose(IntentPurpose.EXIT, ExitReason.STOP_LOSS)
    assert p == "exit:stop_loss" and decode_exit_reason(p) is ExitReason.STOP_LOSS
    assert decode_exit_reason("exit:unknown_reason") is ExitReason.SIGNAL


def test_paper_wallet_exact_decimal_accounting_and_json_roundtrip() -> None:
    w = PaperWallet(available={"USD": D("1000"), "BTC": D("0")})
    # Reserve for limit buy at taker rate, then settle as maker and confirm refund
    w.reserve("USD", D("501"))  # e.g. 500 + 1 max fee
    assert w.avail("USD") == D("499") and w.held("USD") == D("501")
    w.settle_buy(
        base_qty=D("0.01"),
        quote_cost=D("500"),
        fee_quote=D("0.50"),
        from_hold=D("501"),
    )
    assert w.held("USD") == D("0")
    assert w.avail("USD") == D("499.5")  # 1000 - 500.50
    assert w.avail("BTC") == D("0.01")

    w.settle_sell(base_qty=D("0.01"), quote_proceeds=D("510"), fee_quote=D("1.02"))
    assert w.avail("BTC") == D("0")
    assert w.avail("USD") == D("1008.48")

    restored = PaperWallet.from_json(w.to_json())
    assert restored.avail("USD") == D("1008.48")
    assert restored.avail("BTC") == D("0")

    with pytest.raises(ValueError):
        w.reserve("USD", D("2000"))


async def test_market_buy_walks_order_book_levels_with_slippage_and_fees() -> None:
    ob = make_book(
        bids=[("49990", "1.0")],
        asks=[("50000", "0.01"), ("50010", "0.02")],
    )
    wallet = PaperWallet(available={"USD": D("10000"), "BTC": D("0")})
    ex = PaperExchange(
        rules=RULES,
        fees=FEES,
        wallet=wallet,
        book_provider=lambda: ob,
        slippage=PaperSlippageConfig(extra_slippage_bps=D("10")),  # +0.10%
    )
    req = ExchangeOrderRequest(
        client_order_id="sc_mkt_1",
        symbol="BTC/USD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        quantity=D("0.02"),
    )
    upd = await ex.submit_order(req)
    assert upd.state is OrderState.FILLED
    assert len(upd.fills) == 2
    # Level 1: 0.01 @ 50000 * 1.001 = 50050 -> quote 500.50, fee 1.001
    # Level 2: 0.01 @ 50010 * 1.001 = 50060.01 -> quote 500.6001, fee 1.0012002
    assert upd.fills[0].price == D("50050") and upd.fills[0].quantity == D("0.01")
    assert upd.fills[1].price == D("50060.01") and upd.fills[1].quantity == D("0.01")
    total_cost = sum((f.quote_quantity + f.fee_quote_equiv for f in upd.fills), D(0))
    assert wallet.avail("BTC") == D("0.02")
    assert wallet.avail("USD") == D("10000") - total_cost

    # Idempotent re-submission with identical client_order_id does not re-execute
    dup = await ex.submit_order(req)
    assert dup.exchange_order_id == upd.exchange_order_id
    assert wallet.avail("BTC") == D("0.02")


async def test_market_order_partial_fill_when_book_depth_exhausted() -> None:
    ob = make_book(bids=[("49990", "0.5")], asks=[("50000", "0.015")])
    wallet = PaperWallet(available={"USD": D("10000"), "BTC": D("0")})
    ex = PaperExchange(
        rules=RULES,
        fees=FEES,
        wallet=wallet,
        book_provider=lambda: ob,
        slippage=PaperSlippageConfig(extra_slippage_bps=D("0")),
    )
    upd = await ex.submit_order(
        ExchangeOrderRequest(
            client_order_id="sc_partial_mkt",
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.MARKET,
            quantity=D("0.05"),
        )
    )
    # Filled 0.015 available, remainder canceled
    assert upd.state is OrderState.CANCELED
    assert sum((f.quantity for f in upd.fills), D(0)) == D("0.015")
    assert wallet.avail("BTC") == D("0.015")
    assert wallet.held("USD") == D("0")


async def test_market_order_without_book_raises_unavailable() -> None:
    empty_book = OrderBook("BTC/USD")
    ex = PaperExchange(
        rules=RULES,
        fees=FEES,
        wallet=PaperWallet(),
        book_provider=lambda: empty_book,
    )
    with pytest.raises(ExchangeUnavailable):
        await ex.submit_order(
            ExchangeOrderRequest(
                client_order_id="sc_nobook",
                symbol="BTC/USD",
                side=Side.BUY,
                order_type=OrderType.MARKET,
                quantity=D("0.01"),
            )
        )


async def test_resting_limit_order_fills_only_on_trade_through_and_supports_partial_fills() -> None:
    ob = make_book(bids=[("49990", "1.0")], asks=[("50010", "1.0")])
    wallet = PaperWallet(available={"USD": D("5000"), "BTC": D("0")})
    ex = PaperExchange(
        rules=RULES,
        fees=FEES,
        wallet=wallet,
        book_provider=lambda: ob,
        slippage=PaperSlippageConfig(extra_slippage_bps=D("0")),
    )
    upd = await ex.submit_order(
        ExchangeOrderRequest(
            client_order_id="sc_lim_1",
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=D("0.04"),
            price=D("50000"),
            time_in_force=TimeInForce.GTC,
        )
    )
    assert upd.state is OrderState.ACCEPTED and upd.fills == ()
    assert wallet.held("USD") > D("2000")

    # Trade AT limit price (touch, not through) -> MUST NOT fill
    assert ex.on_trade(D("50000"), D("0.10"), NOW + timedelta(seconds=1)) == []

    # Trade strictly below limit price for partial size 0.015 -> partial maker fill
    u1 = ex.on_trade(D("49999"), D("0.015"), NOW + timedelta(seconds=2))
    assert len(u1) == 1 and u1[0].state is OrderState.PARTIALLY_FILLED
    assert u1[0].fills[0].is_maker is True
    assert u1[0].fills[0].price == D("50000")
    assert u1[0].fills[0].quantity == D("0.015")
    assert u1[0].fills[0].fee == D("50000") * D("0.015") * FEES.maker_rate

    # Cancel remaining 0.025 -> releases hold cleanly while keeping 0.015 BTC
    c = await ex.cancel_order(client_order_id="sc_lim_1")
    assert c.state is OrderState.CANCELED
    assert wallet.held("USD") == D("0")
    assert wallet.avail("BTC") == D("0.015")
    expected_usd = D("5000") - D("0.015") * D("50000") * (D("1") + FEES.maker_rate)
    assert wallet.avail("USD") == expected_usd


async def test_fok_and_ioc_limit_orders() -> None:
    ob = make_book(bids=[("49990", "1.0")], asks=[("50000", "0.01"), ("50020", "1.0")])
    wallet = PaperWallet(available={"USD": D("5000"), "BTC": D("0")})
    ex = PaperExchange(
        rules=RULES,
        fees=FEES,
        wallet=wallet,
        book_provider=lambda: ob,
        slippage=PaperSlippageConfig(extra_slippage_bps=D("0")),
    )
    # FOK for 0.02 @ 50005 cannot fill completely (only 0.01 <= 50005) -> rejected, 0 holds leaked
    with pytest.raises(ExchangeRejected):
        await ex.submit_order(
            ExchangeOrderRequest(
                client_order_id="sc_fok",
                symbol="BTC/USD",
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                quantity=D("0.02"),
                price=D("50005"),
                time_in_force=TimeInForce.FOK,
            )
        )
    assert wallet.held("USD") == D("0") and wallet.avail("USD") == D("5000")

    # IOC for 0.02 @ 50005 fills 0.01 immediately and cancels remainder
    ioc = await ex.submit_order(
        ExchangeOrderRequest(
            client_order_id="sc_ioc",
            symbol="BTC/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=D("0.02"),
            price=D("50005"),
            time_in_force=TimeInForce.IOC,
        )
    )
    assert ioc.state is OrderState.CANCELED
    assert len(ioc.fills) == 1 and ioc.fills[0].quantity == D("0.01")
    assert wallet.held("USD") == D("0") and wallet.avail("BTC") == D("0.01")


async def test_post_only_maker_buy_repeg_prevents_book_crossing_and_caps_notional() -> None:
    import uuid

    from scalper.core.redis import close_redis, get_redis
    from scalper.exchanges.rules import default_product_rules
    from scalper.marketdata.health import FeedHealth
    from scalper.paper.runner import PaperBotRunner

    eth_rules = default_product_rules("ETH/USD")
    ob = OrderBook("ETH/USD")
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("1513.83"), D("2.0")),
            BookLevel(BookSide.ASK, D("1513.85"), D("2.0")),
        ],
        NOW,
    )
    runner = PaperBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        symbol="ETH/USD",
        rules=eth_rules,
        book=ob,
        health=FeedHealth("ETH/USD"),
        fees=FEES,
    )

    # 1. Book shifts down 1 tick during async DB awaits so best_ask == planned 1513.83
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("1513.82"), D("2.0")),
            BookLevel(BookSide.ASK, D("1513.83"), D("2.0")),
        ],
        NOW + timedelta(milliseconds=35),
    )
    pegged = runner.resolve_post_only_maker_buy_price(D("1513.83"))
    assert pegged == D("1513.82")

    wallet = PaperWallet(available={"USD": D("2000"), "ETH": D("0")})
    ex = PaperExchange(
        rules=eth_rules,
        fees=FEES,
        wallet=wallet,
        book_provider=lambda: ob,
    )
    # Submitting un-re-pegged 1513.83 crosses best_ask (1513.83) -> rejected
    with pytest.raises(ExchangeRejected, match="post-only limit order would cross"):
        await ex.submit_order(
            ExchangeOrderRequest(
                client_order_id="eth_stale_cross",
                symbol="ETH/USD",
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                quantity=D("0.10"),
                price=D("1513.83"),
                post_only=True,
            )
        )
    # Submitting re-pegged 1513.82 rests passively as ACCEPTED
    ok_upd = await ex.submit_order(
        ExchangeOrderRequest(
            client_order_id="eth_repegged_ok",
            symbol="ETH/USD",
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            quantity=D("0.10"),
            price=pegged,
            post_only=True,
        )
    )
    assert ok_upd.state is OrderState.ACCEPTED

    # 2. Transiently locked/crossed update burst (MarketDataService max_crossed_updates=3)
    # still clamps strictly 1 increment below best_ask!
    burst_ob = OrderBook("ETH/USD", max_crossed_updates=3)
    burst_ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("1513.83"), D("2.0")),
            BookLevel(BookSide.ASK, D("1513.83"), D("2.0")),
        ],
        NOW + timedelta(milliseconds=50),
    )
    runner.book = burst_ob
    assert runner.resolve_post_only_maker_buy_price(D("1513.83")) == D("1513.82")
    runner.book = ob

    # 3. Upward book shift never exceeds planned_limit_px (protects approved sizing notional)
    ob.apply_snapshot(
        [
            BookLevel(BookSide.BID, D("1514.20"), D("2.0")),
            BookLevel(BookSide.ASK, D("1514.25"), D("2.0")),
        ],
        NOW + timedelta(milliseconds=70),
    )
    assert runner.resolve_post_only_maker_buy_price(D("1513.83")) == D("1513.83")

    # 4. Verify Redis client pool hardening parameters
    await close_redis()
    client = get_redis()
    try:
        assert client.connection_pool.max_connections == 64
        conn_kwargs = client.connection_pool.connection_kwargs
        assert conn_kwargs.get("socket_timeout") == 10.0
        assert conn_kwargs.get("retry_on_timeout") is True
        assert conn_kwargs.get("retry") is not None
    finally:
        await close_redis()
