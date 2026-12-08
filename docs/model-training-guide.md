# Model Training, Chronological Validation & HPO Guide

## 1. Supported Algorithms

| `model_type` | Algorithm | Tasks | Artifact Format |
| --- | --- | --- | --- |
| `logreg` | Standardized L2 Logistic Regression / Ridge | Classification, Regression | Pure UTF-8 JSON (`scaler` + `coef` + `intercept`) |
| `random_forest` | Balanced Random Forest Ensemble | Classification, Regression | Pure UTF-8 JSON decision-tree node arrays |
| `xgboost` | XGBoost Histogram Gradient Boosted Trees | Classification, Regression | Native XGBoost JSON booster + JSON calibrator |
| `lightgbm` | LightGBM (native when installed, or leaf-wise `lossguide` histogram GBDT) | Classification, Regression | Pure UTF-8 JSON booster |
| `pytorch_mlp` | Extensible Deep Neural MLP (`torch.nn` when installed, backed by NumPy MLP adapter) | Classification, Regression | Pure UTF-8 JSON layer weights `(W_i, b_i)` |

> **Zero-Pickle Security Policy**: Studio models are serialized strictly as SHA-256 verified UTF-8 JSON (`scalper_studio_json_v1`), eliminating arbitrary code execution during artifact loading.

---

## 2. Target Label Definitions

- **Triple-Barrier Meta-Labeling (`classification`)**:
  - Simulates entry at next-bar open (`t + 1`) accounting for spread, slippage, and maker/taker fees.
  - Assigns `y = 1` only if take-profit is hit strictly before stop-loss within `horizon_bars` **and** net return after round-trip costs is positive; same-bar TP/SL ties resolve conservatively to `y = 0` (`stop_loss_first`).
- **Directional Classification (`classification`, `label_mode="directional"`)**:
  - Assigns `y = 1` when forward `horizon_bars` return exceeds `min_return_pct`.
- **Forward Log-Return (`regression`)**:
  - Predicts continuous forward `horizon_bars` log return in basis points (`bps`).

---

## 3. Purged Chronological Splits & Embargo

Financial time-series samples overlap across `horizon_bars`. Studio training uses `purged_chronological_split`:
1. **Training Fold (`train_frac`, default `60%`)**: Any sample whose label horizon (`event_end_idx`) crosses into the validation boundary is **purged**.
2. **Embargo (`embargo_bars`, default `= horizon_bars`)**: Bars immediately following split boundaries are skipped to break indicator autocorrelation.
3. **Validation Fold (`val_frac`, default `20%`)**: Used for Platt sigmoid / isotonic probability calibration, HPO trial scoring, and experiment ranking.
4. **Locked OOS Test Fold (remaining `20%`)**: Never touched during fitting, calibration, or HPO; evaluated once to report out-of-sample statistical and trading economics.

---

## 4. Asynchronous Worker Execution & Optuna / TPE HPO

- Submitting `POST /api/studio/experiments` creates a `BackgroundJob` (`job_type="studio_experiment"`) and pushes a wake-up event to Redis `worker:jobs` so training runs asynchronously without blocking the API server.
- Enable **Hyperparameter Optimization** (`run_type="hpo"`) to search parameter spaces (`n_trials`, `val_roc_auc` / `val_pr_auc` / `val_brier` / `val_rmse`) using `Optuna` (`TPESampler`) when installed or the built-in deterministic adaptive TPE chronological search engine.
- Cancel queued or running jobs anytime via `POST /api/studio/experiments/{id}/cancel` or the **Cancel** button in ML Studio.
