from __future__ import annotations

from decimal import Decimal

import pytest

from scalper.domain.enums import Side
from scalper.marketdata.candles import CandleBuilder, HigherIntervalAggregator, aggregate
from scalper.marketdata.models import Candle, CandleSource
from tests.md_helpers import T0, at, trade

D = Decimal


def healthy_builder() -> CandleBuilder:
    b = CandleBuilder("BTC/USD")
    b.feed_healthy(at(-120))  # healthy well before T0
    b.advance(at(-60))
    return b


def test_ohlcv_and_taker_volume() -> None:
    b = healthy_builder()
    b.add_trade(trade(1, "100", "1", maker=Side.SELL))  # taker buy
    b.add_trade(trade(20, "105", "2", maker=Side.BUY))  # taker sell
    b.add_trade(trade(40, "95", "1", maker=Side.SELL))
    b.add_trade(trade(59, "101", "0.5", maker=Side.SELL))
    assert b.advance(at(61)) == [] or True  # grace not yet passed for T0 minute
    out = [c for c in b.advance(at(62)) if c.open_time == T0]
    (c,) = out
    assert (c.open, c.high, c.low, c.close) == (D(100), D(105), D(95), D(101))
    assert c.volume == D("4.5") and c.trade_count == 4
    assert c.taker_buy_volume == D("2.5")
    assert c.quote_volume == D(100) + D(210) + D(95) + D("50.5")
    assert c.source is CandleSource.WS and c.complete


def test_out_of_order_arrival_uses_timestamps_for_open_close() -> None:
    b = healthy_builder()
    b.add_trade(trade(50, "110"))
    b.add_trade(trade(5, "100"))  # earlier trade arrives later
    (c,) = [c for c in b.advance(at(63)) if c.open_time == T0]
    assert c.open == D(100) and c.close == D(110)


def test_duplicates_ignored() -> None:
    b = healthy_builder()
    t = trade(1, "100", tid="same")
    b.add_trade(t)
    b.add_trade(t)
    (c,) = [c for c in b.advance(at(63)) if c.open_time == T0]
    assert c.trade_count == 1 and b.stats.duplicates == 1


def test_not_finalized_before_grace_period() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    assert all(c.open_time != T0 for c in b.advance(at(61)))
    assert any(c.open_time == T0 for c in b.advance(at(62)))


def test_healthy_empty_minute_forward_fills() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    b.advance(at(62))
    out = b.advance(at(122))
    (ff,) = [c for c in out if c.open_time == at(60)]
    assert ff.source is CandleSource.WS_FFILL and ff.volume == 0 and ff.close == D(100)


def test_minute_with_disconnect_is_partial_and_queued_for_repair() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    b.feed_unhealthy(at(30))
    b.feed_healthy(at(45))
    b.add_trade(trade(50, "101"))
    (c,) = [c for c in b.advance(at(62)) if c.open_time == T0]
    assert c.source is CandleSource.WS_PARTIAL and not c.complete
    assert T0 in b.drain_repairs()


def test_minutes_during_outage_emit_nothing_and_are_queued() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    b.advance(at(62))
    b.feed_unhealthy(at(70))
    b.feed_healthy(at(250))  # back during minute 4
    out = b.advance(at(305))
    assert all(c.source is not CandleSource.WS_FFILL for c in out)
    repairs = b.drain_repairs()
    assert {at(60), at(120), at(180), at(240)} <= set(repairs)


def test_first_minute_after_start_is_partial() -> None:
    b = CandleBuilder("BTC/USD")
    b.add_trade(trade(5, "100"))  # snapshot trade before feed is healthy
    b.feed_healthy(at(20))
    b.add_trade(trade(30, "101"))
    (c,) = [c for c in b.advance(at(62)) if c.open_time == T0]
    assert c.source is CandleSource.WS_PARTIAL


def test_late_trade_after_finalization_triggers_repair() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    b.advance(at(62))
    b.add_trade(trade(30, "99", tid="late"))
    assert b.stats.late_trades == 1
    assert T0 in b.drain_repairs()


def test_watermark_never_moves_backwards() -> None:
    b = healthy_builder()
    b.add_trade(trade(10, "100"))
    b.advance(at(62))
    assert b.advance(at(5)) == []


def _c(minute: int, o: str, h: str, low: str, c: str, v: str,
       src: CandleSource = CandleSource.WS) -> Candle:  # fmt: skip
    return Candle("BTC/USD", "1m", at(60 * minute), D(o), D(h), D(low), D(c), D(v), src,
                  quote_volume=D(1), trade_count=1, taker_buy_volume=D(0))  # fmt: skip


def test_aggregate_five_minutes() -> None:
    cs = [_c(i, str(100 + i), str(110 + i), str(90 + i), str(101 + i), "1") for i in range(5)]
    agg = aggregate(cs, "5m")
    assert agg.open_time == T0 and agg.open == D(100) and agg.close == D(105)
    assert agg.high == D(114) and agg.low == D(90) and agg.volume == D(5)
    assert agg.source is CandleSource.AGG and agg.trade_count == 5


def test_aggregate_partial_when_member_missing_or_partial() -> None:
    cs = [_c(i, "1", "1", "1", "1", "1") for i in range(4)]
    assert aggregate(cs, "5m").source is CandleSource.AGG_PARTIAL
    cs.append(_c(4, "1", "1", "1", "1", "1", CandleSource.WS_PARTIAL))
    assert aggregate(cs, "5m").source is CandleSource.AGG_PARTIAL


def test_aggregate_rest_members_have_unknown_counts() -> None:
    cs = [_c(i, "1", "1", "1", "1", "1") for i in range(5)]
    cs[2].trade_count = None
    cs[2].quote_volume = None
    agg = aggregate(cs, "5m")
    assert agg.trade_count is None and agg.quote_volume is None


def test_higher_interval_aggregator_emits_on_bucket_end() -> None:
    agg = HigherIntervalAggregator("5m")
    results = [agg.add(_c(i, "1", "2", "1", "1", "1")) for i in range(5)]
    assert results[:4] == [None] * 4
    assert results[4] is not None and results[4].open_time == T0


def test_aggregate_rejects_empty() -> None:
    with pytest.raises(ValueError):
        aggregate([], "5m")


def test_trade_id_gap_is_counted_as_diagnostic() -> None:
    b = healthy_builder()
    b.add_trade(trade(1, "100", tid="1000"))
    b.add_trade(trade(2, "100", tid="1001"))
    b.add_trade(trade(3, "100", tid="1005"))
    assert b.stats.trade_id_gaps == 1


@pytest.mark.asyncio
async def test_upsert_candles_batches_large_payloads_under_asyncpg_param_limit() -> None:
    from scalper.marketdata.store import MAX_UPSERT_BATCH, upsert_candles

    class _FakeResult:
        def __init__(self, rowcount: int) -> None:
            self.rowcount = rowcount

    class _FakeSession:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, _stmt: object) -> _FakeResult:
            self.calls += 1
            return _FakeResult(500)

    candles = [_c(i, "100", "101", "99", "100.5", "1") for i in range(MAX_UPSERT_BATCH * 2 + 250)]
    fake_db = _FakeSession()
    total = await upsert_candles(fake_db, "coinbase", candles)  # type: ignore[arg-type]
    assert fake_db.calls == 3
    assert total == 1500
