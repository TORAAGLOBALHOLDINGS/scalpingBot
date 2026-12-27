"""PostgreSQL + FastAPI integration tests for:
- ``GET /api/ai/overview`` (Unified Section 13.1 AI Command Center payload: active operating mode,
  encrypted provider vault status & daily/monthly spend utilization, Spot Gold XAU/USD snapshot,
  Options watchlist, connected brokers, kill-switch gates, and latest structured recommendations)
- ``POST /api/ai/agents/sweep`` (Candle-close deduplicated scheduled evaluation: evaluates newly
  closed candle once, skips duplicate sweep on the same closed candle, and never autonomously
  executes pending orders without human approval)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers import AIProvider, AIProviderService, OpenAIProvider
from scalper.api.routers.ai_agents import get_agent_orchestrator
from scalper.db.models.market import Candle as DbCandle
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


async def _seed_gold_bars(api: ApiHarness, *, now: datetime, count: int = 65) -> None:
    base_open = now - timedelta(minutes=5 * count)
    for i in range(count):
        ot = base_open + timedelta(minutes=5 * i)
        ct = ot + timedelta(minutes=5)
        px = Decimal("2645.00") + Decimal(str(round(i * 0.25, 2)))
        api.session.add(
            DbCandle(
                exchange="mt5",
                symbol="XAU/USD",
                interval="5m",
                open_time=ot,
                close_time=ct,
                open=px - Decimal("0.20"),
                high=px + Decimal("0.90"),
                low=px - Decimal("0.80"),
                close=px,
                volume=Decimal("150"),
                is_closed=True,
                source="rest",
            )
        )
    await api.session.commit()


def _make_counting_provider_factory(counter: dict[str, int], spot: Decimal):
    def factory(provider: str, api_key: str, timeout_s: float) -> AIProvider:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "gpt-4.1-mini"}]})
            counter["llm_calls"] += 1
            payload = {
                "agent_id": "scheduled_gold_agent",
                "symbol": "XAU/USD",
                "timestamp": datetime.now(UTC).isoformat(),
                "market_regime": "bullish_trend",
                "decision": "BUY",
                "strategy": "ema_trend_following",
                "timeframe": "5m",
                "confidence": 0.79,
                "entry": {"order_type": "LIMIT", "price": float(spot)},
                "stop_loss": float(spot - Decimal("3.50")),
                "take_profit": float(spot + Decimal("8.00")),
                "risk_reward_ratio": 2.28,
                "validity_seconds": 300,
                "reasoning": ["5m closed candle confirmed EMA 9 > 21 above VWAP"],
                "risk_flags": [],
                "requires_risk_validation": True,
            }
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {
                        "prompt_tokens": 800,
                        "completion_tokens": 180,
                        "total_tokens": 980,
                    },
                },
            )

        return OpenAIProvider(
            api_key,
            timeout_seconds=timeout_s,
            max_retries=0,
            transport=httpx.MockTransport(handler),
        )

    return factory


async def test_ai_command_overview_and_candle_deduplicated_scheduled_sweep(
    api: ApiHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import scalper.agents.context_builder as agent_cb
    import scalper.agents.risk_validator as agent_rv

    # Keep HTTP wall-clock Gold integration tests deterministic on Saturdays/Sundays
    open_hours = SimpleNamespace(is_open=lambda *_a, **_kw: True)
    for mod in (agent_rv, agent_cb):
        monkeypatch.setattr(mod, "classify_gold_session", lambda _ts: "london_ny_overlap")
        monkeypatch.setattr(mod, "GOLD_HOURS", open_hours)

    await api.signup_verified("scheduler-architect@example.com")
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    await _seed_gold_bars(api, now=now, count=65)

    r_cred = await api.client.post(
        "/api/ai/providers/credentials",
        json={
            "provider": "openai",
            "api_key": "sk-proj-SchedulerIntegrationKey1234",
            "selected_model": "gpt-4.1-mini",
        },
    )
    assert r_cred.status_code == 201

    r_gold = await api.client.get("/api/gold/overview?timeframe=5m&htf=1h")
    assert r_gold.status_code == 200
    spot = Decimal(r_gold.json()["spot_price"])

    counter = {"llm_calls": 0}
    api.app.dependency_overrides[get_agent_orchestrator] = lambda: AgentOrchestrator(
        api.session,
        AIProviderService(
            api.session,
            api.keyring,
            provider_factory=_make_counting_provider_factory(counter, spot),
        ),
        live_trading_enabled=False,
        options_live_trading_enabled=False,
    )

    try:
        r_ag = await api.client.post(
            "/api/ai/agents",
            json={
                "name": "Scheduled Gold 5m Agent",
                "agent_type": "gold_day_trading",
                "provider": "openai",
                "model": "gpt-4.1-mini",
                "operating_mode": "paper",
                "supported_instruments": ["XAU/USD"],
                "supported_timeframes": ["5m"],
                "analysis_frequency_seconds": 15,
                "enabled": True,
            },
        )
        assert r_ag.status_code == 201

        # 1. First scheduled sweep evaluates the newly closed 5m candle once -> pending proposal
        r_sw1 = await api.client.post("/api/ai/agents/sweep")
        assert r_sw1.status_code == 200
        sw1 = r_sw1.json()
        assert sw1["evaluated_agents"] == 1
        assert sw1["decisions_created"] == 1
        assert counter["llm_calls"] == 1
        # Must await human approval — never auto-executed!
        assert sw1["events"][0]["approval_status"] == "pending"

        # 2. Second immediate sweep on the SAME closed candle is deduplicated (0 extra LLM calls!)
        r_sw2 = await api.client.post("/api/ai/agents/sweep")
        assert r_sw2.status_code == 200
        sw2 = r_sw2.json()
        assert sw2["evaluated_agents"] == 0
        assert sw2["skipped_deduplicated_or_cooldown"] == 1
        assert counter["llm_calls"] == 1

        # 3. GET /api/ai/overview aggregates mode, Gold snapshot, provider spend, watchlist & queue
        r_ov = await api.client.get("/api/ai/overview")
        assert r_ov.status_code == 200
        ov = r_ov.json()
        assert ov["active_operating_mode"] == "paper"
        assert ov["server_gates"]["scalping_live_enabled"] is False
        assert ov["server_gates"]["options_live_enabled"] is False
        assert ov["agents_summary"]["total"] == 1
        assert ov["agents_summary"]["enabled"] == 1
        assert ov["gold_snapshot"]["data_available"] is True
        assert Decimal(ov["gold_snapshot"]["spot_price"]) > Decimal("2645")
        assert Decimal(ov["ai_providers"]["spend_today_usd"]) > Decimal(0)
        assert ov["ai_providers"]["configured"][0]["provider"] == "openai"
        assert "SPY" in ov["options_watchlist"]
        assert ov["portfolio_and_activity"]["pending_approvals"] == 1
        assert len(ov["latest_decisions"]) == 1
    finally:
        api.app.dependency_overrides.pop(get_agent_orchestrator, None)
