export type AIAgentType =
  | "gold_day_trading"
  | "options_trading"
  | "market_intelligence"
  | "strategy_evaluation"
  | "trade_review";

export type AgentOperatingMode = "analysis_only" | "paper" | "live";

export interface AIAgent {
  id: string;
  name: string;
  agent_type: AIAgentType;
  description: string | null;
  enabled: boolean;
  operating_mode: AgentOperatingMode;
  provider: "openai" | "gemini";
  model: string;
  system_prompt: string;
  supported_instruments: string[];
  supported_timeframes: string[];
  analysis_frequency_seconds: number;
  strategy_config: Record<string, unknown>;
  risk_config: Record<string, unknown>;
  max_daily_budget_usd: string;
  active_version: number;
  performance_summary: {
    runs?: number;
    proposals?: number;
    risk_approved?: number;
    [key: string]: unknown;
  };
  last_run_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AIAgentRun {
  id: string;
  agent_id: string;
  agent_version: number;
  trigger_type: string;
  symbol: string;
  timeframe: string;
  provider: string;
  model: string;
  status: string;
  context_summary: Record<string, unknown>;
  output_payload: Record<string, unknown>;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cost_usd: string;
  latency_ms: number;
  error_message: string | null;
  created_at: string;
}

export interface AgentRiskAssessment {
  approved: boolean;
  actionable: boolean;
  rejection_reasons: string[];
  calculated_risk_usd: string | number;
  calculated_reward_usd: string | number;
  actual_risk_reward_ratio: string | number | null;
  position_size: string | number;
  estimated_exposure_usd: string | number;
  estimated_transaction_cost_usd: string | number;
  available_buying_power_usd: string | number;
  remaining_daily_risk_budget_usd: string | number;
  checks_run: string[];
}

export interface AITradeDecision {
  id: string;
  agent_id: string | null;
  run_id: string | null;
  domain: "gold" | "spot" | "options";
  operating_mode: AgentOperatingMode;
  symbol: string;
  contract_identifier: string | null;
  timeframe: string;
  market_regime: string;
  decision: string;
  strategy_name: string;
  confidence_raw: string;
  entry_price: string | null;
  stop_loss: string | null;
  take_profit: string | null;
  quantity: string | null;
  risk_reward_ratio: string | null;
  reasoning: string[];
  risk_flags: string[];
  decision_payload: Record<string, unknown>;
  risk_assessment: Partial<AgentRiskAssessment>;
  risk_approved: boolean;
  approval_status: string;
  expires_at: string;
  is_expired: boolean;
  decided_by_user_at: string | null;
  executed_order_id: string | null;
  rejection_reason: string | null;
  created_at: string;
}

export interface AgentsCatalogResponse {
  agents: AIAgent[];
  supported_agent_types: AIAgentType[];
  operating_modes: AgentOperatingMode[];
  supported_timeframes: string[];
  gold_setups: string[];
  live_trading_enabled: boolean;
  options_live_trading_enabled: boolean;
}

export interface AnalyzeAgentResponse {
  run: AIAgentRun;
  decision: AITradeDecision | null;
  review: Record<string, unknown> | null;
}

export interface DecisionApprovalResponse {
  decision: AITradeDecision;
  risk_assessment: AgentRiskAssessment;
  order_id: string | null;
  order_state: string | null;
}

export interface GoldCandlePoint {
  t: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
}

export interface GoldOverviewResponse {
  symbol: string;
  exchange: string;
  timeframe: string;
  higher_timeframe: string;
  as_of: string;
  data_available: boolean;
  session: string;
  spot_price: string | null;
  bid: string | null;
  ask: string | null;
  spread_bps: string | null;
  data_freshness_seconds: number | null;
  candles: GoldCandlePoint[];
  indicators: Record<string, number | null>;
  market_structure: {
    trend_direction?: string;
    market_regime?: string;
    swing_highs?: number[];
    swing_lows?: number[];
    nearest_support?: number | null;
    nearest_resistance?: number | null;
    demand_zone?: [number, number] | null;
    supply_zone?: [number, number] | null;
    break_of_structure?: string | null;
    change_of_character?: string | null;
    liquidity_sweep?: string | null;
    breakout_retest?: string | null;
    session?: string;
  };
  multi_timeframe_summary: Record<
    string,
    {
      bars: number;
      close: number;
      trend_direction: string;
      market_regime: string;
      ema_9?: number | null;
      ema_21?: number | null;
      rsi_14?: number | null;
      adx_14?: number | null;
    }
  >;
  economic_context: {
    session?: string;
    market_open?: boolean;
    calendar_feed_status?: string;
    high_impact_blackout_active?: boolean;
    upcoming_events?: Array<{
      title: string;
      category: string;
      impact: string;
      minutes_until: number | null;
    }>;
  };
  strategy_signals: Array<{
    strategy: string;
    triggered: boolean;
    side?: string;
    price_ref?: string;
    stop_price?: string;
    take_profit_price?: string;
    reasons?: string[];
    blocked_reasons?: string[];
  }>;
  mt5_connected: boolean;
  mt5_environment: string | null;
  open_positions: Array<{
    id: string;
    mode: string;
    quantity: string;
    avg_entry_price: string | null;
    stop_price: string | null;
    take_profit_price: string | null;
    opened_at: string;
  }>;
  recent_trades: Array<{
    id: string;
    mode: string;
    strategy_code: string;
    entry_price: string;
    exit_price: string;
    quantity: string;
    net_pnl: string;
    outcome: string;
    exit_reason: string;
    exit_time: string;
  }>;
  recent_decisions: AITradeDecision[];
}

export interface GlobalAgentRiskProfile {
  starting_equity_usd: string;
  max_risk_per_trade_pct: string;
  max_risk_per_trade_usd: string;
  max_daily_loss_usd: string;
  max_weekly_loss_usd: string;
  max_drawdown_pct: string;
  max_open_positions: number;
  max_position_size_base: string;
  max_position_notional_usd: string;
  max_trades_per_day: number;
  max_consecutive_losses: number;
  max_spread_bps: string;
  min_risk_reward_ratio: string;
  min_available_buying_power_usd: string;
  max_data_age_seconds: number;
  cooldown_minutes_after_loss: number;
  allow_short_entries: boolean;
}

export interface AITradeReview {
  id: string;
  agent_id: string | null;
  domain: "gold" | "spot" | "options";
  trade_ref_id: string;
  symbol: string;
  provider: string;
  model: string;
  entry_valid: boolean;
  strategy_followed: boolean;
  regime_accurate: boolean;
  stop_appropriate: boolean;
  exit_appropriate: boolean;
  ai_value_added: boolean;
  mfe_quote: string | null;
  mae_quote: string | null;
  slippage_bps: string | null;
  summary: string;
  contributing_factors: string[];
  observations: string[];
  advisory_only: boolean;
  created_at: string;
}

export interface TradeJournalEntry {
  id: string;
  domain: "gold" | "spot" | "options";
  trade_ref_id: string;
  symbol: string;
  strategy_code: string;
  trading_mode: string;
  agent_id: string | null;
  decision_id: string | null;
  review_id: string | null;
  provider: string | null;
  model: string | null;
  side: string;
  entry_time: string;
  exit_time: string;
  entry_price: string;
  exit_price: string;
  quantity: string;
  stop_loss: string | null;
  take_profit: string | null;
  fees: string;
  gross_pnl: string;
  net_pnl: string;
  return_pct: string;
  outcome: "win" | "loss" | "breakeven" | string;
  exit_reason: string;
  mfe_quote: string | null;
  mae_quote: string | null;
  slippage_bps: string | null;
  market_regime: string | null;
  entry_reasoning: string[];
  ai_recommendation: Record<string, unknown>;
  risk_assessment: Record<string, unknown>;
  data_quality: {
    excursion_source?: string;
    bars_sampled?: number;
    quotes_sampled?: number;
    underlying_symbol?: string;
    option_right?: string;
    strike?: string;
    expiration_date?: string;
    [key: string]: unknown;
  };
  notes: string | null;
  review: AITradeReview | null;
  created_at: string;
  updated_at: string;
}

export interface TradeJournalListResponse {
  entries: TradeJournalEntry[];
  total_entries: number;
  reviewed_count: number;
  net_pnl_quote: string;
}

export interface JournalReviewResponse {
  entry: TradeJournalEntry;
  review: AITradeReview;
  run: AIAgentRun;
}

export interface AgentPerformanceRow {
  agent_id: string | null;
  agent_name: string;
  agent_type: string;
  provider: string;
  model: string;
  operating_mode: string;
  runs_count: number;
  succeeded_runs: number;
  failed_runs: number;
  avg_latency_ms: number;
  total_tokens: number;
  proposals_count: number;
  risk_approved_count: number;
  risk_approval_rate: string;
  closed_trades: number;
  wins: number;
  losses: number;
  breakevens: number;
  win_rate: string;
  gross_pnl_usd: string;
  trading_fees_usd: string;
  net_trading_pnl_usd: string;
  ai_api_cost_usd: string;
  net_pnl_after_ai_costs_usd: string;
}

export interface AgentPerformanceReport {
  total_journaled_trades: number;
  total_ai_attributed_trades: number;
  total_non_ai_trades: number;
  total_trading_net_pnl_usd: string;
  total_ai_spend_usd: string;
  net_platform_pnl_after_ai_usd: string;
  agents: AgentPerformanceRow[];
  non_ai_baseline: AgentPerformanceRow;
}

export interface StrategyComparisonVariant {
  variant_id: string;
  label: string;
  variant_kind: string;
  provider: string;
  model: string;
  agent_id: string | null;
  uses_historical_llm: boolean;
  starting_capital_quote: string;
  ending_equity_quote: string;
  total_return_pct: string;
  net_profit_quote: string;
  gross_profit_quote: string;
  gross_loss_quote: string;
  total_gross_pnl_quote: string;
  total_fees_quote: string;
  total_slippage_quote: string;
  win_rate: string;
  profit_factor: string | null;
  max_drawdown_quote: string;
  max_drawdown_pct: string;
  sharpe_ratio: number | null;
  sortino_ratio: number | null;
  avg_win_quote: string;
  avg_loss_quote: string;
  expectancy_quote: string;
  trade_count: number;
  wins: number;
  losses: number;
  breakevens: number;
  avg_hold_seconds: number;
  max_consecutive_wins: number;
  max_consecutive_losses: number;
  recovery_factor: string | null;
  ai_evaluations_run: number;
  ai_tokens_used: number;
  ai_api_cost_usd: string;
  net_profit_after_trading_and_ai_costs_quote: string;
  net_return_after_ai_costs_pct: string;
  sampled_equity_curve: Array<{ ts: string; equity: string; drawdown_pct: string }>;
  notes: string[];
}

export interface StrategyComparisonReport {
  symbol: string;
  timeframe: string;
  strategy_code: string;
  candles_evaluated: number;
  window_start: string;
  window_end: string;
  starting_capital_quote: string;
  hypothetical: boolean;
  disclaimer: string;
  historical_llm_lookahead_disclosure: string;
  best_variant_by_net_after_costs: string;
  variants: StrategyComparisonVariant[];
}

export interface ScheduledSweepSummary {
  evaluated_agents: number;
  decisions_created: number;
  reviews_created: number;
  skipped_deduplicated_or_cooldown: number;
  skipped_missing_data_or_credentials: number;
  errors: number;
  events: Array<Record<string, unknown>>;
}

export interface AICommandOverviewResponse {
  as_of: string;
  active_operating_mode: AgentOperatingMode;
  server_gates: {
    scalping_live_enabled: boolean;
    options_live_enabled: boolean;
    ai_agent_scheduler_enabled: boolean;
  };
  kill_switches: {
    scalping_trading_blocked: boolean;
    options_trading_blocked: boolean;
  };
  ai_providers: {
    configured: Array<{
      provider: string;
      status: string;
      selected_model: string | null;
      key_hint: string;
    }>;
    spend_today_usd: string;
    daily_budget_usd: string;
    daily_budget_utilization_pct: string;
    spend_month_usd: string;
    monthly_budget_usd: string;
  };
  connected_brokers: Array<{
    domain: string;
    venue: string;
    environment: string;
    status: string;
  }>;
  agents_summary: {
    total: number;
    enabled: number;
    by_mode: {
      analysis_only: number;
      paper: number;
      live: number;
    };
  };
  gold_snapshot: {
    data_available: boolean;
    spot_price: string | null;
    spread_bps: string | null;
    session: string;
    market_regime: string;
  };
  options_watchlist: string[];
  portfolio_and_activity: {
    open_spot_positions: number;
    open_options_positions: number;
    pending_approvals: number;
    daily_realized_pnl_usd: string;
    max_daily_loss_limit_usd: string;
    daily_risk_utilization_pct: string;
    total_journaled_trades: number;
    win_rate: string;
  };
  latest_decisions: AITradeDecision[];
}
