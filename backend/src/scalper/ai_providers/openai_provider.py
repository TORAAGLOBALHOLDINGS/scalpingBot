"""OpenAI provider adapter (``https://api.openai.com/v1``) implementing ``AIProvider``."""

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

_EXCLUDED_OPENAI_MODEL_SUBSTRINGS: tuple[str, ...] = (
    "embedding",
    "whisper",
    "tts",
    "dall-e",
    "moderation",
    "babbage",
    "davinci",
    "audio",
    "realtime",
    "transcribe",
    "image",
    "search",
)

_PREFERRED_OPENAI_PREFIXES: tuple[str, ...] = (
    "gpt-4.1",
    "gpt-4o",
    "o4-mini",
    "o3",
    "gpt-5",
    "o1",
)


def _is_chat_capable_openai_model(model_id: str) -> bool:
    low = model_id.lower()
    if any(bad in low for bad in _EXCLUDED_OPENAI_MODEL_SUBSTRINGS):
        return False
    return low.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-"))


def _pick_recommended_openai_model(models: list[ModelInfo]) -> str | None:
    ids = [m.id for m in models]
    for candidate in ("gpt-4.1-mini", "gpt-4o-mini", "gpt-4.1", "gpt-4o", "o4-mini"):
        if candidate in ids:
            return candidate
    for pref in _PREFERRED_OPENAI_PREFIXES:
        for mid in ids:
            if mid.startswith(pref):
                return mid
    return ids[0] if ids else None


class OpenAIProvider:
    """Async OpenAI adapter supporting dynamic model discovery & strict JSON validation."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.openai.com/v1",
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
        return "openai"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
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
        raw_items = payload.get("data", []) if isinstance(payload, dict) else []
        seen: set[str] = set()
        models: list[ModelInfo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id", "")).strip()
            if not mid or mid in seen or not _is_chat_capable_openai_model(mid):
                continue
            seen.add(mid)
            spec = lookup_model_rate("openai", mid)
            models.append(
                ModelInfo(
                    id=mid,
                    display_name=mid,
                    provider="openai",
                    supports_structured_outputs=True,
                    supports_temperature=spec.supports_temperature,
                    context_window=spec.context_window,
                    input_cost_per_1m_usd=spec.input_per_1m_usd,
                    output_cost_per_1m_usd=spec.output_per_1m_usd,
                )
            )
        models.sort(
            key=lambda m: (
                0 if any(m.id.startswith(p) for p in _PREFERRED_OPENAI_PREFIXES) else 1,
                m.id,
            )
        )
        return models

    async def test_connection(self) -> ConnectionResult:
        t0 = time.perf_counter()
        try:
            models = await self.get_available_models()
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            rec = _pick_recommended_openai_model(models)
            return ConnectionResult(
                ok=True,
                provider="openai",
                latency_ms=elapsed_ms,
                discovered_models=models,
                default_recommended_model=rec,
                message=f"Connected to OpenAI ({len(models)} compatible models discovered).",
            )
        except AIProviderError as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return ConnectionResult(
                ok=False,
                provider="openai",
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
        sys_text, user_text = build_task_messages(
            task_description=task_description,
            context_model=context_model,
            output_schema_cls=output_schema_cls,
            custom_system_prompt=system_prompt,
        )
        rate_spec = lookup_model_rate("openai", model)
        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_text},
                {"role": "user", "content": user_text},
            ],
            "response_format": {"type": "json_object"},
        }
        if rate_spec.supports_temperature:
            body["temperature"] = max(0.0, min(2.0, float(temperature)))
            body["max_tokens"] = max(64, int(max_output_tokens))
        else:
            body["max_completion_tokens"] = max(64, int(max_output_tokens))

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await request_with_bounded_backoff(
                lambda: client.post(
                    f"{self._base_url}/chat/completions",
                    headers=self._headers(),
                    json=body,
                ),
                provider=self.name,
                max_retries=self._max_retries,
            )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        data: Any = resp.json()
        choices = data.get("choices", []) if isinstance(data, dict) else []
        first_msg = (
            choices[0].get("message", {}) if choices and isinstance(choices[0], dict) else {}
        )
        raw_content = str(first_msg.get("content") or "")

        usage_raw = data.get("usage", {}) if isinstance(data, dict) else {}
        prompt_tok = int(usage_raw.get("prompt_tokens", 0) or 0)
        comp_tok = int(usage_raw.get("completion_tokens", 0) or 0)
        tot_tok = int(usage_raw.get("total_tokens", prompt_tok + comp_tok) or 0)
        cost = estimate_cost_usd(
            "openai",
            model,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
        )
        validated = parse_and_validate_json(raw_content, output_schema_cls, provider=self.name)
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
            model=model,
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
