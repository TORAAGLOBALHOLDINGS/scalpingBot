/**
 * Strict TypeScript contracts matching the FastAPI Pydantic response schemas.
 * All monetary / quantity values remain fixed-point decimal strings from the backend.
 */

export type TradingMode = "paper" | "sandbox" | "live";
export const LIVE_CONFIRMATION_PHRASE = "I UNDERSTAND LIVE TRADING RISKS";
export type BotStatus = "stopped" | "starting" | "running" | "halted" | "error";
export type TradeOutcome = "win" | "loss" | "breakeven";
export type ExitReason =
  | "take_profit"
  | "stop_loss"
  | "signal"
  | "timeout"
  | "kill_switch"
  | "manual";

export interface User {
  id: string;
  email: string;
  display_name: string | null;
  role: "user" | "admin";
  email_verified: boolean;
  mfa_enabled: boolean;
  mfa_recovery_codes_remaining?: number;
  preferences: Record<string, unknown>;
  created_at: string;
}

export interface SessionInfo {
  id: string;
  created_at: string;
  last_used_at: string | null;
  ip_address: string | null;
  user_agent: string | null;
  current: boolean;
}

export interface FeeTier {
  maker_rate: string | null;
  taker_rate: string | null;
  tier_name: string | null;
}

export interface ConnectExchangeResponse {
  account: ExchangeAccount;
  warnings: string[];
  security_notice: string;
}

export interface Mt5BridgeStatus {
  configured: boolean;
  reachable: boolean;
  bridge_url: string | null;
  novnc_url: string | null;
  terminal_running: boolean;
  ipc_connected: boolean;
  novnc_ready: boolean;
  logged_in: boolean;
  account_login: string | null;
  broker_server: string | null;
  currency: string | null;
  balance: string | null;
  free_margin: string | null;
  leverage: number | null;
  trade_allowed: boolean;
  trade_expert: boolean;
  investor_mode: boolean;
  is_demo: boolean | null;
  recommended_environment: "sandbox" | "production" | null;
  error: string | null;
}

export interface BalancesResponse {
  account_id: string;
  exchange: string;
  environment: "sandbox" | "production";
  fetched_at: string;
  source: string;
  balances: ExchangeBalance[];
}

export interface MfaSetupResponse {
  secret: string;
  otpauth_uri: string;
}

export interface MfaEnableResponse {
  message: string;
  recovery_codes: string[];
}

export interface RiskProfile {
  max_daily_loss_quote: string | null;
  max_total_exposure_quote: string | null;
  current_exposure_quote: string;
  realized_pnl_today_quote: string;
}

export interface AdminOverview {
  checked_at: string;
  app_env: string;
  live_trading_enabled: boolean;
  engine_alive: boolean;
  engine_heartbeat_at: string | null;
  worker_alive: boolean;
  worker_heartbeat_at: string | null;
  engine_leases: Record<string, string | null>;
  global_kill_switch_active: boolean;
  global_kill_switch_reason: string | null;
  users_total: number;
  users_verified: number;
  users_mfa_enabled: number;
  bots_total: number;
  bots_by_status: Record<string, number>;
  bots_by_mode: Record<string, number>;
  jobs_by_status: Record<string, number>;
  active_model_version: string | null;
}

export interface AdminAuditLog {
  id: string;
  user_id: string | null;
  action: string;
  entity_type: string | null;
  entity_id: string | null;
  ip_address: string | null;
  request_id: string | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface InstrumentInfo {
  instrument_id: string;
  symbol: string;
  exchange_symbol: string;
  display_name: string;
  asset_class: "crypto" | "equity" | "forex" | "commodity" | string;
  instrument_type: string;
  exchange: string;
  base_currency: string;
  quote_currency: string;
  contract_multiplier: string;
  min_order_size: string;
  max_order_size: string;
  min_notional: string;
  max_notional: string;
  quantity_precision: number;
  price_precision: number;
  tick_size: string;
  lot_size: string;
  tick_value: string;
  trading_hours: {
    is_24_7: boolean;
    timezone: string;
    summary: string;
    open_buffer_minutes?: number;
    close_buffer_minutes?: number;
  };
  margin_requirement: {
    initial_margin_rate: string;
    maintenance_margin_rate: string;
    max_leverage: string;
  } | null;
  supported_order_types: string[];
  trading_status: string;
  live_trading_approved: boolean;
  rollout_phase: number;
  metadata_source: string;
  engine_tracked: boolean;
  compatible_strategies: string[];
  last_price: string | null;
  spread_bps: string | null;
}

export interface CompatibleStrategyInfo {
  code: string;
  version: number;
  name: string;
  description: string;
  supported_asset_classes: string[];
  supported_instrument_types: string[];
  default_params_by_symbol: Record<string, Record<string, unknown>>;
  params_schema: Record<string, unknown>;
}

export interface InstrumentPerformanceRow {
  symbol: string;
  exchange: string;
  asset_class: string;
  instrument_type: string;
  mode: TradingMode;
  hypothetical: boolean;
  trade_count: number;
  wins: number;
  losses: number;
  breakevens: number;
  win_rate: string;
  profit_factor: string | null;
  gross_pnl: string;
  total_fees: string;
  net_pnl: string;
  open_positions: number;
}

export interface PredictionsResponse {
  items: AIPredictionItem[];
  stats: PredictionStats;
}

export interface ExchangeAccount {
  id: string;
  exchange: string;
  environment: "sandbox" | "production";
  label: string;
  status: "pending_validation" | "active" | "invalid" | "revoked";
  key_hint: string | null;
  can_view: boolean | null;
  can_trade: boolean | null;
  transfer_enabled: boolean | null;
  portfolio_id: string | null;
  fee_tier: FeeTier | null;
  last_validated_at: string | null;
  last_error: string | null;
  created_at: string;
}

export interface SupportedExchange {
  id: string;
  display_name: string;
  environments: string[];
  default_symbol: string;
  credential_fields: Array<{
    name: string;
    label: string;
    help: string;
    multiline: boolean;
  }>;
  setup_instructions: string[];
}

export interface ExchangeBalance {
  asset: string;
  available: string;
  hold: string;
  total: string;
}

export interface Candle {
  open_time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
  trade_count?: number | null;
  source: string;
  complete: boolean;
}

export interface BotConfig {
  id: string;
  version: number;
  candle_interval: string;
  strategy_params: Record<string, unknown>;
  capital_per_trade_pct: string;
  max_position_quote: string;
  max_open_positions: number;
  take_profit_pct: string;
  stop_loss_pct: string;
  max_daily_loss_quote: string;
  max_drawdown_pct: string;
  max_spread_bps: string;
  max_slippage_bps: string;
  min_ai_confidence: string;
  use_ai_filter: boolean;
  max_trades_per_day: number;
  loss_streak_cooldown_n: number;
  cooldown_minutes: number;
  max_hold_minutes: number | null;
  created_at: string;
}

export interface PaperSession {
  id: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  starting_balances: Record<string, string>;
  balances: {
    USD?: string;
    BTC?: string;
    holds?: Record<string, string>;
    peak_equity?: string;
  };
  fee_model: Record<string, string>;
  slippage_model: Record<string, string>;
  hypothetical: boolean;
}

export interface ActivePositionSummary {
  id: string;
  symbol: string;
  status: "open" | "closing" | "closed";
  quantity: string;
  avg_entry_price: string | null;
  stop_price: string | null;
  take_profit_price: string | null;
  opened_at: string;
}

export interface BotSummary {
  id: string;
  name: string;
  exchange: string;
  symbol: string;
  asset_class?: string;
  instrument_type?: string;
  live_trading_approved?: boolean;
  exchange_account_id?: string | null;
  exchange_account_label?: string | null;
  strategy_code: string;
  mode: TradingMode;
  status: BotStatus;
  status_reason: string | null;
  hypothetical: boolean;
  active_config_version: number | null;
  live_confirmed_at: string | null;
  started_at: string | null;
  stopped_at: string | null;
  created_at: string;
}

export interface BotDetail extends BotSummary {
  disclaimer: string | null;
  exchange_account_id: string | null;
  active_config: BotConfig | null;
  paper_session: PaperSession | null;
  open_position: ActivePositionSummary | null;
}

export interface PreflightReport {
  target_mode: TradingMode;
  ready: boolean;
  checks: Array<{ name: string; passed: boolean; message: string }>;
  fee_tier: Record<string, string | null> | null;
  available_quote: string | null;
  available_base: string | null;
  checked_at: string;
}

export interface TradeRecord {
  id: string;
  bot_id: string;
  position_id: string;
  entry_order_id: string | null;
  exit_order_id: string | null;
  mode: TradingMode;
  hypothetical: boolean;
  symbol: string;
  strategy_code: string;
  entry_price: string;
  exit_price: string;
  quantity: string;
  entry_time: string;
  exit_time: string;
  fees_quote: string;
  gross_pnl: string;
  net_pnl: string;
  return_pct: string;
  outcome: TradeOutcome;
  exit_reason: ExitReason;
}

export interface OrderRecord {
  id: string;
  client_order_id: string;
  exchange_order_id: string | null;
  bot_id: string;
  position_id: string | null;
  mode: TradingMode;
  hypothetical: boolean;
  symbol: string;
  side: "buy" | "sell";
  type: "market" | "limit";
  purpose: string;
  price: string | null;
  quantity: string;
  filled_qty: string;
  filled_quote: string;
  avg_fill_price: string | null;
  fee_total: string;
  state: string;
  state_reason: string | null;
  created_at: string;
}

export interface PositionRecord {
  id: string;
  bot_id: string;
  mode: TradingMode;
  hypothetical: boolean;
  symbol: string;
  status: "open" | "closing" | "closed";
  quantity: string;
  avg_entry_price: string | null;
  cost_basis_quote: string;
  entry_fees_quote: string;
  stop_price: string | null;
  take_profit_price: string | null;
  opened_at: string;
  closed_at: string | null;
}

export interface PerformanceSummary {
  mode: TradingMode;
  hypothetical: boolean;
  disclaimer: string | null;
  bot_id: string | null;
  trade_count: number;
  wins: number;
  losses: number;
  breakevens: number;
  win_rate: string;
  profit_factor: string | null;
  gross_pnl: string;
  total_fees: string;
  net_pnl: string;
  daily_pnl: string;
  max_drawdown_pct: string;
  paper_balances: Record<string, string> | null;
  daily_series: Array<{
    bot_id: string;
    day: string;
    mode: TradingMode;
    trades: number;
    wins: number;
    losses: number;
    gross_pnl: string;
    net_pnl: string;
    fees: string;
  }>;
}

export interface RiskStatus {
  trading_blocked: boolean;
  kill_switches: Array<{
    id: string;
    scope: "global" | "user" | "bot";
    scope_id: string | null;
    reason: string;
    activated_at: string;
  }>;
  bots: Array<{
    id: string;
    name: string;
    mode: string;
    status: string;
    status_reason: string | null;
  }>;
  recent_events: Array<{
    id: string;
    bot_id: string | null;
    check_name: string;
    result: string;
    message: string | null;
    created_at: string;
  }>;
}

export interface SignalRecord {
  id: string;
  bot_id: string;
  mode: TradingMode;
  hypothetical: boolean;
  ts: string;
  symbol: string;
  signal_type: "entry" | "exit" | "no_trade";
  side: "buy" | "sell" | null;
  reason_codes: string[];
  price_ref: string | null;
  outcome: string;
  ai_probability: string | null;
  ai_passed: boolean | null;
}

export interface LiveStreamSnapshot {
  symbol: string;
  ts: string;
  engine_running: boolean;
  health: Record<string, unknown> | null;
  ticker: {
    price?: string;
    best_bid?: string;
    best_ask?: string;
    volume_24h?: string | null;
    ts?: string;
  } | null;
  book: {
    best_bid?: string;
    best_ask?: string;
    spread?: string;
    spread_bps?: string;
    bid_depth_quote?: string;
    ask_depth_quote?: string;
    imbalance?: string;
    ts?: string;
  } | null;
  latest_candle: Candle | null;
  trading_blocked: boolean;
  bots: Array<{
    id: string;
    name: string;
    mode: TradingMode;
    status: BotStatus;
    status_reason: string | null;
    hypothetical: boolean;
  }>;
  positions: Array<{
    id: string;
    bot_id: string;
    mode: TradingMode;
    hypothetical: boolean;
    symbol: string;
    status: string;
    quantity: string;
    avg_entry_price: string | null;
    stop_price: string | null;
    take_profit_price: string | null;
    opened_at: string;
  }>;
  open_orders: Array<{
    id: string;
    bot_id: string;
    client_order_id: string;
    mode: TradingMode;
    hypothetical: boolean;
    symbol: string;
    side: "buy" | "sell";
    type: string;
    purpose: string;
    price: string | null;
    quantity: string;
    filled_qty: string;
    state: string;
    created_at: string;
  }>;
  latest_signal: SignalRecord | null;
}

export interface ModelVersionInfo {
  id: string;
  name: string;
  version: number;
  algorithm: string;
  calibration: string | null;
  status: "candidate" | "active" | "retired" | "rejected";
  feature_set_hash: string;
  feature_names: string[];
  label_spec: Record<string, unknown>;
  hyperparams: Record<string, unknown>;
  train_start: string;
  train_end: string;
  val_start: string;
  val_end: string;
  test_start: string;
  test_end: string;
  metrics: Record<string, unknown>;
  artifact_sha256: string;
  promoted_at: string | null;
  notes: string | null;
  created_at: string;
}

export interface PredictionStats {
  total_predictions: number;
  realized_count: number;
  recent_accuracy: number | null;
  passed_precision: number | null;
  empirical_win_rate: number | null;
  brier_score: number | null;
  mean_probability: number | null;
}

export interface ModelStatusResponse {
  role_note: string;
  active_model: ModelVersionInfo | null;
  latest_version: ModelVersionInfo | null;
  market_regime: {
    symbol: string;
    data_available: boolean;
    trend: "uptrend" | "downtrend" | "range" | "unknown";
    volatility_regime: "low" | "normal" | "high" | "unknown";
    atr_pct: number | null;
    realized_vol_1h: number | null;
    rsi_14: number | null;
    latest_model_confidence: string | null;
    as_of: string | null;
  };
  recent_prediction_stats: PredictionStats;
  risk_warnings: string[];
}

export interface AIPredictionItem {
  id: string;
  model_version_id: string;
  bot_id: string | null;
  signal_id: string | null;
  ts: string;
  probability: string;
  threshold: string;
  passed: boolean;
  realized_label: number | null;
  realized_at: string | null;
}

export interface RetrainJobResponse {
  job_id: string;
  status: "pending" | "running" | "completed" | "failed";
  error: string | null;
  model_version: ModelVersionInfo | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface BacktestDetail {
  id: string;
  strategy_code: string;
  symbol: string;
  candle_interval: string;
  data_start: string;
  data_end: string;
  status: string;
  hypothetical: boolean;
  disclaimer: string;
  metrics: Record<string, unknown>;
  cost_assumptions: Record<string, unknown>;
  config?: Record<string, unknown>;
  equity_curve?: Array<{ ts: string; equity: string; drawdown_pct: string }>;
  trades?: Array<{
    id: string;
    entry_price: string;
    exit_price: string;
    quantity: string;
    entry_time: string;
    exit_time: string;
    fees_quote: string;
    slippage_quote: string;
    gross_pnl: string;
    net_pnl: string;
    outcome: TradeOutcome;
    exit_reason: ExitReason;
    ai_probability: string | null;
  }>;
  error: string | null;
  created_at: string;
}
