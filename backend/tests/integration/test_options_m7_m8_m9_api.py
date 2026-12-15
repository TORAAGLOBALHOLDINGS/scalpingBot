"""Integration tests for Options M7 (Backtesting + CSV export + Journal + Performance),
M8 (Purged Walk-Forward ML Research + Model Deployment gate + Grounded GenAI), and
M9 (Triple-gated Live Execution authorization + Health endpoint)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from scalper.options.marketdata.quotes import UnderlyingBar, get_options_quote_cache
from tests.integration.conftest import ApiHarness
from tests.options_fixtures import (
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_REFRESH_TOKEN,
    TastyMock,
)

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")


def _seed_intraday_bars(symbol: str = "F", count: int = 85) -> None:
    cache = get_options_quote_cache()
    start = datetime(2026, 12, 15, 9, 30, tzinfo=NY).astimezone(UTC)
    bars: list[UnderlyingBar] = []
    for i in range(count):
        wave = Decimal(str(0.12 * ((i % 7) - 3)))
        px = Decimal("11.20") + Decimal(i) * Decimal("0.015") + wave
        bars.append(
            UnderlyingBar(
                symbol=symbol,
                ts=start + timedelta(minutes=5 * i),
                open=px - Decimal("0.03"),
                high=px + Decimal("0.09"),
                low=px - Decimal("0.08"),
                close=px,
                volume=Decimal(str(120_000 + (i % 6) * 30_000)),
            )
        )
    cache.put_bars(symbol, "5m", bars)


async def test_m7_m8_m9_backtest_journal_performance_ml_genai_and_live_gate(
    api: ApiHarness,
) -> None:
    from scalper.options.api.router import get_options_broker_factory
    from scalper.options.brokers.tastytrade.adapter import TastytradeAdapter

    tasty = TastyMock()
    api.app.dependency_overrides[get_options_broker_factory] = lambda: (  # type: ignore[attr-defined]
        lambda _b, env, creds: TastytradeAdapter(
            env, creds, transport=tasty.transport(), backoff_base=0.001
        )
    )
    try:
        await api.signup_verified()
        _seed_intraday_bars("F", 85)

        # --- M7: Backtest with missing historical option chains MUST be labeled approximation!
        strats = (await api.client.get("/api/options/strategies")).json()
        bt_res = await api.client.post(
            "/api/options/backtests",
            json={
                "strategy_id": strats[0]["id"],
                "underlyings": ["F"],
                "start_date": "2026-12-14",
                "end_date": "2026-12-16",
                "starting_capital": "1000",
                "slippage_bps": "25",
                "refresh_live_bars": False,
            },
        )
        assert bt_res.status_code == 201, bt_res.text
        bt = bt_res.json()
        assert bt["is_approximation"] is True
        assert bt["data_quality"] == "approximation_synthetic"
        assert "APPROXIMATION" in bt["data_quality_notice"]

        csv_exp = await api.client.get(f"/api/options/backtests/{bt['id']}/export?fmt=csv")
        assert csv_exp.status_code == 200
        assert "IS_APPROXIMATION=True" in csv_exp.text

        # --- M7: Trade Journal & Performance Analytics
        j_create = await api.client.post(
            "/api/options/journal",
            json={
                "occ_symbol": "F     261231C00011000",
                "setup_tag": "vwap_breakout_retest",
                "emotion_tag": "disciplined",
                "rating": 5,
                "notes": "Waited for resistance retest and verified spread < 10%.",
                "lessons_learned": "Stick to fresh quotes only.",
                "adhered_to_plan": True,
            },
        )
        assert j_create.status_code == 201, j_create.text
        j_list = (await api.client.get("/api/options/journal")).json()
        assert len(j_list) == 1
        assert j_list[0]["rating"] == 5

        perf = await api.client.get("/api/options/performance?mode=paper")
        assert perf.status_code == 200
        assert perf.json()["trading_mode"] == "paper"

        # --- M8: Purged Walk-Forward ML Experiment, Model Registry, Paper Deploy, Live Gate & GenAI
        exp_r = await api.client.post(
            "/api/options/research/experiments",
            json={
                "name": "Ford Intraday Breakout LR",
                "task_type": "breakout_probability",
                "algorithm": "logistic_regression",
                "underlyings": ["F"],
                "cv_splits": 3,
                "purge_bars": 3,
                "register_model": True,
                "refresh_live_bars": False,
            },
        )
        assert exp_r.status_code == 201, exp_r.text
        model_id = exp_r.json()["registered_model_id"]
        assert model_id

        dep_paper = await api.client.post(
            f"/api/options/research/models/{model_id}/deploy",
            json={"target_environment": "paper", "approval_note": "Paper validation"},
        )
        assert dep_paper.status_code == 201
        assert dep_paper.json()["target_environment"] == "paper"

        # Promoting model to LIVE without explicit approval or with server live flag off is blocked
        dep_live_blocked = await api.client.post(
            f"/api/options/research/models/{model_id}/deploy",
            json={"target_environment": "live", "confirmed_live_approval": False},
        )
        assert dep_live_blocked.status_code in {400, 409}

        genai_r = await api.client.post(
            "/api/options/genai/query",
            json={
                "report_type": "risk_warnings",
                "prompt": "What risk rules apply to my options account?",
            },
        )
        assert genai_r.status_code == 200
        assert genai_r.json()["order_authority"].startswith("NONE")

        # --- M9: Health check, SSE live stream, & Triple-Gated Live Execution Authorization
        hlth = await api.client.get("/api/options/health")
        assert hlth.status_code == 200
        assert hlth.json()["options_live_trading_enabled"] is False

        import json as _json

        from scalper.options.api.router import reset_local_options_sse_leases

        reset_local_options_sse_leases()
        sse_res = await api.client.get("/api/options/stream?max_events=2&interval_ms=250")
        assert sse_res.status_code == 200, sse_res.text
        assert sse_res.headers["content-type"].startswith("text/event-stream")
        data_lines = [ln for ln in sse_res.text.splitlines() if ln.startswith("data: ")]
        assert len(data_lines) == 2
        first_frame = _json.loads(data_lines[0][len("data: ") :])
        assert first_frame["overview"]["trading_mode"] == "paper"
        assert "working_orders_count" in first_frame
        assert "quote_cache" in first_frame

        conn = await api.client.post(
            "/api/options/brokers/connect",
            json={
                "broker": "tastytrade",
                "environment": "sandbox",
                "label": "m9-gate-test",
                "client_id": TEST_CLIENT_ID,
                "client_secret": TEST_CLIENT_SECRET,
                "refresh_token": TEST_REFRESH_TOKEN,
            },
        )
        assert conn.status_code == 201
        acct_id = conn.json()["account"]["id"]

        live_gate = await api.client.post(
            f"/api/options/brokers/{acct_id}/enable-live",
            json={
                "confirmation_phrase": "I AUTHORIZE LIVE OPTIONS ORDERS",
                "confirmed": True,
            },
        )
        assert live_gate.status_code == 409
        assert "SCALPER_OPTIONS_LIVE_TRADING_ENABLED" in live_gate.text
    finally:
        api.app.dependency_overrides.pop(get_options_broker_factory, None)  # type: ignore[attr-defined]
