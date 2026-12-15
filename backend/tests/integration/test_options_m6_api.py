"""Integration tests for Options M6 Strategy Engine CRUD, immutable versioning, cloning,
experimental live-deployment block (§5), and isolated options-engine cycle."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from scalper.core.config import get_settings
from scalper.options.engine.runtime import run_options_engine_cycle
from scalper.options.marketdata.quotes import OptionsQuoteCache
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


async def test_m6_strategies_crud_versioning_clone_experimental_live_block_and_engine_cycle(
    api: ApiHarness,
) -> None:
    await api.signup_verified()

    # 1. Listing seeds all 4 built-in strategies, all disabled initially
    r = await api.client.get("/api/options/strategies")
    assert r.status_code == 200, r.text
    strats = r.json()
    assert len(strats) == 4
    kinds = {s["strategy_kind"] for s in strats}
    assert kinds == {
        "vwap_breakout_retest",
        "opening_range_breakout",
        "momentum_pullback",
        "trend_continuation",
    }
    assert all(not s["enabled_paper"] and not s["enabled_live"] for s in strats)

    orb = next(s for s in strats if s["strategy_kind"] == "opening_range_breakout")

    # 2. Edit ORB opening_range_minutes 15 -> 30 -> creates immutable version 2
    upd = await api.client.put(
        f"/api/options/strategies/{orb['id']}",
        json={
            "parameters": {
                "opening_range_minutes": 30,
                "min_rvol": "1.20",
                "require_retest": True,
            },
            "notes": "30-minute ORB test",
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["active_version"] == 2
    assert upd.json()["parameters"]["opening_range_minutes"] == 30

    vers = (await api.client.get(f"/api/options/strategies/{orb['id']}/versions")).json()
    assert [v["version"] for v in vers] == [2, 1]
    assert vers[1]["parameters"]["opening_range_minutes"] == 15

    # 3. Clone ORB -> starts experimental & disabled; attempting to enable LIVE is blocked (409)!
    cloned_r = await api.client.post(
        f"/api/options/strategies/{orb['id']}/clone",
        json={"new_name": "ORB 30m Experimental"},
    )
    assert cloned_r.status_code == 201, cloned_r.text
    cloned = cloned_r.json()
    assert cloned["is_experimental"] is True
    assert cloned["enabled_live"] is False
    assert cloned["enabled_paper"] is False

    live_try = await api.client.post(
        f"/api/options/strategies/{cloned['id']}/enable",
        json={"mode": "live", "confirmed_live": True},
    )
    assert live_try.status_code == 409
    assert "Experimental" in live_try.text

    # Enabling PAPER mode succeeds cleanly
    paper_on = await api.client.post(
        f"/api/options/strategies/{cloned['id']}/enable",
        json={"mode": "paper"},
    )
    assert paper_on.status_code == 200
    assert paper_on.json()["enabled_paper"] is True

    # 4. Run one deterministic cycle of options-engine during market hours
    now_ny = datetime.now(NY)
    while now_ny.weekday() >= 5:
        now_ny += timedelta(days=1)
    open_ts = now_ny.replace(hour=10, minute=45, second=0, microsecond=0).astimezone(UTC)

    cycle_stats = await run_options_engine_cycle(
        api.session,
        get_settings(),
        OptionsQuoteCache(),
        refresh_live_quotes=False,
        now=open_ts,
    )
    assert cycle_stats["users"] == 1


async def test_options_engine_applies_deployed_paper_ml_veto_and_publishes_redis_quotes(
    api: ApiHarness,
) -> None:
    from decimal import Decimal

    from fakeredis import FakeAsyncRedis
    from sqlalchemy import select

    from scalper.core.redis import get_redis
    from scalper.options.marketdata.quotes import UnderlyingBar, get_options_quote_cache
    from scalper.options.persistence.models import OptionsSignal

    fake_redis = FakeAsyncRedis(decode_responses=True)
    api.app.dependency_overrides[get_redis] = lambda: fake_redis  # type: ignore[attr-defined]
    try:
        await api.signup_verified("ml-engine@example.com")

        # Seed 85 bars of clean uptrend + breakout on F for ML training & Trend Continuation
        shared_cache = get_options_quote_cache()
        open_ts = datetime(2026, 12, 15, 11, 15, tzinfo=NY).astimezone(UTC)
        start_ts = open_ts - timedelta(minutes=5 * 84)
        bars: list[UnderlyingBar] = []
        for i in range(85):
            wave = Decimal(str(0.06 * ((i % 5) - 2))) if i < 75 else Decimal("0")
            px = Decimal("10.50") + Decimal(i) * Decimal("0.02") + wave
            vol = Decimal("120000") if i < 82 else Decimal("420000")
            bars.append(
                UnderlyingBar(
                    symbol="F",
                    ts=start_ts + timedelta(minutes=5 * i),
                    open=px - Decimal("0.03"),
                    high=px + Decimal("0.05"),
                    low=px - Decimal("0.04"),
                    close=px,
                    volume=vol,
                )
            )
        shared_cache.put_bars("F", "5m", bars)

        # Train & deploy a paper ML model
        exp_r = await api.client.post(
            "/api/options/research/experiments",
            json={
                "name": "Engine Gate Model",
                "task_type": "breakout_probability",
                "algorithm": "xgboost",
                "underlyings": ["F"],
                "cv_splits": 3,
                "purge_bars": 3,
                "register_model": True,
                "refresh_live_bars": False,
            },
        )
        assert exp_r.status_code == 201, exp_r.text
        model_id = exp_r.json()["registered_model_id"]

        dep_r = await api.client.post(
            f"/api/options/research/models/{model_id}/deploy",
            json={"target_environment": "paper", "approval_note": "Deploy for engine scoring test"},
        )
        assert dep_r.status_code == 201, dep_r.text

        # Configure Trend Continuation on F with min_ml_score=0.9999 so ML veto fires
        strats = (await api.client.get("/api/options/strategies")).json()
        tc = next(s for s in strats if s["strategy_kind"] == "trend_continuation")
        upd = await api.client.put(
            f"/api/options/strategies/{tc['id']}",
            json={
                "underlyings": ["F"],
                "parameters": {"min_rvol": "1.10", "min_roc_pct": "0.05"},
                "risk_overrides": {"min_ml_score": 0.9999},
            },
        )
        assert upd.status_code == 200, upd.text
        en = await api.client.post(
            f"/api/options/strategies/{tc['id']}/enable",
            json={"mode": "paper"},
        )
        assert en.status_code == 200

        # Engine cache also holds an option quote to publish onto Redis `options:md:*`
        engine_cache = OptionsQuoteCache()
        engine_cache.put_bars("F", "5m", bars)
        engine_cache.upsert_option_quote(
            "F     261231C00012000",
            streamer_symbol=".F261231C12",
            bid=Decimal("0.11"),
            ask=Decimal("0.12"),
            quote_ts=open_ts,
        )

        stats = await run_options_engine_cycle(
            api.session,
            get_settings(),
            engine_cache,
            redis=fake_redis,
            refresh_live_quotes=False,
            now=open_ts,
        )
        assert stats["signals"] >= 1
        assert stats["ml_vetoed"] >= 1
        assert stats["entries_submitted"] == 0

        sig_rows = list(
            (
                await api.session.execute(
                    select(OptionsSignal).where(OptionsSignal.strategy_id == tc["id"])
                )
            ).scalars()
        )
        assert len(sig_rows) >= 1
        assert sig_rows[0].rationale["outcome"] == "ml_vetoed"
        assert sig_rows[0].rationale["deployed_model_id"] == model_id
        assert isinstance(sig_rows[0].rationale["ml_score"], float)

        # Verify `/api/options/health` hydrates the quote published to Redis by options-engine!
        hlth = await api.client.get("/api/options/health")
        assert hlth.status_code == 200
        assert hlth.json()["cached_option_quotes"] >= 1
    finally:
        api.app.dependency_overrides.pop(get_redis, None)  # type: ignore[attr-defined]
