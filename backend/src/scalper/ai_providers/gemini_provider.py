"""Google Gemini provider adapter (``https://generativelanguage.googleapis.com/v1beta``).

Security note: Authenticates strictly via ``x-goog-api-key`` HTTP header rather than
``?key=...`` query strings so URLs in logs or exception tracebacks can never leak API keys.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from pydantic import BaseModel

from scalper.ai_providers.base import (
    AIProviderError,
    ProviderCallResult,
    parse_and_validate_json,
    request_with_bounded_backoff,
    sanitize_provider_message,
)
from scalper.ai_providers.pricing import estimate_cost_usd, lookup_model_rate
from scalper.ai_providers.prompts import build_task_messages
from scalper.ai_providers.schemas import (
    ConnectionResult,
    MarketAnalysisOutput,
    MarketContext,
    ModelInfo,
    OptionsContext,
    OptionsDecisionOutput,
    TokenUsage,
    TradeContext,
    TradeDecisionOutput,
    TradeReviewContext,
    TradeReviewOutput,
)

_EXCLUDED_GEMINI_SUBSTRINGS: tuple[str, ...] = (
    "embedding",
    "aqa",
    "imagen",
    "veo",
    "tts",
    "audio",
    "vision",
)


def _pick_recommended_gemini_model(models: list[ModelInfo]) -> str | None:
    ids = [m.id for m in models]
    for candidate in (
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash",
        "gemini-1.5-pro",
    ):
        if candidate in ids:
            return candidate
    for mid in ids:
        if mid.startswith("gemini-2.5"):
            return mid
    return ids[0] if ids else None


class GeminiProvider:
    """Async Google Gemini adapter supporting dynamic model discovery & JSON mode."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._transport = transport

    @property
    def name(self) -> str:
        return "gemini"

    def _headers(self) -> dict[str, str]:
        return {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }

    async def get_available_models(self) -> list[ModelInfo]:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await request_with_bounded_backoff(
                lambda: client.get(f"{self._base_url}/models", headers=self._headers()),
                provider=self.name,
                max_retries=self._max_retries,
            )
        payload: Any = resp.json()
        raw_items = payload.get("models", []) if isinstance(payload, dict) else []
        seen: set[str] = set()
        models: list[ModelInfo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            methods = item.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(item.get("name", "")).strip()
            mid = raw_name.removeprefix("models/")
            if not mid or mid in seen or not mid.startswith("gemini-"):
                continue
            if any(bad in mid.lower() for bad in _EXCLUDED_GEMINI_SUBSTRINGS):
                continue
            seen.add(mid)
            spec = lookup_model_rate("gemini", mid)
            ctx_win = item.get("inputTokenLimit")
            disp = str(item.get("displayName") or mid)
            models.append(
                ModelInfo(
                    id=mid,
                    display_name=disp,
                    provider="gemini",
                    supports_structured_outputs=True,
                    supports_temperature=True,
                    context_window=int(ctx_win)
                    if isinstance(ctx_win, int)
                    else spec.context_window,
                    input_cost_per_1m_usd=spec.input_per_1m_usd,
                    output_cost_per_1m_usd=spec.output_per_1m_usd,
                )
            )
        models.sort(
            key=lambda m: (
                0 if m.id.startswith("gemini-2.5") else (1 if m.id.startswith("gemini-2.0") else 2),
                m.id,
            )
        )
        return models

    async def test_connection(self) -> ConnectionResult:
        t0 = time.perf_counter()
        try:
            models = await self.get_available_models()
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            rec = _pick_recommended_gemini_model(models)
            return ConnectionResult(
                ok=True,
                provider="gemini",
                latency_ms=elapsed_ms,
                discovered_models=models,
                default_recommended_model=rec,
                message=f"Connected to Google Gemini ({len(models)} compatible models discovered).",
            )
        except AIProviderError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return ConnectionResult(
                ok=False,
                provider="gemini",
                latency_ms=elapsed_ms,
                error_code=exc.code,
                message=sanitize_provider_message(str(exc)),
            )

    async def _complete_structured[T: BaseModel](
        self,
        *,
        task_description: str,
        context_model: BaseModel,
        output_schema_cls: type[T],
        model: str,
        system_prompt: str | None,
        temperature: float,
        max_output_tokens: int,
    ) -> ProviderCallResult[T]:
        clean_model = model.strip().removeprefix("models/")
        sys_text, user_text = build_task_messages(
            task_description=task_description,
            context_model=context_model,
            output_schema_cls=output_schema_cls,
            custom_system_prompt=system_prompt,
        )
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": sys_text}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": max(0.0, min(2.0, float(temperature))),
                "maxOutputTokens": max(64, int(max_output_tokens)),
            },
        }
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await request_with_bounded_backoff(
                lambda: client.post(
                    f"{self._base_url}/models/{clean_model}:generateContent",
                    headers=self._headers(),
                    json=body,
                ),
                provider=self.name,
                max_retries=self._max_retries,
            )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        data: Any = resp.json()
        candidates = data.get("candidates", []) if isinstance(data, dict) else []
        raw_text = ""
        if candidates and isinstance(candidates[0], dict):
            content = candidates[0].get("content", {})
            parts = content.get("parts", []) if isinstance(content, dict) else []
            raw_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))

        usage_meta = data.get("usageMetadata", {}) if isinstance(data, dict) else {}
        prompt_tok = int(usage_meta.get("promptTokenCount", 0) or 0)
        comp_tok = int(usage_meta.get("candidatesTokenCount", 0) or 0)
        tot_tok = int(usage_meta.get("totalTokenCount", prompt_tok + comp_tok) or 0)
        cost = estimate_cost_usd(
            "gemini",
            clean_model,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
        )
        validated = parse_and_validate_json(raw_text, output_schema_cls, provider=self.name)
        return ProviderCallResult(
            output=validated,
            usage=TokenUsage(
                prompt_tokens=prompt_tok,
                completion_tokens=comp_tok,
                total_tokens=tot_tok,
                estimated_cost_usd=cost,
                latency_ms=latency_ms,
            ),
            provider=self.name,
            model=clean_model,
        )

    async def analyze_market(
        self,
        context: MarketContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[MarketAnalysisOutput]:
        return await self._complete_structured(
            task_description=(
                "Analyze current market structure, regime, levels, and data freshness."
            ),
            context_model=context,
            output_schema_cls=MarketAnalysisOutput,
            model=model,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )

    async def evaluate_trade(
        self,
        context: TradeContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[TradeDecisionOutput]:
        return await self._complete_structured(
            task_description=(
                "Evaluate spot/gold trading context and emit a validated TradeDecisionOutput."
            ),
            context_model=context,
            output_schema_cls=TradeDecisionOutput,
            model=model,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )

    async def analyze_options(
        self,
        context: OptionsContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[OptionsDecisionOutput]:
        return await self._complete_structured(
            task_description=(
                "Evaluate pre-filtered eligible option contracts (long CALL/PUT only) "
                "or emit NO_TRADE if no contract satisfies liquidity, affordability, "
                "and strategy edge."
            ),
            context_model=context,
            output_schema_cls=OptionsDecisionOutput,
            model=model,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )

    async def review_trade(
        self,
        context: TradeReviewContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[TradeReviewOutput]:
        return await self._complete_structured(
            task_description=(
                "Review the completed trade execution, regime accuracy, "
                "stop/exit discipline, and lessons."
            ),
            context_model=context,
            output_schema_cls=TradeReviewOutput,
            model=model,
            system_prompt=system_prompt,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
