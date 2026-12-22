"""Common ``AIProvider`` protocol, error hierarchy, JSON extraction, and bounded backoff."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ValidationError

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

_SECRET_REDACT_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{10,}|AIza[0-9A-Za-z_\-]{15,}|Bearer\s+[A-Za-z0-9._\-]+)",
    re.IGNORECASE,
)


def sanitize_provider_message(text: str, *, max_len: int = 320) -> str:
    """Strip any potential API key fragments before logging or storing errors."""
    cleaned = _SECRET_REDACT_RE.sub("[REDACTED]", text or "").strip()
    return cleaned[:max_len]


class AIProviderError(Exception):
    """Base error for LLM provider failures (NEVER treated as a trading signal)."""

    code: str = "ai_provider_error"

    def __init__(self, message: str, *, provider: str, retryable: bool = False) -> None:
        super().__init__(sanitize_provider_message(message))
        self.provider = provider
        self.retryable = retryable


class AIProviderNotConfiguredError(AIProviderError):
    code = "ai_provider_not_configured"


class AIProviderAuthError(AIProviderError):
    code = "ai_provider_auth_failed"


class AIProviderRateLimitError(AIProviderError):
    code = "ai_provider_rate_limited"

    def __init__(
        self, message: str, *, provider: str, retry_after_seconds: float | None = None
    ) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.retry_after_seconds = retry_after_seconds


class AIProviderTimeoutError(AIProviderError):
    code = "ai_provider_timeout"

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class AIProviderUnavailableError(AIProviderError):
    code = "ai_provider_unavailable"

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class AIProviderMalformedOutputError(AIProviderError):
    code = "ai_provider_malformed_output"


class AIProviderBudgetExceededError(AIProviderError):
    code = "ai_provider_budget_exceeded"


@dataclass(frozen=True, slots=True)
class ProviderCallResult[T: BaseModel]:
    output: T
    usage: TokenUsage
    provider: str
    model: str
    used_fallback: bool = False


@runtime_checkable
class AIProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def test_connection(self) -> ConnectionResult: ...

    async def get_available_models(self) -> list[ModelInfo]: ...

    async def analyze_market(
        self,
        context: MarketContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[MarketAnalysisOutput]: ...

    async def evaluate_trade(
        self,
        context: TradeContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[TradeDecisionOutput]: ...

    async def analyze_options(
        self,
        context: OptionsContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[OptionsDecisionOutput]: ...

    async def review_trade(
        self,
        context: TradeReviewContext,
        *,
        model: str,
        system_prompt: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
    ) -> ProviderCallResult[TradeReviewOutput]: ...


def parse_and_validate_json[T: BaseModel](
    raw_text: str,
    schema_cls: type[T],
    *,
    provider: str,
) -> T:
    """Parse strict JSON text (stripping optional markdown fences) and validate with Pydantic."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    if not cleaned:
        raise AIProviderMalformedOutputError("Provider returned empty output", provider=provider)
    try:
        parsed: Any = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AIProviderMalformedOutputError(
            f"Invalid JSON payload from {provider}: {exc.msg}",
            provider=provider,
        ) from exc
    if not isinstance(parsed, dict):
        raise AIProviderMalformedOutputError(
            f"Expected JSON object from {provider}, got {type(parsed).__name__}",
            provider=provider,
        )
    try:
        return schema_cls.model_validate(parsed)
    except ValidationError as exc:
        first_err = exc.errors()[0] if exc.errors() else {"msg": "schema mismatch"}
        loc = ".".join(str(p) for p in first_err.get("loc", ()))
        raise AIProviderMalformedOutputError(
            f"Schema validation failed at {loc or 'root'}: {first_err.get('msg')}",
            provider=provider,
        ) from exc


async def request_with_bounded_backoff(
    call: Callable[[], Awaitable[httpx.Response]],
    *,
    provider: str,
    max_retries: int = 2,
    base_delay_seconds: float = 0.35,
    max_delay_seconds: float = 3.0,
) -> httpx.Response:
    """Execute an outbound HTTP call with bounded exponential backoff on 429/5xx/timeouts."""
    attempt = 0
    while True:
        try:
            resp = await call()
        except httpx.TimeoutException as exc:
            if attempt >= max_retries:
                raise AIProviderTimeoutError(
                    f"{provider} request timed out after {attempt + 1} attempt(s)",
                    provider=provider,
                ) from exc
            await asyncio.sleep(min(max_delay_seconds, base_delay_seconds * (2**attempt)))
            attempt += 1
            continue
        except httpx.TransportError as exc:
            if attempt >= max_retries:
                raise AIProviderUnavailableError(
                    f"{provider} network transport failure: {type(exc).__name__}",
                    provider=provider,
                ) from exc
            await asyncio.sleep(min(max_delay_seconds, base_delay_seconds * (2**attempt)))
            attempt += 1
            continue

        if resp.status_code in {401, 403}:
            raise AIProviderAuthError(
                f"{provider} rejected credentials (HTTP {resp.status_code})",
                provider=provider,
            )
        if resp.status_code == 429:
            retry_hdr = resp.headers.get("retry-after")
            retry_after: float | None = None
            if retry_hdr:
                try:
                    retry_after = float(retry_hdr)
                except ValueError:
                    retry_after = None
            if attempt >= max_retries:
                raise AIProviderRateLimitError(
                    f"{provider} rate limit exceeded (HTTP 429)",
                    provider=provider,
                    retry_after_seconds=retry_after,
                )
            wait_s = min(
                max_delay_seconds,
                retry_after if retry_after is not None else base_delay_seconds * (2**attempt),
            )
            await asyncio.sleep(max(0.05, wait_s))
            attempt += 1
            continue
        if resp.status_code >= 500:
            if attempt >= max_retries:
                raise AIProviderUnavailableError(
                    f"{provider} upstream server error (HTTP {resp.status_code})",
                    provider=provider,
                )
            await asyncio.sleep(min(max_delay_seconds, base_delay_seconds * (2**attempt)))
            attempt += 1
            continue
        if resp.status_code >= 400:
            detail = sanitize_provider_message(resp.text, max_len=240)
            raise AIProviderError(
                f"{provider} returned HTTP {resp.status_code}: {detail}",
                provider=provider,
                retryable=False,
            )
        return resp
