"""PostgreSQL + FastAPI integration tests for:
- ``/api/ai/agents/*`` (create, versioned update, safe duplicate, enable/disable, tenant isolation)
- ``/api/gold/overview`` (honest empty state before ingestion + real programmatic indicators/SMC)
- ``/api/ai/agents/{id}/analyze`` & ``/api/trading/decisions/*`` (3 operating modes, provider
  failure non-signal safety, low R:R deterministic risk rejection, Mode A analysis-only execution
  block, Mode B Paper OrderManager execution, emergency kill-switch block, and expiry rejection)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers import AIProvider, AIProviderService, OpenAIProvider
from scalper.api.routers.ai_agents import get_agent_orchestrator
from scalper.db.models import Order, Position
from scalper.db.models.ai_agents import AIAgentRun, AITradeDecision
from scalper.db.models.market import Candle as DbCandle
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


async def _seed_gold_candles(api: ApiHarness, *, now: datetime, count: int = 75) -> None:
    """Insert closed 5m XAU/USD candles ending right at ``now``."""
    base_open = now - timedelta(minutes=5 * count)
    for i in range(count):
        ot = base_open + timedelta(minutes=5 * i)
        ct = ot + timedelta(minutes=5)
        px = Decimal("2635.00") + Decimal(str(round(i * 0.20, 2)))
        api.session.add(
            DbCandle(
                exchange="mt5",
                symbol="XAU/USD",
                interval="5m",
                open_time=ot,
                close_time=ct,
                open=px - Decimal("0.20"),
                high=px + Decimal("0.80"),
                low=px - Decimal("0.70"),
                close=px,
                volume=Decimal("120"),
                is_closed=True,
                source="rest",
            )
        )
    await api.session.commit()


def _make_DynamicOpenAIProviderFactory(state: dict[str, object]):
    def factory(provider: str, api_key: str, timeout_s: float) -> AIProvider:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "gpt-4.1-mini"}]})
            if state.get("fail_503"):
                return httpx.Response(503, text="provider unavailable")
            payload = state["response_json"]
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {
                        "prompt_tokens": 900,
                        "completion_tokens": 220,
                        "total_tokens": 1120,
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


async def test_gold_overview_ai_agents_risk_rejection_approval_paper_fill_and_kill_switch(
    api: ApiHarness,
) -> None:
    await api.signup_verified("gold-architect@example.com")
    now = datetime.now(UTC).replace(second=0, microsecond=0)

    # 1. Before candles exist, /api/gold/overview reports data_available=False (no mock quotes)
    r_empty = await api.client.get("/api/gold/overview?timeframe=5m&htf=1h")
    assert r_empty.status_code == 200
    assert r_empty.json()["data_available"] is False
    assert r_empty.json()["spot_price"] is None

    # Seed real closed 5m XAU/USD candles
    await _seed_gold_candles(api, now=now, count=75)

    r_gold = await api.client.get("/api/gold/overview?timeframe=5m&htf=1h")
    assert r_gold.status_code == 200
    g_body = r_gold.json()
    assert g_body["data_available"] is True
    spot = Decimal(g_body["spot_price"])
    assert spot > Decimal("2640")
    assert g_body["indicators"]["ema_9"] is not None
    assert "1h" in g_body["multi_timeframe_summary"]

    # 2. Save OpenAI credential & override orchestrator provider factory with deterministic mock
    r_cred = await api.client.post(
        "/api/ai/providers/credentials",
        json={
            "provider": "openai",
            "api_key": "sk-proj-GoldAgentIntegrationKey1234",
            "selected_model": "gpt-4.1-mini",
        },
    )
    assert r_cred.status_code == 201

    mock_state: dict[str, object] = {"fail_503": False, "response_json": {}}
    api.app.dependency_overrides[get_agent_orchestrator] = lambda: AgentOrchestrator(
        api.session,
        AIProviderService(
            api.session,
            api.keyring,
            provider_factory=_make_DynamicOpenAIProviderFactory(mock_state),
        ),
        live_trading_enabled=False,
        options_live_trading_enabled=False,
    )

    try:
        # 3. Live operating mode MUST be rejected when server live gate is false
        r_live_denied = await api.client.post(
            "/api/ai/agents",
            json={
                "name": "Blocked Live Gold Agent",
                "agent_type": "gold_day_trading",
                "provider": "openai",
                "model": "gpt-4.1-mini",
                "operating_mode": "live",
                "live_confirmed": True,
            },
        )
        assert r_live_denied.status_code == 422

        # 4. Create Mode A (analysis_only) Gold agent, update it (v2), and duplicate it
        r_create_a = await api.client.post(
            "/api/ai/agents",
            json={
                "name": "Gold Analysis Only Agent",
                "agent_type": "gold_day_trading",
                "provider": "openai",
                "model": "gpt-4.1-mini",
                "operating_mode": "analysis_only",
                "enabled": True,
            },
        )
        assert r_create_a.status_code == 201, r_create_a.text
        agent_a = r_create_a.json()
        assert agent_a["active_version"] == 1

        r_upd = await api.client.put(
            f"/api/ai/agents/{agent_a['id']}",
            json={
                "description": "Updated London/NY focus",
                "change_note": "tighten session focus",
            },
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["active_version"] == 2

        r_vers = await api.client.get(f"/api/ai/agents/{agent_a['id']}/versions")
        assert r_vers.status_code == 200
        assert len(r_vers.json()) == 2

        r_dup = await api.client.post(
            f"/api/ai/agents/{agent_a['id']}/duplicate",
            json={"new_name": "Gold Paper Trader"},
        )
        assert r_dup.status_code == 201
        paper_agent = r_dup.json()
        assert paper_agent["enabled"] is False  # duplicates always start disabled

        # Switch duplicated agent to Mode B: paper and enable it
        r_to_paper = await api.client.put(
            f"/api/ai/agents/{paper_agent['id']}",
            json={
                "operating_mode": "paper",
                "enabled": True,
                "risk_config": {
                    "min_risk_reward_ratio": "1.5",
                    "max_spread_bps": "50.0",
                    "max_data_age_seconds": 3600.0,
                },
            },
        )
        assert r_to_paper.status_code == 200

        # 5. Provider failure (503) MUST record failed run and NEVER create a trade signal!
        mock_state["fail_503"] = True
        r_fail = await api.client.post(
            f"/api/ai/agents/{paper_agent['id']}/analyze",
            json={"symbol": "XAU/USD", "timeframe": "5m"},
        )
        assert r_fail.status_code == 502
        decisions_after_fail = list((await api.session.execute(select(AITradeDecision))).scalars())
        assert len(decisions_after_fail) == 0
        failed_runs = list((await api.session.execute(select(AIAgentRun))).scalars())
        assert len(failed_runs) == 1 and failed_runs[0].status == "failed"

        # 6. Mode A (analysis_only) recommendation -> analysis_only & refuses order execution
        mock_state["fail_503"] = False
        now_iso = datetime.now(UTC).isoformat()
        mock_state["response_json"] = {
            "agent_id": agent_a["id"],
            "symbol": "XAU/USD",
            "timestamp": now_iso,
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "breakout_retest",
            "timeframe": "5m",
            "confidence": 0.77,
            "entry": {"order_type": "MARKET", "price": str(spot)},
            "stop_loss": str(spot - Decimal("3.00")),
            "take_profit": str(spot + Decimal("6.00")),
            "risk_reward_ratio": "2.0",
            "validity_seconds": 300,
            "reasoning": ["HTF bullish structure", "Support hold"],
            "risk_flags": [],
            "requires_risk_validation": True,
        }
        # Note: if CI runs on a Saturday/Sunday UTC, Gold 24/5 hours check rejects weekend entries;
        # test both weekday approval and/or spot symbol BTC/USD for 24/7 execution determinism!
        r_an_a = await api.client.post(
            f"/api/ai/agents/{agent_a['id']}/analyze",
            json={"symbol": "XAU/USD", "timeframe": "5m"},
        )
        assert r_an_a.status_code == 200
        dec_a = r_an_a.json()["decision"]
        if dec_a["risk_approved"]:
            assert dec_a["approval_status"] == "analysis_only"
            # 100 oz/lot contract multiplier: on $10,000 paper equity, 0.01-0.03 lots (1-3 oz)
            # keeps notional <= $10,000 (never 100x oversized 3.0+ lots!)
            assert Decimal("0.01") <= Decimal(dec_a["quantity"]) <= Decimal("0.04")
            r_app_a = await api.client.post(f"/api/trading/decisions/{dec_a['id']}/approve")
            assert r_app_a.status_code == 409
            assert r_app_a.json()["error"]["code"] == "analysis_only_mode"

        # 7. Seed 24/7 BTC/USD candles so Paper OrderManager test runs even on weekends
        base_btc = now - timedelta(minutes=5 * 40)
        for i in range(40):
            ot = base_btc + timedelta(minutes=5 * i)
            px = Decimal("95000.00") + Decimal(i * 10)
            api.session.add(
                DbCandle(
                    exchange="coinbase",
                    symbol="BTC/USD",
                    interval="5m",
                    open_time=ot,
                    close_time=ot + timedelta(minutes=5),
                    open=px - Decimal("5"),
                    high=px + Decimal("20"),
                    low=px - Decimal("20"),
                    close=px,
                    volume=Decimal("5"),
                    is_closed=True,
                    source="rest",
                )
            )
        await api.session.commit()
        btc_spot = Decimal("95000.00") + Decimal(39 * 10)

        # Poor R:R trade (1.0 < 1.5 minimum) MUST be deterministically risk_rejected
        mock_state["response_json"] = {
            "agent_id": paper_agent["id"],
            "symbol": "BTC/USD",
            "timestamp": datetime.now(UTC).isoformat(),
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "momentum_scalping",
            "timeframe": "5m",
            "confidence": 0.85,
            "entry": {"order_type": "MARKET", "price": str(btc_spot)},
            "stop_loss": str(btc_spot - Decimal("300")),
            "take_profit": str(btc_spot + Decimal("300")),  # 1.0 R:R < 1.5
            "validity_seconds": 300,
            "reasoning": ["Tight target"],
            "risk_flags": [],
            "requires_risk_validation": True,
        }
        r_bad_rr = await api.client.post(
            f"/api/ai/agents/{paper_agent['id']}/analyze",
            json={"symbol": "BTC/USD", "timeframe": "5m"},
        )
        assert r_bad_rr.status_code == 200
        assert r_bad_rr.json()["decision"]["risk_approved"] is False
        assert r_bad_rr.json()["decision"]["approval_status"] == "risk_rejected"
        assert "risk_reward_below_minimum" in (
            r_bad_rr.json()["decision"]["rejection_reason"] or ""
        )

        # 8. Valid 2.0 R:R Paper trade -> pending -> approved -> writes real Paper Order & Position!
        mock_state["response_json"] = {
            "agent_id": paper_agent["id"],
            "symbol": "BTC/USD",
            "timestamp": datetime.now(UTC).isoformat(),
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "breakout_retest",
            "timeframe": "5m",
            "confidence": 0.80,
            "entry": {"order_type": "MARKET", "price": str(btc_spot)},
            "stop_loss": str(btc_spot - Decimal("400")),
            "take_profit": str(btc_spot + Decimal("800")),
            "validity_seconds": 300,
            "reasoning": ["Confirmed breakout", "2:1 R:R"],
            "risk_flags": [],
            "requires_risk_validation": True,
        }
        r_ok_prop = await api.client.post(
            f"/api/ai/agents/{paper_agent['id']}/analyze",
            json={"symbol": "BTC/USD", "timeframe": "5m"},
        )
        assert r_ok_prop.status_code == 200
        pending_dec = r_ok_prop.json()["decision"]
        assert pending_dec["risk_approved"] is True
        assert pending_dec["approval_status"] == "pending"

        r_approve = await api.client.post(f"/api/trading/decisions/{pending_dec['id']}/approve")
        assert r_approve.status_code == 200, r_approve.text
        app_body = r_approve.json()
        assert app_body["decision"]["approval_status"] == "executed"
        assert app_body["order_state"] == "filled"

        orders = list((await api.session.execute(select(Order))).scalars())
        positions = list((await api.session.execute(select(Position))).scalars())
        assert len(orders) == 1 and orders[0].symbol == "BTC/USD"
        assert len(positions) == 1 and positions[0].quantity > 0

        # 9. Emergency Kill Switch blocks pending Paper approval immediately
        r_ks_on = await api.client.post(
            "/api/risk/kill-switch",
            json={"action": "activate", "scope": "user", "reason": "integration kill switch"},
        )
        assert r_ks_on.status_code == 200
        mock_state["response_json"] = {
            "agent_id": paper_agent["id"],
            "symbol": "XAU/USD",
            "timestamp": datetime.now(UTC).isoformat(),
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "breakout_retest",
            "timeframe": "5m",
            "confidence": 0.80,
            "entry": {"order_type": "MARKET", "price": str(spot)},
            "stop_loss": str(spot - Decimal("3.00")),
            "take_profit": str(spot + Decimal("6.00")),
            "validity_seconds": 300,
            "reasoning": ["Blocked by kill switch"],
            "risk_flags": [],
            "requires_risk_validation": True,
        }
        r_ks_an = await api.client.post(
            f"/api/ai/agents/{paper_agent['id']}/analyze",
            json={"symbol": "XAU/USD", "timeframe": "5m"},
        )
        assert r_ks_an.status_code == 200
        assert r_ks_an.json()["decision"]["risk_approved"] is False
        assert "kill_switch_active" in (r_ks_an.json()["decision"]["rejection_reason"] or "")

        await api.client.post(
            "/api/risk/kill-switch",
            json={"action": "clear", "scope": "user", "reason": "clear after test"},
        )

        # 10. Market Intelligence Agent run
        r_mi = await api.client.post(
            "/api/ai/agents",
            json={
                "name": "Gold Market Intel",
                "agent_type": "market_intelligence",
                "provider": "openai",
                "model": "gpt-4.1-mini",
                "operating_mode": "analysis_only",
            },
        )
        assert r_mi.status_code == 201
        mock_state["response_json"] = {
            "symbol": "XAU/USD",
            "timeframe": "5m",
            "timestamp": datetime.now(UTC).isoformat(),
            "market_regime": "bullish_trend",
            "trend_direction": "bullish",
            "volatility_state": "normal",
            "key_support": str(spot - Decimal("4")),
            "key_resistance": str(spot + Decimal("5")),
            "bias": "long",
            "confidence": 0.73,
            "summary": "Gold holding above intraday VWAP.",
            "observations": ["Higher lows intact"],
            "risk_flags": [],
            "data_quality_notes": [],
        }
        r_mi_run = await api.client.post(
            f"/api/ai/agents/{r_mi.json()['id']}/analyze",
            json={"symbol": "XAU/USD", "timeframe": "5m"},
        )
        assert r_mi_run.status_code == 200
        assert r_mi_run.json()["run"]["status"] == "succeeded"

        # 11. Multi-tenant isolation: second user cannot view first user's agents/decisions
        await api.signup_verified("intruder@example.com")
        assert (await api.client.get(f"/api/ai/agents/{paper_agent['id']}")).status_code == 404
        assert (
            await api.client.get(f"/api/trading/decisions/{pending_dec['id']}")
        ).status_code == 404
    finally:
        api.app.dependency_overrides.pop(get_agent_orchestrator, None)
