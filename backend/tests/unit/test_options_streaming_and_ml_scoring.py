"""Unit tests for:
1. Isolated `options:md:*` Redis cross-container quote bus (`redis_bus.py`).
2. `PersistentDxlinkStreamer` handshake, live bar/quote streaming, incremental subscriptions,
   and automatic WebSocket reconnect (`dxlink.py`).
3. Pure-JSON `options_ml_inference_v2` model scoring across all 4 ML algorithms (`research/ml.py`).
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fakeredis import FakeAsyncRedis

from scalper.options.brokers.base import QuoteStreamToken
from scalper.options.brokers.tastytrade.dxlink import PersistentDxlinkStreamer
from scalper.options.marketdata.quotes import OptionsQuoteCache, UnderlyingBar
from scalper.options.marketdata.redis_bus import (
    hydrate_options_cache_from_redis,
    publish_options_quotes_to_redis,
)
from scalper.options.research.ml import (
    AVAILABLE_OPTIONS_FEATURES,
    build_options_feature_dataset,
    predict_options_model_score,
    train_and_evaluate_options_experiment,
)


async def test_redis_quote_bus_roundtrip_and_strict_key_namespace() -> None:
    redis = FakeAsyncRedis(decode_responses=True)
    engine_cache = OptionsQuoteCache()
    now = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)

    engine_cache.upsert_underlying_quote(
        "F",
        bid=Decimal("11.10"),
        ask=Decimal("11.11"),
        last=Decimal("11.11"),
        prev_close=Decimal("10.95"),
        day_volume=Decimal("12500000"),
        ts=now,
    )
    engine_cache.upsert_option_quote(
        "F     261231C00011000",
        streamer_symbol=".F261231C11",
        bid=Decimal("0.11"),
        ask=Decimal("0.12"),
        last=Decimal("0.11"),
        volume=Decimal("840"),
        open_interest=Decimal("5200"),
        implied_volatility=Decimal("0.34"),
        delta=Decimal("0.52"),
        gamma=Decimal("0.18"),
        theta=Decimal("-0.01"),
        vega=Decimal("0.02"),
        quote_ts=now,
        greeks_ts=now,
    )
    engine_cache.upsert_bar(
        UnderlyingBar(
            symbol="F",
            ts=now - timedelta(minutes=5),
            open=Decimal("11.05"),
            high=Decimal("11.12"),
            low=Decimal("11.04"),
            close=Decimal("11.11"),
            volume=Decimal("450000"),
            vwap=Decimal("11.09"),
        ),
        "5m",
    )

    written = await publish_options_quotes_to_redis(
        redis,
        engine_cache,
        streamer_up=True,
        subscribed_underlyings=1,
        subscribed_options=1,
    )
    assert written >= 4

    # Strictly verify EVERY Redis key starts with `options:md:` (disjoint from `md:*`)
    keys = [str(k) for k in await redis.keys("*")]
    assert keys
    assert all(k.startswith("options:md:") for k in keys)

    # Hydrate into a brand-new `api` process cache
    api_cache = OptionsQuoteCache()
    health = await hydrate_options_cache_from_redis(redis, api_cache)
    assert health is not None
    assert health["streamer_up"] is True
    assert api_cache.option_quotes_count == 1

    oq = api_cache.get_option_quote("F     261231C00011000")
    assert oq is not None
    assert oq.bid == Decimal("0.11")
    assert oq.ask == Decimal("0.12")
    assert oq.delta == Decimal("0.52")

    uq = api_cache.get_underlying_quote("F")
    assert uq is not None
    assert uq.mark == Decimal("11.105")
    assert len(api_cache.get_bars("F", "5m")) == 1

    # Newer local quote in api_cache must NOT be overwritten by older Redis snapshot
    newer_ts = now + timedelta(seconds=3)
    api_cache.upsert_option_quote(
        "F     261231C00011000",
        bid=Decimal("0.13"),
        ask=Decimal("0.14"),
        quote_ts=newer_ts,
    )
    await hydrate_options_cache_from_redis(redis, api_cache)
    oq_after = api_cache.get_option_quote("F     261231C00011000")
    assert oq_after is not None
    assert oq_after.bid == Decimal("0.13")


class _ScriptedDxlinkSocket:
    def __init__(self, *, fail_midstream: bool, sent_log: list[dict]) -> None:
        self._fail_midstream = fail_midstream
        self._sent_log = sent_log
        self._inbox: asyncio.Queue[str | Exception] = asyncio.Queue()
        self.closed = False

    async def send(self, data: str) -> None:
        msg = json.loads(data)
        self._sent_log.append(msg)
        mtype = msg.get("type")
        if mtype == "SETUP":
            await self._inbox.put(
                json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "UNAUTHORIZED"})
            )
        elif mtype == "AUTH":
            await self._inbox.put(
                json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "AUTHORIZED"})
            )
        elif mtype == "CHANNEL_REQUEST":
            await self._inbox.put(
                json.dumps({"type": "CHANNEL_OPENED", "channel": 1, "service": "FEED"})
            )
        elif mtype == "FEED_SUBSCRIPTION":
            now_ms = int(datetime.now(UTC).timestamp() * 1000)
            bar_ms = 1_765_800_000_000
            if msg.get("reset") is True:
                await self._inbox.put(
                    json.dumps(
                        {
                            "type": "FEED_DATA",
                            "channel": 1,
                            "data": [
                                {
                                    "eventType": "Quote",
                                    "eventSymbol": "F",
                                    "bidPrice": "11.20",
                                    "askPrice": "11.21",
                                },
                                {
                                    "eventType": "Candle",
                                    "eventSymbol": "F{=5m}",
                                    "time": bar_ms,
                                    "open": "11.15",
                                    "high": "11.22",
                                    "low": "11.14",
                                    "close": "11.20",
                                    "volume": "320000",
                                    "vwap": "11.19",
                                },
                            ],
                        }
                    )
                )
                if self._fail_midstream:
                    await self._inbox.put(ConnectionError("simulated_socket_drop"))
            else:
                await self._inbox.put(
                    json.dumps(
                        {
                            "type": "FEED_DATA",
                            "channel": 1,
                            "data": [
                                {
                                    "eventType": "Quote",
                                    "eventSymbol": ".F261231C11",
                                    "bidPrice": "0.12",
                                    "askPrice": "0.13",
                                    "bidTime": now_ms,
                                    "askTime": now_ms,
                                }
                            ],
                        }
                    )
                )

    async def recv(self) -> str:
        item = await self._inbox.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


async def test_persistent_dxlink_streamer_reconnects_and_pushes_incremental_subs() -> None:
    cache = OptionsQuoteCache()
    sent_log: list[dict] = []
    flushes: list[tuple[bool, int, int]] = []
    conn_count = 0

    async def _connect(_url: str) -> _ScriptedDxlinkSocket:
        nonlocal conn_count
        conn_count += 1
        # First connection drops after initial FEED_DATA; second stays alive for incremental sub
        return _ScriptedDxlinkSocket(fail_midstream=(conn_count == 1), sent_log=sent_log)

    async def _token_provider() -> QuoteStreamToken:
        return QuoteStreamToken(
            token="dx-tok-test",
            websocket_url="wss://dxlink.test/realtime",
            level="demo",
            expires_at=datetime.now(UTC) + timedelta(hours=2),
        )

    async def _on_flush(up: bool, u_cnt: int, o_cnt: int) -> None:
        flushes.append((up, u_cnt, o_cnt))

    streamer = PersistentDxlinkStreamer(
        _token_provider,
        cache,
        connect=_connect,
        on_flush=_on_flush,
        flush_interval_s=0.1,
        recv_poll_s=0.05,
        backoff_base_s=0.02,
        backoff_max_s=0.05,
    )
    streamer.set_subscriptions(
        underlying_symbols=["F"],
        candle_symbols=[("F", "5m", 1_700_000_000_000)],
    )

    stop_ev = asyncio.Event()
    task = asyncio.create_task(streamer.run(stop_ev))
    try:
        # Wait for reconnect onto connection #2 and initial quote/bar ingestion
        for _ in range(60):
            if conn_count >= 2 and streamer.is_streaming and cache.get_underlying_quote("F"):
                break
            await asyncio.sleep(0.02)

        assert conn_count >= 2
        assert streamer.reconnects_count >= 1
        assert len(cache.get_bars("F", "5m")) == 1

        # Dynamically add an option contract while connection #2 is live -> incremental sub!
        streamer.set_subscriptions(option_streamer_to_occ={".F261231C11": "F     261231C00011000"})
        for _ in range(60):
            if cache.get_option_quote("F     261231C00011000") is not None:
                break
            await asyncio.sleep(0.02)

        oq = cache.get_option_quote("F     261231C00011000")
        assert oq is not None
        assert oq.bid == Decimal("0.12")
        assert oq.ask == Decimal("0.13")

        inc_subs = [
            m for m in sent_log if m.get("type") == "FEED_SUBSCRIPTION" and m.get("reset") is False
        ]
        assert len(inc_subs) >= 1
        assert any(item["symbol"] == ".F261231C11" for item in inc_subs[0]["add"])
        assert any(up is True for up, _, _ in flushes)
    finally:
        stop_ev.set()
        await asyncio.wait_for(task, timeout=2.0)


def test_pure_json_ml_inference_v2_across_all_algorithms() -> None:
    start = datetime(2026, 12, 15, 14, 30, tzinfo=UTC)
    bars: list[UnderlyingBar] = []
    for i in range(95):
        wave = Decimal(str(0.16 * ((i % 7) - 3)))
        px = Decimal("20.00") + Decimal(i) * Decimal("0.05") + wave
        bars.append(
            UnderlyingBar(
                symbol="SOFI",
                ts=start + timedelta(minutes=5 * i),
                open=px - Decimal("0.04"),
                high=px + Decimal("0.14"),
                low=px - Decimal("0.12"),
                close=px,
                volume=Decimal(str(150_000 + (i % 6) * 35_000)),
            )
        )

    x, y, feats = build_options_feature_dataset(
        {"SOFI": bars},
        AVAILABLE_OPTIONS_FEATURES,
        task_type="directional_movement",
        horizon_bars=3,
    )
    for algo in ("logistic_regression", "random_forest", "xgboost", "lightgbm"):
        trained = train_and_evaluate_options_experiment(
            x,
            y,
            feats,
            algorithm=algo,
            hyperparameters={"n_estimators": 25},
            cv_splits=3,
            purge_bars=3,
        )
        art = trained.artifact_json
        assert art["format"] == "options_ml_inference_v2"
        # Guarantee pure JSON serializability (zero pickle / binary objects)
        roundtripped = json.loads(json.dumps(art))

        p_call = predict_options_model_score(
            roundtripped,
            bars,
            task_type="directional_movement",
            direction="call",
        )
        p_put = predict_options_model_score(
            roundtripped,
            bars,
            task_type="directional_movement",
            direction="put",
        )
        assert p_call is not None and p_put is not None
        assert 0.0 <= p_call <= 1.0
        assert 0.0 <= p_put <= 1.0
        assert p_call + p_put == pytest.approx(1.0, abs=1e-9)

        # Breakout probability is direction-symmetric
        p_brk_c = predict_options_model_score(
            roundtripped, bars, task_type="breakout_probability", direction="call"
        )
        p_brk_p = predict_options_model_score(
            roundtripped, bars, task_type="breakout_probability", direction="put"
        )
        assert p_brk_c == pytest.approx(p_brk_p)
