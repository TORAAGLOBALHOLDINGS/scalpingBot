"""PostgreSQL integration tests for Milestone 3: AI Options Trading Agent ↔ isolated Options domain.

Covers:
- NO_TRADE without any LLM call when zero contracts survive the deterministic ContractSelector
- LLM picks outside the whitelist / oversized quantity / limit above ask -> risk_rejected
- Valid whitelisted BUY_CALL -> pending -> approved through the real ``OptionsOrderManager``
  (13-check risk engine + HMAC preview token + idempotent client order id) -> paper fill
- Re-approval refused; stale quote at approval time -> OMS revalidation rejection
- Live-mode decision cannot be executed while the Options account resolves to PAPER
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from scalper.agents.approval_gateway import ApprovalGatewayError, TradeApprovalGateway
from scalper.agents.options_bridge import limits_payload
from scalper.agents.orchestrator import AgentOrchestrator
from scalper.ai_providers import AIProviderService
from scalper.ai_providers.schemas import OptionsContext, OptionsContractCandidateContext
from scalper.db.models import User
from scalper.db.models.ai_agents import AITradeDecision, AIUsageRecord
from scalper.options.marketdata.quotes import OptionsQuoteCache
from scalper.options.oms.order_manager import OptionsOrderManager, derive_preview_secret
from scalper.options.persistence.models import OptionsOrder, OptionsPosition
from scalper.options.risk.engine import OptionsRiskLimits
from scalper.options.services.brokerage import OptionsBrokerageService
from scalper.options.services.config import OptionsConfigService
from tests.integration.conftest import ApiHarness
from tests.integration.test_ai_agents_and_decisions_api import (
    _make_DynamicOpenAIProviderFactory,
)

pytestmark = pytest.mark.integration
NY = ZoneInfo("America/New_York")
DAY_TS = datetime(2026, 12, 16, 15, 30, tzinfo=UTC)  # Wednesday 10:30 ET


def _occ(base_ts: datetime, root: str = "SPY", strike_int: int = 600) -> tuple[str, str]:
    exp = base_ts.astimezone(NY).date() + timedelta(days=20)
    return f"{root:<6}{exp:%y%m%d}C{strike_int * 1000:08d}", exp.isoformat()


def _llm_options_payload(
    agent_id: str, contract_id: str, expiration: str, *, qty: int = 1, limit: str = "1.00"
) -> dict[str, object]:
    return {
        "agent_id": agent_id,
        "underlying": "SPY",
        "timestamp": DAY_TS.isoformat(),
        "market_regime": "bullish_trend",
        "decision": "BUY_CALL",
        "contract_id": contract_id,
        "expiration": expiration,
        "strike": "600",
        "quantity": qty,
        "limit_price": limit,
        "estimated_total_cost": "101.00",
        "confidence": 0.7,
        "strategy": "momentum_breakout",
        "validity_seconds": 900,
        "exit_conditions": {"profit_target_percent": "30", "stop_loss_percent": "20"},
        "reasoning": ["Underlying above VWAP with rising relative volume"],
        "risk_flags": [],
        "requires_risk_validation": True,
    }


async def test_options_agent_whitelist_no_trade_and_oms_paper_execution(api: ApiHarness) -> None:
    await api.signup_verified("options-ai@example.com")
    db = api.session
    user = (
        await db.execute(select(User).where(User.email == "options-ai@example.com"))
    ).scalar_one()

    cfg = OptionsConfigService(db)
    profile = await cfg.update_default_profile(
        user,
        {
            "starting_capital": Decimal("2000"),
            "max_premium_per_trade": Decimal("300"),
            "preferred_premium_min": Decimal("40"),
            "preferred_premium_max": Decimal("220"),
            "max_loss_per_trade": Decimal("110"),
            "max_daily_loss": Decimal("140"),
            "max_contracts": 1,
            "max_trades_per_day": 5,
            "max_open_positions": 2,
            "max_spread_pct": Decimal("15"),
            "allowed_underlyings": ["SPY"],
        },
    )
    limits = limits_payload(OptionsRiskLimits.from_profile_model(profile))

    cache = OptionsQuoteCache()
    brok = OptionsBrokerageService(db, api.keyring, lambda *_: None)  # type: ignore[arg-type]
    oms = OptionsOrderManager(
        db,
        brok,
        cfg,
        preview_secret=derive_preview_secret("m3-secret"),
        quote_cache=cache,
        server_live_enabled=False,
    )
    await oms.reset_paper_account(
        user, starting_capital=Decimal("2000"), slippage_bps=Decimal("0"), now=DAY_TS
    )

    occ, exp_iso = _occ(DAY_TS)
    other_occ, _ = _occ(DAY_TS, strike_int=610)

    # AI provider credential + deterministic mocked OpenAI transport
    prov_svc_seed = AIProviderService(db, api.keyring)
    await prov_svc_seed.save_credential(
        user,
        provider="openai",
        api_key="sk-proj-OptionsAgentKey5678",
        selected_model="gpt-4.1-mini",
    )
    await db.commit()
    mock_state: dict[str, object] = {"fail_503": False, "response_json": {}}
    orch = AgentOrchestrator(
        db,
        AIProviderService(
            db, api.keyring, provider_factory=_make_DynamicOpenAIProviderFactory(mock_state)
        ),
    )
    agent = await orch.create_agent(
        user,
        name="SPY Options Paper Agent",
        agent_type="options_trading",
        provider="openai",
        model="gpt-4.1-mini",
        operating_mode="paper",
        enabled=True,
    )
    await db.commit()

    # 1. Zero eligible contracts -> NO_TRADE, and the LLM is NOT called (no usage rows)
    empty_ctx = OptionsContext(
        agent_id=str(agent.id),
        underlying="SPY",
        as_of=DAY_TS,
        underlying_price=Decimal("600"),
        eligible_contracts=[],
        available_buying_power_usd=Decimal("2000"),
        settled_cash_usd=Decimal("2000"),
        risk_limits=limits,
    )
    usage_before = (await db.execute(select(func.count(AIUsageRecord.id)))).scalar_one()
    out_none = await orch.run_agent_analysis(
        user, agent.id, symbol="SPY", options_context_override=empty_ctx, now=DAY_TS
    )
    await db.commit()
    assert out_none.decision is not None
    assert out_none.decision.decision == "NO_TRADE"
    assert out_none.decision.approval_status == "non_actionable"
    usage_after = (await db.execute(select(func.count(AIUsageRecord.id)))).scalar_one()
    assert usage_after == usage_before

    # Context with exactly one deterministic whitelisted contract
    ctx = OptionsContext(
        agent_id=str(agent.id),
        underlying="SPY",
        as_of=DAY_TS,
        underlying_price=Decimal("600"),
        eligible_contracts=[
            OptionsContractCandidateContext(
                contract_id=occ,
                expiration=exp_iso,
                dte=20,
                right="call",
                strike=Decimal("600"),
                bid=Decimal("0.98"),
                ask=Decimal("1.00"),
                spread_pct=Decimal("2.02"),
                volume=1500,
                open_interest=9000,
                delta=Decimal("0.52"),
                estimated_debit_usd=Decimal("100.00"),
                estimated_fees_usd=Decimal("1.00"),
                selector_score=Decimal("82.5"),
            )
        ],
        available_buying_power_usd=Decimal("2000"),
        settled_cash_usd=Decimal("2000"),
        risk_limits=limits,
    )

    # 2. LLM picks a contract OUTSIDE the whitelist -> risk_rejected
    mock_state["response_json"] = _llm_options_payload(str(agent.id), other_occ, exp_iso)
    bad = await orch.run_agent_analysis(
        user, agent.id, symbol="SPY", options_context_override=ctx, now=DAY_TS
    )
    await db.commit()
    assert bad.decision is not None and bad.decision.approval_status == "risk_rejected"
    assert "contract_not_eligible" in (bad.decision.rejection_reason or "")

    # 3. Oversized quantity + limit above ask -> risk_rejected (LLM can only narrow risk)
    mock_state["response_json"] = _llm_options_payload(
        str(agent.id), occ, exp_iso, qty=3, limit="1.10"
    )
    big = await orch.run_agent_analysis(
        user, agent.id, symbol="SPY", options_context_override=ctx, now=DAY_TS
    )
    await db.commit()
    assert big.decision is not None and big.decision.approval_status == "risk_rejected"
    assert "quantity_exceeds_limit" in (big.decision.rejection_reason or "")
    assert "limit_above_ask" in (big.decision.rejection_reason or "")

    # 4. Valid whitelisted proposal -> pending
    mock_state["response_json"] = _llm_options_payload(str(agent.id), occ, exp_iso)
    good = await orch.run_agent_analysis(
        user, agent.id, symbol="SPY", options_context_override=ctx, now=DAY_TS
    )
    await db.commit()
    assert good.decision is not None
    assert good.decision.approval_status == "pending", good.decision.rejection_reason
    assert good.decision.contract_identifier == occ
    assert good.decision.quantity == Decimal(1)

    # 5. Approve -> real Options OMS preview (13 checks) + submit -> paper fill
    approve_ts = DAY_TS + timedelta(minutes=1)
    cache.upsert_option_quote(
        occ,
        streamer_symbol=".SPY600",
        bid=Decimal("0.98"),
        ask=Decimal("1.00"),
        bid_size=Decimal("50"),
        ask_size=Decimal("50"),
        quote_ts=approve_ts,
    )
    gateway = TradeApprovalGateway(db, api.keyring, options_oms=oms)
    res = await gateway.approve_decision(user, good.decision.id, now=approve_ts)
    await db.commit()
    assert res.decision.approval_status == "executed", res.decision.rejection_reason
    assert res.order_id is not None

    order = await db.get(OptionsOrder, uuid.UUID(res.order_id))
    assert order is not None and order.occ_symbol == occ and order.filled_quantity == 1
    assert order.profit_target_pct == Decimal("30")
    assert order.stop_threshold_pct == Decimal("20")
    open_pos = list(
        (
            await db.execute(select(OptionsPosition).where(OptionsPosition.user_id == user.id))
        ).scalars()
    )
    assert len(open_pos) == 1 and open_pos[0].occ_symbol == occ

    # 6. Re-approving the same decision is refused (terminal state)
    with pytest.raises(ApprovalGatewayError) as ei:
        await gateway.approve_decision(user, good.decision.id, now=approve_ts)
    assert ei.value.code == "decision_not_pending"

    # 7. Stale quote at approval time -> OMS revalidation rejection (no order placed)
    stale_dec = AITradeDecision(
        user_id=user.id,
        agent_id=agent.id,
        domain="options",
        operating_mode="paper",
        symbol="SPY",
        contract_identifier=other_occ,
        timeframe="5m",
        market_regime="bullish_trend",
        decision="BUY_CALL",
        strategy_name="momentum_breakout",
        confidence_raw=Decimal("0.6"),
        entry_price=Decimal("1.00"),
        quantity=Decimal(1),
        reasoning=["stale test"],
        risk_flags=[],
        decision_payload={},
        risk_assessment={},
        risk_approved=True,
        approval_status="pending",
        expires_at=approve_ts + timedelta(minutes=10),
    )
    db.add(stale_dec)
    await db.commit()
    cache.upsert_option_quote(
        other_occ,
        streamer_symbol=".SPY610",
        bid=Decimal("0.98"),
        ask=Decimal("1.00"),
        quote_ts=approve_ts - timedelta(hours=2),
    )
    orders_before = (await db.execute(select(func.count(OptionsOrder.id)))).scalar_one()
    with pytest.raises(ApprovalGatewayError) as stale_err:
        await gateway.approve_decision(user, stale_dec.id, now=approve_ts)
    await db.commit()
    assert stale_err.value.code == "revalidation_rejected"
    refreshed = await db.get(AITradeDecision, stale_dec.id)
    assert refreshed is not None and refreshed.approval_status == "risk_rejected"
    orders_after = (await db.execute(select(func.count(OptionsOrder.id)))).scalar_one()
    assert orders_after == orders_before

    # 8. Live-mode decision cannot execute while the Options account resolves to PAPER
    live_dec = AITradeDecision(
        user_id=user.id,
        agent_id=agent.id,
        domain="options",
        operating_mode="live",
        symbol="SPY",
        contract_identifier=occ,
        timeframe="5m",
        market_regime="bullish_trend",
        decision="BUY_CALL",
        strategy_name="momentum_breakout",
        confidence_raw=Decimal("0.6"),
        entry_price=Decimal("1.00"),
        quantity=Decimal(1),
        reasoning=["live mismatch test"],
        risk_flags=[],
        decision_payload={},
        risk_assessment={},
        risk_approved=True,
        approval_status="pending",
        expires_at=approve_ts + timedelta(minutes=10),
    )
    db.add(live_dec)
    await db.commit()
    with pytest.raises(ApprovalGatewayError) as mm:
        await gateway.approve_decision(user, live_dec.id, now=approve_ts)
    assert mm.value.code == "options_mode_mismatch"
