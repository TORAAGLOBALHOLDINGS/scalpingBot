export type StudioSectionId =
  | "overview"
  | "ai-overview"
  | "gold-trading"
  | "ai-agents"
  | "trade-journal"
  | "ai-comparison"
  | "strategy-lab"
  | "data-features"
  | "ml-studio"
  | "experiments"
  | "genai"
  | "registry"
  | "deployments"
  | "monitoring"
  | "ai-providers"
  | "settings";

export type StudioTheme = "dark" | "light";

export interface StudioAlgorithmCapability {
  model_type: "logreg" | "random_forest" | "xgboost" | "lightgbm" | "pytorch_mlp";
  display_name: string;
  tasks: string[];
  native_installed: boolean;
  engine: string;
  default_hyperparams: Record<string, unknown>;
}

export interface StudioFeatureCatalogItem {
  name: string;
  category: string;
  description: string;
}

export interface VisualNode {
  id: string;
  type:
    | "market_data"
    | "indicator"
    | "feature_filter"
    | "ai_prediction"
    | "entry_condition"
    | "exit_condition"
    | "stop_loss"
    | "take_profit"
    | "position_sizing"
    | "risk_control";
  label: string;
  position: { x: number; y: number };
  params: Record<string, unknown>;
}

export interface VisualEdge {
  source: string;
  target: string;
}

export interface VisualGraphSpec {
  nodes: VisualNode[];
  edges: VisualEdge[];
}

export interface StudioOverviewResponse {
  counts: Record<string, number>;
  active_jobs: number;
  capabilities: {
    algorithms: StudioAlgorithmCapability[];
    default_hpo_spaces: Record<string, Record<string, Record<string, unknown>>>;
    feature_catalog: StudioFeatureCatalogItem[];
    genai_capabilities: string[];
    default_visual_graph: VisualGraphSpec;
    runtime_flags: {
      optuna_installed: boolean;
      lightgbm_installed: boolean;
      pytorch_installed: boolean;
      mlflow_installed: boolean;
      mlflow_tracking_configured: boolean;
      genai_provider: string;
      live_trading_enabled: boolean;
      live_approved_symbols: string[];
      sandbox_timeout_s: number;
      sandbox_max_mem_mb: number;
    };
  };
  instruments: Array<{
    symbol: string;
    exchange: string;
    asset_class: string;
    live_trading_approved: boolean;
  }>;
}

export interface StudioProject {
  id: string;
  name: string;
  description: string | null;
  exchange: string;
  symbol: string;
  candle_interval: string;
  default_dataset_id: string | null;
  default_feature_set_id: string | null;
  model_type: string;
  target_spec: Record<string, unknown>;
  training_config: Record<string, unknown>;
  tags: string[];
  is_archived: boolean;
  created_at: string;
  updated_at: string;
}

export interface StudioDataset {
  id: string;
  project_id: string | null;
  name: string;
  version: number;
  exchange: string;
  symbol: string;
  candle_interval: string;
  data_start: string;
  data_end: string;
  row_count: number;
  missing_bars_count: number;
  gap_summary: Array<{ gap_start: string; gap_end: string; missing_bars: number }>;
  quality_report: Record<string, unknown>;
  content_sha256: string;
  spec: Record<string, unknown>;
  created_at: string;
}

export interface StudioFeatureSet {
  id: string;
  project_id: string | null;
  name: string;
  version: number;
  builtin_features: string[];
  custom_transforms: Array<{ name: string; code: string }>;
  feature_names: string[];
  feature_hash: string;
  leakage_check_passed: boolean;
  leakage_report: Record<string, unknown>;
  created_at: string;
}

export interface StudioStrategy {
  id: string;
  project_id: string | null;
  code: string;
  version: number;
  name: string;
  description: string | null;
  creation_method: "visual" | "python" | "genai";
  supported_instruments: string[];
  graph_spec: VisualGraphSpec;
  python_code: string | null;
  params_schema: Record<string, unknown>;
  default_params: Record<string, unknown>;
  risk_params: Record<string, unknown>;
  validation_status: "draft" | "validated" | "tested" | "invalid";
  validation_report: Record<string, unknown>;
  test_results: {
    passed?: boolean;
    tests?: Array<{ name: string; passed: boolean; detail: string }>;
    error?: string | null;
  };
  code_sha256: string;
  created_at: string;
  updated_at: string;
}

export interface StudioExperiment {
  id: string;
  project_id: string;
  dataset_id: string;
  feature_set_id: string;
  job_id: string | null;
  experiment_group: string;
  run_name: string;
  run_type: "training" | "hpo";
  model_type: string;
  task_type: "classification" | "regression";
  target_spec: Record<string, unknown>;
  hyperparams: Record<string, unknown>;
  training_config: Record<string, unknown>;
  hpo_spec: Record<string, unknown>;
  hpo_trials: Array<{
    trial_number: number;
    params: Record<string, unknown>;
    objective_name: string;
    objective_value: number;
    direction: string;
    duration_ms: number;
    sampler: string;
  }>;
  split_spec: Record<string, unknown>;
  status: "pending" | "running" | "completed" | "failed" | "canceled";
  progress_pct: number;
  cancel_requested: boolean;
  train_metrics: Record<string, unknown>;
  val_metrics: Record<string, unknown>;
  test_metrics: Record<string, unknown>;
  trading_metrics: Record<string, unknown>;
  walk_forward_report: Record<string, unknown>;
  feature_importances: Record<string, number>;
  artifact_sha256: string | null;
  code_version: string;
  logs: string[];
  resource_usage: Record<string, unknown>;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface StudioRegisteredModel {
  id: string;
  project_id: string | null;
  experiment_id: string | null;
  core_model_version_id: string | null;
  dataset_id: string | null;
  feature_set_id: string | null;
  name: string;
  version: number;
  model_type: string;
  task_type: string;
  dataset_version_label: string;
  feature_config: Record<string, unknown>;
  training_params: Record<string, unknown>;
  evaluation_metrics: Record<string, unknown>;
  trading_metrics: Record<string, unknown>;
  artifact_sha256: string;
  code_version: string;
  trained_at: string;
  lifecycle_stage:
    | "draft"
    | "training"
    | "evaluated"
    | "registered"
    | "approved"
    | "deployed"
    | "archived";
  approval_status: "pending" | "approved" | "rejected";
  approved_at: string | null;
  approval_notes: string | null;
  supported_instruments: string[];
  supported_strategies: string[];
  immutable_hash: string;
  created_at: string;
}

export interface StudioDeployment {
  id: string;
  project_id: string | null;
  registered_model_id: string;
  previous_registered_model_id: string | null;
  studio_strategy_id: string | null;
  builtin_strategy_code: string | null;
  bot_id: string | null;
  name: string;
  exchange: string;
  symbol: string;
  mode: "paper" | "sandbox" | "live";
  status: "pending_validation" | "active" | "paused" | "stopped" | "rolled_back" | "failed";
  inference_frequency: string;
  capital_allocation_quote: string;
  risk_parameters: Record<string, string>;
  precheck_report: {
    passed?: boolean;
    checks?: Array<{ name: string; passed: boolean; detail: string }>;
  };
  live_approved_at: string | null;
  deployed_at: string | null;
  stopped_at: string | null;
  logs: string[];
  created_at: string;
}

export interface StudioMonitoringSnapshot {
  deployment_id: string;
  deployment_name: string;
  deployment_status: string;
  symbol: string;
  mode: string;
  model: {
    id: string;
    name: string;
    version: number;
    model_type: string;
    task_type: string;
  };
  telemetry: {
    prediction_count_24h: number;
    predictions_per_hour: number;
    inference_latency_ms: number;
    mean_confidence: number;
    inference_errors: number;
    error_rate: number;
  };
  drift: {
    max_feature_psi: number;
    prediction_psi: number;
    feature_distributions: Array<{
      feature: string;
      live_mean: number;
      live_std: number;
      psi: number;
      status: "stable" | "watch" | "critical";
    }>;
  };
  model_performance: {
    realized_or_oos_accuracy: number | null;
    realized_or_oos_brier: number | null;
  };
  trading_performance: {
    hypothetical: boolean;
    trade_count: number;
    win_rate: number | null;
    net_pnl_quote: string;
    fees_quote: string;
    risk_violations_blocked: number;
  };
  independent_risk_controls: {
    active: boolean;
    kill_switch_engaged: boolean;
    risk_parameters: Record<string, string>;
    note: string;
  };
  alerts: {
    thresholds: {
      max_feature_psi: number;
      max_prediction_psi: number;
      min_confidence_mean: number;
      max_latency_ms: number;
      max_error_rate: number;
      auto_suspend_on_breach: boolean;
    };
    active_breaches: Array<{ code: string; severity: string; message: string }>;
    auto_suspended: boolean;
  };
  evaluated_at: string;
}

export const STARTER_PYTHON_STRATEGY = `"""Custom Studio Python Strategy (executed in isolated python -I worker)."""


def on_bar(bar, history, state, params):
    sl_pct = float(params.get("stop_loss_pct", 0.25))
    tp_pct = float(params.get("take_profit_pct", 0.45))
    min_ai = float(params.get("min_ai_confidence", 0.55))
    max_hold = int(params.get("max_hold_bars", 18))

    if state.get("has_position"):
        if state.get("bars_held", 0) >= max_hold or bar.get("rsi", 50.0) >= 76.0:
            return {"action": "exit", "reason": "rsi_or_time_exit"}
        return {"action": "hold", "reason": "holding"}

    if bar.get("spread_bps", 0.0) > 6.0:
        return {"action": "hold", "reason": "wide_spread"}

    if (
        bar.get("ema_fast", 0.0) > bar.get("ema_slow", 0.0)
        and 46.0 <= bar.get("rsi", 50.0) <= 72.0
        and bar.get("ai_prob", 0.0) >= min_ai
    ):
        return {
            "action": "enter_long",
            "reason": "trend_momentum_ai_confirmed",
            "stop_loss_pct": sl_pct,
            "take_profit_pct": tp_pct,
        }
    return {"action": "hold", "reason": "no_setup"}


def test_wide_spread_blocks_entry():
    bar = {
        "close": 68000.0,
        "ema_fast": 68100.0,
        "ema_slow": 67900.0,
        "rsi": 55.0,
        "spread_bps": 12.0,
        "ai_prob": 0.75,
    }
    res = on_bar(bar, [bar], {"has_position": False, "bars_held": 0}, {})
    assert res["action"] == "hold"
`;

export const STARTER_CUSTOM_FEATURE = `def compute_feature(bar, history):
    closes = [h["close"] for h in history[-12:]]
    mean_c = sum(closes) / len(closes)
    return ((bar["close"] - mean_c) / mean_c) * 100.0 if mean_c > 0 else 0.0
`;
