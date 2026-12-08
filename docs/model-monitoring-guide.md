# Model Monitoring & Drift Detection Guide

## 1. Monitored Telemetry (`GET /api/studio/monitoring/{deployment_id}`)

Every deployed Studio model is continuously evaluated across five operational dimensions:

1. **Inference Operational Health**:
   - `prediction_count_24h` and `predictions_per_hour`
   - `inference_latency_ms` (measured on live pure-JSON artifact inference)
   - `mean_confidence` (average calibrated probability)
   - `inference_errors` and `error_rate`
2. **Feature Distribution Drift (PSI — Population Stability Index)**:
   - During training, baseline quintile boundaries (`[0, 20, 40, 60, 80, 100]` percentiles) are recorded for every input feature on the training split.
   - Live monitoring extracts causal features from recent closed market candles and computes:
     `PSI = sum((actual_p - expected_p) * ln(actual_p / expected_p))`
   - Interpretation: `< 0.10` (`stable`), `0.10 – 0.25` (`watch`), `>= 0.25` (`critical`).
3. **Prediction Drift (PSI)**:
   - Compares recent model output probability distributions against validation-fold baseline quintiles.
4. **Statistical Model Performance vs Actual Trading Performance**:
   - Displays realized/OOS classification accuracy and Brier score alongside actual execution `trade_count`, `win_rate`, `net_pnl_quote`, `fees_quote`, and `risk_violations_blocked`.

---

## 2. Configurable Alert Thresholds & Auto-Suspension

Configure per-deployment alert policies via **Model Monitoring** or `PUT /api/studio/monitoring/{id}/alerts`:
- `max_feature_psi` (default `0.25`)
- `max_prediction_psi` (default `0.25`)
- `min_confidence_mean` (default `0.45`)
- `max_latency_ms` (default `250.0`)
- `max_error_rate` (default `0.05`)
- `auto_suspend_on_breach` (default `false`)

When `auto_suspend_on_breach` is enabled and any threshold is breached, the deployment transitions to `paused` and halts new bot entries until an operator inspects drift or rolls back to a prior model version.

---

## 3. Independence of Trading Risk Controls

> **Safety Invariant**: Model monitoring issues, degraded model confidence, or inference errors **never** disable or relax `RiskEngine` position sizing, stop-loss/take-profit enforcement, daily loss caps, spread/slippage gates, or `KillSwitch` circuit breakers.
