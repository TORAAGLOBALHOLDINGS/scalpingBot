from __future__ import annotations

from decimal import Decimal

import pytest

from scalper.exchanges.coinbase.ws import parse_message
from scalper.marketdata.models import BookEvent, BookLevel, BookSide
from scalper.marketdata.orderbook import BookIntegrityError, OrderBook
from tests.md_helpers import T0, recorded_messages

D = Decimal


def lv(side: str, price: str, qty: str) -> BookLevel:
    return BookLevel(BookSide.BID if side == "b" else BookSide.ASK, D(price), D(qty))


def book_with(*levels: BookLevel) -> OrderBook:
    b = OrderBook("BTC/USD")
    b.apply_snapshot(levels, T0)
    return b


def test_snapshot_and_metrics() -> None:
    b = book_with(lv("b", "100", "2"), lv("b", "99", "1"), lv("a", "101", "1"), lv("a", "102", "3"))
    top = b.top(2)
    assert top is not None
    assert (top.best_bid, top.best_ask) == (D(100), D(101))
    assert top.mid == D("100.5") and top.spread == D(1)
    assert top.spread_bps.quantize(D("0.01")) == D("99.50")
    assert top.bid_depth_quote == D(299) and top.ask_depth_quote == D(407)
    assert top.imbalance == (D(299) - D(407)) / D(706)


def test_update_replaces_and_zero_removes() -> None:
    b = book_with(lv("b", "100", "2"), lv("a", "101", "1"))
    b.apply_update([lv("b", "100", "5"), lv("b", "100.5", "1"), lv("a", "101", "0"),
                    lv("a", "103", "2")], T0)  # fmt: skip
    assert b.bids(5) == [(D("100.5"), D(1)), (D(100), D(5))]
    assert b.asks(5) == [(D(103), D(2))]


def test_update_before_snapshot_is_integrity_error() -> None:
    with pytest.raises(BookIntegrityError):
        OrderBook("BTC/USD").apply_update([lv("b", "1", "1")], T0)


def test_crossed_book_detected_after_tolerance() -> None:
    b = OrderBook("BTC/USD", max_crossed_updates=1)
    b.apply_snapshot([lv("b", "100", "1"), lv("a", "101", "1")], T0)
    b.apply_update([lv("b", "102", "1")], T0)  # crossed once: tolerated
    with pytest.raises(BookIntegrityError, match="crossed"):
        b.apply_update([lv("b", "102", "2")], T0)


def test_crossed_streak_resets_when_uncrossed() -> None:
    b = OrderBook("BTC/USD", max_crossed_updates=1)
    b.apply_snapshot([lv("b", "100", "1"), lv("a", "101", "1")], T0)
    b.apply_update([lv("b", "102", "1")], T0)
    b.apply_update([lv("b", "102", "0")], T0)
    b.apply_update([lv("b", "102", "1")], T0)  # streak restarted: still tolerated


def test_invalid_level_rejected() -> None:
    b = book_with(lv("b", "100", "1"), lv("a", "101", "1"))
    with pytest.raises(BookIntegrityError):
        b.apply_update([BookLevel(BookSide.BID, D(100), D(-1))], T0)


def test_replay_recorded_feed_keeps_book_consistent() -> None:
    b = OrderBook("BTC/USD", max_crossed_updates=3)
    for m in recorded_messages():
        if m["channel"] != "l2_data":
            continue
        for ev in parse_message(m, frozenset({"BTC-USD"})).events:
            if isinstance(ev, BookEvent):
                (b.apply_snapshot if ev.is_snapshot else b.apply_update)(ev.levels, ev.ts)
    top = b.top(10)
    assert top is not None and top.best_bid < top.best_ask
    assert D(0) < top.spread_bps < D(50)
    assert b.updates_applied > 10
