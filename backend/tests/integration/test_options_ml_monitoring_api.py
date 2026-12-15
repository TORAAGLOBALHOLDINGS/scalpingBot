"""End-to-end integration test for Options ML Drift, Brier Calibration & Automatic Rule-Only
Fallback across `GET /api/options/research/monitoring` and `run_options_engine_cycle`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from scalper.core.config import get_settings
from scalper.db.models.identity import User
from scalper.options.domain.enums import OptionsStrategyKind
from scalper.options.engine.runtime import run_options_engine_cycle
from scalper.options.marketdata.quotes import (
    OptionsQuoteCache,
    UnderlyingBar,
    get_options_quote_cache,
)
from scalper.options.persistence.models import (
    OptionsMlModel,
    OptionsSignal,
    OptionsStrategy,
    OptionsStrategyVersion,
)
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


def _seed_trend_continuation_bars(
    cache: OptionsQuoteCache,
    symbol: str,
    *,
    atr_shock: Decimal = Decimal("1.0"),
) -> datetime:
    """Seed 75 5m RTH bars ending with a strong bullish Trend Continuation breakout on `symbol`."""
    # 2026-12-15 14:35 UTC = 09:35 ET (Regular Trading Hours open)
    base_ts = datetime(2026, 12, 15, 14, 35, tzinfo=UTC)
    bars: list[UnderlyingBar] = []
    for i in range(75):
        ts = base_ts + timedelta(minutes=5 * i)
        # Keep inside RTH (wrap across two RTH days so timestamps are all during RTH)
        if i >= 45:
            ts = datetime(2026, 12, 16, 14, 35, tzinfo=UTC) + timedelta(minutes=5 * (i - 45))
        slope = Decimal(i) * Decimal("0.04")
        px = Decimal("11.00") + slope
        rng = Decimal("0.05") * atr_shock
        vol = Decimal("250000") if i < 72 else Decimal("750000")
        bars.append(
            UnderlyingBar(
                symbol=symbol,
                ts=ts,
                open=px - Decimal("0.03") * atr_shock,
                high=px + rng,
                low=max(Decimal("1.00"), px - rng),
                close=px + Decimal("0.02") * atr_shock,
                volume=vol,
            )
        )
    cache.put_bars(symbol, "5m", bars)
    cache.upsert_underlying_quote(
        symbol,
        bid=bars[-1].close - Decimal("0.01"),
        ask=bars[-1].close + Decimal("0.01"),
        last=bars[-1].close,
        prev_close=bars[0].close,
        day_volume=Decimal("18000000"),
        ts=bars[-1].ts,
        source="test",
    )
    return bars[-1].ts


async def test_ml_drift_monitoring_api_and_options_engine_rule_only_fallback(
    api: ApiHarness,
) -> None:
    await api.signup_verified("ml-monitor@example.com")
    cache = get_options_quote_cache()
    latest_ts = _seed_trend_continuation_bars(cache, "F", atr_shock=Decimal("1.0"))

    # 1. Train & register an Options ML model on normal-regime 5m bars
    exp_r = await api.client.post(
        "/api/options/research/experiments",
        json={
            "name": "F Trend Scorer",
            "task_type": "breakout_probability",
            "algorithm": "logistic_regression",
            "underlyings": ["F"],
            "features": ["vwap_distance_pct", "ema_9_20_spread_pct", "atr_pct", "relative_volume"],
            "cv_splits": 3,
            "purge_bars": 3,
            "register_model": True,
            "refresh_live_bars": False,
        },
    )
    assert exp_r.status_code == 201, exp_r.text
    model_id = exp_r.json()["registered_model_id"]
    assert model_id is not None

    # 2. Deploy model to PAPER trading
    dep_r = await api.client.post(
        f"/api/options/research/models/{model_id}/deploy",
        json={"target_environment": "paper", "approval_note": "Deploy for drift test"},
    )
    assert dep_r.status_code == 201, dep_r.text

    # 3. `GET /api/options/research/monitoring` reports healthy / non-fallback in-distribution
    mon_ok = await api.client.get("/api/options/research/monitoring")
    assert mon_ok.status_code == 200, mon_ok.text
    rep_ok = mon_ok.json()[0]
    assert rep_ok["model_id"] == model_id
    assert rep_ok["active"] is True
    assert rep_ok["fallback_to_rules_only"] is False

    # 4. Inject severe regime drift (8x ATR volatility shock) AND force model intercept deeply
    # negative (-12.0) so an unmonitored ML model WOULD veto every bullish signal (`ml_score ~ 0`),
    # proving automatic rule-only fallback prevents the drifted model from vetoing valid signals!
    model_row = await api.session.get(OptionsMlModel, model_id)
    assert model_row is not None
    art = dict(model_row.artifact_json)
    art["linear_intercept"] = -12.0
    model_row.artifact_json = art
    await api.session.commit()

    shock_ts = _seed_trend_continuation_bars(cache, "F", atr_shock=Decimal("8.5"))

    mon_drift = await api.client.get("/api/options/research/monitoring")
    assert mon_drift.status_code == 200, mon_drift.text
    rep_drift = mon_drift.json()[0]
    assert rep_drift["fallback_to_rules_only"] is True
    assert rep_drift["status"] == "fallback_rules_only"
    assert rep_drift["max_feature_psi"] > 0.25
    assert "atr_pct" in rep_drift["drifted_features"]

    # 5. Enable a PAPER Trend Continuation strategy on F and run one `options-engine` cycle:
    # verify the signal is NOT `ml_vetoed` and records `ml_status == "fallback_rules_only"`!
    user = (
        await api.session.execute(select(User).where(User.email == "ml-monitor@example.com"))
    ).scalar_one()
    strat = OptionsStrategy(
        user_id=user.id,
        name="Auto Fallback Trend F",
        strategy_kind=OptionsStrategyKind.TREND_CONTINUATION,
        description="Test rule-only fallback",
        timeframe="5m",
        enabled_paper=True,
        enabled_live=False,
        is_experimental=False,
        active_version=1,
        underlyings=["F"],
        risk_overrides={"min_ml_score": 0.60},
    )
    api.session.add(strat)
    await api.session.flush()
    api.session.add(
        OptionsStrategyVersion(
            user_id=user.id,
            strategy_id=strat.id,
            version=1,
            parameters={"min_relative_volume": 1.0, "min_roc_pct": 0.05},
            entry_rules={},
            exit_rules={"profit_target_pct": 25, "stop_threshold_pct": 30, "max_hold_minutes": 90},
            backtest_config={},
        )
    )
    await api.session.commit()

    stats = await run_options_engine_cycle(
        api.session,
        get_settings(),
        cache,
        refresh_live_quotes=False,
        reconcile_brokers=False,
        now=shock_ts if shock_ts else latest_ts,
    )
    assert stats["signals"] >= 1
    assert stats["ml_vetoed"] == 0
    assert stats.get("ml_fallbacks", 0) >= 1

    sig = (
        (
            await api.session.execute(
                select(OptionsSignal)
                .where(OptionsSignal.strategy_id == strat.id)
                .order_by(OptionsSignal.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    assert sig is not None
    assert Decimal("0") <= sig.signal_quality <= Decimal("1")
    assert sig.rationale["ml_status"] == "fallback_rules_only"
    assert len(sig.rationale["ml_fallback_reasons"]) >= 1

    diag_r = await api.client.get("/api/options/signals/diagnostics")
    assert diag_r.status_code == 200, diag_r.text
    diag = diag_r.json()
    assert diag["evaluated_signals"] >= 1
    assert diag["ml_statuses"]["fallback_rules_only"] >= 1
    assert diag["by_underlying"]["F"]["chain_unavailable"] >= 1
