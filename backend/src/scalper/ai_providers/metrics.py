"""Prometheus metrics for AI provider calls, latency, token usage, and USD expenditure."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

AI_PROVIDER_REQUESTS_TOTAL = Counter(
    "scalper_ai_provider_requests_total",
    "Total AI provider requests partitioned by provider, operation, and status.",
    ["provider", "operation", "status"],
)

AI_PROVIDER_FAILURES_TOTAL = Counter(
    "scalper_ai_provider_failures_total",
    "Total AI provider failures partitioned by provider and error_code.",
    ["provider", "error_code"],
)

AI_PROVIDER_LATENCY_SECONDS = Histogram(
    "scalper_ai_provider_latency_seconds",
    "End-to-end LLM request latency in seconds.",
    ["provider", "operation"],
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 35.0, 60.0),
)

AI_PROVIDER_TOKENS_TOTAL = Counter(
    "scalper_ai_provider_tokens_total",
    "Total prompt and completion tokens consumed by AI providers.",
    ["provider", "direction"],
)

AI_PROVIDER_COST_USD_TOTAL = Counter(
    "scalper_ai_provider_cost_usd_total",
    "Cumulative estimated USD cost across AI provider calls.",
    ["provider"],
)
