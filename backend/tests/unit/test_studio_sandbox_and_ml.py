"""Unit tests for AI Trading Studio security sandbox, visual DAG compiler,
anti-leakage causal feature studio, 5-algorithm pure-JSON ML engine, HPO, and PSI drift.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pytest

from scalper.marketdata.models import Candle, CandleSource
from scalper.studio.algorithms import (
    SUPPORTED_MODEL_TYPES,
    deserialize_studio_artifact,
    fit_studio_estimator,
    serialize_studio_artifact,
)
from scalper.studio.evaluation import (
    evaluate_classification_fold,
    evaluate_regression_fold,
    evaluate_walk_forward,
)
from scalper.studio.feature_engineering import (
    DEFAULT_STUDIO_FEATURES,
    build_studio_feature_matrix,
    summarize_feature_matrix,
    verify_no_future_leakage,
)
from scalper.studio.hpo import run_chronological_hpo
from scalper.studio.monitoring import compute_psi_from_quintiles
from scalper.studio.sandbox import (
    execute_sandboxed_strategy,
    run_sandboxed_unit_tests,
    verify_python_ast,
)
from scalper.studio.visual_strategy import (
    build_causal_bar_dicts,
    compile_visual_graph_to_python,
    default_visual_graph,
    evaluate_visual_graph_signals,
    simulate_signals_backtest,
    validate_visual_graph,
)


def _synthetic_candles(n: int = 160, symbol: str = "BTC/USD") -> list[Candle]:
    base = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    out: list[Candle] = []
    px = 68000.0
    for i in range(n):
        wave = 45.0 * float(np.sin(i / 6.0)) + (0.8 * (i % 7 - 3))
        px = max(1000.0, px + wave * 0.25)
        op = Decimal(f"{px:.2f}")
        cl = Decimal(f"{px + (8.0 if i % 2 == 0 else -6.0):.2f}")
        hi = max(op, cl) + Decimal("14.50")
        lo = min(op, cl) - Decimal("12.25")
        vol = Decimal(f"{18.0 + (i % 9) * 2.5:.2f}")
        out.append(
            Candle(
                symbol=symbol,
                interval="1m",
                open_time=base + timedelta(minutes=i),
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=vol,
                source=CandleSource.REST,
            )
        )
    return out


async def test_python_sandbox_blocks_forbidden_imports_dunders_and_builtins() -> None:
    for malicious in (
        "import os\ndef on_bar(b, h, s, p): return {'action': 'hold'}",
        "import subprocess\ndef on_bar(b, h, s, p): return {'action': 'hold'}",
        "from socket import socket\ndef on_bar(b, h, s, p): return {'action': 'hold'}",
        "def on_bar(b, h, s, p):\n    open('/etc/passwd')\n    return {'action': 'hold'}",
        (
            "def on_bar(b, h, s, p):\n"
            "    x = ().__class__.__bases__[0].__subclasses__()\n"
            "    return {'action': 'hold'}"
        ),
        "def on_bar(b, h, s, p):\n    eval('1+1')\n    return {'action': 'hold'}",
    ):
        rep = verify_python_ast(malicious, mode="strategy")
        assert rep.valid is False
        assert len(rep.errors) >= 1

    # Valid strategy + custom unit test runs in isolated subprocess without parent env secrets
    valid_code = """
import math

def on_bar(bar, history, state, params):
    if state.get("has_position") and state.get("bars_held", 0) >= 5:
        return {"action": "exit", "reason": "max_hold"}
    if bar["ema_fast"] > bar["ema_slow"] and math.isfinite(bar["rsi"]):
        return {
            "action": "enter_long",
            "reason": "ema_cross",
            "stop_loss_pct": 0.25,
            "take_profit_pct": 0.45,
        }
    return {"action": "hold", "reason": "flat"}

def test_math_entry():
    sample = {"ema_fast": 105.0, "ema_slow": 100.0, "rsi": 55.0}
    out = on_bar(sample, [], {"has_position": False}, {})
    assert out["action"] == "enter_long"
"""
    res = await run_sandboxed_unit_tests(valid_code)
    assert res["ok"] is True
    assert res["passed"] is True
    test_names = {t["name"] for t in res["tests"]}
    assert {
        "contract_valid_signal_schema",
        "contract_deterministic_execution",
        "test_math_entry",
    }.issubset(test_names)

    # Infinite loop is terminated by isolated worker timeout
    hang_code = """
def on_bar(bar, history, state, params):
    while True:
        pass
"""
    hang_res = await run_sandboxed_unit_tests(hang_code, timeout_s=1.0)
    assert hang_res["ok"] is False
    assert "timed out" in str(hang_res.get("error", "")).lower()


async def test_visual_strategy_dag_validator_cycle_detection_and_backtest() -> None:
    candles = _synthetic_candles(90)
    dag = default_visual_graph("BTC/USD")
    rep = validate_visual_graph(dag)
    assert rep.valid is True
    assert len(rep.topological_order) == len(dag["nodes"])

    # Inject a cycle and confirm rejection
    cyclic = {
        "nodes": list(dag["nodes"]),
        "edges": [*dag["edges"], {"source": "entry_1", "target": "ind_ema_fast"}],
    }
    cyc_rep = validate_visual_graph(cyclic)
    assert cyc_rep.valid is False
    assert any("cycle" in e.lower() for e in cyc_rep.errors)

    # Compiled Python passes AST & runs in sandbox
    py = compile_visual_graph_to_python(dag)
    assert verify_python_ast(py, mode="strategy").valid is True
    bars = build_causal_bar_dicts(candles)
    sb_out = await execute_sandboxed_strategy(py, bars)
    assert sb_out["ok"] is True
    assert len(sb_out["signals"]) == len(candles)

    # Causal DAG evaluation & net-of-cost backtest simulation
    signals, risk_cfg = evaluate_visual_graph_signals(dag, candles)
    bt = simulate_signals_backtest(
        candles,
        signals,
        default_sl_pct=Decimal(str(risk_cfg["stop_loss_pct"])),
        default_tp_pct=Decimal(str(risk_cfg["take_profit_pct"])),
    )
    assert bt["hypothetical"] is True
    assert "net_pnl" in bt["metrics"]
    assert "total_fees_quote" in bt["metrics"]


async def test_causal_feature_studio_zero_future_leakage_and_custom_transform() -> None:
    candles = _synthetic_candles(110)
    custom_tf = [
        {
            "name": "close_z_10",
            "code": (
                "def compute_feature(bar, history):\n"
                "    arr = [h['close'] for h in history[-10:]]\n"
                "    m = sum(arr) / len(arr)\n"
                "    return (bar['close'] - m) / m * 100.0 if m > 0 else 0.0\n"
            ),
        }
    ]
    leak = await verify_no_future_leakage(
        candles,
        symbol="BTC/USD",
        builtin_features=[
            *DEFAULT_STUDIO_FEATURES[:8],
            "parkinson_vol_20",
            "kaufman_efficiency_15",
        ],
        custom_transforms=custom_tf,
    )
    assert leak["passed"] is True
    assert leak["max_abs_delta"] == 0.0

    X, f_names, idxs, _ = await build_studio_feature_matrix(
        candles,
        symbol="BTC/USD",
        builtin_features=["ema_spread_pct", "rsi_14", "bollinger_pct_b_20", "macd_hist_pct"],
        custom_transforms=custom_tf,
    )
    assert X.shape[1] == 5
    assert "close_z_10" in f_names
    summary = summarize_feature_matrix(
        X, f_names, [candles[i].close_time.isoformat() for i in idxs]
    )
    assert len(summary["distributions"]) == 5
    assert len(summary["correlations"]) == 5


@pytest.mark.parametrize("model_type", list(SUPPORTED_MODEL_TYPES))
def test_all_five_algorithms_pure_json_roundtrip_classification_and_regression(
    model_type: str,
) -> None:
    rng = np.random.default_rng(42)
    X_tr = rng.normal(size=(90, 6))
    X_va = rng.normal(size=(35, 6))
    X_te = rng.normal(size=(30, 6))
    signal = X_tr[:, 0] * 0.9 - X_tr[:, 1] * 0.6
    y_tr_clf = (signal + rng.normal(scale=0.5, size=90) > 0).astype(np.int64)
    y_va_clf = ((X_va[:, 0] * 0.9 - X_va[:, 1] * 0.6) > 0).astype(np.int64)
    y_te_clf = ((X_te[:, 0] * 0.9 - X_te[:, 1] * 0.6) > 0).astype(np.int64)
    f_names = [f"f_{i}" for i in range(6)]

    # 1. Classification + SHA-256 pure-JSON bundle round-trip
    art, imp, _ = fit_studio_estimator(
        model_type=model_type,
        task_type="classification",
        X_train=X_tr,
        y_train=y_tr_clf,
        X_val=X_va,
        y_val=y_va_clf,
        feature_names=f_names,
        feature_hash="hash123",
    )
    assert set(imp.keys()) == set(f_names)
    raw_bytes, sha = serialize_studio_artifact(
        name="unit_test_model",
        version=1,
        model_type=model_type,
        task_type="classification",
        feature_names=f_names,
        feature_hash="hash123",
        calibrator=art.calibrator,
        payload=art.payload,
    )
    reloaded = deserialize_studio_artifact(raw_bytes, expected_sha256=sha)
    preds_before = art.predict(X_te)
    preds_after = reloaded.predict(X_te)
    assert np.allclose(preds_before, preds_after, atol=1e-6)
    assert np.all((preds_after >= 0.0) & (preds_after <= 1.0))

    clf_eval = evaluate_classification_fold(y_te_clf, preds_after, vol_column=np.abs(X_te[:, 2]))
    assert "confusion_matrix" in clf_eval
    assert len(clf_eval["error_analysis"]) >= 2

    # 2. Regression
    y_tr_reg = signal * 12.0
    y_va_reg = (X_va[:, 0] * 0.9 - X_va[:, 1] * 0.6) * 12.0
    y_te_reg = (X_te[:, 0] * 0.9 - X_te[:, 1] * 0.6) * 12.0
    reg_art, _, _ = fit_studio_estimator(
        model_type=model_type,
        task_type="regression",
        X_train=X_tr,
        y_train=y_tr_reg,
        X_val=X_va,
        y_val=y_va_reg,
        feature_names=f_names,
        feature_hash="hash123",
    )
    reg_preds = reg_art.predict(X_te)
    reg_eval = evaluate_regression_fold(y_te_reg, reg_preds)
    assert reg_eval["rmse"] >= 0.0


def test_chronological_hpo_walk_forward_and_psi_drift() -> None:
    rng = np.random.default_rng(7)
    X_tr = rng.normal(size=(80, 5))
    X_va = rng.normal(size=(30, 5))
    y_tr = (X_tr[:, 0] - 0.5 * X_tr[:, 1] > 0).astype(np.int64)
    y_va = (X_va[:, 0] - 0.5 * X_va[:, 1] > 0).astype(np.int64)
    f_names = [f"feat_{i}" for i in range(5)]

    best_art, _, best_hp, trials = run_chronological_hpo(
        model_type="logreg",
        task_type="classification",
        X_train=X_tr,
        y_train=y_tr,
        X_val=X_va,
        y_val=y_va,
        feature_names=f_names,
        feature_hash="hpo_hash",
        n_trials=4,
    )
    assert len(trials) == 4
    assert "best_trial_objective" in best_hp
    assert len(best_art.predict(X_va)) == 30

    wf = evaluate_walk_forward(
        model_type="logreg",
        task_type="classification",
        X_dev=np.vstack([X_tr, X_va]),
        y_dev=np.concatenate([y_tr, y_va]),
        feature_names=f_names,
        feature_hash="hpo_hash",
        hyperparams={"C": 1.0},
        n_splits=3,
    )
    assert wf["enabled"] is True
    assert len(wf["folds"]) >= 2

    # PSI drift: identical distribution -> ~0.0; shifted distribution -> > 0.25
    base_col = rng.normal(loc=0.0, scale=1.0, size=500)
    quintiles = np.percentile(base_col, [0, 20, 40, 60, 80, 100]).tolist()
    psi_same = compute_psi_from_quintiles(base_col, quintiles)
    psi_shifted = compute_psi_from_quintiles(base_col + 2.5, quintiles)
    assert psi_same < 0.02
    assert psi_shifted > 0.25


@pytest.mark.asyncio
async def test_scheduled_studio_monitoring_cadence_and_edge_triggered_alerts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from datetime import UTC, datetime, timedelta
    from typing import Any

    from scalper.db.models import StudioDeployment, StudioMonitoringAlertConfig
    from scalper.domain.enums import DeploymentStatus, TradingMode
    from scalper.studio import monitoring as mon_mod

    user_id = uuid.uuid4()
    dep_id = uuid.uuid4()
    t0 = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)

    dep = StudioDeployment(
        id=dep_id,
        user_id=user_id,
        registered_model_id=uuid.uuid4(),
        name="ETH Paper Soak",
        exchange="coinbase",
        symbol="ETH/USD",
        mode=TradingMode.PAPER,
        status=DeploymentStatus.ACTIVE,
        inference_frequency="1m",
        capital_allocation_quote=Decimal("1000"),
    )
    cfg = StudioMonitoringAlertConfig(
        id=uuid.uuid4(),
        user_id=user_id,
        deployment_id=dep_id,
        active_breaches=[],
        last_evaluated_at=None,
    )

    class _FakeScalarResult:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        def scalars(self) -> list[Any]:
            return self._items

    class _FakeSession:
        def __init__(self) -> None:
            self.added: list[Any] = []
            self.call_idx = 0

        async def execute(self, _stmt: Any) -> _FakeScalarResult:
            self.call_idx += 1
            if self.call_idx % 2 == 1:
                return _FakeScalarResult([dep])
            return _FakeScalarResult([cfg])

        def add(self, obj: Any) -> None:
            self.added.append(obj)

    dispatched_events: list[Any] = []

    class _FakeNotifier:
        async def notify_user(self, _db: Any, *, user_id: Any, event: Any) -> dict[str, bool]:
            _ = user_id
            dispatched_events.append(event)
            return {"email": True, "webhook": False}

    next_breaches: list[dict[str, Any]] = [
        {
            "code": "feature_drift_exceeded",
            "severity": "high",
            "message": "Max feature PSI (0.420) exceeded threshold (0.250).",
        }
    ]
    next_auto_suspended = False

    async def _fake_eval(
        _db: Any, *, user_id: Any, deployment_id: Any, now: datetime | None = None
    ) -> dict[str, Any]:
        _ = (user_id, deployment_id)
        cfg.active_breaches = list(next_breaches)
        cfg.last_evaluated_at = now
        return {
            "drift": {"max_feature_psi": 0.42, "prediction_psi": 0.11},
            "telemetry": {"mean_confidence": 0.34},
            "alerts": {
                "active_breaches": list(next_breaches),
                "auto_suspended": next_auto_suspended,
            },
        }

    monkeypatch.setattr(mon_mod, "evaluate_deployment_monitoring", _fake_eval)
    fake_db = _FakeSession()
    notifier = _FakeNotifier()

    # 1. First evaluation: newly entered breach -> dispatches 1 alert
    s1 = await mon_mod.run_scheduled_studio_monitoring(
        fake_db,  # type: ignore[arg-type]
        min_interval_s=900,
        now=t0,
        notifier=notifier,  # type: ignore[arg-type]
    )
    assert s1.evaluated == 1
    assert s1.breached_deployments == 1
    assert s1.alerts_dispatched == 1
    assert len(dispatched_events) == 1
    assert dispatched_events[0].severity == "warning"

    # 2. 5 minutes later (< 900s): throttled / skipped
    s2 = await mon_mod.run_scheduled_studio_monitoring(
        fake_db,  # type: ignore[arg-type]
        min_interval_s=900,
        now=t0 + timedelta(minutes=5),
        notifier=notifier,  # type: ignore[arg-type]
    )
    assert s2.evaluated == 0
    assert s2.skipped_recent == 1
    assert len(dispatched_events) == 1

    # 3. 16 minutes later (>= 900s) with SAME breach active -> no duplicate spam
    s3 = await mon_mod.run_scheduled_studio_monitoring(
        fake_db,  # type: ignore[arg-type]
        min_interval_s=900,
        now=t0 + timedelta(minutes=16),
        notifier=notifier,  # type: ignore[arg-type]
    )
    assert s3.evaluated == 1
    assert s3.breached_deployments == 1
    assert s3.alerts_dispatched == 0
    assert len(dispatched_events) == 1

    # 4. 32 minutes later with auto_suspended=True -> dispatches critical suspension alert
    next_auto_suspended = True
    s4 = await mon_mod.run_scheduled_studio_monitoring(
        fake_db,  # type: ignore[arg-type]
        min_interval_s=900,
        now=t0 + timedelta(minutes=32),
        notifier=notifier,  # type: ignore[arg-type]
    )
    assert s4.evaluated == 1
    assert s4.auto_suspended == 1
    assert s4.alerts_dispatched == 1
    assert len(dispatched_events) == 2
    assert dispatched_events[1].severity == "critical"


@pytest.mark.asyncio
async def test_online_studio_31_feature_extractor_zero_skew_and_runner_adapter() -> None:
    from scalper.execution.base_runner import _StudioPredictorAdapter
    from scalper.studio.feature_engineering import (
        FEATURE_CATALOG,
        OnlineStudioFeatureExtractor,
    )

    all_33 = [item["name"] for item in FEATURE_CATALOG]
    assert "atr_zscore_30" in all_33
    assert "range_to_atr_ratio" in all_33
    candles = _synthetic_candles(140, symbol="ETH/USD")

    X_batch, f_names, bar_idxs, f_hash = await build_studio_feature_matrix(
        candles,
        symbol="ETH/USD",
        builtin_features=all_33,
    )
    assert len(f_names) == 33
    assert X_batch.shape[1] == 33

    rng = np.random.default_rng(19)
    y_dummy = rng.integers(0, 2, size=len(X_batch)).astype(np.int64)
    art, _, _ = fit_studio_estimator(
        model_type="random_forest",
        task_type="classification",
        X_train=X_batch[:60],
        y_train=y_dummy[:60],
        X_val=X_batch[60:],
        y_val=y_dummy[60:],
        feature_names=f_names,
        feature_hash=f_hash,
    )
    batch_probs = art.predict(X_batch)

    online_ext = OnlineStudioFeatureExtractor(symbol="ETH/USD")
    adapter = _StudioPredictorAdapter(
        art,
        name="eth_31f_rf",
        version=3,
        model_version_id=None,
        extractor=online_ext,
    )

    pos_by_bar = {b_idx: pos for pos, b_idx in enumerate(bar_idxs)}
    checked = 0
    for idx, c in enumerate(candles):
        vec19 = online_ext.step(c)
        if idx in pos_by_bar:
            assert vec19 is not None
            assert online_ext.last_feature_map is not None
            pos = pos_by_bar[idx]
            online_row = np.asarray(
                [online_ext.last_feature_map[name] for name in f_names], dtype=np.float64
            )
            assert np.max(np.abs(online_row - X_batch[pos])) < 1e-12
            online_p = float(adapter.predict_proba(vec19))
            assert abs(online_p - float(batch_probs[pos])) < 1e-6
            checked += 1
    assert checked == len(bar_idxs)


def test_optimize_validation_probability_threshold_recovers_low_base_rate_alpha() -> None:
    from scalper.studio.evaluation import (
        evaluate_oos_trading_economics,
        optimize_validation_probability_threshold,
    )

    # Build a 220-bar series where every 12th bar has a clean +0.8% spike (model assigns p=0.41)
    # and all other bars drift down -0.4% (model assigns p=0.19). Static 0.55 executes 0 trades.
    base = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    candles: list[Candle] = []
    px = 2000.0
    spike_starts = {i for i in range(10, 200, 12)}
    for i in range(220):
        op = Decimal(f"{px:.2f}")
        if (i - 1) in spike_starts:
            cl = Decimal(f"{px * 1.009:.2f}")
            hi = cl + Decimal("2.00")
            lo = op - Decimal("0.50")
        else:
            cl = Decimal(f"{px * 0.9985:.2f}")
            hi = op + Decimal("0.50")
            lo = cl - Decimal("4.00")
        px = float(cl)
        candles.append(
            Candle(
                symbol="ETH/USD",
                interval="5m",
                open_time=base + timedelta(minutes=5 * i),
                open=op,
                high=hi,
                low=lo,
                close=cl,
                volume=Decimal("50.0"),
                source=CandleSource.REST,
            )
        )

    val_bars = list(range(5, 115))
    test_bars = list(range(120, 210))
    val_preds = np.asarray(
        [0.41 if b in spike_starts else 0.19 for b in val_bars], dtype=np.float64
    )
    test_preds = np.asarray(
        [0.41 if b in spike_starts else 0.19 for b in test_bars], dtype=np.float64
    )

    static_oos = evaluate_oos_trading_economics(
        candles=candles,
        test_bar_indices=test_bars,
        predictions=test_preds,
        task_type="classification",
        threshold=0.55,
        horizon_bars=4,
        take_profit_pct=Decimal("0.55"),
        stop_loss_pct=Decimal("0.35"),
        fee_rate=Decimal("0.0005"),
        slippage_bps=Decimal("2"),
    )
    assert static_oos["trade_count"] == 0

    opt_thr, rep = optimize_validation_probability_threshold(
        candles=candles,
        val_bar_indices=val_bars,
        val_predictions=val_preds,
        horizon_bars=4,
        take_profit_pct=Decimal("0.55"),
        stop_loss_pct=Decimal("0.35"),
        fee_rate=Decimal("0.0005"),
        slippage_bps=Decimal("2"),
        fallback_threshold=0.55,
    )
    assert rep["enabled"] is True
    assert rep["test_fold_touched"] is False
    assert 0.25 < opt_thr <= 0.42
    assert rep["val_net_pnl_after_costs"] > 0

    calibrated_oos = evaluate_oos_trading_economics(
        candles=candles,
        test_bar_indices=test_bars,
        predictions=test_preds,
        task_type="classification",
        threshold=opt_thr,
        horizon_bars=4,
        take_profit_pct=Decimal("0.55"),
        stop_loss_pct=Decimal("0.35"),
        fee_rate=Decimal("0.0005"),
        slippage_bps=Decimal("2"),
    )
    assert calibrated_oos["trade_count"] >= 5
    assert Decimal(calibrated_oos["net_pnl_after_costs"]) > Decimal("0")


@pytest.mark.asyncio
async def test_resolve_model_candle_interval_and_monitoring_floor() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from scalper.studio.deployments import (
        _default_monitoring_confidence_floor,
        _resolve_model_candle_interval,
    )

    fake_db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(candle_interval="5m")))
    model_with_ds = SimpleNamespace(
        dataset_id="00000000-0000-0000-0000-000000000001",
        dataset_version_label="btc_5m_60d_multiregime:v2",
        training_params={"hyperparams": {"monitoring_baseline": {"val_confidence_mean": 0.24}}},
    )
    assert await _resolve_model_candle_interval(fake_db, model_with_ds) == "5m"  # type: ignore[arg-type]
    assert _default_monitoring_confidence_floor(model_with_ds) == Decimal("0.168")  # type: ignore[arg-type]

    fake_db_none = SimpleNamespace(get=AsyncMock(return_value=None))
    model_label_only = SimpleNamespace(
        dataset_id=None,
        dataset_version_label="sol_5m_60d_multiregime:v1",
        training_params={},
    )
    assert await _resolve_model_candle_interval(fake_db_none, model_label_only) == "5m"  # type: ignore[arg-type]
    assert _default_monitoring_confidence_floor(model_label_only) == Decimal("0.20")  # type: ignore[arg-type]


def test_agent_orchestrator_validates_provider_model_compatibility() -> None:
    from unittest.mock import MagicMock

    from scalper.agents.orchestrator import AgentOrchestrator

    orch = AgentOrchestrator(MagicMock(), MagicMock())
    orch._validate_provider_model_compatibility("openai", "gpt-4.1-mini")
    orch._validate_provider_model_compatibility("gemini", "gemini-2.5-flash")

    with pytest.raises(ValueError, match="OpenAI model"):
        orch._validate_provider_model_compatibility("gemini", "gpt-4.1-mini")
    with pytest.raises(ValueError, match="Google Gemini model"):
        orch._validate_provider_model_compatibility("openai", "gemini-2.5-flash")


@pytest.mark.asyncio
async def test_base_runner_scopes_global_btc_meta_model_to_btc_symbols(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uuid
    from unittest.mock import AsyncMock, MagicMock

    import scalper.execution.base_runner as br_mod
    from scalper.instruments.registry import get_instrument_registry
    from scalper.marketdata.health import FeedHealth
    from scalper.marketdata.orderbook import OrderBook
    from scalper.paper.runner import PaperBotRunner

    fake_loaded = MagicMock(name="btc_meta_predictor")
    load_mock = AsyncMock(return_value=(MagicMock(), fake_loaded))
    monkeypatch.setattr(br_mod, "load_active_model", load_mock)

    reg = get_instrument_registry()
    gold_inst = reg.get_by_symbol("XAU/USD", exchange="mt5")
    btc_inst = reg.get_by_symbol("BTC/USD", exchange="coinbase")
    assert gold_inst is not None and btc_inst is not None

    gold_runner = PaperBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        symbol="XAU/USD",
        rules=gold_inst.to_product_rules(),
        book=OrderBook("XAU/USD"),
        health=FeedHealth("XAU/USD"),
        exchange="mt5",
    )
    await gold_runner._refresh_predictor(AsyncMock())
    assert gold_runner._predictor is None
    assert load_mock.await_count == 0

    btc_runner = PaperBotRunner(
        bot_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        symbol="BTC/USD",
        rules=btc_inst.to_product_rules(),
        book=OrderBook("BTC/USD"),
        health=FeedHealth("BTC/USD"),
        exchange="coinbase",
    )
    await btc_runner._refresh_predictor(AsyncMock())
    assert btc_runner._predictor is fake_loaded
    assert load_mock.await_count == 1
