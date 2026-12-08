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
