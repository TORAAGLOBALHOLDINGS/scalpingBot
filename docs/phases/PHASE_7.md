# Phase 7 — AI/ML Probability Filter

Status: **complete** (see "Not verified / limitations" below). Date: 2026-12-07.

> **Decision-support & hypothetical notice:** The ML model acts strictly as a **decision-support probability filter** (`P(take-profit before stop-loss within horizon)`) gated by `RiskEngine`. It never predicts prices via an LLM, never sizes positions, and cannot place or force orders. All historical evaluation metrics and economic backtest comparisons are **HYPOTHETICAL** and do not guarantee future profits.

## Architecture

```mermaid
flowchart LR
    subgraph Training["Offline / Admin Training Pipeline"]
        CANDLES[("PostgreSQL candles")] --> FEAT["OnlineFeatureExtractor<br/>20 scale-invariant features · past-of-t only"]
        CANDLES --> LBL["Triple-Barrier Labeling<br/>t+1 open entry · SL-first tie · horizon H"]
        FEAT & LBL --> SPLIT["Purged + Embargoed Chronological Split<br/>train · val · test (zero horizon overlap)"]
        SPLIT --> FIT["XGBoost / LogisticRegression (train)<br/>+ Isotonic / Platt Sigmoid Calibration (val)"]
        FIT --> GATE["Statistical + Calibration + Economic Gate<br/>ROC-AUC · Brier vs Climatology · ECE · Net P&L Lift"]
        GATE --> REG["Pure-JSON Bundle (SHA-256) + model_versions"]
    end

    subgraph Serving["Online Engine & Backtest Inference"]
        REG -- "load_active_model (SHA-256 verified)" --> MOD["LoadedModel.predict_proba → Decimal [0,1]"]
        LIVE["Closed Candle"] --> FEAT2["OnlineFeatureExtractor (exact parity)"] --> MOD
        MOD --> PRED[("ai_predictions<br/>probability · threshold · passed · realized_label")]
        MOD -- "OrderIntent.ai_probability" --> RISK["RiskEngine (ai_confidence check · fail-closed)"]
    end
```

## Components delivered

### 1. Shared Streaming/Batch Feature Pipeline (`scalper.ml.features`)
- **`OnlineFeatureExtractor` & `extract_feature_matrix` (`ml/features.py`):**
  - Computes 20 dimensionless, scale-invariant features (`FEATURE_NAMES`, versioned by `FEATURE_SET_HASH`):
    `ema_spread_pct`, `close_to_ema_fast_pct`, `close_to_ema_slow_pct`, `close_to_vwap_pct`, `rsi_14`, `rsi_slope_3`, `atr_pct`, `ret_1`, `ret_3`, `ret_5`, `ret_15`, `realized_vol_30`, `vol_ratio_20`, `vol_zscore_20`, `body_to_range`, `upper_wick_ratio`, `lower_wick_ratio`, `taker_buy_ratio`, `hour_sin`, `hour_cos`.
  - Batch dataset extraction invokes `OnlineFeatureExtractor.step(candle)` bar-by-bar in chronological order, guaranteeing **bit-identical (`0.0` ULP) train/inference parity** and strictly causal past-only features.

### 2. Cost-Aware Triple-Barrier Labeling & Purged Chronological Splits (`scalper.ml.labeling`, `scalper.ml.splits`)
- **`resolve_triple_barrier` & `build_labeled_dataset` (`ml/labeling.py`):**
  - Anchors simulated entry at bar `t + 1` open ask + slippage (matching `run_backtest`), sets `take_profit_price` and `stop_loss_price`, and scans `t + 1 .. t + horizon_bars`.
  - Conservative intrabar tie-breaking: if both `SL` and `TP` are touched in the same future bar, assigns `0` (`STOP_LOSS` first).
  - Supports both full-bar labeling and `candidate_only=True` meta-labeling on `ema_scalper` technical setups; omits right-censored trailing bars where `< horizon_bars` remain.
- **`purged_chronological_split` (`ml/splits.py`):**
  - Splits chronologically into `train` / `val` / `test`, **purging** every training (or validation) sample whose `event_end_idx` reaches into the next fold and applying an **embargo** of `embargo_bars` (default `horizon_bars`) after each boundary to prevent label and indicator leakage.

### 3. Training, Calibration, Pure-JSON Bundle & Promotion Gate (`scalper.ml.training`, `scalper.ml.evaluation`, `scalper.ml.bundle`, `scalper.ml.registry`)
- **Base estimators (`ml/training.py`):** Regularized shallow `xgboost.XGBClassifier` (with class-imbalance `scale_pos_weight` from `train` only and validation early stopping) and standardized `sklearn.linear_model.LogisticRegression`.
- **Validation-only calibration:** Fits `"isotonic"` (`IsotonicRegression`, auto-selected when `len(val) >= 200` and `>= 25` positives) or `"sigmoid"` (monotonic Platt scaling on validation log-odds) strictly on the validation fold—never touching `train` or `test`.
- **Zero-pickle pure-JSON serialization (`ml/bundle.py`):**
  - Exports XGBoost trees via `booster.save_raw("json")` and logistic/calibrator parameters as UTF-8 JSON (`scalper_ml_bundle_v1`), eliminating `pickle`/`joblib` deserialization code-execution risks.
  - Every load verifies `SHA-256(bytes) == model_versions.artifact_sha256` (`ModelIntegrityError` on tampering) and `feature_set_hash == FEATURE_SET_HASH` (`ModelCompatibilityError` on schema drift).
- **Evaluation & Promotion Gate (`ml/evaluation.py`, `ml/registry.py`):**
  - Computes `roc_auc`, `pr_auc`, `brier_score`, `climatology_brier`, `log_loss`, 10-bin `reliability_curve`, `ece`, threshold precision/pass-rate, and a **held-out economic backtest** (`run_backtest` without vs. with the ML filter).
  - Promotes a trained model to `ModelStatus.ACTIVE` (atomically retiring any previous active version of the same `name`) *only* if it clears held-out `min_test_roc_auc` (`0.52`), beats climatology Brier, stays below `max_test_ece` (`0.15`), and achieves non-negative net P&L lift on the held-out test slice; otherwise records it as `REJECTED` / `CANDIDATE` with explicit gate reasons.

### 4. Runtime Inference, Ex-Post Outcome Scoring, REST API & CLI
- **Inference & ex-post outcome scoring (`ml/inference.py`, `paper/runner.py`, `backtest/engine.py`, `backtest/service.py`):**
  - `PaperBotRunner` scores entry candidates via the active `LoadedModel`, logs `AIPrediction` rows, and passes `ai_probability` to `OrderIntent` so `RiskEngine` enforces `min_ai_confidence` (and fails closed if `use_ai_filter=true` with no active model).
  - `resolve_pending_predictions` scores `realized_label` (`1` or `0`) and `realized_at` across *both* accepted and vetoed predictions once `horizon_bars` elapse, avoiding selection bias in accuracy monitoring.
  - `run_backtest` and `POST /api/backtests` accept `use_ai_filter=true`, link `BacktestRun.model_version_id`, and record `ai_probability` on each `BacktestTrade`.
- **AI REST API (`api/routers/ai.py`) & CLI (`cli.py`):**
  - `GET /api/ai/predictions`: Tenant-isolated prediction log + rolling realized accuracy, pass precision, empirical win rate, and Brier score.
  - `GET /api/ai/model-status`: Active & latest `ModelVersion`, live `market_regime` (`trend`, `volatility_regime`, `atr_pct`, annualized `realized_vol_1h`, `rsi_14`, `latest_model_confidence`), prediction accuracy summary, and actionable `risk_warnings`.
  - `POST /api/ai/retrain`: Admin-only (`AdminUser` RBAC) non-blocking retraining endpoint (`asyncio.to_thread`) with audit logging (`ai_model_retrained`).
  - CLI: `python -m scalper.cli train-model --days 7 ...`.

## Empirical 7-Day Real Coinbase `BTC/USD` Training Runs (HYPOTHETICAL)

Trained `xgboost` (`0.30%` TP, `0.20%` SL, `15`-minute horizon) on the `10,028` real 1-minute Coinbase `BTC/USD` candles stored locally:

| Mode | Purged Folds (`train / val / test`) | Calibration | Test ROC-AUC | Test Brier (vs Climatology) | Test ECE | Held-Out Economic Net P&L (Baseline → Filtered) | Promotion Verdict |
|---|---|---|---:|---:|---:|---:|---|
| **All post-warmup bars** | `5,957 / 1,969 / 1,972` | `isotonic` | `0.5110` | `0.22731` (`0.22716`) | **`0.0227`** | `-\$101.33` → `\$0.00` (`+\$101.33`) | **`rejected`** (`ROC-AUC < 0.52`, `Brier > climatology`) |
| **Candidate-only meta-labels** | `443 / 145 / 142` | `none` (Platt guard) | `0.4901` | `0.25206` (`0.23567`) | `0.1250` | `-\$77.50` (`54` trades) → `-\$48.29` (`37` trades, `+\$29.21`) | **`rejected`** (`ROC-AUC < 0.52`, `Brier > climatology`) |

**Key findings:**
1. Isotonic calibration produced well-calibrated probabilities on held-out real BTC data (`ECE = 0.0227`), and both runs improved hypothetical net P&L on the held-out test window by filtering losing trades.
2. However, 7 days of 1m OHLCV data (`142` held-out candidate setups) does not yield statistically significant out-of-sample discrimination (`ROC-AUC ~0.49–0.51`), and the **promotion gate automatically refused to promote** either model (`status = "rejected"`), preventing overfit trees from silently activating in production. Training on 60–180+ days of backfilled candles (and incorporating accumulated `orderbook_snapshots` features in v2) is recommended before promoting an active model.

## Files created or modified

- **Created:**
  - `backend/src/scalper/ml/__init__.py`, `features.py`, `labeling.py`, `splits.py`, `bundle.py`, `evaluation.py`, `training.py`, `registry.py`, `inference.py`
  - `backend/src/scalper/api/routers/ai.py`
  - `backend/tests/unit/test_ml.py`
  - `backend/tests/integration/test_ai_api.py`
- **Modified:**
  - `backend/pyproject.toml`, `backend/uv.lock` (`numpy`, `scikit-learn`, `xgboost`)
  - `backend/Dockerfile` (`libgomp1` runtime dependency + `/app/artifacts/models` directory)
  - `.gitignore` (`backend/var/`)
  - `backend/src/scalper/core/config.py` (`ml_artifacts_dir`, `ml_default_model_name`)
  - `backend/src/scalper/backtest/engine.py`, `service.py` (optional `LoadedModel` predictor + `model_version_id` tracking)
  - `backend/src/scalper/paper/runner.py` (`OnlineFeatureExtractor`, active model scoring, `AIPrediction` logging, pending outcome resolution)
  - `backend/src/scalper/api/main.py` (mounted `/api/ai` router)
  - `backend/src/scalper/cli.py` (`train-model` subcommand)

## Test and quality results

```
ruff check ................. All checks passed
ruff format --check ........ 166 files already formatted
mypy --strict .............. Success: no issues found in 122 source/test files
alembic check .............. No new upgrade operations detected
pytest ..................... 426 passed, 5 skipped in 16.06s (321 unit + 105 PostgreSQL integration)
pip-audit .................. No known vulnerabilities found
```

## Not verified / limitations

- **OHLCV-only v1 feature set (Risk R4):** Because historical L2 order-book depth cannot be backfilled from Coinbase REST, v1 ML features use scale-invariant OHLCV/volume/time features only; live spread and order-book imbalance continue to act as hard strategy and `RiskEngine` filters while `orderbook_snapshots` accumulate for v2.
- **No scheduled background retraining daemon yet:** Retraining runs via `POST /api/ai/retrain` (`asyncio.to_thread`) or `python -m scalper.cli train-model`; periodic scheduled retraining jobs belong to the background worker runtime in Phase 10.
- **7-day local sample rightly rejected by promotion gate:** As documented above, no model is pre-seeded as `ACTIVE` by default; `GET /api/ai/model-status` transparently reports when no active model is promoted.

## Next: Phase 8 — Order Execution and Reconciliation (Sandbox → Live Gated)
Coinbase `ExecutionAdapter` (`orders/preview` for `TradingMode.SANDBOX`, idempotent `orders` create & `orders/batch_cancel` with deterministic `client_order_id` for `TradingMode.LIVE`), authenticated Coinbase `user` WebSocket channel for real-time order/fill updates, periodic REST order/fill/balance reconciliation (`exchange is source of truth`), automated live-trading preflight checks, and triple-gated live activation (`SCALPER_LIVE_TRADING_ENABLED=false` by default).
