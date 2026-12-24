import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AIAgentsApprovalPanel,
  GoldTradingPanel,
} from "@/components/studio/gold-and-agents-panel";

describe("Gold Trading & AI Agents / Trade Approval Gateway UI", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_gold_agents; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Spot Gold XAU/USD indicators, candlesticks, and runs manual Gold AI analysis", async () => {
    const user = userEvent.setup();
    let analyzed = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();

        if (url.includes("/api/gold/overview")) {
          return new Response(
            JSON.stringify({
              symbol: "XAU/USD",
              exchange: "mt5",
              timeframe: "5m",
              higher_timeframe: "1h",
              as_of: "2026-12-22T15:00:00Z",
              data_available: true,
              session: "london_ny_overlap",
              spot_price: "2652.40",
              bid: "2652.30",
              ask: "2652.50",
              spread_bps: "0.75",
              data_freshness_seconds: 2.0,
              candles: [
                { t: "2026-12-22T14:50:00Z", o: 2650, h: 2653, l: 2649.5, c: 2652.4, v: 120 },
              ],
              indicators: { ema_9: 2651.2, ema_21: 2648.9, rsi_14: 61.5, vwap: 2650.1 },
              market_structure: {
                trend_direction: "bullish",
                market_regime: "bullish_trend",
                nearest_support: 2647.5,
                nearest_resistance: 2658.0,
                break_of_structure: "bullish_bos",
              },
              multi_timeframe_summary: {},
              economic_context: { calendar_feed_status: "unconfigured_no_fabricated_events" },
              strategy_signals: [
                { strategy: "breakout_retest", triggered: true, side: "BUY" },
              ],
              mt5_connected: true,
              mt5_environment: "sandbox",
              open_positions: [],
              recent_trades: [],
              recent_decisions: [],
            }),
            { status: 200 }
          );
        }

        if (url.includes("/api/ai/agents?agent_type=gold_day_trading")) {
          return new Response(
            JSON.stringify({
              agents: [
                {
                  id: "ag-gold-1",
                  name: "London Gold Agent",
                  agent_type: "gold_day_trading",
                  description: null,
                  enabled: true,
                  operating_mode: "paper",
                  provider: "openai",
                  model: "gpt-4.1-mini",
                  system_prompt: "prompt",
                  supported_instruments: ["XAU/USD"],
                  supported_timeframes: ["5m"],
                  analysis_frequency_seconds: 300,
                  strategy_config: {},
                  risk_config: {},
                  max_daily_budget_usd: "2.00",
                  active_version: 1,
                  performance_summary: { runs: 1 },
                  last_run_at: null,
                  created_at: "2026-12-22T14:00:00Z",
                  updated_at: "2026-12-22T14:00:00Z",
                },
              ],
              supported_agent_types: ["gold_day_trading"],
              operating_modes: ["analysis_only", "paper", "live"],
              supported_timeframes: ["5m"],
              gold_setups: ["breakout_retest"],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/ai/agents/ag-gold-1/analyze") && method === "POST") {
          analyzed = true;
          return new Response(
            JSON.stringify({
              run: {
                id: "run-1",
                agent_id: "ag-gold-1",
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
                estimated_cost_usd: "0.00044000",
                latency_ms: 320,
                error_message: null,
                created_at: "2026-12-22T15:00:05Z",
              },
              decision: {
                id: "dec-1",
                agent_id: "ag-gold-1",
                run_id: "run-1",
                domain: "gold",
                operating_mode: "paper",
                symbol: "XAU/USD",
                contract_identifier: null,
                timeframe: "5m",
                market_regime: "bullish_trend",
                decision: "BUY",
                strategy_name: "breakout_retest",
                confidence_raw: "0.79",
                entry_price: "2652.50",
                stop_loss: "2649.50",
                take_profit: "2658.50",
                quantity: "0.33",
                risk_reward_ratio: "2.00",
                reasoning: ["Support retest confirmed"],
                risk_flags: [],
                decision_payload: {},
                risk_assessment: { calculated_risk_usd: "99.00" },
                risk_approved: true,
                approval_status: "pending",
                expires_at: "2026-12-22T16:00:00Z",
                is_expired: false,
                decided_by_user_at: null,
                executed_order_id: null,
                rejection_reason: null,
                created_at: "2026-12-22T15:00:05Z",
              },
              review: null,
            }),
            { status: 200 }
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      })
    );

    render(<GoldTradingPanel />);

    await screen.findByText("$2652.40");
    expect(screen.getByText(/MT5 CONNECTED \(SANDBOX\)/i)).toBeInTheDocument();
    expect(screen.getByText("bullish_trend")).toBeInTheDocument();
    expect(screen.getByLabelText("XAU/USD candlestick chart")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Run Gold AI Analysis/i }));
    await waitFor(() => {
      expect(analyzed).toBe(true);
      expect(screen.getByText(/Gold AI analysis complete: BUY/i)).toBeInTheDocument();
    });
  });

  it("creates a versioned AI agent and approves a pending Paper trade via ConfirmDialog", async () => {
    const user = userEvent.setup();
    let decisionStatus = "pending";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();

        if (url.endsWith("/api/ai/agents") && method === "GET") {
          return new Response(
            JSON.stringify({
              agents: [],
              supported_agent_types: [
                "gold_day_trading",
                "options_trading",
                "market_intelligence",
                "strategy_evaluation",
                "trade_review",
              ],
              operating_modes: ["analysis_only", "paper", "live"],
              supported_timeframes: ["5m", "15m", "1h"],
              gold_setups: ["breakout_retest"],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/ai/agents") && method === "POST") {
          const body = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              id: "ag-new-1",
              name: body.name,
              agent_type: body.agent_type,
              description: null,
              enabled: true,
              operating_mode: body.operating_mode,
              provider: body.provider,
              model: body.model,
              system_prompt: "default",
              supported_instruments: body.supported_instruments,
              supported_timeframes: body.supported_timeframes,
              analysis_frequency_seconds: 300,
              strategy_config: {},
              risk_config: {},
              max_daily_budget_usd: "2.00",
              active_version: 1,
              performance_summary: {},
              last_run_at: null,
              created_at: "2026-12-22T15:00:00Z",
              updated_at: "2026-12-22T15:00:00Z",
            }),
            { status: 201 }
          );
        }

        if (url.includes("/api/trading/decisions") && method === "GET") {
          return new Response(
            JSON.stringify([
              {
                id: "dec-paper-1",
                agent_id: "ag-new-1",
                run_id: "run-1",
                domain: "gold",
                operating_mode: "paper",
                symbol: "XAU/USD",
                contract_identifier: null,
                timeframe: "5m",
                market_regime: "bullish_trend",
                decision: "BUY",
                strategy_name: "breakout_retest",
                confidence_raw: "0.81",
                entry_price: "2650.00",
                stop_loss: "2647.00",
                take_profit: "2656.00",
                quantity: "0.33",
                risk_reward_ratio: "2.00",
                reasoning: ["HTF bullish trend", "Support retest"],
                risk_flags: [],
                decision_payload: {},
                risk_assessment: { calculated_risk_usd: "99.00" },
                risk_approved: true,
                approval_status: decisionStatus,
                expires_at: "2026-12-23T15:00:00Z",
                is_expired: false,
                decided_by_user_at: null,
                executed_order_id: decisionStatus === "executed" ? "ord-99" : null,
                rejection_reason: null,
                created_at: "2026-12-22T15:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/trading/decisions/dec-paper-1/approve") && method === "POST") {
          decisionStatus = "executed";
          return new Response(
            JSON.stringify({
              decision: {
                id: "dec-paper-1",
                symbol: "XAU/USD",
                decision: "BUY",
                approval_status: "executed",
                operating_mode: "paper",
              },
              risk_assessment: { approved: true },
              order_id: "ord-99",
              order_state: "filled",
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/ai/providers")) {
          return new Response(
            JSON.stringify({
              providers: [],
              settings: { default_provider: "openai", default_model: "gpt-4.1-mini" },
              spend: {},
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/ai/risk-profile")) {
          return new Response(
            JSON.stringify({
              starting_equity_usd: "10000",
              max_risk_per_trade_pct: "1.0",
              max_risk_per_trade_usd: "100",
              max_daily_loss_usd: "250",
              max_weekly_loss_usd: "600",
              max_drawdown_pct: "8.0",
              max_open_positions: 1,
              max_position_size_base: "5.0",
              max_position_notional_usd: "15000",
              max_trades_per_day: 8,
              max_consecutive_losses: 3,
              max_spread_bps: "25.0",
              min_risk_reward_ratio: "1.5",
              min_available_buying_power_usd: "50",
              max_data_age_seconds: 180,
              cooldown_minutes_after_loss: 15,
              allow_short_entries: false,
            }),
            { status: 200 }
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      })
    );

    render(<AIAgentsApprovalPanel />);

    await screen.findByText("XAU/USD");
    expect(screen.getByText(/HTF bullish trend/i)).toBeInTheDocument();

    // Create a new agent
    await user.type(
      screen.getByPlaceholderText(/e\.g\. London Session Gold Scalper/i),
      "NY Gold Scalper"
    );
    await user.click(screen.getByRole("button", { name: /Create Versioned AI Agent/i }));
    await screen.findByText(/Created AI Agent "NY Gold Scalper"/i);

    // Approve the pending Paper proposal via confirmation dialog
    await user.click(screen.getByRole("button", { name: /Approve \(PAPER\)/i }));
    await user.click(screen.getByRole("button", { name: /Revalidate & Submit Order/i }));

    await waitFor(() => {
      expect(screen.getByText(/Order ord-99 \(filled\)/i)).toBeInTheDocument();
    });
  });

  it("deploys and starts SMC Pro v3.3 on a connected MT5 account from GoldTradingPanel", async () => {
    const user = userEvent.setup();
    let createdPayload: Record<string, unknown> | null = null;
    let startedBotId: string | null = null;
    const botsList: Array<Record<string, unknown>> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();

        if (url.includes("/api/gold/overview")) {
          return new Response(
            JSON.stringify({
              symbol: "XAU/USD",
              exchange: "mt5",
              timeframe: "5m",
              higher_timeframe: "1h",
              as_of: "2026-12-23T15:00:00Z",
              data_available: true,
              session: "london_ny_overlap",
              spot_price: "3614.16",
              bid: "3614.09",
              ask: "3614.23",
              spread_bps: "0.39",
              data_freshness_seconds: 1.2,
              candles: [
                { t: "2026-12-23T14:55:00Z", o: 3610, h: 3616, l: 3609, c: 3614.16, v: 210 },
              ],
              indicators: { ema_9: 3612.4, ema_21: 3608.1, rsi_14: 64.2, vwap: 3611.0 },
              market_structure: {
                trend_direction: "bullish",
                market_regime: "bullish_trend",
                nearest_support: 3605.0,
                nearest_resistance: 3622.0,
                break_of_structure: "bullish_bos",
              },
              multi_timeframe_summary: {},
              economic_context: { calendar_feed_status: "unconfigured_no_fabricated_events" },
              strategy_signals: [
                { strategy: "smc_pro_v3 [A · 82%]", triggered: true, side: "BUY" },
              ],
              mt5_connected: true,
              mt5_environment: "sandbox",
              open_positions: [],
              recent_trades: [],
              recent_decisions: [],
            }),
            { status: 200 }
          );
        }

        if (url.includes("/api/ai/agents?agent_type=gold_day_trading")) {
          return new Response(
            JSON.stringify({
              agents: [],
              supported_agent_types: ["gold_day_trading"],
              operating_modes: ["analysis_only", "paper", "live"],
              supported_timeframes: ["5m"],
              gold_setups: ["smc_pro_v3"],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/exchanges") && method === "GET") {
          return new Response(
            JSON.stringify([
              {
                id: "mt5-acct-1",
                exchange: "mt5",
                label: "mt5-gold-primary",
                environment: "sandbox",
                status: "active",
                key_hint: "492088805",
                last_validated_at: "2026-12-23T14:59:00Z",
                last_error: null,
                created_at: "2026-12-23T10:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/bots") && method === "GET") {
          return new Response(JSON.stringify(botsList), { status: 200 });
        }

        if (url.endsWith("/api/bots") && method === "POST") {
          createdPayload = JSON.parse(String(init?.body ?? "{}"));
          const created = {
            id: "bot-smc-1",
            name: createdPayload?.name ?? "Gold SMC Pro v3.3 MT5",
            exchange: "mt5",
            symbol: "XAU/USD",
            strategy_code: "smc_pro_v3",
            mode: "sandbox",
            status: "stopped",
            exchange_account_id: "mt5-acct-1",
            exchange_account_label: "mt5-gold-primary",
            candle_interval: "5m",
          };
          return new Response(JSON.stringify(created), { status: 201 });
        }

        if (url.endsWith("/api/bots/bot-smc-1/start") && method === "POST") {
          startedBotId = "bot-smc-1";
          const running = {
            id: "bot-smc-1",
            name: "Gold SMC Pro v3.3 MT5",
            exchange: "mt5",
            symbol: "XAU/USD",
            strategy_code: "smc_pro_v3",
            mode: "sandbox",
            status: "running",
            exchange_account_id: "mt5-acct-1",
            exchange_account_label: "mt5-gold-primary",
            candle_interval: "5m",
          };
          botsList.splice(0, botsList.length, running);
          return new Response(JSON.stringify(running), { status: 200 });
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      })
    );

    render(<GoldTradingPanel />);

    await screen.findByText("$3614.16");
    expect(screen.getByTestId("gold-mt5-bot-deploy-card")).toBeInTheDocument();
    await screen.findByText(/MT5 Account Ready: mt5-gold-primary \(sandbox\)/i);

    const deployBtn = await screen.findByTestId("deploy-gold-bot-btn");
    expect(deployBtn).toHaveTextContent(/Deploy & Start on Connected MT5/i);

    await user.click(deployBtn);

    await waitFor(() => {
      expect(createdPayload).not.toBeNull();
      expect(createdPayload?.exchange).toBe("mt5");
      expect(createdPayload?.symbol).toBe("XAU/USD");
      expect(createdPayload?.strategy_code).toBe("smc_pro_v3");
      expect(createdPayload?.mode).toBe("sandbox");
      expect(createdPayload?.exchange_account_id).toBe("mt5-acct-1");
      expect(startedBotId).toBe("bot-smc-1");
    });

    await screen.findByText(
      /Deployed & started "Gold SMC Pro v3.3 MT5" \(smc_pro_v3\) on connected MT5 account!/i
    );
    expect(screen.getByTestId("gold-bot-row-bot-smc-1")).toBeInTheDocument();
  });

  it("selects Gold Velocity Scalper (1m/5m) and deploys it onto the connected MT5 account", async () => {
    const user = userEvent.setup();
    let createdPayload: Record<string, unknown> | null = null;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();

        if (url.includes("/api/gold/overview")) {
          return new Response(
            JSON.stringify({
              symbol: "XAU/USD",
              exchange: "mt5",
              timeframe: "5m",
              higher_timeframe: "1h",
              as_of: "2026-12-23T15:00:00Z",
              data_available: true,
              session: "london_ny_overlap",
              spot_price: "3624.16",
              bid: "3624.09",
              ask: "3624.23",
              spread_bps: "0.39",
              data_freshness_seconds: 1.0,
              candles: [
                { t: "2026-12-23T14:55:00Z", o: 3620, h: 3626, l: 3619, c: 3624.16, v: 240 },
              ],
              indicators: { ema_9: 3622.4, ema_21: 3618.1, rsi_14: 62.0, vwap: 3621.0 },
              market_structure: {
                trend_direction: "bullish",
                market_regime: "bullish_trend",
                nearest_support: 3615.0,
                nearest_resistance: 3632.0,
              },
              multi_timeframe_summary: {},
              economic_context: { calendar_feed_status: "unconfigured_no_fabricated_events" },
              strategy_signals: [
                { strategy: "gold_velocity_scalper [SQZ · ny_comex_open_kz]", triggered: true, side: "BUY" },
              ],
              mt5_connected: true,
              mt5_environment: "sandbox",
              open_positions: [],
              recent_trades: [],
              recent_decisions: [],
            }),
            { status: 200 }
          );
        }

        if (url.includes("/api/ai/agents?agent_type=gold_day_trading")) {
          return new Response(
            JSON.stringify({
              agents: [],
              supported_agent_types: ["gold_day_trading"],
              operating_modes: ["analysis_only", "paper", "live"],
              supported_timeframes: ["1m", "5m"],
              gold_setups: ["gold_velocity_scalper"],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/exchanges") && method === "GET") {
          return new Response(
            JSON.stringify([
              {
                id: "mt5-acct-1",
                exchange: "mt5",
                label: "mt5-gold-primary",
                environment: "sandbox",
                status: "active",
                key_hint: "492088805",
                last_validated_at: "2026-12-23T14:59:00Z",
                last_error: null,
                created_at: "2026-12-23T10:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }

        if (url.endsWith("/api/bots") && method === "GET") {
          return new Response(JSON.stringify([]), { status: 200 });
        }

        if (url.endsWith("/api/bots") && method === "POST") {
          createdPayload = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              id: "bot-vel-1",
              name: createdPayload?.name ?? "Gold Velocity Scalper MT5",
              exchange: "mt5",
              symbol: "XAU/USD",
              strategy_code: "gold_velocity_scalper",
              mode: "sandbox",
              status: "stopped",
              exchange_account_id: "mt5-acct-1",
              exchange_account_label: "mt5-gold-primary",
              candle_interval: "1m",
            }),
            { status: 201 }
          );
        }

        if (url.endsWith("/api/bots/bot-vel-1/start") && method === "POST") {
          return new Response(
            JSON.stringify({
              id: "bot-vel-1",
              name: "Gold Velocity Scalper MT5",
              exchange: "mt5",
              symbol: "XAU/USD",
              strategy_code: "gold_velocity_scalper",
              mode: "sandbox",
              status: "running",
              exchange_account_id: "mt5-acct-1",
              exchange_account_label: "mt5-gold-primary",
              candle_interval: "1m",
            }),
            { status: 200 }
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      })
    );

    render(<GoldTradingPanel />);

    await screen.findByText("$3624.16");
    await screen.findByText(/MT5 Account Ready: mt5-gold-primary \(sandbox\)/i);

    await user.selectOptions(
      screen.getByLabelText(/Gold Trading Strategy/i),
      "gold_velocity_scalper"
    );
    expect(screen.getByTestId("gold-velocity-params")).toBeInTheDocument();

    await user.click(screen.getByTestId("deploy-gold-bot-btn"));

    await waitFor(() => {
      expect(createdPayload).not.toBeNull();
      expect(createdPayload?.strategy_code).toBe("gold_velocity_scalper");
      expect(createdPayload?.candle_interval).toBe("1m");
      expect(createdPayload?.mode).toBe("sandbox");
      expect(createdPayload?.exchange_account_id).toBe("mt5-acct-1");
      expect(createdPayload?.name).toBe("Gold Velocity Scalper MT5");
    });

    await screen.findByText(
      /Deployed & started "Gold Velocity Scalper MT5" \(gold_velocity_scalper\) on connected MT5 account!/i
    );
  });
});
