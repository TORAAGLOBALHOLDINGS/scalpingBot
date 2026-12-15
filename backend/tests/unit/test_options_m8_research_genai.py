"""Unit & AST boundary tests for Options M8 AI/ML Research & Grounded Read-Only GenAI (§10):
1. AST check proving ZERO modules in ``scalper.options.research`` import ``scalper.options.oms``,
   ``scalper.options.paper``, or ``scalper.options.brokers`` (no path to order submission!).
2. Purged walk-forward time-series CV enforces ``max(train_idx) + purge_bars <= min(val_idx)``
   and trains Logistic Regression, Random Forest, XGBoost, and LightGBM cleanly.
3. Grounded GenAI synthesizes factual reports with ``order_authority == NONE``."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from scalper.options.domain.enums import OptionsAccountType
from scalper.options.marketdata.quotes import UnderlyingBar
from scalper.options.persistence.models import OptionsRiskProfile
from scalper.options.research.genai import (
    ORDER_AUTHORITY_DECLARATION,
    generate_grounded_options_insight,
)
from scalper.options.research.ml import (
    AVAILABLE_OPTIONS_FEATURES,
    build_options_feature_dataset,
    purged_walk_forward_splits,
    train_and_evaluate_options_experiment,
)

RESEARCH_DIR = Path(__file__).resolve().parents[2] / "src" / "scalper" / "options" / "research"
FORBIDDEN_RESEARCH_IMPORTS = (
    "scalper.options.oms",
    "scalper.options.paper",
    "scalper.options.brokers",
    "scalper.execution",
)


def test_research_and_genai_have_zero_import_path_to_order_submission() -> None:
    py_files = sorted(RESEARCH_DIR.rglob("*.py"))
    assert len(py_files) >= 3
    offenders: list[str] = []
    for fpath in py_files:
        tree = ast.parse(fpath.read_text(encoding="utf-8"), filename=str(fpath))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(FORBIDDEN_RESEARCH_IMPORTS):
                        offenders.append(f"{fpath.name}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(FORBIDDEN_RESEARCH_IMPORTS):
                    offenders.append(f"{fpath.name}:{node.module}")
    assert offenders == []


def test_purged_walk_forward_cv_and_all_four_candidate_algorithms() -> None:
    splits = purged_walk_forward_splits(80, n_splits=4, purge_bars=3)
    assert len(splits) == 4
    for tr_idx, val_idx in splits:
        # Strict chronological gap >= purge_bars prevents forward-label leakage!
        assert int(tr_idx[-1]) + 3 <= int(val_idx[0])

    start = datetime(2026, 12, 15, 14, 30, tzinfo=UTC)
    bars: list[UnderlyingBar] = []
    for i in range(95):
        wave = Decimal(str(0.18 * ((i % 9) - 4)))
        px = Decimal("50.00") + Decimal(i) * Decimal("0.04") + wave
        bars.append(
            UnderlyingBar(
                symbol="SPY",
                ts=start + timedelta(minutes=5 * i),
                open=px - Decimal("0.05"),
                high=px + Decimal("0.18"),
                low=px - Decimal("0.15"),
                close=px,
                volume=Decimal(str(100_000 + (i % 5) * 25_000)),
            )
        )

    x, y, feats = build_options_feature_dataset(
        {"SPY": bars},
        AVAILABLE_OPTIONS_FEATURES,
        task_type="breakout_probability",
        horizon_bars=3,
    )
    assert len(x) >= 60

    for algo in ("logistic_regression", "random_forest", "xgboost", "lightgbm"):
        res = train_and_evaluate_options_experiment(
            x,
            y,
            feats,
            algorithm=algo,
            hyperparameters={"n_estimators": 25},
            cv_splits=3,
            purge_bars=3,
        )
        assert Decimal(0) <= res.oos_accuracy <= Decimal(1)
        assert Decimal(0) <= res.oos_brier <= Decimal(1)
        assert res.out_of_sample_metrics["cv_method"] == "purged_walk_forward_expanding"


def test_grounded_genai_never_claims_order_authority() -> None:
    prof = OptionsRiskProfile(
        name="Default",
        account_type=OptionsAccountType.CASH,
        starting_capital=Decimal("100"),
        max_premium_per_trade=Decimal("15"),
        preferred_premium_min=Decimal("5"),
        preferred_premium_max=Decimal("10"),
        max_contracts=1,
        max_loss_per_trade=Decimal("5"),
        max_daily_loss=Decimal("7"),
        max_trades_per_day=1,
        max_open_positions=1,
        max_consecutive_losses=2,
        allow_overnight=False,
        allow_0dte=False,
        settled_cash_only=True,
        allowed_rights=["call", "put"],
        min_dte=14,
        max_dte=30,
        allowed_underlyings=["F", "SPY"],
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
        version=1,
    )
    out = generate_grounded_options_insight(
        report_type="market_summary",
        prompt="Summarize market",
        profile=prof,
        trades=[],
        risk_events=[],
        strategies=[],
        scanner_snapshot=[
            {
                "symbol": "SPY",
                "price": "$701.18",
                "vwap": "$699.13",
                "direction": "bullish",
                "regime": "range_bound",
                "breakout_signal": "none",
            }
        ],
    )
    assert out.order_authority == ORDER_AUTHORITY_DECLARATION
    assert "SPY" in out.answer
    assert any("T+1" in w for w in out.risk_warnings)
