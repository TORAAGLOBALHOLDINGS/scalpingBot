"""Local L2 order book (full depth) with integrity checks and derived metrics."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sortedcontainers import SortedDict

from scalper.marketdata.models import BookLevel, BookSide

BPS = Decimal(10_000)


class BookIntegrityError(Exception):
    """The local book can no longer be trusted (crossed, negative, update before snapshot)."""


@dataclass(frozen=True, slots=True)
class BookTop:
    best_bid: Decimal
    best_ask: Decimal
    best_bid_qty: Decimal
    best_ask_qty: Decimal
    mid: Decimal
    spread: Decimal
    spread_bps: Decimal
    bid_depth_quote: Decimal  # sum(price*qty) over top-N levels
    ask_depth_quote: Decimal
    imbalance: Decimal  # (bid_depth - ask_depth) / (bid_depth + ask_depth), in [-1, 1]
    depth_levels: int
    ts: datetime | None


class OrderBook:
    def __init__(self, symbol: str, *, max_crossed_updates: int = 0) -> None:
        self.symbol = symbol
        # bids: keys negated so iteration order is best (highest) first
        self._bids: SortedDict = SortedDict()
        self._asks: SortedDict = SortedDict()
        self.initialized = False
        self.last_update: datetime | None = None
        self.updates_applied = 0
        self._max_crossed = max_crossed_updates
        self._crossed_streak = 0

    # ------------------------------------------------------------------ mutation
    def reset(self) -> None:
        self._bids.clear()
        self._asks.clear()
        self.initialized = False
        self._crossed_streak = 0

    def apply_snapshot(self, levels: Iterable[BookLevel], ts: datetime) -> None:
        self.reset()
        self._apply(levels)
        self.initialized = True
        self.last_update = ts
        self._check()

    def apply_update(self, levels: Iterable[BookLevel], ts: datetime) -> None:
        if not self.initialized:
            raise BookIntegrityError("update received before snapshot")
        self._apply(levels)
        self.last_update = ts
        self.updates_applied += 1
        self._check()

    def _apply(self, levels: Iterable[BookLevel]) -> None:
        for lvl in levels:
            if lvl.price <= 0 or lvl.quantity < 0:
                raise BookIntegrityError(f"invalid level {lvl.price}/{lvl.quantity}")
            book, key = (
                (self._bids, -lvl.price) if lvl.side is BookSide.BID else (self._asks, lvl.price)
            )
            if lvl.quantity == 0:
                book.pop(key, None)
            else:
                book[key] = lvl.quantity

    def _check(self) -> None:
        if self._bids and self._asks and self.best_bid() >= self.best_ask():
            # Transiently crossed books can appear between two halves of an update burst;
            # tolerate a configurable number of consecutive crossed states.
            self._crossed_streak += 1
            if self._crossed_streak > self._max_crossed:
                raise BookIntegrityError(
                    f"crossed book: bid {self.best_bid()} >= ask {self.best_ask()}"
                )
        else:
            self._crossed_streak = 0

    # ------------------------------------------------------------------- queries
    def best_bid(self) -> Decimal:
        return Decimal(-self._bids.keys()[0])

    def best_ask(self) -> Decimal:
        return Decimal(self._asks.keys()[0])

    def bids(self, n: int) -> list[tuple[Decimal, Decimal]]:
        keys = self._bids.keys()[:n]
        return [(-k, self._bids[k]) for k in keys]

    def asks(self, n: int) -> list[tuple[Decimal, Decimal]]:
        keys = self._asks.keys()[:n]
        return [(k, self._asks[k]) for k in keys]

    @property
    def depth(self) -> tuple[int, int]:
        return len(self._bids), len(self._asks)

    def top(self, levels: int = 10) -> BookTop | None:
        if not self.initialized or not self._bids or not self._asks:
            return None
        bids, asks = self.bids(levels), self.asks(levels)
        bb, bq = bids[0]
        ba, aq = asks[0]
        mid = (bb + ba) / 2
        spread = ba - bb
        bid_depth = sum((p * q for p, q in bids), Decimal(0))
        ask_depth = sum((p * q for p, q in asks), Decimal(0))
        total = bid_depth + ask_depth
        return BookTop(
            best_bid=bb, best_ask=ba, best_bid_qty=bq, best_ask_qty=aq, mid=mid,
            spread=spread, spread_bps=(spread / mid * BPS) if mid else Decimal(0),
            bid_depth_quote=bid_depth, ask_depth_quote=ask_depth,
            imbalance=((bid_depth - ask_depth) / total) if total else Decimal(0),
            depth_levels=levels, ts=self.last_update,
        )  # fmt: skip
