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
