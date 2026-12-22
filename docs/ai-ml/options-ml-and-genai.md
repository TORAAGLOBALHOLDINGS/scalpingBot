# Options AI/ML Research Lab, Drift Fallback & Grounded GenAI

Accessible at **`/dashboard/options/research`**, the Options AI/ML Research Lab (`scalper.options.research`) provides an independent machine-learning and grounded Generative AI environment tailored specifically to intraday U.S. equity options market structure—isolated by an AST compile-time firewall from both the Scalping AI Trading Studio and the Options OMS.

---

## 1. Pure-RTH Purged Walk-Forward ML Trainer (`scalper.options.research.ml`)

### Supported Tasks & Algorithms
- **6 Prediction Tasks**:
  1. `breakout_probability`
  2. `directional_movement`
  3. `regime_classification`
  4. `volatility_forecasting`
  5. `entry_quality_scoring`
  6. `contract_ranking`
- **4 Pure-JSON Algorithms** (zero `pickle` / `joblib`):
  - `logistic_regression` (standardized L2 classifier)
  - `random_forest` (balanced decision-tree ensemble)
  - `lightgbm` (leaf-wise histogram GBDT)
  - `xgboost` (depth-wise gradient boosted trees)

### 8 Causal Intraday 5-Minute RTH Features
Extracted exclusively from Regular Trading Hours (`09:30–16:00 ET`) bars—automatically stripping flat extended-hours/overnight bars so morning indicators and reference quantiles are never distorted:

| Feature | Definition |
|---|---|
| `vwap_distance_pct` | Signed percentage distance of underlying close from session `VWAP` |
| `ema_9_20_spread_pct` | Normalized spread between `9 EMA` and `20 EMA` |
| `relative_volume` | Current 5m bar volume divided by trailing 20-bar RTH volume mean |
| `atr_pct` | `14 ATR` expressed as percentage of underlying spot price |
| `roc_4_pct` | 4-bar (20-minute) underlying rate of change (%) |
| `bar_range_atr_ratio` | `(high - low) / ATR(14)` impulse expansion ratio |
| `candle_body_ratio` | Signed `(close - open) / max(high - low, eps)` conviction ratio |
| `intraday_minute_norm` | Normalized RTH session clock (`0.0` at `09:30 ET` -> `1.0` at `16:00 ET`) capturing U-shaped intraday volatility/volume seasonality |

### Time-Series Purged Cross-Validation & Promotion Governance
- Uses chronological purged walk-forward folds (`embargo_bars` >= label horizon) reporting out-of-sample ROC-AUC, Brier calibration score, log-loss, and empirical 5-bin reference quantiles.
- Models deploy to **`PAPER`** first (`POST /api/options/research/models/{id}/deploy`); promotion to **`LIVE`** requires `validated == true`, an active live-authorized brokerage account, and explicit operator confirmation.
- Model confidence is treated strictly as a statistical signal-quality filter—**never** as a probability of guaranteed profit.

---

## 2. Champion vs. Challenger Multi-Algorithm Auto-Retrainer

Operators (or the automated `16:05 ET` post-close self-heal hook) can invoke **`POST /api/options/research/retrain-challenger`**:

- Trains all 4 candidate algorithms on identical purged walk-forward folds over the durable `options_underlying_bars` RTH archive.
- Compares the best validated Challenger against the currently deployed `PAPER` Champion:
  - Promotes to **`PAPER` mode only** when `validated == true` and OOS Brier improves on the Champion by at least `min_brier_improvement` (or replaces a Champion currently degraded in `fallback_rules_only`).
  - Never auto-promotes any model into `LIVE` trading.

---

## 3. Continuous PSI Drift, Brier Calibration & Automatic Rule-Only Fallback

```mermaid
flowchart LR
    BARS["Recent 78-Bar RTH Window<br/>(Full Session 5m Bars)"] --> MON["OptionsMlDriftMonitor<br/>5-Bin Feature PSI + Prediction PSI + Realized Brier"]
    MON -->|All Within Thresholds| ACTIVE["ML Filter Active<br/>scalper_options_ml_fallback_active = 0"]
    MON -->|PSI > 0.25 or Brier Degraded| FALLBACK["Deterministic Rule-Only Fallback<br/>scalper_options_ml_fallback_active = 1<br/>ml_status = 'fallback_rules_only'"]
    ACTIVE & FALLBACK --> RISK["13-Check OptionsRiskEngine<br/>(100% Active in Both States)"]
```

- **Thresholds Evaluated (`scalper.options.research.monitoring`)**:
  - Maximum 5-bin Feature PSI across all 8 features `<= 0.25`
  - 5-bin Predicted Probability PSI `<= 0.25`
  - Realized trade-outcome Brier score `<= min(0.28, oos_brier_baseline + 0.06)`
- **Fail-Safe Behavior**:
  - When a deployed ML model drifts during a regime shift, `options-engine` sets `scalper_options_ml_fallback_active = 1` (triggering Prometheus alert `OptionsMlDriftRuleOnlyFallbackActive`), marks signals `ml_status = "fallback_rules_only"`, and falls back cleanly to deterministic strategy rule quality rather than making erratic ML vetoes or halting `OptionsRiskEngine`.

---

## 4. Read-Only Grounded Options Generative AI (`POST /api/options/genai/query`)

- Synthesizes **Market Summaries**, **Trade Explanations**, **Small-Account Fee-Drag & Affordability Critiques**, **Strategy Diagnostics**, **Risk Posture Warnings**, and **Natural-Language Trading History Queries** grounded 100% in the authenticated user's `options_*` PostgreSQL records.
- Every response includes explicit database citations and stamps `order_authority = "NONE — read-only advisory"`. Prompts attempting to extract credentials or trigger orders are blocked by deterministic guardrails.
