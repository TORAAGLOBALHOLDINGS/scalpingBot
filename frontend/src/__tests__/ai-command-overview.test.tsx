import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AICommandOverviewPanel } from "@/components/studio/ai-command-overview-panel";

describe("AICommandOverviewPanel", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_ai_overview; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders unified Gold, Options, AI spend, and safety telemetry and runs a candle-close sweep", async () => {
    const user = userEvent.setup();
    let sweepCalled = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = init?.method ?? "GET";

        if (url.endsWith("/api/ai/overview") && method === "GET") {
          return new Response(
            JSON.stringify({
              as_of: "2026-12-22T20:00:00Z",
              active_operating_mode: "paper",
              server_gates: {
                scalping_live_enabled: false,
                options_live_enabled: false,
                ai_agent_scheduler_enabled: false,
              },
              kill_switches: {
                scalping_trading_blocked: false,
                options_trading_blocked: false,
              },
              ai_providers: {
                configured: [
                  {
                    provider: "openai",
                    status: "connected",
                    selected_model: "gpt-4.1-mini",
                    key_hint: "1234",
                  },
                ],
                spend_today_usd: "0.0420",
                daily_budget_usd: "5.00",
                daily_budget_utilization_pct: "0.84",
                spend_month_usd: "0.3100",
                monthly_budget_usd: "50.00",
              },
              connected_brokers: [
                {
                  domain: "options",
                  venue: "tastytrade",
                  environment: "sandbox",
                  status: "connected",
                },
              ],
              agents_summary: {
                total: 2,
                enabled: 2,
                by_mode: { analysis_only: 1, paper: 1, live: 0 },
              },
              gold_snapshot: {
                data_available: true,
                spot_price: "2654.25",
                spread_bps: "1.80",
                session: "london_ny_overlap",
                market_regime: "bullish_trend",
              },
              options_watchlist: ["SPY", "QQQ", "IWM", "GLD", "SLV"],
              portfolio_and_activity: {
                open_spot_positions: 1,
                open_options_positions: 0,
                pending_approvals: 1,
                daily_realized_pnl_usd: "18.50",
                max_daily_loss_limit_usd: "100.00",
                daily_risk_utilization_pct: "0.00",
                total_journaled_trades: 4,
                win_rate: "0.7500",
              },
              latest_decisions: [
                {
                  id: "dec-ov-1",
                  agent_id: "ag-1",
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
                  entry_price: "2654.00",
                  stop_loss: "2650.00",
                  take_profit: "2662.00",
                  quantity: "0.5",
                  risk_reward_ratio: "2.0",
                  reasoning: ["London/NY overlap breakout"],
                  risk_flags: [],
                  decision_payload: {},
                  risk_assessment: {},
                  risk_approved: true,
                  approval_status: "pending",
                  expires_at: "2099-01-01T00:00:00Z",
                  is_expired: false,
                  decided_by_user_at: null,
                  executed_order_id: null,
                  rejection_reason: null,
                  created_at: "2026-12-22T19:59:00Z",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (url.endsWith("/api/ai/agents/sweep") && method === "POST") {
          sweepCalled = true;
          return new Response(
            JSON.stringify({
              evaluated_agents: 1,
              decisions_created: 1,
              reviews_created: 0,
              skipped_deduplicated_or_cooldown: 1,
              skipped_missing_data_or_credentials: 0,
              errors: 0,
              events: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    render(<AICommandOverviewPanel />);

    expect(await screen.findByText("$2654.25")).toBeInTheDocument();
    expect(screen.getByText(/tastytrade \(sandbox\)/i)).toBeInTheDocument();
    expect(screen.getByText("GLD")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Run Candle-Close Sweep/i }));
    expect(
      await screen.findByText(/Candle-deduplicated sweep complete: 1 evaluated/i),
    ).toBeInTheDocument();
    expect(sweepCalled).toBe(true);
  });
});
