"""Decimal-safe per-1M-token USD pricing table & model capability heuristics.

Model names are NEVER hardcoded into business logic; this table enriches dynamically
discovered models from ``GET /v1/models`` (OpenAI) and ``GET /v1beta/models`` (Gemini)
with transparent input/output token cost estimates, falling back conservatively for
newly released models so budget circuit breakers always remain active.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

ONE_MILLION = Decimal("1000000")


@dataclass(frozen=True, slots=True)
class ModelRateSpec:
    prefix: str
    input_per_1m_usd: Decimal
    output_per_1m_usd: Decimal
    context_window: int | None
    supports_temperature: bool = True


_OPENAI_PREFIX_RATES: tuple[ModelRateSpec, ...] = (
    ModelRateSpec("gpt-4.1-nano", Decimal("0.10"), Decimal("0.40"), 1_047_576),
    ModelRateSpec("gpt-4.1-mini", Decimal("0.40"), Decimal("1.60"), 1_047_576),
    ModelRateSpec("gpt-4.1", Decimal("2.00"), Decimal("8.00"), 1_047_576),
    ModelRateSpec("gpt-4o-mini", Decimal("0.15"), Decimal("0.60"), 128_000),
    ModelRateSpec("gpt-4o", Decimal("2.50"), Decimal("10.00"), 128_000),
    ModelRateSpec("o4-mini", Decimal("1.10"), Decimal("4.40"), 200_000, False),
    ModelRateSpec("o3-mini", Decimal("1.10"), Decimal("4.40"), 200_000, False),
    ModelRateSpec("o3", Decimal("2.00"), Decimal("8.00"), 200_000, False),
    ModelRateSpec("o1-mini", Decimal("1.10"), Decimal("4.40"), 128_000, False),
    ModelRateSpec("o1", Decimal("15.00"), Decimal("60.00"), 200_000, False),
    ModelRateSpec("gpt-5-mini", Decimal("0.40"), Decimal("1.60"), 400_000),
    ModelRateSpec("gpt-5", Decimal("2.50"), Decimal("10.00"), 400_000),
)

_GEMINI_PREFIX_RATES: tuple[ModelRateSpec, ...] = (
    ModelRateSpec("gemini-2.5-flash-lite", Decimal("0.10"), Decimal("0.40"), 1_048_576),
    ModelRateSpec("gemini-2.5-flash", Decimal("0.30"), Decimal("2.50"), 1_048_576),
    ModelRateSpec("gemini-2.5-pro", Decimal("1.25"), Decimal("10.00"), 1_048_576),
    ModelRateSpec("gemini-2.0-flash-lite", Decimal("0.075"), Decimal("0.30"), 1_048_576),
    ModelRateSpec("gemini-2.0-flash", Decimal("0.10"), Decimal("0.40"), 1_048_576),
    ModelRateSpec("gemini-1.5-flash", Decimal("0.075"), Decimal("0.30"), 1_048_576),
    ModelRateSpec("gemini-1.5-pro", Decimal("1.25"), Decimal("5.00"), 2_097_152),
    ModelRateSpec("gemini-3", Decimal("1.25"), Decimal("10.00"), 1_048_576),
)

_DEFAULT_FALLBACK_SPEC = ModelRateSpec("default", Decimal("2.00"), Decimal("8.00"), 128_000)


def lookup_model_rate(provider: str, model_id: str) -> ModelRateSpec:
    norm = model_id.lower().strip().removeprefix("models/")
    table = _OPENAI_PREFIX_RATES if provider == "openai" else _GEMINI_PREFIX_RATES
    for spec in table:
        if norm == spec.prefix or norm.startswith(f"{spec.prefix}-"):
            return spec
    # Reasoning models prefixed o1/o3/o4 reject temperature parameter on OpenAI
    if provider == "openai" and norm.startswith(("o1", "o3", "o4")):
        return ModelRateSpec(
            norm, Decimal("2.00"), Decimal("8.00"), 200_000, supports_temperature=False
        )
    return _DEFAULT_FALLBACK_SPEC


def estimate_cost_usd(
    provider: str,
    model_id: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
) -> Decimal:
    spec = lookup_model_rate(provider, model_id)
    in_cost = (Decimal(max(0, prompt_tokens)) * spec.input_per_1m_usd) / ONE_MILLION
    out_cost = (Decimal(max(0, completion_tokens)) * spec.output_per_1m_usd) / ONE_MILLION
    return (in_cost + out_cost).quantize(Decimal("0.00000001"))
