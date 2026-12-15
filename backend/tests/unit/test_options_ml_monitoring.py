"""Unit tests for the Options ML Signal Drift (PSI), Brier Calibration & Automatic Rule-Only
Fallback Monitor (`scalper.options.research.monitoring`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.research.ml import (
    AVAILABLE_OPTIONS_FEATURES,
    build_options_feature_dataset,
    train_and_evaluate_options_experiment,
)
from scalper.options.research.monitoring import (
    compute_psi_from_quantiles,
    evaluate_options_model_health,
)


def _make_bars(
    symbol: str,
    *,
    count: int = 90,
    base_px: Decimal = Decimal("100.00"),
    vol_mult: int = 1,
    range_mult: Decimal = Decimal("1.0"),
) -> list[UnderlyingBar]:
    start = datetime(2026, 12, 15, 14, 30, tzinfo=UTC)
    bars: list[UnderlyingBar] = []
    for i in range(count):
        wave = Decimal(str(0.22 * ((i % 9) - 4))) * range_mult
        px = base_px + Decimal(i) * Decimal("0.04") + wave
        spread = Decimal("0.18") * range_mult
        bars.append(
            UnderlyingBar(
                symbol=symbol,
                ts=start + timedelta(minutes=5 * i),
                open=px - Decimal("0.05") * range_mult,
                high=px + spread,
                low=max(Decimal("1.00"), px - spread),
                close=px,
                volume=Decimal(str((120_000 + (i % 6) * 20_000) * vol_mult)),
            )
        )
    return bars


def test_psi_near_zero_on_in_distribution_and_high_on_shifted_distribution() -> None:
    cuts = [-0.84, -0.25, 0.25, 0.84]
    # 20% in each quintile bucket -> PSI ~ 0
    balanced = [-1.5, -0.5, 0.0, 0.5, 1.5] * 30
    assert compute_psi_from_quantiles(balanced, cuts) < 0.01

    # Severe upward regime shift (all values in top bucket) -> PSI >> 0.25
    shifted = [3.5, 4.0, 5.0] * 40
    assert compute_psi_from_quantiles(shifted, cuts) > 0.50


def test_healthy_vs_drifted_and_brier_degraded_triggers_rule_only_fallback() -> None:
    train_bars = _make_bars("SPY", count=95)
    x, y, feats = build_options_feature_dataset(
        {"SPY": train_bars},
        AVAILABLE_OPTIONS_FEATURES,
        task_type="breakout_probability",
        horizon_bars=3,
    )
    trained = train_and_evaluate_options_experiment(
        x,
        y,
        feats,
        algorithm="logistic_regression",
        hyperparameters={"C": 1.0},
        cv_splits=3,
        purge_bars=3,
    )
    assert "reference_quantiles" in trained.artifact_json
    assert "prediction_quantiles" in trained.artifact_json

    # 1. Same regime -> healthy, fallback_to_rules_only is False
    rep_ok = evaluate_options_model_health(
        model_id="00000000-0000-0000-0000-000000000001",
        model_name="SPY Breakout Classifier",
        model_version=1,
        task_type="breakout_probability",
        oos_brier_baseline=float(trained.oos_brier),
        artifact_json=trained.artifact_json,
        bars_by_symbol={"SPY": train_bars},
    )
    assert rep_ok.fallback_to_rules_only is False
    assert rep_ok.status in {"healthy", "warning"}
    assert rep_ok.max_feature_psi <= 0.25

    # 2. Extreme volatility shock (6x ATR range) -> feature PSI breaches 0.25 -> auto-fallback!
    shock_bars = _make_bars("SPY", count=70, range_mult=Decimal("6.5"), vol_mult=8)
    rep_drift = evaluate_options_model_health(
        model_id="00000000-0000-0000-0000-000000000001",
        model_name="SPY Breakout Classifier",
        model_version=1,
        task_type="breakout_probability",
        oos_brier_baseline=float(trained.oos_brier),
        artifact_json=trained.artifact_json,
        bars_by_symbol={"SPY": shock_bars},
    )
    assert rep_drift.fallback_to_rules_only is True
    assert rep_drift.status == "fallback_rules_only"
    assert rep_drift.max_feature_psi > 0.25
    assert len(rep_drift.drifted_features) >= 1
    assert any("feature_drift_high" in r for r in rep_drift.reasons)

    # 3. Poor realized Brier calibration on resolved signal outcomes (confident 0.90 on losses 0)
    bad_outcomes = [(0.90, 0) for _ in range(12)]
    rep_brier = evaluate_options_model_health(
        model_id="00000000-0000-0000-0000-000000000001",
        model_name="SPY Breakout Classifier",
        model_version=1,
        task_type="breakout_probability",
        oos_brier_baseline=0.18,
        artifact_json=trained.artifact_json,
        bars_by_symbol={"SPY": train_bars},
        recent_signal_outcomes=bad_outcomes,
    )
    assert rep_brier.fallback_to_rules_only is True
    assert rep_brier.status == "fallback_rules_only"
    assert rep_brier.realized_brier is not None and rep_brier.realized_brier > 0.70
    assert any("brier_calibration_degraded" in r for r in rep_brier.reasons)

    # 4. Backward compatibility: legacy v2 artifact without reference_quantiles + insufficient data
    legacy_artifact = {
        k: v
        for k, v in trained.artifact_json.items()
        if k not in {"reference_quantiles", "prediction_quantiles"}
    }
    rep_legacy = evaluate_options_model_health(
        model_id="00000000-0000-0000-0000-000000000002",
        model_name="Legacy v2 Model",
        model_version=1,
        task_type="breakout_probability",
        oos_brier_baseline=float(trained.oos_brier),
        artifact_json=legacy_artifact,
        bars_by_symbol={"SPY": train_bars[:10]},
    )
    assert rep_legacy.status == "insufficient_data"
    assert rep_legacy.fallback_to_rules_only is False


def test_persistent_dxlink_streamer_bounds_merged_option_subscriptions() -> None:
    from scalper.options.brokers.tastytrade.dxlink import PersistentDxlinkStreamer
    from scalper.options.marketdata.quotes import OptionsQuoteCache

    async def _noop_tok() -> None:
        return None

    streamer = PersistentDxlinkStreamer(_noop_tok, OptionsQuoteCache())
    big_map = {f".SPY261231C{500 + i}": f"SPY   261231C{500 + i:05d}000" for i in range(720)}
    streamer.set_subscriptions(option_streamer_to_occ=big_map, merge_options=True)
    assert streamer.subscribed_options_count == 640


def test_multi_symbol_balanced_window_prevents_alphabetical_tail_psi_spike() -> None:
    # SOFI (~$14, higher % ATR) + XLF (~$50, lower % ATR), >180 combined samples
    bars_map: dict[str, Sequence[UnderlyingBar]] = {
        "F": _make_bars("F", count=130, base_px=Decimal("11.00")),
        "SOFI": _make_bars("SOFI", count=130, base_px=Decimal("15.00"), range_mult=Decimal("1.8")),
        "SPY": _make_bars("SPY", count=130, base_px=Decimal("590.00")),
        "XLF": _make_bars("XLF", count=130, base_px=Decimal("50.00"), range_mult=Decimal("0.5")),
    }
    x, y, feats = build_options_feature_dataset(
        bars_map,
        AVAILABLE_OPTIONS_FEATURES,
        task_type="breakout_probability",
        horizon_bars=3,
    )
    trained = train_and_evaluate_options_experiment(
        x,
        y,
        feats,
        algorithm="xgboost",
        hyperparameters={"n_estimators": 25},
        cv_splits=3,
        purge_bars=3,
    )
    rep = evaluate_options_model_health(
        model_id="00000000-0000-0000-0000-000000000099",
        model_name="Multi-Symbol Scorer",
        model_version=1,
        task_type="breakout_probability",
        oos_brier_baseline=float(trained.oos_brier),
        artifact_json=trained.artifact_json,
        bars_by_symbol=bars_map,
        max_window_samples=180,
    )
    assert rep.fallback_to_rules_only is False
    assert rep.status in {"healthy", "warning"}
    assert "intraday_minute_norm" not in rep.drifted_features
