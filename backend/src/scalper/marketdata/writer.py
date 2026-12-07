"""Batched, non-blocking persistence for the market-data hot path.

The WebSocket consumer never awaits the database: it appends to in-memory buffers that a
background task flushes. Candles are never dropped (small, critical). Trades and book
snapshots are bounded; if the database is down long enough to fill the buffer, the
OLDEST items are dropped and counted. Those minutes get repaired from REST later.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, Protocol

from prometheus_client import Counter, Gauge
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scalper.core.logging import get_logger
from scalper.marketdata import store
from scalper.marketdata.models import Candle, TradeEvent

log = get_logger("marketdata.writer")

WRITES = Counter("scalper_md_db_rows_written_total", "Rows written", ["kind"])
DROPPED = Counter("scalper_md_db_rows_dropped_total", "Rows dropped (buffer full)", ["kind"])
WRITE_ERRORS = Counter("scalper_md_db_write_errors_total", "DB flush failures")
BUFFERED = Gauge("scalper_md_db_buffered_rows", "Rows waiting to be written", ["kind"])


class MarketSink(Protocol):
    def add_trade(self, trade: TradeEvent) -> None: ...
    def add_candle(self, candle: Candle) -> None: ...
    def add_book_snapshot(self, row: dict[str, Any]) -> None: ...


class BatchWriter:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        exchange: str,
        *,
        flush_interval: float = 0.5,
        max_trades: int = 100_000,
        max_book_rows: int = 3_600,
        batch_size: int = 2_000,
    ) -> None:
        self.sessions = sessions
        self.exchange = exchange
        self.flush_interval = flush_interval
        self.batch_size = batch_size
        self._trades: deque[TradeEvent] = deque()
        self._candles: list[Candle] = []
        self._book: deque[dict[str, Any]] = deque()
        self._max_trades = max_trades
        self._max_book = max_book_rows
        self._failures = 0

    # ------------------------------------------------------------------ input
    def add_trade(self, trade: TradeEvent) -> None:
        if len(self._trades) >= self._max_trades:
            self._trades.popleft()
            DROPPED.labels("trade").inc()
        self._trades.append(trade)

    def add_candle(self, candle: Candle) -> None:
        self._candles.append(candle)

    def add_book_snapshot(self, row: dict[str, Any]) -> None:
        if len(self._book) >= self._max_book:
            self._book.popleft()
            DROPPED.labels("book").inc()
        self._book.append(row)

    @property
    def pending(self) -> int:
        return len(self._trades) + len(self._candles) + len(self._book)

    # ------------------------------------------------------------------ flush
    async def flush(self) -> None:
        BUFFERED.labels("trade").set(len(self._trades))
        BUFFERED.labels("candle").set(len(self._candles))
        BUFFERED.labels("book").set(len(self._book))
        if not self.pending:
            return
        candles = list(self._candles)
        trades = [self._trades[i] for i in range(min(len(self._trades), self.batch_size))]
        book = [self._book[i] for i in range(min(len(self._book), self.batch_size))]
        async with self.sessions() as db:
            await store.upsert_candles(db, self.exchange, candles)
            await store.insert_trades(db, self.exchange, trades)
            await store.insert_book_snapshots(db, book)
            await db.commit()
        # Only remove what was durably written.
        del self._candles[: len(candles)]
        for _ in trades:
            self._trades.popleft()
        for _ in book:
            self._book.popleft()
        WRITES.labels("candle").inc(len(candles))
        WRITES.labels("trade").inc(len(trades))
        WRITES.labels("book").inc(len(book))

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.flush()
                self._failures = 0
                delay = self.flush_interval
            except Exception as exc:  # DB down: keep buffering, back off
                self._failures += 1
                WRITE_ERRORS.inc()
                delay = min(30.0, self.flush_interval * (2 ** min(self._failures, 6)))
                log.error("md_db_flush_failed", error=type(exc).__name__, retry_in=delay)
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
        # Final drain on shutdown (best effort).
        for _ in range(5):
            if not self.pending:
                break
            try:
                await self.flush()
            except Exception as exc:
                log.error("md_db_final_flush_failed", error=type(exc).__name__)
                break


class MemorySink:
    """Test double."""

    def __init__(self) -> None:
        self.trades: list[TradeEvent] = []
        self.candles: list[Candle] = []
        self.book: list[dict[str, Any]] = []

    def add_trade(self, trade: TradeEvent) -> None:
        self.trades.append(trade)

    def add_candle(self, candle: Candle) -> None:
        self.candles.append(candle)

    def add_book_snapshot(self, row: dict[str, Any]) -> None:
        self.book.append(row)
