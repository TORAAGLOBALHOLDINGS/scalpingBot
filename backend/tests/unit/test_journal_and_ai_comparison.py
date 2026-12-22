"""Unit tests for Milestone 4:
- Stored-data-only MFE/MAE excursions (Spot/Gold OHLCV & Options executable bid quotes)
- Signed entry slippage (bps)
- Consecutive win/loss streak & recovery-factor calculations
- Causal AI-vs-Non-AI strategy backtest comparison + AI API cost deduction + LLM look-ahead warning
- Grafana MLOps dashboard JSON & Prometheus AI provider failure alert rule validation
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import yaml

from scalper.agents.comparison_service import (
    HISTORICAL_LLM_LOOKAHEAD_DISCLOSURE,
    build_variant_result_from_backtest,
    compare_backtest_variants_on_candles,
    compute_streak_and_recovery_metrics,
)
from scalper.agents.journal_service import (
    compute_entry_slippage_bps,
    compute_options_excursions,
    compute_spot_excursions,
)
from scalper.backtest.engine import BacktestConfig, run_backtest
from scalper.backtest.metrics import BacktestTradeRecord
from scalper.domain.enums import ExitReason, TradeOutcome
from scalper.marketdata.models import Candle, CandleSource

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_gold_candles(count: int = 120) -> list[Candle]:
    base = datetime(2026, 12, 18, 13, 0, tzinfo=UTC)
    bars: list[Candle] = []
    px = Decimal("2640.00")
    for i in range(count):
        wave = Decimal(str(round(((i % 14) - 5) * 0.55 + i * 0.12, 2)))
        close_px = px + wave
        open_px = close_px - Decimal("0.35")
        high_px = max(open_px, close_px) + Decimal("1.10")
        low_px = min(open_px, close_px) - Decimal("0.85")
        bars.append(
            Candle(
                symbol="XAU/USD",
                interval="5m",
                open_time=base + timedelta(minutes=5 * i),
                open=open_px,
                high=high_px,
                low=low_px,
                close=close_px,
                volume=Decimal("180") + Decimal((i % 7) * 25),
                source=CandleSource.REST,
            )
        )
    return bars


def test_spot_and_options_excursions_never_fabricate_missing_data() -> None:
    assert compute_spot_excursions(
        entry_price=Decimal("2650.00"),
        quantity=Decimal("0.5"),
        side="buy",
        highs=[],
        lows=[],
    ) == (None, None)

    mfe_long, mae_long = compute_spot_excursions(
        entry_price=Decimal("2650.00"),
        quantity=Decimal("2"),
        side="buy",
        highs=[Decimal("2651.00"), Decimal("2658.50"), Decimal("2654.00")],
        lows=[Decimal("2649.00"), Decimal("2647.25"), Decimal("2650.50")],
    )
    assert mfe_long == Decimal("17")
    assert mae_long == Decimal("5.5")

    mfe_short, mae_short = compute_spot_excursions(
        entry_price=Decimal("2650.00"),
        quantity=Decimal("2"),
        side="sell",
        highs=[Decimal("2653.00")],
        lows=[Decimal("2644.00")],
    )
    assert mfe_short == Decimal("12")
    assert mae_short == Decimal("6")

    assert compute_options_excursions(
        entry_price=Decimal("1.20"),
        contracts=1,
        multiplier=100,
        bids=[],
    ) == (None, None)

    opt_mfe, opt_mae = compute_options_excursions(
        entry_price=Decimal("1.20"),
        contracts=2,
        multiplier=100,
        bids=[Decimal("1.15"), Decimal("1.45"), Decimal("1.05")],
    )
    assert opt_mfe == Decimal("50")
    assert opt_mae == Decimal("30")


def test_entry_slippage_bps_signed_for_buy_and_sell() -> None:
    assert compute_entry_slippage_bps(None, Decimal("100")) is None
    assert compute_entry_slippage_bps(Decimal("2000"), Decimal("2001"), side="buy") == Decimal(
        "5.00"
    )
    assert compute_entry_slippage_bps(Decimal("2000"), Decimal("1999.50"), side="buy") == Decimal(
        "-2.50"
    )
    assert compute_entry_slippage_bps(Decimal("2000"), Decimal("1998"), side="sell") == Decimal(
        "10.00"
    )


def test_streak_and_recovery_factor_calculation() -> None:
    ts = datetime(2026, 12, 18, 14, 0, tzinfo=UTC)

    def _tr(outcome: TradeOutcome, net: str, idx: int) -> BacktestTradeRecord:
        return BacktestTradeRecord(
            entry_price=Decimal("100"),
            exit_price=Decimal("101"),
            quantity=Decimal("1"),
            entry_time=ts + timedelta(minutes=idx * 5),
            exit_time=ts + timedelta(minutes=idx * 5 + 4),
            fees_quote=Decimal("0.10"),
            slippage_quote=Decimal("0.05"),
            gross_pnl=Decimal(net),
            net_pnl=Decimal(net),
            return_pct=Decimal("1"),
            outcome=outcome,
            exit_reason=ExitReason.TAKE_PROFIT,
        )

    seq = [
        _tr(TradeOutcome.WIN, "12", 0),
        _tr(TradeOutcome.WIN, "15", 1),
        _tr(TradeOutcome.WIN, "9", 2),
        _tr(TradeOutcome.LOSS, "-6", 3),
        _tr(TradeOutcome.LOSS, "-7", 4),
        _tr(TradeOutcome.WIN, "10", 5),
    ]
    max_w, max_l, rec = compute_streak_and_recovery_metrics(
        seq,
        net_profit_after_all_costs=Decimal("30"),
        max_drawdown_quote=Decimal("12"),
    )
    assert max_w == 3
    assert max_l == 2
    assert rec == Decimal("2.5")


def test_compare_backtest_variants_deducts_ai_costs_and_includes_lookahead_disclosure() -> None:
    candles = _make_gold_candles(120)
    cfg = BacktestConfig(
        symbol="XAU/USD",
        candle_interval="5m",
        strategy_code="gold_intraday",
        initial_equity=Decimal("10000"),
        assumed_spread_bps=Decimal("2"),
        slippage_bps=Decimal("2"),
        max_spread_bps=Decimal("20"),
        max_slippage_bps=Decimal("20"),
        take_profit_pct=Decimal("0.30"),
        stop_loss_pct=Decimal("0.20"),
    )
    bt = run_backtest(candles, cfg)
    llm_sim = build_variant_result_from_backtest(
        bt,
        variant_id="agent_openai_sim",
        label="Gold Agent (openai · gpt-4.1-mini)",
        variant_kind="llm_agent_validation",
        provider="openai",
        model="gpt-4.1-mini",
        uses_historical_llm=True,
        ai_evaluations_run=6,
        ai_tokens_used=6400,
        ai_api_cost_usd=Decimal("1.25"),
    )
    assert llm_sim.net_profit_after_trading_and_ai_costs_quote == (
        llm_sim.net_profit_quote - Decimal("1.25")
    )

    report = compare_backtest_variants_on_candles(
        candles,
        cfg,
        extra_variants=[llm_sim],
    )
    assert len(report.variants) == 4
    assert report.historical_llm_lookahead_disclosure == HISTORICAL_LLM_LOOKAHEAD_DISCLOSURE
    ids = [v.variant_id for v in report.variants]
    assert ids == [
        "baseline_no_ai",
        "strategy_with_ai_validation",
        "ai_enhanced_strategy",
        "agent_openai_sim",
    ]
    assert report.best_variant_by_net_after_costs in ids


def test_grafana_dashboard_and_prometheus_ai_provider_alerts_valid() -> None:
    dash_path = REPO_ROOT / "infra" / "grafana" / "dashboards" / "scalper-studio-mlops.json"
    dash = json.loads(dash_path.read_text(encoding="utf-8"))
    exprs = " ".join(
        t.get("expr", "") for p in dash.get("panels", []) for t in p.get("targets", [])
    )
    for metric_name in (
        "scalper_ai_provider_requests_total",
        "scalper_ai_provider_failures_total",
        "scalper_ai_provider_latency_seconds_bucket",
        "scalper_ai_provider_tokens_total",
        "scalper_ai_provider_cost_usd_total",
    ):
        assert metric_name in exprs, f"Missing {metric_name} in Grafana dashboard"

    alerts_path = REPO_ROOT / "infra" / "prometheus" / "alerts.yml"
    alerts_doc = yaml.safe_load(alerts_path.read_text(encoding="utf-8"))
    alert_names = {
        rule["alert"] for grp in alerts_doc.get("groups", []) for rule in grp.get("rules", [])
    }
    assert "AIProviderHighFailureRate" in alert_names
    assert "ScalperEngineDown" in alert_names
    assert "OptionsEngineDown" in alert_names


def test_scheduler_settings_defaults_and_env_templates_contain_no_secrets() -> None:
    from scalper.agents.scheduler import ScheduledSweepSummary
    from scalper.core.config import Settings

    s = Settings()
    assert s.ai_agent_scheduler_enabled is False
    assert s.live_trading_enabled is False
    assert s.options_live_trading_enabled is False
    assert s.ai_agent_sweep_interval_s == 60.0
    assert s.ai_agent_max_concurrency == 2

    summary = ScheduledSweepSummary(evaluated_agents=1, decisions_created=1)
    assert summary.to_json()["evaluated_agents"] == 1

    prod_tpl = (REPO_ROOT / "env" / "production.env.example").read_text(encoding="utf-8")
    assert "SCALPER_LIVE_TRADING_ENABLED=false" in prod_tpl
    assert "SCALPER_OPTIONS_LIVE_TRADING_ENABLED=false" in prod_tpl
    assert "SCALPER_AI_AGENT_SCHEDULER_ENABLED=false" in prod_tpl
    assert "sk-" not in prod_tpl
    assert "AIza" not in prod_tpl
