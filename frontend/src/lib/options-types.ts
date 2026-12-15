// Options Trading domain API types (mirrors backend scalper.options.api.schemas).
// Secrets are input-only and never appear in any response type.

export type OptionsEnvironment = "sandbox" | "production";
export type OptionsTradingMode = "paper" | "live";
export type OptionsAccountType = "cash" | "margin";

export interface OptionsCredentialField {
  name: "client_id" | "client_secret" | "refresh_token" | string;
  label: string;
  help: string;
  secret: boolean;
  multiline: boolean;
  required?: boolean;
}

export interface OptionsSupportedBroker {
  id: string;
  display_name: string;
  environments: OptionsEnvironment[];
  credential_fields: OptionsCredentialField[];
  setup_instructions: string[];
  capabilities: Record<string, unknown>;
  security_notice: string;
}

export interface OptionsAvailableAccount {
  account_number: string;
  account_type: string | null;
  nickname: string | null;
  is_closed: boolean;
  options_level: string | null;
}

export interface OptionsBrokerageAccount {
  id: string;
  broker: string;
  environment: OptionsEnvironment;
  label: string;
  status: string;
  broker_account_number: string | null;
  account_type: OptionsAccountType | null;
  trading_mode: OptionsTradingMode;
  live_enabled: boolean;
  key_hint: string | null;
  available_accounts: OptionsAvailableAccount[];
  options_level: string | null;
  last_validated_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface OptionsConnectResponse {
  account: OptionsBrokerageAccount;
  warnings: string[];
  security_notice: string;
}

export interface OptionsBalances {
  account_id: string;
  broker_account_number: string;
  environment: OptionsEnvironment;
  cash_balance: string;
  net_liquidating_value: string;
  derivative_buying_power: string;
  equity_buying_power: string;
  cash_available_to_withdraw: string;
  settled_cash_estimate: string;
  pending_cash: string;
  fetched_at: string;
  source: string;
}

export interface OptionsChainExpiration {
  expiration: string;
  days_to_expiration: number;
  expiration_type: string | null;
  settlement_type: string | null;
  strike_count: number;
  min_strike: string | null;
  max_strike: string | null;
  within_profile_dte: boolean;
}

export interface OptionsChainSummary {
  underlying_symbol: string;
  shares_per_contract: number;
  expirations: OptionsChainExpiration[];
  note: string;
}

export interface OptionsRiskProfile {
  id: string;
  version: number;
  name: string;
  account_type: OptionsAccountType;
  starting_capital: string;
  max_premium_per_trade: string;
  preferred_premium_min: string;
  preferred_premium_max: string;
  max_contracts: number;
  max_loss_per_trade: string;
  max_daily_loss: string;
  max_trades_per_day: number;
  max_paper_trades_per_day?: number | null;
  max_open_positions: number;
  max_consecutive_losses: number;
  allow_overnight: boolean;
  allow_0dte: boolean;
  settled_cash_only: boolean;
  allowed_rights: string[];
  min_dte: number;
  max_dte: number;
  allowed_underlyings: string[];
  trading_start: string;
  trading_end: string;
  force_exit_time: string;
  timezone: string;
  commission_per_contract_open: string;
  commission_per_contract_close: string;
  fees_per_contract: string;
  max_spread_pct: string;
  max_quote_age_seconds: number;
  updated_at: string;
  max_debit_note: string;
}

export interface OptionsOverview {
  trading_mode: OptionsTradingMode;
  server_live_trading_enabled: boolean;
  connected: boolean;
  broker: string | null;
  environment: OptionsEnvironment | null;
  broker_account_number: string | null;
  account_type: OptionsAccountType | null;
  brokerage_status: string;
  last_validated_at: string | null;
  balances_as_of: string | null;
  account_equity: string | null;
  cash_balance: string | null;
  settled_cash_estimate: string | null;
  derivative_buying_power: string | null;
  open_positions: number | null;
  realized_pnl_today: string | null;
  unrealized_pnl: string | null;
  fees_today: string | null;
  trades_today: number | null;
  win_rate: string | null;
  profit_factor: string | null;
  max_drawdown_pct: string | null;
  daily_loss_limit: string;
  daily_risk_used: string;
  max_trades_per_day: number;
  market_status: string;
  data_connection_status: string;
  kill_switch_active: boolean;
  kill_switch_reason: string | null;
  starting_capital: string;
  notes: string[];
}

export interface OptionsKillSwitch {
  active: boolean;
  reason: string | null;
  activated_at: string | null;
  note: string;
}

export interface OptionsUnderlyingScanItem {
  symbol: string;
  underlying_price: string | null;
  bid: string | null;
  ask: string | null;
  daily_change_pct: string | null;
  vwap: string | null;
  ema_9: string | null;
  ema_20: string | null;
  relative_volume: string | null;
  atr_14: string | null;
  support_level: string | null;
  resistance_level: string | null;
  market_direction: string;
  trend_strength: number;
  breakout_signal: string;
  market_regime: string;
  bars_count: number;
  as_of: string | null;
  data_source: string;
}

export interface OptionsScannerResponse {
  data_status: string;
  scanned_at: string;
  items: OptionsUnderlyingScanItem[];
}

export interface OptionsEnrichedLeg {
  occ_symbol: string;
  streamer_symbol: string | null;
  underlying_symbol: string;
  expiration: string;
  days_to_expiration: number;
  right: "call" | "put";
  strike: string;
  multiplier: number;
  bid: string | null;
  ask: string | null;
  mid: string | null;
  last: string | null;
  spread: string | null;
  spread_pct: string | null;
  volume: string | null;
  open_interest: string | null;
  implied_volatility: string | null;
  delta: string | null;
  gamma: string | null;
  theta: string | null;
  vega: string | null;
  intrinsic_value: string | null;
  extrinsic_value: string | null;
  breakeven_price: string | null;
  total_debit: string | null;
  estimated_open_fees: string;
  total_entry_cost: string | null;
  quote_fresh: boolean;
  quote_executable: boolean;
  quote_age_seconds: number | null;
  freshness_reasons: string[];
  affordable: boolean;
  profile_eligible: boolean;
  ineligible_reasons: string[];
}

export interface OptionsEnrichedStrikeRow {
  strike: string;
  strike_distance_pct: string | null;
  call: OptionsEnrichedLeg | null;
  put: OptionsEnrichedLeg | null;
}

export interface OptionsEnrichedChain {
  underlying_symbol: string;
  underlying_price: string | null;
  shares_per_contract: number;
  selected_expiration: string | null;
  days_to_expiration: number | null;
  available_expirations: OptionsChainExpiration[];
  rows: OptionsEnrichedStrikeRow[];
  available_capital: string;
  max_debit_limit: string;
  data_status: string;
  pricing_notice: string;
}

export interface OptionsScoringWeights {
  liquidity: string;
  spread: string;
  strategy_alignment: string;
  delta_suitability: string;
  affordability: string;
  iv_suitability: string;
  empirically_validated: boolean;
  validation_note: string;
}

export interface OptionsCalibrateWeightsResponse {
  weights: OptionsScoringWeights;
  empirically_validated: boolean;
  snapshots_evaluated: number;
  contracts_evaluated: number;
  train_snapshots: number;
  oos_snapshots: number;
  baseline_oos_edge_pct: string;
  calibrated_oos_edge_pct: string;
  applied: boolean;
  validation_note: string;
}

export interface OptionsRiskCheckItem {
  name: string;
  verdict: string;
  passed: boolean;
  message: string;
  details: Record<string, unknown>;
}

export interface OptionsRiskValidation {
  approved: boolean;
  halt: boolean;
  estimated_debit: string;
  estimated_fees: string;
  total_cost: string;
  max_possible_loss: string;
  planned_loss: string;
  stop_disclaimer: string;
  checks: OptionsRiskCheckItem[];
  reasons: string[];
}

export interface OptionsRankedContract {
  contract: OptionsEnrichedLeg;
  total_score: string;
  component_scores: Record<string, string>;
  weighted_contributions: Record<string, string>;
  risk_validation: OptionsRiskValidation;
}

export interface OptionsContractRankResponse {
  underlying_symbol: string;
  evaluated_count: number;
  eligible_count: number;
  rejected_count: number;
  rejection_counts: Record<string, number>;
  weights: OptionsScoringWeights;
  ranked: OptionsRankedContract[];
}

export type OptionsOrderAction = "buy_to_open" | "sell_to_close";
export type OptionsOrderStatus =
  | "pending_submit"
  | "submitted"
  | "accepted"
  | "partially_filled"
  | "filled"
  | "canceled"
  | "rejected"
  | "expired"
  | "unknown";

export interface OptionsOrderPreview {
  trading_mode: OptionsTradingMode;
  occ_symbol: string;
  underlying_symbol: string;
  option_right: "call" | "put";
  strike: string;
  expiration_date: string;
  days_to_expiration: number;
  action: OptionsOrderAction;
  quantity: number;
  limit_price: string;
  bid: string | null;
  ask: string | null;
  risk_validation: OptionsRiskValidation;
  preview_token: string | null;
  preview_expires_at: string | null;
}

export interface OptionsOrder {
  id: string;
  trading_mode: OptionsTradingMode;
  client_order_id: string;
  broker_order_id: string | null;
  occ_symbol: string;
  underlying_symbol: string;
  option_right: "call" | "put";
  strike: string;
  expiration_date: string;
  multiplier: number;
  action: OptionsOrderAction;
  order_type: "limit";
  time_in_force: "day" | "ioc" | "gtc";
  quantity: number;
  filled_quantity: number;
  limit_price: string;
  avg_fill_price: string | null;
  estimated_fees: string;
  realized_fees: string;
  status: OptionsOrderStatus;
  rejection_reason: string | null;
  profit_target_pct: string | null;
  stop_threshold_pct: string | null;
  underlying_invalidation_price: string | null;
  max_hold_minutes: number | null;
  submitted_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  idempotent_replay: boolean;
}

export interface OptionsOrderEvent {
  id: string;
  from_status: string | null;
  to_status: string;
  event_type: string;
  message: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface OptionsFill {
  id: string;
  trading_mode: OptionsTradingMode;
  broker_fill_id: string | null;
  occ_symbol: string;
  action: OptionsOrderAction;
  quantity: number;
  fill_price: string;
  commission: string;
  regulatory_fees: string;
  slippage: string;
  filled_at: string;
}

export interface OptionsOrderDetail {
  order: OptionsOrder;
  events: OptionsOrderEvent[];
  fills: OptionsFill[];
}

export interface OptionsPosition {
  id: string;
  trading_mode: OptionsTradingMode;
  occ_symbol: string;
  underlying_symbol: string;
  option_right: "call" | "put";
  strike: string;
  expiration_date: string;
  multiplier: number;
  status: "open" | "closed" | "expired";
  quantity: number;
  initial_quantity: number;
  avg_entry_price: string;
  current_bid: string | null;
  current_ask: string | null;
  current_mark: string | null;
  entry_fees: string;
  exit_fees: string;
  realized_pnl: string;
  unrealized_pnl: string;
  profit_target_pct: string | null;
  stop_threshold_pct: string | null;
  underlying_invalidation_price: string | null;
  max_hold_minutes: number | null;
  opened_at: string;
  closed_at: string | null;
  close_reason: string | null;
}

export interface OptionsTrade {
  id: string;
  trading_mode: OptionsTradingMode;
  position_id: string | null;
  occ_symbol: string;
  underlying_symbol: string;
  option_right: "call" | "put";
  strike: string;
  expiration_date: string;
  multiplier: number;
  quantity: number;
  entry_price: string;
  exit_price: string;
  gross_pnl: string;
  total_fees: string;
  net_pnl: string;
  return_pct: string;
  opened_at: string;
  closed_at: string;
  exit_reason: string;
}

export interface OptionsPaperAccount {
  id: string;
  starting_capital: string;
  cash_balance: string;
  settled_cash: string;
  unsettled_proceeds: string;
  reserved_cash: string;
  available_settled_cash: string;
  total_equity: string;
  unrealized_pnl: string;
  realized_pnl_today: string;
  realized_pnl_total: string;
  total_fees_paid: string;
  slippage_bps: string;
  open_positions_count: number;
  working_orders_count: number;
  trades_today: number;
  reset_count: number;
  last_settlement_date: string | null;
  isolation_note: string;
}

export interface OptionsReconciliationReport {
  checked_at: string;
  orders_checked: number;
  unknown_orders_resolved: number;
  orders_updated: number;
  unresolved_unknown_order_ids: string[];
  positions_matched: number;
  position_discrepancies: Array<{
    occ_symbol: string;
    discrepancy_type: string;
    local_quantity: number;
    broker_quantity: number;
    detail: string;
  }>;
}

export type OptionsStrategyKind =
  | "vwap_breakout_retest"
  | "opening_range_breakout"
  | "momentum_pullback"
  | "trend_continuation"
  | "custom";

export interface OptionsStrategyMetrics {
  signals_count: number;
  trades_count: number;
  win_rate: string | null;
  net_pnl: string;
  profit_factor: string | null;
  avg_return_pct: string | null;
}

export interface OptionsStrategy {
  id: string;
  name: string;
  strategy_kind: OptionsStrategyKind;
  description: string;
  timeframe: string;
  enabled_paper: boolean;
  enabled_live: boolean;
  is_experimental: boolean;
  active_version: number;
  underlyings: string[];
  risk_overrides: Record<string, unknown>;
  parameters: Record<string, unknown>;
  entry_rules: Record<string, unknown>;
  exit_rules: Record<string, unknown>;
  backtest_config: Record<string, unknown>;
  metrics: OptionsStrategyMetrics;
  created_at: string;
  updated_at: string;
}

export interface OptionsStrategyVersion {
  id: string;
  strategy_id: string;
  version: number;
  parameters: Record<string, unknown>;
  entry_rules: Record<string, unknown>;
  exit_rules: Record<string, unknown>;
  backtest_config: Record<string, unknown>;
  notes: string | null;
  created_at: string;
}

export interface OptionsSignal {
  id: string;
  strategy_id: string | null;
  strategy_version: number | null;
  underlying_symbol: string;
  direction: "call" | "put";
  occ_symbol: string | null;
  signal_quality: string;
  underlying_price: string;
  rationale: Record<string, unknown>;
  created_at: string;
}

export interface OptionsSignalDiagnostics {
  evaluated_signals: number;
  outcomes: Record<string, number>;
  ml_statuses: Record<string, number>;
  top_rejection_reasons: Record<string, number>;
  by_underlying: Record<string, Record<string, number>>;
}

export interface OptionsBacktestRun {
  id: string;
  strategy_id: string | null;
  strategy_version: number;
  strategy_kind: OptionsStrategyKind;
  underlyings: string[];
  start_date: string;
  end_date: string;
  min_dte: number;
  max_dte: number;
  starting_capital: string;
  slippage_bps: string;
  data_quality: string;
  is_approximation: boolean;
  data_quality_notice: string;
  status: string;
  trades_count: number;
  win_rate: string | null;
  avg_return_pct: string | null;
  avg_win: string | null;
  avg_loss: string | null;
  profit_factor: string | null;
  max_drawdown_pct: string;
  expectancy: string | null;
  sharpe_ratio: string | null;
  total_fees: string;
  total_slippage: string;
  net_pnl: string;
  ending_equity: string;
  equity_curve: Array<{ ts: string; equity: string }>;
  trades_ledger: Array<Record<string, string>>;
  created_at: string;
}

export interface OptionsJournalEntry {
  id: string;
  trade_id: string | null;
  position_id: string | null;
  occ_symbol: string | null;
  setup_tag: string | null;
  emotion_tag: string | null;
  rating: number | null;
  notes: string;
  lessons_learned: string | null;
  adhered_to_plan: boolean;
  created_at: string;
  updated_at: string;
}

export interface OptionsHistoricalQuoteImportResult {
  contracts_upserted: number;
  quotes_upserted: number;
  bars_derived: number;
  skipped_invalid_rows: number;
  underlyings: string[];
  min_ts: string | null;
  max_ts: string | null;
  rejection_reasons: Record<string, number>;
}

export interface OptionsQuoteArchiveCoverage {
  underlying_symbol: string;
  distinct_contracts: number;
  quote_rows: number;
  min_ts: string;
  max_ts: string;
}

export interface OptionsFeeDragAttribution {
  avg_fee_per_trade: string;
  fee_to_gross_win_pct: string | null;
  fee_pct_of_starting_capital: string;
  breakeven_win_rate_after_fees_pct: string | null;
}

export interface OptionsStrategyPerformanceAttribution {
  strategy_id: string | null;
  strategy_name: string;
  trades: number;
  win_rate: string;
  gross_pnl: string;
  total_fees: string;
  net_pnl: string;
  expectancy: string;
  fee_drag_pct: string | null;
}

export interface OptionsPerformanceSnapshot {
  id: string;
  trading_mode: OptionsTradingMode;
  snapshot_date: string;
  equity: string;
  cash_balance: string;
  realized_pnl_day: string;
  unrealized_pnl: string;
  fees_day: string;
  trades_count: number;
  win_rate: string | null;
  profit_factor: string | null;
  max_drawdown_pct: string;
  created_at: string;
}

export interface OptionsPerformanceReport {
  trading_mode: OptionsTradingMode;
  starting_capital: string;
  current_equity: string;
  net_pnl: string;
  gross_pnl: string;
  total_fees: string;
  trades_count: number;
  win_rate: string | null;
  avg_return_pct: string | null;
  avg_win: string | null;
  avg_loss: string | null;
  profit_factor: string | null;
  expectancy: string | null;
  sharpe_ratio: string | null;
  max_drawdown_pct: string;
  by_underlying: Record<
    string,
    { trades: number; win_rate: string; gross_pnl?: string; fees?: string; net_pnl: string }
  >;
  by_exit_reason: Record<string, number>;
  equity_curve: Array<{ ts: string; equity: string }>;
  fee_drag?: OptionsFeeDragAttribution;
  by_strategy?: OptionsStrategyPerformanceAttribution[];
  daily_snapshots?: OptionsPerformanceSnapshot[];
}

export interface OptionsMlExperiment {
  id: string;
  name: string;
  task_type: string;
  algorithm: string;
  underlyings: string[];
  features: string[];
  hyperparameters: Record<string, unknown>;
  cv_splits: number;
  purge_bars: number;
  status: string;
  metrics_in_sample: Record<string, unknown>;
  metrics_out_of_sample: Record<string, unknown>;
  notes: string | null;
  registered_model_id: string | null;
  created_at: string;
}

export interface OptionsMlModel {
  id: string;
  experiment_id: string;
  name: string;
  version: number;
  task_type: string;
  algorithm: string;
  features: string[];
  feature_importances: Record<string, number>;
  oos_accuracy: string;
  oos_brier: string;
  validated: boolean;
  disclaimer: string;
  created_at: string;
}

export interface OptionsModelDeployment {
  id: string;
  model_id: string;
  target_environment: OptionsTradingMode;
  active: boolean;
  approval_note: string | null;
  deployed_at: string;
  deactivated_at: string | null;
}

export interface OptionsMlModelHealth {
  model_id: string;
  model_name: string;
  model_version: number;
  task_type: string;
  target_environment: string;
  active: boolean;
  evaluated_at: string;
  status: "healthy" | "warning" | "fallback_rules_only" | "insufficient_data";
  fallback_to_rules_only: boolean;
  evaluation_samples: number;
  realized_samples: number;
  max_feature_psi: number;
  prediction_psi: number;
  oos_brier_baseline: number;
  realized_brier: number | null;
  brier_ceiling: number;
  feature_psi: Record<string, number>;
  drifted_features: string[];
  reasons: string[];
}

export interface OptionsChampionChallengerCandidate {
  algorithm: string;
  experiment_id: string;
  oos_accuracy: number;
  oos_brier: number;
  validated: boolean;
}

export interface OptionsChampionChallengerResult {
  evaluated_at: string;
  task_type: string;
  underlyings: string[];
  sample_count: number;
  champion_model_id: string | null;
  champion_model_name: string | null;
  champion_oos_brier: number | null;
  champion_fallback_active: boolean;
  winner_algorithm: string;
  winner_model_id: string;
  winner_model_name: string;
  winner_model_version: number;
  winner_oos_brier: number;
  winner_oos_accuracy: number;
  winner_validated: boolean;
  promoted_to_paper: boolean;
  promotion_reason: string;
  candidates: OptionsChampionChallengerCandidate[];
}

export interface OptionsGenAiResponse {
  report_type: string;
  answer: string;
  citations: Record<string, unknown>;
  risk_warnings: string[];
  order_authority: string;
}

export interface OptionsSubsystemHealth {
  status: string;
  options_live_trading_enabled: boolean;
  scalping_live_trading_enabled: boolean;
  market_status: string;
  cached_option_quotes: number;
  last_dxlink_event_at: string | null;
  account_streamer_up: boolean;
  subscribed_accounts: string[];
  last_account_event_at: string | null;
  last_reconciled_at: string | null;
  position_discrepancies_count: number;
  unresolved_unknown_orders_count: number;
  required_confirmation_phrase: string;
}

export interface OptionsTournamentEntry {
  rank: number;
  strategy_id: string | null;
  strategy_kind: OptionsStrategyKind;
  variant_label: string;
  parameters: Record<string, unknown>;
  exit_rules: Record<string, unknown>;
  tournament_score: string;
  data_quality: string;
  is_approximation: boolean;
  train_trades: number;
  train_net_pnl: string;
  train_expectancy: string | null;
  train_win_rate: string | null;
  oos_trades: number;
  oos_net_pnl: string;
  oos_expectancy: string | null;
  oos_win_rate: string | null;
  oos_profit_factor: string | null;
  oos_max_drawdown_pct: string;
  oos_total_fees: string;
  oos_fee_drag_pct: string | null;
}

export interface OptionsWalkForwardTournament {
  data_quality: string;
  is_approximation: boolean;
  data_quality_notice: string;
  underlyings: string[];
  train_bar_count: number;
  oos_bar_count: number;
  purge_bars: number;
  train_start_ts: string | null;
  train_end_ts: string | null;
  oos_start_ts: string | null;
  oos_end_ts: string | null;
  candidates_evaluated: number;
  persisted_winner_run_id: string | null;
  entries: OptionsTournamentEntry[];
}

export interface OptionsReadinessGate {
  name: string;
  label: string;
  category: string;
  passed: boolean;
  current_value: string;
  required_value: string;
  detail: string;
}

export interface OptionsLiveReadiness {
  evaluated_at: string;
  ready_for_live: boolean;
  soak_ready: boolean;
  passed_count: number;
  total_count: number;
  min_required_paper_trades: number;
  completed_paper_trades: number;
  paper_net_pnl: string;
  paper_net_expectancy: string | null;
  paper_profit_factor: string | null;
  paper_fee_drag_pct: string | null;
  worst_daily_paper_pnl: string;
  max_daily_loss_limit: string;
  gates: OptionsReadinessGate[];
  blocking_reasons: string[];
  summary_note: string;
}

export interface OptionsDailyDigest {
  session_date: string;
  generated_at: string;
  equity: string;
  realized_pnl_day: string;
  fees_day: string;
  trades_day: number;
  readiness_passed_count: number;
  readiness_total_count: number;
  ready_for_live: boolean;
  soak_ready: boolean;
  completed_paper_trades: number;
  min_required_paper_trades: number;
  paper_net_pnl: string;
  paper_net_expectancy: string | null;
  paper_fee_drag_pct: string | null;
  blocking_reasons: string[];
  weights_empirically_validated: boolean;
  calibration_snapshots: number;
  calibrated_oos_edge_pct: string | null;
  ml_status: string;
  ml_fallback_active: boolean;
  ml_max_feature_psi: number;
  ml_realized_brier: number | null;
  tournament_data_quality: string;
  tournament_is_approximation: boolean;
  tournament_underlyings: string[];
  tournament_top_variant: string | null;
  tournament_top_strategy_kind: string | null;
  tournament_top_oos_net_pnl: string | null;
  tournament_top_oos_trades: number;
  email_delivered: boolean;
}
