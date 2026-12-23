# Observability, Prometheus Metrics & 22 Alert Rules

Scalper ships a complete, pre-wired observability stack using **Structured JSON Logging (`structlog`)**, **Prometheus**, **Alertmanager**, and **Grafana**—with public `/metrics` strictly blocked (`HTTP 403`) at the Caddy reverse proxy edge.

---

## 1. Four Prometheus Scrape Targets (`infra/prometheus/prometheus.yml`)

| Job / Target | Internal Endpoint | Runtime Process | Primary Telemetry Emitted |
|---|---|---|---|
| `scalper-api` | `api:8000/metrics` | FastAPI Control Plane | HTTP request latency histograms, status-code counters, active SSE connections, auth/rate-limit events |
| `scalper-engine` | `engine:9101/metrics` | Scalping Engine | Coinbase/Alpaca WS liveness (`scalper_md_feed_live`), book age, bot lease count, 18-check risk rejections, order submissions, reconciliation drift |
| `scalper-worker` | `worker:9102/metrics` | Background Worker | Async Studio job durations, 15m diurnal PSI feature/prediction drift gauges, 1m candle gap repairs, retention sweeps |
| `scalper-options-engine` | `options-engine:9103/metrics` | Options Engine | `scalper_options_engine_up`, DXLink & Account Streamer liveness, 5m signal funnel counters, 13-check risk halts/rejections, position discrepancies, `UNKNOWN` orders, Options ML PSI/Brier & `scalper_options_ml_fallback_active`, 5m bar archival, `16:05 ET` digest counter |

---

## 2. All 22 Automated Prometheus Alert Rules (`infra/prometheus/alerts.yml`)

### Group A — Core Infrastructure & Scalping Safety (10 Rules)

| Alert Name | Severity | Trigger Condition | Operational Meaning & Action |
|---|---|---|---|
| `ScalperEngineDown` | `critical` | `up{job="scalper-engine"} == 0` for `1m` | Scalping engine container unreachable; inspect `engine` logs |
| `ScalperApiDown` | `critical` | `up{job="scalper-api"} == 0` for `1m` | FastAPI control plane unreachable |
| `ScalperWorkerDown` | `warning` | `up{job="scalper-worker"} == 0` for `2m` | Async Studio HPO, PSI sweeps, and gap repair paused |
| `MarketDataFeedStale` | `warning` | `scalper_md_feed_live == 0` for `1m` | Venue WS disconnected (`RiskEngine` auto-blocks new entries until live) |
| `EmergencyKillSwitchActivated` | `critical` | Active scalping kill switch gauge `> 0` | Global, user, or bot emergency stop triggered |
| `BalanceReconciliationDriftHalt` | `critical` | Reconciliation drift halt counter increase | Exchange held asset balance dropped below open `LIVE` ledger inventory |
| `ExchangeReconciliationUnreachable` | `warning` | Consecutive venue REST reconciliation failures | Check Coinbase/Alpaca API status & clock sync |
| `UncertainOrderSubmissionDetected` | `critical` | Scalping `UNKNOWN` order gauge `> 0` | Network timeout on `POST /orders`; entries paused until 30s reconciler resolves |
| `ApiHigh5xxRate` | `warning` | HTTP `5xx` ratio `> 2%` over `5m` | Inspect `scalper-api` structured error logs |
| `WorkerMaintenanceJobFailing` | `warning` | Background maintenance failure increase | Check TimescaleDB/venue REST reachability in `scalper-worker` |

### Group B — AI Trading Studio MLOps & LLM Provider Governance (5 Rules)

| Alert Name | Severity | Trigger Condition | Operational Meaning & Action |
|---|---|---|---|
| `StudioModelFeatureDriftHigh` | `warning` | `scalper_studio_deployment_max_feature_psi > 0.25` for `5m` | Input feature distribution shifted vs. training quintiles |
| `StudioModelPredictionDriftHigh` | `warning` | `scalper_studio_deployment_prediction_psi > 0.25` for `5m` | Calibrated output probability distribution shifted |
| `StudioModelInferenceErrorCritical` | `critical` | `scalper_studio_monitoring_breaches_total{code="inference_error_rate_high"}` increase | Inspect pure-JSON artifact or auto-suspended deployment |
| `StudioMonitoringSweepFailing` | `warning` | 15-minute Studio monitoring job error in `30m` | Inspect `scalper-worker` monitoring logs |
| `AIProviderHighFailureRate` | `warning` | `increase(scalper_ai_provider_failures_total[15m]) > 3` for `1m` | OpenAI/Gemini API failure spike (`timeout`, `rate_limited`, `auth_failed`); deterministic engines & `RiskEngine` remain unaffected |

### Group C — Dedicated Options Trading & ML Fallback (7 Rules)

| Alert Name | Severity | Trigger Condition | Operational Meaning & Action |
|---|---|---|---|
| `OptionsEngineDown` | `critical` | `up{job="scalper-options-engine"} == 0` for `1m` | Options background engine down; automated exits & DXLink paused |
| `OptionsRiskHaltTriggered` | `critical` | `OptionsRiskEngine` `HALT` decision emitted | Options kill switch or hard risk halt triggered |
| `OptionsBrokerErrorSpike` | `warning` | `> 3` broker REST timeouts / 5xx in `5m` | Broker API instability (tastytrade / Tradier / IBKR) |
| `OptionsPositionDiscrepancyDetected` | `critical` | `scalper_options_position_discrepancies > 0` for `1m` | Broker vs. local position count mismatch; run **Reconcile Broker** |
| `OptionsUnresolvedUnknownOrder` | `warning` | `scalper_options_unresolved_unknown_orders > 0` for `2m` | Timed-out options order awaiting authoritative broker reconciliation |
| `OptionsMlDriftRuleOnlyFallbackActive` | `warning` | `scalper_options_ml_fallback_active == 1` for `2m` | Options ML breached PSI/Brier threshold; safely running deterministic rule-only fallback |
| `OptionsMlBrierCalibrationDegraded` | `warning` | `scalper_options_ml_realized_brier > 0.28` for `5m` | Trigger Champion/Challenger pure-RTH retrain on `/dashboard/options/research` |

---

## 3. Three Provisioned Grafana Dashboards (`infra/grafana/dashboards/`)

Open `http://localhost:3001` locally (or via `ssh -L 3001:127.0.0.1:3001` in production):

1. **`scalper-overview.json` — Scalper: Trading, Risk & Reconciliation Overview**
   - Spot feed freshness, order-book spread/imbalance, active bot leases, 18-check risk rejection breakdown, order latency, and live Coinbase reconciliation telemetry.
2. **`scalper-studio-mlops.json` — Scalper: AI Trading Studio MLOps & Drift**
   - Active Studio deployments, 15-minute diurnal feature & prediction PSI heatmaps, inference latency (`ms`), mean calibrated confidence, and HPO worker throughput.
3. **`scalper-options-trading.json` (`uid: scalper-options-trading`, 12 Panels) — Scalper: Options Trading & Risk Engine**
   - `options-engine` / DXLink / Account Streamer status indicators, position discrepancy & `UNKNOWN` order gauges, Options ML PSI / Brier / Rule-Only Fallback panels, 5m Signal-to-Order Execution Funnel, 13-Check Risk Rejections, Automated Exit Reasons, `options_underlying_bars` 5m archival rate, and `16:05 ET` Post-Close Digest execution tracking.
