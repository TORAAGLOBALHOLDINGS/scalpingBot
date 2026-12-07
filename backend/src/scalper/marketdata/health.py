"""Feed health tracking (exposed via Redis, the API and Prometheus)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from prometheus_client import Gauge

FEED_STATE = Gauge("scalper_md_feed_live", "1 if the market-data feed is live", ["symbol"])
LAST_MESSAGE_AGE = Gauge(
    "scalper_md_last_message_age_seconds", "Seconds since last market message", ["symbol"]
)


class FeedState(StrEnum):
    STARTING = "starting"
    CONNECTING = "connecting"
    SYNCING = "syncing"  # connected, waiting for snapshots
    LIVE = "live"
    STALE = "stale"  # no messages within the staleness threshold
    DISCONNECTED = "disconnected"


@dataclass
class FeedHealth:
    symbol: str
    stale_after_seconds: float = 5.0
    state: FeedState = FeedState.STARTING
    connected_since: datetime | None = None
    live_since: datetime | None = None
    last_message_at: datetime | None = None  # local time
    last_exchange_ts: datetime | None = None
    last_trade_at: datetime | None = None
    last_book_update_at: datetime | None = None
    last_heartbeat_counter: int | None = None
    last_disconnect_reason: str | None = None
    last_disconnect_at: datetime | None = None
    reconnects: int = 0
    book_resyncs: int = 0
    last_candle_open_time: datetime | None = None
    realized_vol_1h: float | None = None  # annualized, from 1 m log returns

    def on_connected(self, now: datetime) -> None:
        self.state = FeedState.SYNCING
        self.connected_since = now

    def on_live(self, now: datetime) -> None:
        self.state = FeedState.LIVE
        self.live_since = now

    def on_disconnected(self, reason: str, now: datetime) -> None:
        self.state = FeedState.DISCONNECTED
        self.reconnects += 1
        self.last_disconnect_reason = reason
        self.last_disconnect_at = now
        self.connected_since = None
        self.live_since = None

    def on_message(self, now: datetime, exchange_ts: datetime) -> None:
        self.last_message_at = now
        self.last_exchange_ts = exchange_ts
        if self.state is FeedState.STALE:
            self.state = FeedState.LIVE

    def evaluate(self, now: datetime) -> FeedState:
        if self.state is FeedState.LIVE and self.last_message_at is not None:
            age = (now - self.last_message_at).total_seconds()
            LAST_MESSAGE_AGE.labels(self.symbol).set(age)
            if age > self.stale_after_seconds:
                self.state = FeedState.STALE
        FEED_STATE.labels(self.symbol).set(1 if self.state is FeedState.LIVE else 0)
        return self.state

    @property
    def is_live(self) -> bool:
        return self.state is FeedState.LIVE

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        self.evaluate(now)
        lag = (
            (self.last_message_at - self.last_exchange_ts).total_seconds()
            if self.last_message_at and self.last_exchange_ts
            else None
        )
        return {
            "symbol": self.symbol,
            "state": self.state.value,
            "live": self.is_live,
            "connected_since": self.connected_since,
            "live_since": self.live_since,
            "last_message_at": self.last_message_at,
            "last_trade_at": self.last_trade_at,
            "last_book_update_at": self.last_book_update_at,
            "exchange_lag_seconds": round(lag, 3) if lag is not None else None,
            "reconnects": self.reconnects,
            "book_resyncs": self.book_resyncs,
            "last_disconnect_reason": self.last_disconnect_reason,
            "last_disconnect_at": self.last_disconnect_at,
            "last_candle_open_time": self.last_candle_open_time,
            "realized_vol_1h": self.realized_vol_1h,
            "reported_at": now,
        }
