# ML Experimentation & Feature Engineering Guide

## 1. End-to-End Experimentation Workflow

1. **Create an ML Project** (`ML Studio → ML Project Workspace`):
   - Define project name, primary instrument (`BTC/USD`, `ETH/USD`, `SOL/USD`, `BTC/USDT`), default candle interval (`1m`, `5m`), and target structure.
2. **Prepare & Version a Dataset** (`Data & Features`):
   - Run **Inspect Available Data & Gaps** to verify bar count and missing intervals.
   - Click **Create Versioned Dataset** to lock an immutable `(name, version)` snapshot with a canonical `content_sha256` digest over `(open_time, open, high, low, close, volume)`.
   - Export snapshots as `CSV` or `JSONL` for offline auditability.
3. **Engineer Causal Features** (`Data & Features → Feature Studio`):
   - Select from 31 built-in scale-invariant features across 7 categories:
     - **Technical**: `ema_spread_pct`, `close_to_ema_fast_pct`, `close_to_ema_slow_pct`, `close_to_vwap_pct`, `rsi_14`, `bollinger_pct_b_20`, `macd_hist_pct`
     - **Rolling Statistics**: `rolling_zscore_20`, `rolling_skew_20`, `rolling_minmax_pct_20`
     - **Momentum**: `ret_1`, `ret_3`, `ret_5`, `ret_15`, `rsi_slope_3`, `roc_10`
     - **Volatility**: `atr_pct`, `realized_vol_30`, `parkinson_vol_20`, `garman_klass_vol_20`
     - **Volume**: `vol_ratio_20`, `vol_zscore_20`, `obv_slope_10`
     - **Order-Book & Microstructure**: `body_to_range`, `upper_wick_ratio`, `lower_wick_ratio`, `wick_pressure_imbalance`
     - **Market Regime & Time**: `kaufman_efficiency_15`, `vol_regime_ratio`, `hour_sin`, `hour_cos`
   - Optionally attach custom Python transforms (`def compute_feature(bar, history):`).

---

## 2. Anti-Leakage Verification

Every feature set undergoes an automated **Forward-Perturbation Test** (`verify_no_future_leakage`) before saving:
1. Features are extracted on a baseline candle window `0..T`.
2. Future bars `k > cut_bar` are perturbed (`price * 2.3`, `volume * 5.0`).
3. Features are re-extracted and the platform asserts `max(|X_orig[:cut_bar] - X_pert[:cut_bar]|) <= 1e-12`.
4. Any feature set failing this test is rejected (`422 future_leakage_detected`) and blocked from model training.

---

## 3. Comparing Experiments & Avoiding Test-Set Contamination

- In **Experiment Tracking**, select two or more completed runs and click **Compare Runs**.
- Runs are ranked **exclusively on the purged chronological validation fold** (`val_roc_auc` for classification, `val_rmse` for regression).
- The held-out out-of-sample (OOS) `test_metrics` and `trading_metrics` are displayed for final generalization audit only and are **never** used during hyperparameter optimization or candidate ranking.
- Optional MLflow synchronization: set `SCALPER_MLFLOW_TRACKING_URI` to mirror completed Studio experiment metadata to an external MLflow tracking server.
