"""REST candle backfill client (mocked HTTP) and pure backfill helpers."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from scalper.exchanges.base import ExchangeError
from scalper.exchanges.coinbase.market_data import CoinbaseMarketData, parse_rest_candle
from scalper.marketdata.backfill import forward_fill_interior, mismatch
from scalper.marketdata.models import Candle, CandleSource
from scalper.marketdata.store import group_contiguous
from tests.md_helpers import T0, at

D = Decimal


def raw(minute: int, close: str = "100", vol: str = "1") -> dict[str, str]:
    high = str(max(D("101"), D(close)))
    return {"start": str(int(at(60 * minute).timestamp())), "open": "100", "high": high,
            "low": "99", "close": close, "volume": vol}  # fmt: skip


async def test_fetch_candles_chunks_and_filters() -> None:
    requests: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        start = int(req.url.params["start"])
        end = int(req.url.params["end"])
        minutes = [(t - int(T0.timestamp())) // 60 for t in range(start, end + 1, 60)]
        # Coinbase returns newest first and omits empty minutes (here: minute 3).
        body = {"candles": [raw(m) for m in reversed(minutes) if m != 3]}
        return httpx.Response(200, content=json.dumps(body).encode())

    md = CoinbaseMarketData(transport=httpx.MockTransport(handler), rest_rate_per_sec=1000)
    candles = await md.fetch_candles("BTC/USD", "1m", T0, at(60 * 800))
    await md.close()
    assert len(requests) == 3  # 800 minutes / 350 per request
    assert requests[0].url.path == "/api/v3/brokerage/market/products/BTC-USD/candles"
    assert requests[0].url.params["granularity"] == "ONE_MINUTE"
    assert "authorization" not in requests[0].headers
    assert len(candles) == 799 and candles[0].open_time == T0
    assert [c.open_time for c in candles] == sorted(c.open_time for c in candles)
    assert all(c.source is CandleSource.REST and c.trade_count is None for c in candles)


def test_parse_rest_candle_sanity_checks() -> None:
    c = parse_rest_candle("BTC/USD", "1m", raw(0))
    assert c.close == D(100) and isinstance(c.volume, Decimal)
    with pytest.raises(ExchangeError):
        parse_rest_candle("BTC/USD", "1m", {**raw(0), "low": "200"})
    with pytest.raises(ExchangeError):
        parse_rest_candle("BTC/USD", "1m", {"start": "x"})


def rc(minute: int, close: str = "100") -> Candle:
    return parse_rest_candle("BTC/USD", "1m", raw(minute, close))


def test_forward_fill_interior_only() -> None:
    fetched = [rc(0, "100"), rc(3, "103")]
    out, filled = forward_fill_interior(fetched, "1m", T0, at(60 * 6))
    assert [c.open_time for c in out] == [at(0), at(60), at(120), at(180)]
    assert filled == 2 and out[1].source is CandleSource.REST_FFILL and out[1].close == D(100)
    # minutes 4-5 are trailing (maybe not yet published) -> left for later


def test_forward_fill_uses_previous_close_for_leading_hole() -> None:
    out, filled = forward_fill_interior([rc(2)], "1m", T0, at(180), previous_close=D(99))
    assert filled == 2 and out[0].close == D(99)


def test_group_contiguous() -> None:
    step = timedelta(minutes=1)
    times = [at(0), at(60), at(120), at(300), at(360), at(600)]
    assert group_contiguous(times, step) == [(at(0), at(180)), (at(300), at(420)),
                                             (at(600), at(660))]  # fmt: skip


def test_mismatch_rules() -> None:
    base = rc(0)
    same = rc(0)
    assert not mismatch(base, same)
    vol_off = Candle("BTC/USD", "1m", T0, base.open, base.high, base.low, base.close,
                     D("1.01"), CandleSource.WS)  # fmt: skip
    assert mismatch(vol_off, base)
    vol_close = Candle("BTC/USD", "1m", T0, base.open, base.high, base.low, base.close,
                       D("1.004"), CandleSource.WS)  # fmt: skip
    assert not mismatch(vol_close, base)
    assert mismatch(rc(0, "100.5"), base)  # close differs
    # open/high/low divergence alone is NOT a mismatch (REST OHLC != trade tape; see docstring)
    diverging = Candle("BTC/USD", "1m", T0, D("100.2"), D("101"), D("98"), base.close,
                       base.volume, CandleSource.WS)  # fmt: skip
    assert not mismatch(diverging, base)
