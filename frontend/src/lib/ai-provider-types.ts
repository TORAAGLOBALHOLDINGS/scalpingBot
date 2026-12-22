export type AIProviderId = "openai" | "gemini";

export interface AIModelInfo {
  id: string;
  display_name: string;
  provider: AIProviderId;
  supports_structured_outputs: boolean;
  supports_temperature: boolean;
  context_window: number | null;
  input_cost_per_1m_usd: string;
  output_cost_per_1m_usd: string;
}

export interface AIProviderCard {
  provider: AIProviderId;
  display_name: string;
  configured: boolean;
  credential_id: string | null;
  status: string;
  key_hint: string | null;
  selected_model: string | null;
  available_models: AIModelInfo[];
  last_tested_at: string | null;
  updated_at: string | null;
  last_error: string | null;
}

export interface AIProviderSettings {
  default_provider: AIProviderId;
  default_model: string | null;
  fallback_enabled: boolean;
  fallback_provider: AIProviderId | null;
  fallback_model: string | null;
  temperature: string;
  max_output_tokens: number;
  request_timeout_seconds: number;
  max_requests_per_minute: number;
  daily_budget_usd: string;
  monthly_budget_usd: string;
  default_analysis_frequency_seconds: number;
  updated_at: string;
}

export interface AISpendSummary {
  daily_spent_usd: string;
  monthly_spent_usd: string;
  daily_budget_remaining_usd: string;
  monthly_budget_remaining_usd: string;
  daily_requests: number;
  monthly_requests: number;
  daily_tokens: number;
  monthly_tokens: number;
}

export interface AIProvidersOverview {
  providers: AIProviderCard[];
  settings: AIProviderSettings;
  spend: AISpendSummary;
}

export interface AIConnectionTestResult {
  ok: boolean;
  provider: AIProviderId;
  latency_ms: number;
  discovered_models: AIModelInfo[];
  default_recommended_model: string | null;
  error_code: string | null;
  message: string;
}

export interface AIUsageRecord {
  id: string;
  provider: string;
  model: string;
  operation: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: string;
  latency_ms: number;
  status: string;
  used_fallback: boolean;
  error_code: string | null;
  created_at: string;
}

export interface AIUsageHistoryResponse {
  spend: AISpendSummary;
  items: AIUsageRecord[];
}
