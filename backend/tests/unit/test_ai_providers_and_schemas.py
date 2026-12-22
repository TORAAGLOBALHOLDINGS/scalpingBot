"""Unit tests for provider-agnostic AI adapters (OpenAI & Google Gemini), strict decision
schemas, directional geometry guards, token/USD pricing, backoff, and secret redaction.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from scalper.ai_providers import (
    AIProviderAuthError,
    AIProviderMalformedOutputError,
    AIProviderRateLimitError,
    DecisionAction,
    GeminiProvider,
    MarketContext,
    MarketRegimeLabel,
    OpenAIProvider,
    OptionsContext,
    OptionsContractCandidateContext,
    TradeContext,
    TradeDecisionOutput,
    TradeReviewContext,
    mask_api_key,
)
from scalper.ai_providers.base import sanitize_provider_message
from scalper.ai_providers.pricing import estimate_cost_usd


def _sample_market_ctx() -> MarketContext:
    return MarketContext(
        symbol="XAU/USD",
        timeframe="5m",
        as_of=datetime(2026, 12, 22, 15, 0, tzinfo=UTC),
        spot_price=Decimal("2650.50"),
        bid=Decimal("2650.30"),
        ask=Decimal("2650.70"),
        spread_bps=Decimal("1.51"),
        session="london_ny_overlap",
        indicators={"ema_9": 2649.8, "ema_21": 2647.2, "rsi_14": 58.4, "atr_14": 2.4},
        data_freshness_seconds=1.2,
    )


def test_mask_api_key_and_secret_redaction() -> None:
    assert mask_api_key("sk-proj-1234567890abcdef") == "••••cdef"
    with pytest.raises(ValueError, match="at least 12 characters"):
        mask_api_key("short")
    with pytest.raises(ValueError, match="whitespace"):
        mask_api_key("sk-proj-123456 7890abcdef")

    leaked = "Error calling upstream with sk-proj-SECRET1234567890 and AIzaSyA1234567890abcdefXYZ"
    redacted = sanitize_provider_message(leaked)
    assert "SECRET123456" not in redacted
    assert "AIzaSy" not in redacted
    assert "[REDACTED]" in redacted


def test_trade_decision_schema_rejects_inverted_geometry_and_checks_expiry() -> None:
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    valid = TradeDecisionOutput.model_validate(
        {
            "agent_id": "gold_day_trader",
            "symbol": "XAU/USD",
            "timestamp": now.isoformat(),
            "market_regime": "bullish_trend",
            "decision": "BUY",
            "strategy": "breakout_retest",
            "timeframe": "5m",
            "confidence": 0.78,
            "entry": {"order_type": "LIMIT", "price": "2650.50"},
            "stop_loss": "2647.50",
            "take_profit": "2656.50",
            "risk_reward_ratio": "2.0",
            "validity_seconds": 60,
            "reasoning": ["HTF bullish structure", "Confirmed retest"],
            "risk_flags": [],
            "requires_risk_validation": True,
        }
    )
    assert valid.decision is DecisionAction.BUY
    assert valid.is_expired(now=now + timedelta(seconds=30)) is False
    assert valid.is_expired(now=now + timedelta(seconds=61)) is True

    # BUY with stop_loss ABOVE entry must be rejected
    with pytest.raises(ValueError, match=r"stop_loss < entry\.price < take_profit"):
        TradeDecisionOutput.model_validate(
            {
                "agent_id": "gold_day_trader",
                "symbol": "XAU/USD",
                "timestamp": now.isoformat(),
                "market_regime": "bullish_trend",
                "decision": "BUY",
                "strategy": "breakout_retest",
                "timeframe": "5m",
                "confidence": 0.7,
                "entry": {"order_type": "LIMIT", "price": "2650.50"},
                "stop_loss": "2652.00",
                "take_profit": "2656.50",
                "validity_seconds": 60,
                "reasoning": ["Invalid stop"],
            }
        )

    # Options action BUY_CALL must be rejected on spot/gold TradeDecisionOutput
    with pytest.raises(ValueError, match="Options decision"):
        TradeDecisionOutput.model_validate(
            {
                "agent_id": "gold_day_trader",
                "symbol": "XAU/USD",
                "timestamp": now.isoformat(),
                "market_regime": "bullish_trend",
                "decision": "BUY_CALL",
                "strategy": "breakout_retest",
                "timeframe": "5m",
                "confidence": 0.7,
                "reasoning": ["Wrong domain"],
            }
        )


async def test_openai_provider_model_discovery_structured_trade_and_reasoning_params() -> None:
    captured_bodies: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("authorization") == "Bearer sk-test-openai-key-1234"
        if req.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "gpt-4.1-mini"},
                        {"id": "o4-mini"},
                        {"id": "text-embedding-3-small"},
                        {"id": "whisper-1"},
                        {"id": "dall-e-3"},
                    ]
                },
            )
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode("utf-8"))
            captured_bodies.append(body)
            payload = {
                "agent_id": "gold_day_trader",
                "symbol": "XAU/USD",
                "timestamp": "2026-12-22T15:00:00Z",
                "market_regime": "bullish_trend",
                "decision": "BUY",
                "strategy": "breakout_retest",
                "timeframe": "5m",
                "confidence": 0.76,
                "entry": {"order_type": "LIMIT", "price": "2650.50"},
                "stop_loss": "2647.50",
                "take_profit": "2656.50",
                "risk_reward_ratio": "2.0",
                "validity_seconds": 90,
                "reasoning": ["London-NY overlap breakout hold"],
                "risk_flags": [],
                "requires_risk_validation": True,
            }
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(payload)}}],
                    "usage": {
                        "prompt_tokens": 1000,
                        "completion_tokens": 250,
                        "total_tokens": 1250,
                    },
                },
            )
        return httpx.Response(404)

    prov = OpenAIProvider(
        "sk-test-openai-key-1234",
        transport=httpx.MockTransport(handler),
    )
    conn = await prov.test_connection()
    assert conn.ok is True
    model_ids = [m.id for m in conn.discovered_models]
    assert model_ids == ["gpt-4.1-mini", "o4-mini"]
    assert conn.default_recommended_model == "gpt-4.1-mini"

    t_ctx = TradeContext(agent_id="gold_day_trader", market=_sample_market_ctx())
    res = await prov.evaluate_trade(t_ctx, model="o4-mini", temperature=0.3)
    assert res.output.decision is DecisionAction.BUY
    assert res.output.market_regime is MarketRegimeLabel.BULLISH_TREND
    assert res.usage.total_tokens == 1250
    assert res.usage.estimated_cost_usd == estimate_cost_usd(
        "openai", "o4-mini", prompt_tokens=1000, completion_tokens=250
    )
    # Reasoning model o4-mini must NOT send temperature
    assert "temperature" not in captured_bodies[0]
    assert "max_completion_tokens" in captured_bodies[0]


async def test_gemini_provider_uses_header_auth_and_validates_options_and_review() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        # CRITICAL SECURITY CHECK: API key must be in x-goog-api-key header, NEVER in URL query!
        assert "key=" not in str(req.url)
        assert req.headers.get("x-goog-api-key") == "AIzaSyTestGeminiKey123456"

        if req.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash",
                            "displayName": "Gemini 2.5 Flash",
                            "supportedGenerationMethods": ["generateContent"],
                            "inputTokenLimit": 1048576,
                        },
                        {
                            "name": "models/text-embedding-004",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ]
                },
            )
        if ":generateContent" in req.url.path:
            req_json = json.loads(req.content.decode("utf-8"))
            prompt_blob = json.dumps(req_json)
            if "eligible_contracts" in prompt_blob:
                out_obj = {
                    "agent_id": "options_trader",
                    "underlying": "SPY",
                    "timestamp": "2026-12-22T15:00:00Z",
                    "market_regime": "breakout",
                    "decision": "BUY_CALL",
                    "contract_id": "SPY   270115C00600000",
                    "expiration": "2027-01-15",
                    "strike": "600",
                    "quantity": 1,
                    "limit_price": "1.20",
                    "estimated_total_cost": "121.00",
                    "confidence": 0.72,
                    "strategy": "opening_range_breakout",
                    "validity_seconds": 60,
                    "exit_conditions": {
                        "profit_target_percent": "25",
                        "stop_loss_percent": "15",
                    },
                    "reasoning": ["ORB breakout + high liquidity"],
                    "risk_flags": [],
                    "requires_risk_validation": True,
                }
            else:
                out_obj = {
                    "trade_id": "tr-1",
                    "symbol": "XAU/USD",
                    "entry_valid": True,
                    "strategy_followed": True,
                    "regime_accurate": True,
                    "stop_appropriate": True,
                    "exit_appropriate": True,
                    "ai_value_added": True,
                    "summary": "Clean breakout retest execution.",
                    "contributing_factors": ["Tight spread"],
                    "improvement_observations": ["Trail stop after 1.5R"],
                    "advisory_only": True,
                }
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": json.dumps(out_obj)}]}}],
                    "usageMetadata": {
                        "promptTokenCount": 800,
                        "candidatesTokenCount": 200,
                        "totalTokenCount": 1000,
                    },
                },
            )
        return httpx.Response(404)

    prov = GeminiProvider(
        "AIzaSyTestGeminiKey123456",
        transport=httpx.MockTransport(handler),
    )
    models = await prov.get_available_models()
    assert [m.id for m in models] == ["gemini-2.5-flash"]

    opt_ctx = OptionsContext(
        agent_id="options_trader",
        underlying="SPY",
        as_of=datetime(2026, 12, 22, 15, 0, tzinfo=UTC),
        underlying_price=Decimal("599.50"),
        available_buying_power_usd=Decimal("500"),
        settled_cash_usd=Decimal("500"),
        eligible_contracts=[
            OptionsContractCandidateContext(
                contract_id="SPY   270115C00600000",
                expiration="2027-01-15",
                dte=24,
                right="call",
                strike=Decimal("600"),
                bid=Decimal("1.18"),
                ask=Decimal("1.20"),
                spread_pct=Decimal("1.68"),
                volume=1400,
                open_interest=9200,
                delta=Decimal("0.51"),
                estimated_debit_usd=Decimal("120.00"),
                estimated_fees_usd=Decimal("1.00"),
                selector_score=Decimal("88.5"),
            )
        ],
    )
    opt_res = await prov.analyze_options(opt_ctx, model="gemini-2.5-flash")
    assert opt_res.output.decision == "BUY_CALL"
    assert opt_res.output.contract_id == "SPY   270115C00600000"
    assert opt_res.usage.total_tokens == 1000

    rev_ctx = TradeReviewContext(
        trade_id="tr-1",
        domain="gold",
        symbol="XAU/USD",
        strategy="breakout_retest",
        side_or_action="BUY",
        entry_time=datetime(2026, 12, 22, 14, 0, tzinfo=UTC),
        exit_time=datetime(2026, 12, 22, 14, 25, tzinfo=UTC),
        entry_price=Decimal("2650.00"),
        exit_price=Decimal("2656.00"),
        quantity=Decimal("0.10"),
        gross_pnl_usd=Decimal("60.00"),
        fees_usd=Decimal("0.70"),
        net_pnl_usd=Decimal("59.30"),
    )
    rev_res = await prov.review_trade(rev_ctx, model="gemini-2.5-flash")
    assert rev_res.output.advisory_only is True
    assert rev_res.output.entry_valid is True


async def test_provider_failure_modes_auth_ratelimit_and_malformed_json() -> None:
    calls = 0

    def rate_limit_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"retry-after": "0.05"}, text="rate limit")

    prov_429 = OpenAIProvider(
        "sk-test-1234567890abcd",
        max_retries=1,
        transport=httpx.MockTransport(rate_limit_handler),
    )
    with pytest.raises(AIProviderRateLimitError):
        await prov_429.get_available_models()
    assert calls == 2  # initial + 1 bounded retry

    # 401 must fail immediately with 0 retries
    auth_calls = 0

    def auth_fail_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(401, text="invalid_api_key sk-test-1234567890abcd")

    prov_401 = OpenAIProvider(
        "sk-test-1234567890abcd",
        max_retries=2,
        transport=httpx.MockTransport(auth_fail_handler),
    )
    with pytest.raises(AIProviderAuthError):
        await prov_401.get_available_models()
    assert auth_calls == 1

    # Malformed LLM JSON must raise AIProviderMalformedOutputError (never synthesize a signal!)
    def bad_json_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{not valid json"}}]},
        )

    prov_bad = OpenAIProvider(
        "sk-test-1234567890abcd",
        transport=httpx.MockTransport(bad_json_handler),
    )
    with pytest.raises(AIProviderMalformedOutputError):
        await prov_bad.analyze_market(_sample_market_ctx(), model="gpt-4.1-mini")
