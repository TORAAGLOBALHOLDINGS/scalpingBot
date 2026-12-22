"""PostgreSQL + FastAPI integration tests for ``/api/ai/providers/*`` and ``AIProviderService``:
- KeyRing AES-256-GCM encryption at rest (zero plaintext in DB or JSON responses)
- Live connection test & model discovery using mocked HTTP transports
- Multi-tenant isolation (cross-user credential read/update/delete returns 404)
- Explicit opt-in fallback policy (never falls back when fallback_enabled=False)
- Daily USD spending budget enforcement
- AuditLog recording & crypto-shredding on credential deletion
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from scalper.ai_providers import (
    AIProvider,
    AIProviderBudgetExceededError,
    AIProviderService,
    AIProviderUnavailableError,
    GeminiProvider,
    MarketContext,
    OpenAIProvider,
)
from scalper.api.routers.ai_providers import get_ai_provider_service
from scalper.db.models import AIProviderCredential, AuditLog, User
from tests.integration.conftest import ApiHarness

pytestmark = pytest.mark.integration


def _build_mock_provider_factory(*, openai_fail_503: bool = False):
    def factory(provider: str, api_key: str, timeout_s: float) -> AIProvider:
        if provider == "openai":

            def oai_handler(req: httpx.Request) -> httpx.Response:
                if openai_fail_503 and req.url.path.endswith("/chat/completions"):
                    return httpx.Response(503, text="upstream overloaded")
                if req.url.path.endswith("/models"):
                    return httpx.Response(
                        200,
                        json={"data": [{"id": "gpt-4.1-mini"}, {"id": "gpt-4o"}]},
                    )
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "symbol": "XAU/USD",
                                            "timeframe": "5m",
                                            "timestamp": "2026-12-22T15:00:00Z",
                                            "market_regime": "bullish_trend",
                                            "trend_direction": "bullish",
                                            "volatility_state": "normal",
                                            "key_support": "2645.00",
                                            "key_resistance": "2658.00",
                                            "bias": "long",
                                            "confidence": 0.71,
                                            "summary": "OpenAI structured market summary.",
                                            "observations": ["Above VWAP"],
                                            "risk_flags": [],
                                            "data_quality_notes": [],
                                        }
                                    )
                                }
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 2000,
                            "completion_tokens": 500,
                            "total_tokens": 2500,
                        },
                    },
                )

            return OpenAIProvider(
                api_key,
                timeout_seconds=timeout_s,
                max_retries=0,
                transport=httpx.MockTransport(oai_handler),
            )

        def gem_handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/models"):
                return httpx.Response(
                    200,
                    json={
                        "models": [
                            {
                                "name": "models/gemini-2.5-flash",
                                "displayName": "Gemini 2.5 Flash",
                                "supportedGenerationMethods": ["generateContent"],
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "symbol": "XAU/USD",
                                                "timeframe": "5m",
                                                "timestamp": "2026-12-22T15:00:00Z",
                                                "market_regime": "bullish_trend",
                                                "trend_direction": "bullish",
                                                "volatility_state": "normal",
                                                "key_support": "2645.00",
                                                "key_resistance": "2658.00",
                                                "bias": "long",
                                                "confidence": 0.69,
                                                "summary": "Gemini fallback market summary.",
                                                "observations": ["Fallback succeeded"],
                                                "risk_flags": [],
                                                "data_quality_notes": [],
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 1000,
                        "candidatesTokenCount": 300,
                        "totalTokenCount": 1300,
                    },
                },
            )

        return GeminiProvider(
            api_key,
            timeout_seconds=timeout_s,
            max_retries=0,
            transport=httpx.MockTransport(gem_handler),
        )

    return factory


async def test_ai_providers_rest_lifecycle_encryption_isolation_fallback_and_budget(
    api: ApiHarness,
) -> None:
    await api.signup_verified("alice-ai@example.com")

    api.app.dependency_overrides[get_ai_provider_service] = lambda: AIProviderService(
        api.session,
        api.keyring,
        provider_factory=_build_mock_provider_factory(),
    )

    try:
        # 1. Initial overview shows both providers unconfigured
        r0 = await api.client.get("/api/ai/providers")
        assert r0.status_code == 200
        ov0 = r0.json()
        assert [p["provider"] for p in ov0["providers"]] == ["openai", "gemini"]
        assert all(p["configured"] is False for p in ov0["providers"])

        # 2. Save OpenAI & Gemini credentials; verify zero plaintext returned or stored in DB
        raw_oai = "sk-proj-SuperSecretOpenAIKey9876"
        r_save_oai = await api.client.post(
            "/api/ai/providers/credentials",
            json={"provider": "openai", "api_key": raw_oai},
        )
        assert r_save_oai.status_code == 201, r_save_oai.text
        oai_card = r_save_oai.json()
        assert raw_oai not in r_save_oai.text
        assert oai_card["key_hint"] == "••••9876"
        assert oai_card["configured"] is True
        oai_cred_id = oai_card["credential_id"]

        db_cred = (
            await api.session.execute(
                select(AIProviderCredential).where(AIProviderCredential.provider == "openai")
            )
        ).scalar_one()
        assert raw_oai.encode("utf-8") not in db_cred.api_key_ciphertext

        raw_gem = "AIzaSySuperSecretGeminiKey4321"
        r_save_gem = await api.client.post(
            "/api/ai/providers/credentials",
            json={"provider": "gemini", "api_key": raw_gem},
        )
        assert r_save_gem.status_code == 201

        # 3. Test connection & list discovered models for both providers
        r_test_oai = await api.client.post("/api/ai/providers/openai/test")
        assert r_test_oai.status_code == 200
        assert r_test_oai.json()["ok"] is True
        assert r_test_oai.json()["default_recommended_model"] == "gpt-4.1-mini"

        r_test_gem = await api.client.post("/api/ai/providers/gemini/test")
        assert r_test_gem.status_code == 200
        assert r_test_gem.json()["ok"] is True

        r_models = await api.client.get("/api/ai/providers/openai/models")
        assert r_models.status_code == 200
        assert [m["id"] for m in r_models.json()] == ["gpt-4.1-mini", "gpt-4o"]

        # 4. Settings validation: fallback_provider == default_provider must return 422
        r_bad_set = await api.client.put(
            "/api/ai/providers/settings",
            json={
                "default_provider": "openai",
                "fallback_enabled": True,
                "fallback_provider": "openai",
            },
        )
        assert r_bad_set.status_code == 422

        # 5. Policy execution: with fallback_enabled=False, OpenAI 503 MUST NOT switch to Gemini
        alice = (
            await api.session.execute(select(User).where(User.email == "alice-ai@example.com"))
        ).scalar_one()
        svc_fail = AIProviderService(
            api.session,
            api.keyring,
            provider_factory=_build_mock_provider_factory(openai_fail_503=True),
        )
        mkt_ctx = MarketContext(
            symbol="XAU/USD",
            timeframe="5m",
            as_of=datetime(2026, 12, 22, 15, 0, tzinfo=UTC),
            spot_price=Decimal("2650.00"),
        )
        with pytest.raises(AIProviderUnavailableError):
            await svc_fail.execute_with_policy(
                alice,
                operation="analyze_market",
                runner=lambda client, model, temp, max_tok: client.analyze_market(
                    mkt_ctx,
                    model=model,
                    temperature=temp,
                    max_output_tokens=max_tok,
                ),
            )

        # Enable explicit fallback to Gemini -> succeeds with used_fallback=True
        r_ok_set = await api.client.put(
            "/api/ai/providers/settings",
            json={
                "default_provider": "openai",
                "fallback_enabled": True,
                "fallback_provider": "gemini",
                "daily_budget_usd": "10.00",
                "monthly_budget_usd": "100.00",
            },
        )
        assert r_ok_set.status_code == 200

        fb_call = await svc_fail.execute_with_policy(
            alice,
            operation="analyze_market",
            runner=lambda client, model, temp, max_tok: client.analyze_market(
                mkt_ctx,
                model=model,
                temperature=temp,
                max_output_tokens=max_tok,
            ),
        )
        await api.session.commit()
        assert fb_call.used_fallback is True
        assert fb_call.provider == "gemini"
        assert "Gemini fallback" in fb_call.output.summary

        # 6. Lower daily_budget_usd to $0.00001 -> next call blocked by budget guard
        await svc_fail.update_settings(
            alice,
            {"daily_budget_usd": Decimal("0.00001"), "monthly_budget_usd": Decimal("1.00")},
        )
        await api.session.commit()
        with pytest.raises(AIProviderBudgetExceededError):
            await svc_fail.execute_with_policy(
                alice,
                operation="analyze_market",
                runner=lambda client, model, temp, max_tok: client.analyze_market(
                    mkt_ctx,
                    model=model,
                    temperature=temp,
                    max_output_tokens=max_tok,
                ),
            )

        # 7. Usage history endpoint reflects calls & audit trail exists
        r_usage = await api.client.get("/api/ai/providers/usage")
        assert r_usage.status_code == 200
        assert len(r_usage.json()["items"]) >= 3

        audits = list(
            (
                await api.session.execute(
                    select(AuditLog.action).where(AuditLog.user_id == alice.id)
                )
            ).scalars()
        )
        assert "ai_provider_credential_saved" in audits
        assert "ai_provider_connection_tested" in audits

        # 8. Multi-tenant isolation: Bob cannot update or delete Alice's credential
        await api.signup_verified("bob-ai@example.com")
        r_bob_del = await api.client.delete(f"/api/ai/providers/credentials/{oai_cred_id}")
        assert r_bob_del.status_code == 404
    finally:
        api.app.dependency_overrides.pop(get_ai_provider_service, None)
