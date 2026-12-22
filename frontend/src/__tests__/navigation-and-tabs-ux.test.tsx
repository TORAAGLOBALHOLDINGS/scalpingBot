import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import TradeJournalAndReviewsPage from "@/app/dashboard/journal/page";
import OptionsLayout from "@/app/dashboard/options/layout";
import AITradingStudioPage from "@/app/dashboard/studio/page";
import { DashboardShell } from "@/components/dashboard-shell";

let mockedPathname = "/dashboard/options/chain";

vi.mock("next/navigation", () => ({
  usePathname: () => mockedPathname,
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "u-nav-1",
      email: "ux@example.com",
      display_name: "UX Trader",
      role: "user",
      email_verified: true,
      mfa_enabled: true,
      preferences: {},
      created_at: "2026-12-22T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("Dashboard Navigation, Grouped Sub-Navs & URL-Synced Tabs UX", () => {
  beforeEach(() => {
    mockedPathname = "/dashboard/options/chain";
    document.cookie = "sc_csrf=csrf_ux_test; path=/";
    window.history.replaceState({}, "", "/dashboard/studio");
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders Options-scoped kill switch, active breadcrumb, mobile drawer toggle, and 4 Options workflow groups", async () => {
    const user = userEvent.setup();
    let optionsHalted = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/api/risk/status")) {
          return new Response(
            JSON.stringify({
              trading_blocked: false,
              kill_switches: [],
              bots: [],
              recent_events: [],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/options/kill-switch")) {
          if (method === "POST") optionsHalted = true;
          if (method === "DELETE") optionsHalted = false;
          return new Response(
            JSON.stringify({
              active: optionsHalted,
              reason: optionsHalted ? "top-bar options emergency kill switch" : null,
            }),
            { status: 200 },
          );
        }
        throw new Error(`Unexpected fetch: ${method} ${url}`);
      }),
    );

    render(
      <DashboardShell>
        <OptionsLayout>
          <div>Options Chain Content</div>
        </OptionsLayout>
      </DashboardShell>,
    );

    await screen.findByText(/SCALPING RISK ENGINE ARMED/i);
    expect(await screen.findByText(/OPTIONS DESK ARMED/i)).toBeInTheDocument();
    expect(screen.getByTestId("active-breadcrumb")).toHaveTextContent(/Options Trading/i);

    // 4 logical Options workflow clusters rendered
    expect(screen.getByTestId("options-nav-group-market")).toHaveTextContent(
      /1\. Market & Chains/i,
    );
    expect(screen.getByTestId("options-nav-group-execution")).toHaveTextContent(
      /2\. Trade & Manage/i,
    );
    expect(screen.getByTestId("options-nav-group-research")).toHaveTextContent(
      /3\. Simulate & Research/i,
    );
    expect(screen.getByTestId("options-nav-group-setup")).toHaveTextContent(
      /4\. Risk & Setup/i,
    );

    // Mobile drawer toggle updates aria-expanded
    const mobileBtn = screen.getByTestId("mobile-menu-toggle");
    expect(mobileBtn).toHaveAttribute("aria-expanded", "false");
    await user.click(mobileBtn);
    expect(mobileBtn).toHaveAttribute("aria-expanded", "true");

    // Context-aware Options Kill Switch in global header toggles Options halt independently
    const optKsBtn = screen.getByTestId("options-header-kill-switch-btn");
    await user.click(optKsBtn);
    expect(await screen.findByText(/OPTIONS KILL SWITCH ACTIVE/i)).toBeInTheDocument();
  });

  it("groups Studio into 3 tracks and synchronizes ?tab= with browser URL", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/dashboard/studio?tab=strategy-lab");

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/studio/overview")) {
          return new Response(
            JSON.stringify({
              counts: {},
              active_jobs: 0,
              capabilities: {
                algorithms: [],
                default_hpo_spaces: {},
                feature_catalog: [],
                genai_capabilities: [],
                default_visual_graph: { nodes: [], edges: [] },
                runtime_flags: {
                  optuna_installed: false,
                  lightgbm_installed: false,
                  pytorch_installed: false,
                  mlflow_installed: false,
                  mlflow_tracking_configured: false,
                  genai_provider: "grounded_local",
                  live_trading_enabled: false,
                  live_approved_symbols: ["BTC/USD"],
                  sandbox_timeout_s: 8,
                  sandbox_max_mem_mb: 384,
                },
              },
              instruments: [],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );

    render(<AITradingStudioPage />);

    expect(screen.getByTestId("studio-nav-group-ai-desks")).toBeInTheDocument();
    expect(screen.getByTestId("studio-nav-group-mlops-pipeline")).toBeInTheDocument();
    expect(screen.getByTestId("studio-nav-group-governance")).toBeInTheDocument();

    // Hydrated initial tab from ?tab=strategy-lab
    await waitFor(() => {
      expect(screen.getByText(/Python Strategy Editor/i)).toBeInTheDocument();
    });

    // Clicking "Model Registry" updates window.location.search to ?tab=registry
    await user.click(screen.getByRole("button", { name: "Model Registry" }));
    expect(window.location.search).toBe("?tab=registry");
  });

  it("switches cleanly between Trade Journal and AI Strategy Comparison tabs on /dashboard/journal", async () => {
    const user = userEvent.setup();
    const hitUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        hitUrls.push(url);
        if (url.includes("/api/journal")) {
          return new Response(
            JSON.stringify({
              entries: [],
              total_entries: 0,
              reviewed_count: 0,
              net_pnl_quote: "0",
            }),
            { status: 200 },
          );
        }
        if (url.includes("/api/ai/agents")) {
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
            { status: 200 },
          );
        }
        if (url.endsWith("/api/ai/performance")) {
          return new Response(
            JSON.stringify({
              total_journaled_trades: 0,
              total_ai_attributed_trades: 0,
              total_non_ai_trades: 0,
              total_trading_net_pnl_usd: "0",
              total_ai_spend_usd: "0",
              net_platform_pnl_after_ai_usd: "0",
              agents: [],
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
                closed_trades: 0,
                wins: 0,
                losses: 0,
                breakevens: 0,
                win_rate: "0",
                gross_pnl_usd: "0",
                trading_fees_usd: "0",
                net_trading_pnl_usd: "0",
                ai_api_cost_usd: "0",
                net_pnl_after_ai_costs_usd: "0",
              },
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      }),
    );

    render(<TradeJournalAndReviewsPage />);

    expect(
      await screen.findByText(/Automatic Trade Journal & Advisory AI Coaching/i),
    ).toBeInTheDocument();
    // Strategy comparison API is NOT fetched until user switches to Comparison tab
    expect(hitUrls.some((u) => u.endsWith("/api/ai/performance"))).toBe(false);

    await user.click(screen.getByRole("tab", { name: /AI Strategy Comparison/i }));
    expect(
      await screen.findByText(/Agent vs\. Non-AI Performance & API Cost Efficiency/i),
    ).toBeInTheDocument();
  });
});
