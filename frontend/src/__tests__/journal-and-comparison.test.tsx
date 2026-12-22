import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AIStrategyComparisonPanel,
  TradeJournalAndReviewPanel,
} from "@/components/studio/journal-and-comparison-panel";

describe("TradeJournalAndReviewPanel & AIStrategyComparisonPanel", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_journal_test; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders synced journal excursions, saves trader notes, and generates advisory AI review", async () => {
    const user = userEvent.setup();
    let savedNotes: string | null = null;
    let reviewObj: Record<string, unknown> | null = null;

    const makeEntry = () => ({
      id: "j-gold-1",
      domain: "gold",
      trade_ref_id: "tr-101",
      symbol: "XAU/USD",
      strategy_code: "gold_intraday",
      trading_mode: "paper",
      agent_id: "ag-gold-1",
      decision_id: "dec-1",
      review_id: reviewObj ? "rev-1" : null,
      provider: "openai",
      model: "gpt-4.1-mini",
      side: "buy",
      entry_time: "2026-12-22T14:00:00Z",
      exit_time: "2026-12-22T14:25:00Z",
      entry_price: "2650.00",
      exit_price: "2656.50",
      quantity: "1.0",
      stop_loss: "2647.00",
      take_profit: "2657.00",
      fees: "0.40",
      gross_pnl: "6.50",
      net_pnl: "6.10",
      return_pct: "0.23",
      outcome: "win",
      exit_reason: "take_profit",
      mfe_quote: "7.80",
      mae_quote: "1.15",
      slippage_bps: "1.50",
      market_regime: "bullish_trend",
      entry_reasoning: ["London breakout and support retest"],
      ai_recommendation: {},
      risk_assessment: {},
      data_quality: { excursion_source: "stored_ohlcv_candles", bars_sampled: 5 },
      notes: savedNotes,
      review: reviewObj,
      created_at: "2026-12-22T14:25:00Z",
      updated_at: "2026-12-22T14:25:00Z",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = init?.method ?? "GET";

        if (url.includes("/api/journal?") && method === "GET") {
          return new Response(
            JSON.stringify({
              entries: [makeEntry()],
              total_entries: 1,
              reviewed_count: reviewObj ? 1 : 0,
              net_pnl_quote: "6.10",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.includes("/api/ai/agents") && method === "GET") {
          return new Response(
            JSON.stringify({
              agents: [
                {
                  id: "ag-rev-1",
                  name: "Post-Trade Reviewer",
                  agent_type: "trade_review",
                  description: null,
                  enabled: true,
                  operating_mode: "analysis_only",
                  provider: "openai",
                  model: "gpt-4.1-mini",
                  system_prompt: "review",
                  supported_instruments: ["XAU/USD"],
                  supported_timeframes: ["5m"],
                  analysis_frequency_seconds: 300,
                  strategy_config: {},
                  risk_config: {},
                  max_daily_budget_usd: "2.00",
                  active_version: 1,
                  performance_summary: {},
                  last_run_at: null,
                  created_at: "2026-12-22T12:00:00Z",
                  updated_at: "2026-12-22T12:00:00Z",
                },
              ],
              supported_agent_types: ["trade_review"],
              operating_modes: ["analysis_only"],
              supported_timeframes: ["5m"],
              gold_setups: [],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/api/journal/j-gold-1") && method === "PATCH") {
          const body = JSON.parse(String(init?.body ?? "{}")) as { notes?: string };
          savedNotes = body.notes ?? null;
          return new Response(JSON.stringify(makeEntry()), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }

        if (url.endsWith("/api/journal/j-gold-1/review") && method === "POST") {
          reviewObj = {
            id: "rev-1",
            agent_id: "ag-rev-1",
            domain: "gold",
            trade_ref_id: "tr-101",
            symbol: "XAU/USD",
            provider: "openai",
            model: "gpt-4.1-mini",
            entry_valid: true,
            strategy_followed: true,
            regime_accurate: true,
            stop_appropriate: true,
            exit_appropriate: true,
            ai_value_added: true,
            mfe_quote: "7.80",
            mae_quote: "1.15",
            slippage_bps: "1.50",
            summary: "Well-timed London session retest with low adverse excursion.",
            contributing_factors: ["Tight 1.50 bps fill slippage"],
            observations: ["Test partial profit-taking at +1.5R in Strategy Lab."],
            advisory_only: true,
            created_at: "2026-12-22T14:30:00Z",
          };
          return new Response(
            JSON.stringify({
              entry: makeEntry(),
              review: reviewObj,
              run: {
                id: "run-rev-1",
                agent_id: "ag-rev-1",
                agent_version: 1,
                trigger_type: "manual",
                symbol: "XAU/USD",
                timeframe: "5m",
                provider: "openai",
                model: "gpt-4.1-mini",
                status: "succeeded",
                context_summary: {},
                output_payload: {},
                prompt_tokens: 500,
                completion_tokens: 150,
                estimated_cost_usd: "0.0004",
                latency_ms: 420,
                error_message: null,
                created_at: "2026-12-22T14:30:00Z",
              },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    render(<TradeJournalAndReviewPanel />);

    expect(await screen.findByText(/stored_ohlcv_candles/i)).toBeInTheDocument();
    expect(screen.getByText("$7.80")).toBeInTheDocument();
    expect(screen.getByText("1.50 bps")).toBeInTheDocument();

    const textarea = screen.getByLabelText(/Trader Notes/i);
    await user.type(textarea, "Followed London plan.");
    await user.click(screen.getByRole("button", { name: /Save Notes/i }));
    expect(await screen.findByText(/Journal notes saved/i)).toBeInTheDocument();
    expect(savedNotes).toBe("Followed London plan.");

    await user.click(screen.getByRole("button", { name: /Generate AI Trade Review/i }));
    expect(
      await screen.findByText(/Well-timed London session retest/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Advisory Only — No Auto-Mutation/i),
    ).toBeInTheDocument();
  });

  it("renders net-after-AI-cost leaderboard and multi-variant strategy comparison", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = init?.method ?? "GET";

        if (url.endsWith("/api/ai/performance") && method === "GET") {
          return new Response(
            JSON.stringify({
              total_journaled_trades: 3,
              total_ai_attributed_trades: 2,
              total_non_ai_trades: 1,
              total_trading_net_pnl_usd: "42.00",
              total_ai_spend_usd: "0.8500",
              net_platform_pnl_after_ai_usd: "41.15",
              non_ai_baseline: {
                agent_id: null,
                agent_name: "Deterministic Strategies (Without AI Agent)",
                agent_type: "deterministic_baseline",
                provider: "none",
                model: "deterministic_rules",
                operating_mode: "paper_or_live",
                runs_count: 0,
                succeeded_runs: 0,
                failed_runs: 0,
                avg_latency_ms: 0,
                total_tokens: 0,
                proposals_count: 0,
                risk_approved_count: 0,
                risk_approval_rate: "0",
                closed_trades: 1,
                wins: 1,
                losses: 0,
                breakevens: 0,
                win_rate: "1.0",
                gross_pnl_usd: "12.50",
                trading_fees_usd: "0.50",
                net_trading_pnl_usd: "12.00",
                ai_api_cost_usd: "0",
                net_pnl_after_ai_costs_usd: "12.00",
              },
              agents: [
                {
                  agent_id: "ag-gold-1",
                  agent_name: "Gold OpenAI Agent",
                  agent_type: "gold_day_trading",
                  provider: "openai",
                  model: "gpt-4.1-mini",
                  operating_mode: "paper",
                  runs_count: 8,
                  succeeded_runs: 8,
                  failed_runs: 0,
                  avg_latency_ms: 510,
                  total_tokens: 9200,
                  proposals_count: 4,
                  risk_approved_count: 3,
                  risk_approval_rate: "0.75",
                  closed_trades: 2,
                  wins: 2,
                  losses: 0,
                  breakevens: 0,
                  win_rate: "1.0",
                  gross_pnl_usd: "31.00",
                  trading_fees_usd: "1.00",
                  net_trading_pnl_usd: "30.00",
                  ai_api_cost_usd: "0.85",
                  net_pnl_after_ai_costs_usd: "29.15",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/api/ai/agents") && method === "GET") {
          return new Response(
            JSON.stringify({
              agents: [],
              supported_agent_types: [],
              operating_modes: [],
              supported_timeframes: ["5m"],
              gold_setups: [],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/api/ai/compare-strategies") && method === "POST") {
          return new Response(
            JSON.stringify({
              symbol: "XAU/USD",
              timeframe: "5m",
              strategy_code: "gold_intraday",
              candles_evaluated: 400,
              window_start: "2026-12-20T00:00:00Z",
              window_end: "2026-12-22T00:00:00Z",
              starting_capital_quote: "10000",
              hypothetical: true,
              disclaimer: "HYPOTHETICAL BACKTEST RESULTS",
              historical_llm_lookahead_disclosure:
                "HISTORICAL LLM BACKTEST DISCLOSURE: Prioritize forward Paper Trading.",
              best_variant_by_net_after_costs: "strategy_with_ai_validation",
              variants: [
                {
                  variant_id: "baseline_no_ai",
                  label: "gold_intraday (Without AI)",
                  variant_kind: "baseline_no_ai",
                  provider: "none",
                  model: "deterministic_rules",
                  agent_id: null,
                  uses_historical_llm: false,
                  starting_capital_quote: "10000",
                  ending_equity_quote: "10045",
                  total_return_pct: "0.45",
                  net_profit_quote: "45.00",
                  gross_profit_quote: "80.00",
                  gross_loss_quote: "30.00",
                  total_gross_pnl_quote: "50.00",
                  total_fees_quote: "5.00",
                  total_slippage_quote: "2.00",
                  win_rate: "0.55",
                  profit_factor: "2.10",
                  max_drawdown_quote: "25.00",
                  max_drawdown_pct: "0.25",
                  sharpe_ratio: 1.4,
                  sortino_ratio: 1.9,
                  avg_win_quote: "16.00",
                  avg_loss_quote: "-7.50",
                  expectancy_quote: "5.00",
                  trade_count: 9,
                  wins: 5,
                  losses: 4,
                  breakevens: 0,
                  avg_hold_seconds: 900,
                  max_consecutive_wins: 3,
                  max_consecutive_losses: 2,
                  recovery_factor: "1.80",
                  ai_evaluations_run: 0,
                  ai_tokens_used: 0,
                  ai_api_cost_usd: "0",
                  net_profit_after_trading_and_ai_costs_quote: "45.00",
                  net_return_after_ai_costs_pct: "0.45",
                  sampled_equity_curve: [],
                  notes: [],
                },
                {
                  variant_id: "strategy_with_ai_validation",
                  label: "gold_intraday + Causal AI Regime Gate",
                  variant_kind: "strategy_with_ai_validation",
                  provider: "local_quant_gate",
                  model: "causal_regime_v2",
                  agent_id: null,
                  uses_historical_llm: false,
                  starting_capital_quote: "10000",
                  ending_equity_quote: "10072",
                  total_return_pct: "0.72",
                  net_profit_quote: "72.00",
                  gross_profit_quote: "90.00",
                  gross_loss_quote: "15.00",
                  total_gross_pnl_quote: "75.00",
                  total_fees_quote: "3.00",
                  total_slippage_quote: "1.20",
                  win_rate: "0.75",
                  profit_factor: "4.80",
                  max_drawdown_quote: "15.00",
                  max_drawdown_pct: "0.15",
                  sharpe_ratio: 2.2,
                  sortino_ratio: 3.1,
                  avg_win_quote: "30.00",
                  avg_loss_quote: "-15.00",
                  expectancy_quote: "18.00",
                  trade_count: 4,
                  wins: 3,
                  losses: 1,
                  breakevens: 0,
                  avg_hold_seconds: 1050,
                  max_consecutive_wins: 3,
                  max_consecutive_losses: 1,
                  recovery_factor: "4.80",
                  ai_evaluations_run: 0,
                  ai_tokens_used: 0,
                  ai_api_cost_usd: "0",
                  net_profit_after_trading_and_ai_costs_quote: "72.00",
                  net_return_after_ai_costs_pct: "0.72",
                  sampled_equity_curve: [],
                  notes: [],
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    render(<AIStrategyComparisonPanel />);

    expect(await screen.findByText("Gold OpenAI Agent")).toBeInTheDocument();
    expect(screen.getByText("$29.15")).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: /Compare Without AI vs\. AI Variants/i }),
    );

    await waitFor(() => {
      expect(
        screen.getByText(/gold_intraday \+ Causal AI Regime Gate/i),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(/HISTORICAL LLM BACKTEST DISCLOSURE/i),
    ).toBeInTheDocument();
  });
});
