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
