"""Coinbase WS message parsing, using recorded live traffic as fixtures."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from scalper.domain.enums import Side
from scalper.exchanges.coinbase.ws import (
    FeedError,
    InvalidMessage,
    parse_message,
    parse_ts,
)
from scalper.marketdata.models import BookEvent, BookSide, ClockTick, TickerEvent, TradeEvent
from tests.md_helpers import envelope, recorded_messages

PRODUCTS = frozenset({"BTC-USD"})


def test_parse_ts_nanoseconds_truncated_to_micros() -> None:
    assert parse_ts("2026-12-07T05:34:22.26271449Z") == datetime(
        2026, 12, 7, 5, 34, 22, 262714, tzinfo=UTC
    )
    assert parse_ts("2026-12-07T05:34:22Z").second == 22
    with pytest.raises(InvalidMessage):
        parse_ts("2026-12-07 05:34:22")


def test_recorded_stream_is_contiguous_and_parses() -> None:
    msgs = recorded_messages()
    parsed = [parse_message(m, PRODUCTS) for m in msgs]
    assert [p.sequence for p in parsed] == list(range(len(msgs)))
    kinds = set().union(*(p.snapshot_kinds for p in parsed))
    assert kinds == {"l2", "trades"}
    assert all(isinstance(p.events[0], ClockTick) for p in parsed)


def test_l2_snapshot_and_updates() -> None:
    msgs = recorded_messages()
    l2 = [parse_message(m, PRODUCTS) for m in msgs if m["channel"] == "l2_data"]
    snap = next(e for e in l2[0].events if isinstance(e, BookEvent))
    assert snap.is_snapshot and snap.symbol == "BTC/USD"
    assert {lvl.side for lvl in snap.levels} == {BookSide.BID, BookSide.ASK}
    upd = next(e for e in l2[1].events if isinstance(e, BookEvent))
    assert not upd.is_snapshot


def test_trades_are_emitted_oldest_first_with_maker_side() -> None:
    msgs = recorded_messages()
    first = next(m for m in msgs if m["channel"] == "market_trades")
    trades = [e for e in parse_message(first, PRODUCTS).events if isinstance(e, TradeEvent)]
    assert len(trades) == 100  # Coinbase sends the last 100 trades on subscribe
    assert [t.ts for t in trades] == sorted(t.ts for t in trades)
    raw = first["events"][0]["trades"][0]
    newest = trades[-1]
    assert newest.trade_id == raw["trade_id"]
    assert newest.maker_side is (Side.BUY if raw["side"] == "BUY" else Side.SELL)
    assert newest.taker_side is not newest.maker_side


def test_ticker_parsed_as_decimals() -> None:
    msgs = recorded_messages()
    tk_msg = next(m for m in msgs if m["channel"] == "ticker")
    tk = next(e for e in parse_message(tk_msg, PRODUCTS).events if isinstance(e, TickerEvent))
    assert isinstance(tk.price, Decimal) and tk.best_ask >= tk.best_bid


TS = "2026-12-07T05:00:00.000000Z"


@pytest.mark.parametrize(
    "bad",
    [
        {"channel": "ticker", "timestamp": TS},  # missing sequence
        envelope(0, "market_trades", [{"type": "update", "trades": [
            {"product_id": "ETH-USD", "trade_id": "1", "price": "1", "size": "1",
             "side": "BUY", "time": TS}]}], TS),  # unexpected product
        envelope(0, "market_trades", [{"type": "update", "trades": [
            {"product_id": "BTC-USD", "trade_id": "1", "price": "-5", "size": "1",
             "side": "BUY", "time": TS}]}], TS),  # negative price
        envelope(0, "market_trades", [{"type": "update", "trades": [
            {"product_id": "BTC-USD", "trade_id": "1", "price": "NaN", "size": "1",
             "side": "BUY", "time": TS}]}], TS),  # NaN
        envelope(0, "l2_data", [{"type": "update", "product_id": "BTC-USD", "updates": [
            {"side": "middle", "price_level": "1", "new_quantity": "1", "event_time": TS}]}],
            TS),  # bad side
    ],
)  # fmt: skip
def test_invalid_payloads_rejected(bad: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(InvalidMessage):
        parse_message(bad, PRODUCTS)


def test_server_error_message_forces_reconnect() -> None:
    with pytest.raises(FeedError, match="server_error"):
        parse_message({"type": "error", "message": "rate limited"}, PRODUCTS)
