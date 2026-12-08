"""Centralized Prometheus collectors for trading, risk, reconciliation, ML, and worker jobs."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

ORDERS_SUBMITTED = Counter(
    "scalper_orders_submitted_total",
    "Order submission attempts classified by terminal/initial outcome",
    ["mode", "side", "type", "outcome"],
)

ORDER_FILLS_INGESTED = Counter(
    "scalper_order_fills_total",
    "Confirmed order fills ingested into the ledger",
    ["mode", "liquidity"],
)

TRADES_CLOSED = Counter(
    "scalper_trades_closed_total",
    "Closed round-trip spot trades recorded in the ledger",
    ["mode", "outcome", "exit_reason"],
)

RISK_CHECKS = Counter(
    "scalper_risk_checks_total",
    "In-process risk engine check evaluations",
    ["check_name", "result"],
)

RISK_DECISIONS = Counter(
    "scalper_risk_decisions_total",
    "Aggregate risk engine order-intent decisions",
    ["purpose", "outcome"],
)

KILL_SWITCH_EVENTS = Counter(
    "scalper_kill_switch_events_total",
    "Kill switch activations and clears",
    ["action", "scope"],
)

RECONCILIATION_RUNS = Counter(
    "scalper_reconciliation_runs_total",
    "Exchange reconciliation cycles executed",
    ["reachable", "drift_halted"],
)

AI_PREDICTIONS = Counter(
    "scalper_ai_predictions_total",
    "Calibrated AI decision-support predictions evaluated",
    ["decision"],
)

AI_PREDICTIONS_RESOLVED = Counter(
    "scalper_ai_predictions_resolved_total",
    "Ex-post triple-barrier AI prediction outcomes scored",
)

WORKER_JOBS = Counter(
    "scalper_worker_jobs_total",
    "Background maintenance worker job executions",
    ["job", "status"],
)

WORKER_JOB_DURATION = Histogram(
    "scalper_worker_job_duration_seconds",
    "Background maintenance worker job execution latency",
    ["job"],
)

WORKER_UP = Gauge(
    "scalper_worker_up",
    "1 when the background maintenance worker loop is active",
)

STUDIO_MONITORING_EVALUATIONS = Counter(
    "scalper_studio_monitoring_evaluations_total",
    "Scheduled Studio deployment PSI monitoring evaluations",
    ["outcome"],
)

STUDIO_MONITORING_BREACHES = Counter(
    "scalper_studio_monitoring_breaches_total",
    "Studio deployment PSI and telemetry alert breaches",
    ["code", "severity"],
)

STUDIO_DEPLOYMENT_FEATURE_PSI = Gauge(
    "scalper_studio_deployment_max_feature_psi",
    "Latest max feature PSI for active Studio deployment",
    ["deployment_id", "symbol"],
)

STUDIO_DEPLOYMENT_PREDICTION_PSI = Gauge(
    "scalper_studio_deployment_prediction_psi",
    "Latest prediction PSI for active Studio deployment",
    ["deployment_id", "symbol"],
)
