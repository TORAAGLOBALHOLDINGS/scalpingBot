"""PostgreSQL + FastAPI integration tests for Milestone 4:
- Automatic Trade Journal synchronization across Spot/Gold (``trades``) and isolated Options
  (``options_trades``) with MFE/MAE from stored candles/quotes and entry slippage (bps)
- Trader notes editing (``PATCH /api/journal/{id}``) and cross-user tenant isolation
- Advisory ``TradeReviewAgent`` execution (``POST /api/journal/{id}/review``)
- Per-agent vs. Non-AI performance attribution net of AI API spend (``GET /api/ai/performance``)
- Multi-variant AI vs. Non-AI & Provider strategy backtest comparison
  (``POST /api/ai/compare-strategies``)
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers import AIProvider, AIProviderService, OpenAIProvider
from scalper.api.routers.ai_agents import get_agent_orchestrator
from scalper.db.models import Bot, Order, Position, Trade, User
from scalper.db.models.market import Candle as DbCandle
from scalper.domain.enums import (
    ExitReason,
    OrderState,
    PositionStatus,
    TradeOutcome,
    TradingMode,
)
from scalper.options.domain.enums import OptionRight, OptionsTradingMode
from scalper.options.persistence.models import OptionsMarketQuote, OptionsTrade
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


async def _seed_gold_candles(api: ApiHarness, *, now: datetime, count: int = 80) -> None:
    base_open = now - timedelta(minutes=5 * count)
    for i in range(count):
        ot = base_open + timedelta(minutes=5 * i)
        ct = ot + timedelta(minutes=5)
        px = Decimal("2640.00") + Decimal(str(round(((i % 9) - 3) * 0.40 + i * 0.15, 2)))
        api.session.add(
            DbCandle(
                exchange="mt5",
                symbol="XAU/USD",
                interval="5m",
                open_time=ot,
                close_time=ct,
                open=px - Decimal("0.25"),
                high=px + Decimal("1.40"),
                low=px - Decimal("0.90"),
                close=px,
                volume=Decimal("160"),
                is_closed=True,
                source="rest",
            )
        )
    await api.session.commit()


def _make_journal_provider_factory(state: dict[str, object]):
    def factory(provider: str, api_key: str, timeout_s: float) -> AIProvider:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "gpt-4.1-mini"}]})
            body_text = req.content.decode("utf-8", errors="ignore")
            if "entry_valid" in body_text or "Post-Trade Review" in body_text:
                payload = state["review_json"]
            else:
                payload = state["trade_json"]
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {
                        "prompt_tokens": 700,
                        "completion_tokens": 180,
                        "total_tokens": 880,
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


async def test_automatic_trade_journal_ai_review_performance_comparison_and_isolation(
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

    await api.signup_verified("journal-owner@example.com")
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    await _seed_gold_candles(api, now=now, count=85)

    user = (
        await api.session.execute(select(User).where(User.email == "journal-owner@example.com"))
    ).scalar_one()

    r_cred = await api.client.post(
        "/api/ai/providers/credentials",
        json={
            "provider": "openai",
            "api_key": "sk-proj-JournalIntegrationTestKey9999",
            "selected_model": "gpt-4.1-mini",
        },
    )
    assert r_cred.status_code == 201

    r_gold = await api.client.get("/api/gold/overview?timeframe=5m&htf=1h")
    assert r_gold.status_code == 200
    spot = Decimal(r_gold.json()["spot_price"])

    mock_state: dict[str, object] = {
        "trade_json": {
            "agent_id": "gold_agent",
            "symbol": "XAU/USD",
            "timestamp": now.isoformat(),
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "breakout_retest",
            "timeframe": "5m",
            "confidence": 0.81,
            "entry": {"order_type": "MARKET", "price": float(spot)},
            "stop_loss": float(spot - Decimal("4.00")),
            "take_profit": float(spot + Decimal("9.00")),
            "risk_reward_ratio": 2.25,
            "validity_seconds": 300,
            "reasoning": ["HTF bullish trend", "Clean London breakout retest"],
            "risk_flags": [],
            "requires_risk_validation": True,
        },
        "review_json": {
            "trade_id": "placeholder",
            "symbol": "XAU/USD",
            "entry_valid": True,
            "strategy_followed": True,
            "regime_accurate": True,
            "stop_appropriate": True,
            "exit_appropriate": True,
            "ai_value_added": True,
            "summary": "Disciplined breakout-retest entry aligned with bullish 1h structure.",
            "contributing_factors": ["Low entry slippage", "Positive MFE capture"],
            "improvement_observations": ["Consider trailing stop once +1.5R MFE is reached."],
            "advisory_only": True,
        },
    }

    api.app.dependency_overrides[get_agent_orchestrator] = lambda: AgentOrchestrator(
        api.session,
        AIProviderService(
            api.session,
            api.keyring,
            provider_factory=_make_journal_provider_factory(mock_state),
        ),
        live_trading_enabled=False,
        options_live_trading_enabled=False,
    )

    try:
        # 1. Create Gold Paper Agent, run analysis, and approve decision -> creates Order & Position
        r_agent = await api.client.post(
            "/api/ai/agents",
            json={
                "name": "Gold Paper Strategist",
                "agent_type": "gold_day_trading",
                "provider": "openai",
                "model": "gpt-4.1-mini",
                "operating_mode": "paper",
                "supported_instruments": ["XAU/USD"],
                "supported_timeframes": ["5m"],
                "enabled": True,
            },
        )
        assert r_agent.status_code == 201
        gold_agent_id = r_agent.json()["id"]

        r_an = await api.client.post(
            f"/api/ai/agents/{gold_agent_id}/analyze",
            json={"symbol": "XAU/USD", "timeframe": "5m"},
        )
        assert r_an.status_code == 200
        dec_id = r_an.json()["decision"]["id"]

        r_app = await api.client.post(f"/api/trading/decisions/{dec_id}/approve")
        assert r_app.status_code == 200
        order_id = uuid.UUID(r_app.json()["order_id"])

        # Complete the round-trip trade on that Position & Order so TradeJournalService picks it up
        ord_row = (
            await api.session.execute(select(Order).where(Order.id == order_id))
        ).scalar_one()
        assert ord_row.state == OrderState.FILLED
        pos_row = (
            await api.session.execute(select(Position).where(Position.bot_id == ord_row.bot_id))
        ).scalar_one()
        bot_row = (
            await api.session.execute(select(Bot).where(Bot.id == ord_row.bot_id))
        ).scalar_one()

        entry_ts = now - timedelta(minutes=20)
        exit_ts = now - timedelta(minutes=5)
        entry_px = ord_row.avg_fill_price or spot
        exit_px = entry_px + Decimal("3.50")
        qty = pos_row.quantity
        gross = (exit_px - entry_px) * qty
        fees = ord_row.fee_total
        net = gross - fees

        pos_row.status = PositionStatus.CLOSED
        pos_row.closed_at = exit_ts
        gold_trade = Trade(
            bot_id=bot_row.id,
            position_id=pos_row.id,
            entry_order_id=ord_row.id,
            exit_order_id=None,
            mode=TradingMode.PAPER,
            symbol="XAU/USD",
            strategy_code="gold_intraday",
            entry_price=entry_px,
            exit_price=exit_px,
            quantity=qty,
            entry_time=entry_ts,
            exit_time=exit_ts,
            fees_quote=fees,
            gross_pnl=gross,
            net_pnl=net,
            return_pct=Decimal("0.15"),
            outcome=TradeOutcome.WIN if net > 0 else TradeOutcome.LOSS,
            exit_reason=ExitReason.TAKE_PROFIT,
        )
        api.session.add(gold_trade)

        # Also seed a closed OptionsTrade + stored OptionsMarketQuote rows to verify Options sync
        occ = "SPY   270115C00600000"
        opt_open = now - timedelta(minutes=30)
        opt_close = now - timedelta(minutes=10)
        api.session.add_all(
            [
                OptionsMarketQuote(
                    occ_symbol=occ,
                    ts=opt_open + timedelta(minutes=5),
                    bid=Decimal("1.35"),
                    ask=Decimal("1.38"),
                    source="paper",
                ),
                OptionsMarketQuote(
                    occ_symbol=occ,
                    ts=opt_open + timedelta(minutes=12),
                    bid=Decimal("0.92"),
                    ask=Decimal("0.95"),
                    source="paper",
                ),
                OptionsTrade(
                    user_id=user.id,
                    trading_mode=OptionsTradingMode.PAPER,
                    occ_symbol=occ,
                    underlying_symbol="SPY",
                    option_right=OptionRight.CALL,
                    strike=Decimal("600"),
                    expiration_date=date(2027, 1, 15),
                    multiplier=100,
                    quantity=1,
                    entry_price=Decimal("1.00"),
                    exit_price=Decimal("1.25"),
                    gross_pnl=Decimal("25.00"),
                    total_fees=Decimal("1.30"),
                    net_pnl=Decimal("23.70"),
                    return_pct=Decimal("23.70"),
                    opened_at=opt_open,
                    closed_at=opt_close,
                    exit_reason="profit_target",
                ),
            ]
        )
        await api.session.commit()

        # 2. GET /api/journal automatically syncs both Gold and Options trades idempotently
        r_j1 = await api.client.get("/api/journal")
        assert r_j1.status_code == 200
        j_body = r_j1.json()
        assert j_body["total_entries"] == 2
        assert j_body["reviewed_count"] == 0

        # Idempotent re-fetch
        r_j2 = await api.client.get("/api/journal")
        assert r_j2.status_code == 200
        assert r_j2.json()["total_entries"] == 2

        by_domain = {e["domain"]: e for e in j_body["entries"]}
        gold_entry = by_domain["gold"]
        opt_entry = by_domain["options"]

        assert gold_entry["agent_id"] == gold_agent_id
        assert gold_entry["decision_id"] == dec_id
        assert gold_entry["market_regime"] == "bullish_trend"
        assert gold_entry["mfe_quote"] is not None
        assert gold_entry["mae_quote"] is not None
        assert gold_entry["data_quality"]["excursion_source"] == "stored_ohlcv_candles"

        # Options MFE = (1.35 - 1.00) * 100 = 35, MAE = (1.00 - 0.92) * 100 = 8
        assert Decimal(opt_entry["mfe_quote"]) == Decimal("35")
        assert Decimal(opt_entry["mae_quote"]) == Decimal("8")

        # 3. PATCH /api/journal/{id} saves trader notes
        r_notes = await api.client.patch(
            f"/api/journal/{gold_entry['id']}",
            json={"notes": "Clean London retest; held for target."},
        )
        assert r_notes.status_code == 200
        assert r_notes.json()["notes"] == "Clean London retest; held for target."

        # 4. POST /api/journal/{id}/review triggers advisory TradeReviewAgent
        mock_state["review_json"] = {
            **dict(mock_state["review_json"]),  # type: ignore[arg-type]
            "trade_id": gold_entry["trade_ref_id"],
        }
        r_rev = await api.client.post(f"/api/journal/{gold_entry['id']}/review")
        assert r_rev.status_code == 200
        rev_body = r_rev.json()
        assert rev_body["review"]["advisory_only"] is True
        assert rev_body["review"]["entry_valid"] is True
        assert rev_body["review"]["ai_value_added"] is True
        assert len(rev_body["review"]["observations"]) == 1
        assert rev_body["entry"]["review"]["id"] == rev_body["review"]["id"]

        # 5. GET /api/ai/performance attributes trading P&L & deducts AI API cost
        r_perf = await api.client.get("/api/ai/performance")
        assert r_perf.status_code == 200
        perf = r_perf.json()
        assert perf["total_journaled_trades"] == 2
        assert perf["total_ai_attributed_trades"] == 1
        assert perf["total_non_ai_trades"] == 1
        assert Decimal(perf["total_ai_spend_usd"]) > Decimal(0)
        gold_perf_row = next(a for a in perf["agents"] if a["agent_id"] == gold_agent_id)
        assert gold_perf_row["closed_trades"] == 1
        assert Decimal(gold_perf_row["net_pnl_after_ai_costs_usd"]) == (
            Decimal(gold_perf_row["net_trading_pnl_usd"])
            - Decimal(gold_perf_row["ai_api_cost_usd"])
        )

        # 6. POST /api/ai/compare-strategies runs Baseline vs Regime Gate vs AI-Enhanced vs LLM
        r_cmp = await api.client.post(
            "/api/ai/compare-strategies",
            json={
                "symbol": "XAU/USD",
                "timeframe": "5m",
                "strategy_code": "gold_intraday",
                "starting_capital": "10000",
                "max_bars": 80,
                "agent_ids": [gold_agent_id],
                "max_ai_evaluations": 4,
            },
        )
        assert r_cmp.status_code == 200
        cmp_body = r_cmp.json()
        assert cmp_body["candles_evaluated"] >= 80
        assert (
            "HISTORICAL LLM BACKTEST DISCLOSURE"
            in (cmp_body["historical_llm_lookahead_disclosure"])
        )
        variant_ids = [v["variant_id"] for v in cmp_body["variants"]]
        assert "baseline_no_ai" in variant_ids
        assert "strategy_with_ai_validation" in variant_ids
        assert f"agent_{gold_agent_id}" in variant_ids

        # 7. Cross-user tenant isolation: User B gets 404 on User A's journal entry
        await api.signup_verified("other-trader@example.com")
        r_other = await api.client.get(f"/api/journal/{gold_entry['id']}")
        assert r_other.status_code == 404
        r_other_patch = await api.client.patch(
            f"/api/journal/{gold_entry['id']}",
            json={"notes": "intruder"},
        )
        assert r_other_patch.status_code == 404
    finally:
        api.app.dependency_overrides.pop(get_agent_orchestrator, None)
