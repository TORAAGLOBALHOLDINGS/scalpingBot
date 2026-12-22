import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OptionsAIAgentPanel } from "@/components/options/options-ai-agent-panel";

const AGENT = {
  id: "opt-ag-1",
  name: "SPY Options Agent",
  agent_type: "options_trading",
  description: null,
  enabled: true,
  operating_mode: "paper",
  provider: "openai",
  model: "gpt-4.1-mini",
  system_prompt: "p",
  supported_instruments: ["SPY"],
  supported_timeframes: ["5m"],
  analysis_frequency_seconds: 300,
  strategy_config: {},
  risk_config: {},
  max_daily_budget_usd: "2.00",
  active_version: 1,
  performance_summary: {},
  last_run_at: null,
  created_at: "2026-12-22T15:00:00Z",
  updated_at: "2026-12-22T15:00:00Z",
};

function decision(status: string) {
  return {
    id: "opt-dec-1",
    agent_id: "opt-ag-1",
    run_id: "run-1",
    domain: "options",
    operating_mode: "paper",
    symbol: "SPY",
    contract_identifier: "SPY   270105C00600000",
    timeframe: "5m",
    market_regime: "bullish_trend",
    decision: "BUY_CALL",
    strategy_name: "momentum_breakout",
    confidence_raw: "0.70",
    entry_price: "1.00",
    stop_loss: "0.80",
    take_profit: "1.30",
    quantity: "1",
    risk_reward_ratio: null,
    reasoning: ["Above VWAP with rising volume"],
    risk_flags: [],
    decision_payload: {},
    risk_assessment: {
      estimated_total_cost_usd: "101.10",
      selection: { evaluated: 40, eligible: 3, trading_mode: "paper" },
    },
    risk_approved: true,
    approval_status: status,
    expires_at: "2099-01-01T00:00:00Z",
    is_expired: false,
    decided_by_user_at: null,
    executed_order_id: status === "executed" ? "ord-opt-1" : null,
    rejection_reason: null,
    created_at: "2026-12-22T15:00:00Z",
  };
}

describe("Options AI Agent panel", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_opt_ai; path=/";
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("runs whitelist-constrained analysis and approves through the Options OMS", async () => {
    const user = userEvent.setup();
    let status = "none";
    let analyzeBody: Record<string, unknown> = {};

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        if (url.includes("/api/ai/agents?agent_type=options_trading")) {
          return new Response(
            JSON.stringify({
              agents: [AGENT],
              supported_agent_types: ["options_trading"],
              operating_modes: ["analysis_only", "paper", "live"],
              supported_timeframes: ["5m"],
              gold_setups: [],
              live_trading_enabled: false,
              options_live_trading_enabled: false,
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/trading/decisions?domain=options")) {
          return new Response(JSON.stringify(status === "none" ? [] : [decision(status)]), {
            status: 200,
          });
        }
        if (url.endsWith("/api/options/analyze") && method === "POST") {
          analyzeBody = JSON.parse(String(init?.body ?? "{}"));
          status = "pending";
          return new Response(
            JSON.stringify({ run: { id: "run-1" }, decision: decision("pending"), review: null }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/trading/decisions/opt-dec-1/approve") && method === "POST") {
          status = "executed";
          return new Response(
            JSON.stringify({
              decision: decision("executed"),
              risk_assessment: { approved: true },
              order_id: "ord-opt-1",
              order_state: "filled",
            }),
            { status: 200 }
          );
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      })
    );

    render(<OptionsAIAgentPanel />);
    await screen.findByText(/No Options AI recommendations yet/i);

    await user.selectOptions(screen.getByLabelText("Direction filter"), "call");
    await user.click(screen.getByRole("button", { name: /Run Options AI Analysis/i }));

    await screen.findByText(/SPY: BUY_CALL SPY\s+270105C00600000 \(pending\)/);
    expect(analyzeBody).toMatchObject({
      agent_id: "opt-ag-1",
      underlying: "SPY",
      desired_right: "call",
    });
    expect(screen.getByText("3 / 40")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Approve via Options OMS/i }));
    await user.click(screen.getByRole("button", { name: /Re-check & Submit/i }));

    await waitFor(() => {
      expect(screen.getByText(/order ord-opt-1 \(filled\)/i)).toBeInTheDocument();
    });
  });
});
