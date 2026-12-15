"""PostgreSQL integration tests for `options_underlying_bars` (Alembic 0018):
1. `upsert_underlying_bars` & `overwrite_existing=False` preserving real OHLCV+Volume bars when
   historical option quotes are imported.
2. Cold-cache resilience: clearing `OptionsQuoteCache` still runs a `qualified_historical_chains`
   (`is_approximation=False`) 4-Strategy Walk-Forward Tournament AND trains a pure-RTH Options ML
   experiment directly from persisted `options_underlying_bars`.
3. `GET/PUT /api/options/risk-profile` returns `Coherence Warning` when `max_loss_per_trade`
   silently chokes `max_premium_per_trade`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from scalper.options.marketdata.bar_store import load_underlying_bars, upsert_underlying_bars
from scalper.options.marketdata.quotes import UnderlyingBar, get_options_quote_cache
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


async def test_persisted_underlying_bars_power_cold_cache_qualified_tournament_and_ml(
    api: ApiHarness,
) -> None:
    await api.signup_verified("bars-archive@example.com")
    cache = get_options_quote_cache()

    # 1. Seed 60 RTH 5m bars on F with volume surges into PostgreSQL `options_underlying_bars`
    bars: list[UnderlyingBar] = []
    for i in range(60):
        if i < 30:
            ts = datetime(2026, 12, 14, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * i)
        else:
            ts = datetime(2026, 12, 15, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * (i - 30))
        px = Decimal("11.20") + Decimal(i) * Decimal("0.03")
        vol = Decimal("210000") if (i % 10 < 8) else Decimal("820000")
        bars.append(
            UnderlyingBar(
                symbol="F",
                ts=ts,
                open=px - Decimal("0.02"),
                high=px + Decimal("0.05"),
                low=px - Decimal("0.04"),
                close=px + Decimal("0.02"),
                volume=vol,
                vwap=px,
            )
        )
    upserted = await upsert_underlying_bars(api.session, bars, timeframe="5m", source="dxlink")
    await api.session.commit()
    assert upserted == 60

    # 2. Import historical two-sided option chain quotes across those timestamps; verify that
    # `derive_underlying_bars=True` does NOT overwrite our real dxlink volume (`820000`)!
    csv_lines = [
        "occ_symbol,ts,bid,ask,delta,implied_volatility,volume,open_interest,underlying_price"
    ]
    for b in bars:
        bid_c = (Decimal("0.08") + (b.close - Decimal("11.20")) * Decimal("0.03")).quantize(
            Decimal("0.01")
        )
        ask_c = (bid_c + Decimal("0.01")).quantize(Decimal("0.01"))
        csv_lines.append(
            f"F261231C00012000,{b.ts.isoformat()},{bid_c},{ask_c},0.50,0.33,900,4000,{b.close}"
        )
        csv_lines.append(
            f"F261231P00012000,{b.ts.isoformat()},0.08,0.09,-0.48,0.34,750,3500,{b.close}"
        )

    imp_r = await api.client.post(
        "/api/options/backtests/import-quotes",
        json={"format": "csv", "source": "opra_csv", "payload": "\n".join(csv_lines)},
    )
    assert imp_r.status_code == 201, imp_r.text

    loaded = await load_underlying_bars(api.session, ["F"], timeframe="5m")
    assert len(loaded["F"]) == 60
    assert any(b.volume == Decimal("820000") for b in loaded["F"])

    # 3. Wipe the in-memory quote cache (`put_bars("F", "5m", [])`) to simulate a cold restart
    # and verify BOTH the Walk-Forward Tournament AND ML Experiment succeed from PostgreSQL!
    cache.put_bars("F", "5m", [])
    assert cache.get_bars("F", "5m") == []

    tourn_r = await api.client.post(
        "/api/options/backtests/tournament",
        json={
            "underlyings": ["F"],
            "start_date": "2026-12-14",
            "end_date": "2026-12-15",
            "starting_capital": "100",
            "max_premium_per_trade": "15",
            "train_ratio": 0.70,
            "purge_bars": 2,
            "refresh_live_bars": False,
        },
    )
    assert tourn_r.status_code == 200, tourn_r.text
    tourn = tourn_r.json()
    assert tourn["data_quality"] == "qualified_historical_chains"
    assert tourn["is_approximation"] is False
    assert tourn["train_bar_count"] + tourn["oos_bar_count"] >= 50

    exp_r = await api.client.post(
        "/api/options/research/experiments",
        json={
            "name": "Cold Cache DB-Backed RTH Scorer",
            "task_type": "breakout_probability",
            "algorithm": "logistic_regression",
            "underlyings": ["F"],
            "features": ["vwap_distance_pct", "ema_9_20_spread_pct", "atr_pct", "relative_volume"],
            "cv_splits": 3,
            "purge_bars": 2,
            "register_model": True,
            "refresh_live_bars": False,
        },
    )
    assert exp_r.status_code == 201, exp_r.text
    assert exp_r.json()["registered_model_id"] is not None

    # 4. Verify proportional risk-profile coherence diagnostic in max_debit_note
    prof_r = await api.client.put(
        "/api/options/risk-profile",
        json={
            "starting_capital": "2000",
            "max_premium_per_trade": "300",
            "max_loss_per_trade": "5",
        },
    )
    assert prof_r.status_code == 200, prof_r.text
    assert "Coherence Warning:" in prof_r.json()["max_debit_note"]
