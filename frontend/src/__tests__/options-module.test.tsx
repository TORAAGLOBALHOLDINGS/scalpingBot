import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OptionsAccountConfigPage from "@/app/dashboard/options/account/page";
import OptionsContractAnalysisPage from "@/app/dashboard/options/analysis/page";
import OptionsBacktestingPage from "@/app/dashboard/options/backtesting/page";
import OptionsBrokeragePage from "@/app/dashboard/options/brokerage/page";
import OptionsChainExplorerPage from "@/app/dashboard/options/chain/page";
import OptionsExecutionPage from "@/app/dashboard/options/execution/page";
import OptionsOrdersPage from "@/app/dashboard/options/orders/page";
import OptionsOverviewPage from "@/app/dashboard/options/page";
import OptionsPaperPage from "@/app/dashboard/options/paper/page";
import OptionsPerformancePage from "@/app/dashboard/options/performance/page";
import OptionsResearchPage from "@/app/dashboard/options/research/page";
import OptionsRiskManagementPage from "@/app/dashboard/options/risk/page";
import OptionsScannerPage from "@/app/dashboard/options/scanner/page";
import OptionsStrategiesPage from "@/app/dashboard/options/strategies/page";
import { DashboardShell } from "@/components/dashboard-shell";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/options",
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "u-opt-1",
      email: "trader@example.com",
      display_name: "Options Trader",
      role: "admin",
      email_verified: true,
      mfa_enabled: true,
      preferences: {},
      created_at: "2026-12-14T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("Options Trading Module UI & Strict Separation", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_options_test; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders all 5 top-level navigation domains with dedicated OPTIONS TRADING entry", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({ trading_blocked: false, active_switches: [], recent_events: [] }),
          { status: 200 }
        )
      )
    );

    render(
      <DashboardShell>
        <div>child</div>
      </DashboardShell>
    );

    await screen.findByText(/RISK ENGINE ARMED/i);
    expect(screen.getByTestId("nav-section-scalping")).toHaveTextContent("Scalping Trading");
    expect(screen.getByTestId("nav-section-options")).toHaveTextContent("OPTIONS TRADING");
    expect(screen.getByTestId("nav-section-research")).toHaveTextContent("AI/ML Research Lab");
    expect(screen.getByTestId("nav-section-intelligence")).toHaveTextContent("Market Intelligence");
    expect(screen.getByTestId("nav-section-admin")).toHaveTextContent("System Administration");
  });

  it("displays PAPER mode banner and toggles independent Options kill switch", async () => {
    const user = userEvent.setup();
    let ksActive = false;
    const hitUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        hitUrls.push(`${init?.method ?? "GET"} ${url}`);
        if (url.endsWith("/api/options/overview")) {
          return new Response(
            JSON.stringify({
              trading_mode: "paper",
              server_live_trading_enabled: false,
              connected: true,
              broker: "tastytrade",
              environment: "sandbox",
              broker_account_number: "5WT00001",
              account_type: "cash",
              brokerage_status: "active",
              last_validated_at: "2026-12-14T15:00:00Z",
              balances_as_of: "2026-12-14T15:01:00Z",
              account_equity: "100.25",
              cash_balance: "100.25",
              settled_cash_estimate: "95.00",
              derivative_buying_power: "100.25",
              open_positions: null,
              realized_pnl_today: null,
              unrealized_pnl: null,
              fees_today: null,
              trades_today: null,
              win_rate: null,
              profit_factor: null,
              max_drawdown_pct: null,
              daily_loss_limit: "7",
              daily_risk_used: "0",
              max_trades_per_day: 1,
              market_status: "open",
              data_connection_status: "not_streaming",
              kill_switch_active: ksActive,
              kill_switch_reason: ksActive ? "options dashboard emergency halt" : null,
              starting_capital: "100",
              notes: [],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/kill-switch")) {
          ksActive = (init?.method ?? "GET") === "POST";
          return new Response(
            JSON.stringify({
              active: ksActive,
              reason: ksActive ? "options dashboard emergency halt" : null,
              activated_at: "2026-12-14T15:02:00Z",
              note: "isolated",
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsOverviewPage />);

    await waitFor(() => {
      expect(screen.getByTestId("options-mode-banner")).toHaveTextContent("PAPER MODE");
    });
    expect(screen.getByText("5WT00001")).toBeInTheDocument();

    await user.click(screen.getByTestId("options-kill-switch-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("options-kill-switch-btn")).toHaveTextContent(
        "Clear Options Kill Switch"
      );
    });
    expect(hitUrls.some((u) => u.includes("/api/risk/kill-switch"))).toBe(false);
  });

  it("clears write-only tastytrade OAuth secrets immediately on submit and fetches balances & chain", async () => {
    const user = userEvent.setup();
    let accounts: Array<Record<string, unknown>> = [];
    let submittedSecret = "";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/brokers/supported")) {
          return new Response(
            JSON.stringify([
              {
                id: "tastytrade",
                display_name: "tastytrade",
                environments: ["sandbox", "production"],
                credential_fields: [],
                setup_instructions: ["Use OAuth2 credentials from my.tastytrade.com"],
                capabilities: { supports_order_dry_run: true },
                security_notice: "Credentials encrypted at rest.",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/brokers") && (!init?.method || init.method === "GET")) {
          return new Response(JSON.stringify(accounts), { status: 200 });
        }
        if (url.endsWith("/api/options/brokers/connect")) {
          const parsed = JSON.parse(String(init?.body ?? "{}")) as Record<string, string>;
          submittedSecret = parsed.client_secret ?? "";
          const created = {
            id: "opt-acct-1",
            broker: "tastytrade",
            environment: "sandbox",
            label: parsed.label,
            status: "active",
            broker_account_number: "5WT00001",
            account_type: "cash",
            trading_mode: "paper",
            live_enabled: false,
            key_hint: "0001",
            available_accounts: [
              {
                account_number: "5WT00001",
                account_type: "cash",
                nickname: "Options Cash",
                is_closed: false,
                options_level: "Covered And Long",
              },
            ],
            options_level: "Covered And Long",
            last_validated_at: "2026-12-14T15:00:00Z",
            last_error: null,
            created_at: "2026-12-14T15:00:00Z",
          };
          accounts = [created];
          return new Response(
            JSON.stringify({ account: created, warnings: [], security_notice: "ok" }),
            { status: 201 }
          );
        }
        if (url.endsWith("/api/options/brokers/opt-acct-1/balances")) {
          return new Response(
            JSON.stringify({
              account_id: "opt-acct-1",
              broker_account_number: "5WT00001",
              environment: "sandbox",
              cash_balance: "100.25",
              net_liquidating_value: "100.25",
              derivative_buying_power: "100.25",
              equity_buying_power: "100.25",
              cash_available_to_withdraw: "95",
              settled_cash_estimate: "95",
              pending_cash: "-5.25",
              fetched_at: "2026-12-14T15:05:00Z",
              source: "broker",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/chains/SPY/expirations")) {
          return new Response(
            JSON.stringify({
              underlying_symbol: "SPY",
              shares_per_contract: 100,
              note: "Contract listing only.",
              expirations: [
                {
                  expiration: "2026-12-31",
                  days_to_expiration: 17,
                  expiration_type: "Weekly",
                  settlement_type: "PM",
                  strike_count: 42,
                  min_strike: "580",
                  max_strike: "620",
                  within_profile_dte: true,
                },
              ],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsBrokeragePage />);

    const clientIdInput = await screen.findByLabelText("OAuth Client ID");
    const secretInput = screen.getByLabelText("OAuth Client Secret") as HTMLInputElement;
    const refreshInput = screen.getByLabelText("Refresh Token") as HTMLInputElement;

    await user.type(clientIdInput, "scalper-client-0001");
    await user.type(secretInput, "super-secret-client-value-12345");
    await user.type(refreshInput, "super-secret-refresh-token-123456789");

    await user.click(screen.getByRole("button", { name: /validate & connect/i }));

    await waitFor(() => {
      expect(secretInput.value).toBe("");
      expect(refreshInput.value).toBe("");
      expect(screen.getByTestId("options-broker-account")).toHaveTextContent("5WT00001");
    });
    expect(submittedSecret).toBe("super-secret-client-value-12345");

    await user.click(screen.getByRole("button", { name: /fetch balances/i }));
    await waitFor(() => {
      expect(screen.getByTestId("options-balances")).toHaveTextContent("Settled cash (est.): $95");
    });

    await user.click(screen.getByRole("button", { name: /retrieve option chain/i }));
    await waitFor(() => {
      expect(screen.getByText("2026-12-31")).toBeInTheDocument();
      expect(screen.getByText("eligible")).toBeInTheDocument();
    });
  });

  it("loads and updates independent Options risk profile and watchlist", async () => {
    const user = userEvent.setup();
    let savedCapital = "100";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/risk-profile")) {
          if (init?.method === "PUT") {
            const body = JSON.parse(String(init.body ?? "{}"));
            savedCapital = String(body.starting_capital);
          }
          return new Response(
            JSON.stringify({
              id: "prof-1",
              version: init?.method === "PUT" ? 2 : 1,
              name: "Default options risk profile",
              account_type: "cash",
              starting_capital: savedCapital,
              max_premium_per_trade: "15",
              preferred_premium_min: "5",
              preferred_premium_max: "10",
              max_contracts: 1,
              max_loss_per_trade: "5",
              max_daily_loss: "7",
              max_trades_per_day: 1,
              max_open_positions: 1,
              max_consecutive_losses: 2,
              allow_overnight: false,
              allow_0dte: false,
              settled_cash_only: true,
              allowed_rights: ["call", "put"],
              min_dte: 14,
              max_dte: 30,
              allowed_underlyings: ["IWM", "SPY", "QQQ", "F", "SOFI"],
              trading_start: "09:45",
              trading_end: "15:30",
              force_exit_time: "15:45",
              timezone: "America/New_York",
              commission_per_contract_open: "1.00",
              commission_per_contract_close: "0.00",
              fees_per_contract: "0.15",
              max_spread_pct: "10",
              max_quote_age_seconds: 5,
              updated_at: "2026-12-14T15:00:00Z",
              max_debit_note: "Premium limits are TOTAL debits per contract (quoted price x 100).",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/watchlist")) {
          const syms =
            init?.method === "PUT"
              ? JSON.parse(String(init.body ?? "{}")).symbols
              : ["IWM", "SPY", "QQQ", "F", "SOFI"];
          return new Response(JSON.stringify({ symbols: syms }), { status: 200 });
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsAccountConfigPage />);

    const capInput = (await screen.findByLabelText("Starting Capital")) as HTMLInputElement;
    expect(capInput.value).toBe("100");
    expect(screen.getByTestId("watchlist-chip-F")).toBeInTheDocument();

    await user.clear(capInput);
    await user.type(capInput, "2500");
    await user.click(screen.getByRole("button", { name: /save options risk configuration/i }));

    await waitFor(() => {
      expect(screen.getByText(/Saved Options Risk Profile v2/i)).toBeInTheDocument();
    });
  });

  it("renders Market Scanner, Chain Explorer, Contract Selector, and 13-Check Risk Simulator", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/options/watchlist")) {
          return new Response(JSON.stringify({ symbols: ["SPY", "F"] }), { status: 200 });
        }
        if (url.includes("/api/options/scanner")) {
          return new Response(
            JSON.stringify({
              data_status: "dxlink_demo_events_12",
              scanned_at: "2026-12-14T15:10:00Z",
              items: [
                {
                  symbol: "SPY",
                  underlying_price: "600.25",
                  bid: "600.24",
                  ask: "600.26",
                  daily_change_pct: "0.65",
                  vwap: "599.10",
                  ema_9: "599.80",
                  ema_20: "598.90",
                  relative_volume: "1.45",
                  atr_14: "1.12",
                  support_level: "597.50",
                  resistance_level: "600.00",
                  market_direction: "bullish",
                  trend_strength: 74,
                  breakout_signal: "resistance_breakout",
                  market_regime: "trending_up",
                  bars_count: 35,
                  as_of: "2026-12-14T15:10:00Z",
                  data_source: "dxlink",
                },
              ],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/chains/")) {
          return new Response(
            JSON.stringify({
              underlying_symbol: "SPY",
              underlying_price: "600.25",
              shares_per_contract: 100,
              selected_expiration: "2026-12-31",
              days_to_expiration: 17,
              available_expirations: [],
              rows: [
                {
                  strike: "600",
                  strike_distance_pct: "0.04",
                  call: {
                    occ_symbol: "SPY   261231C00600000",
                    streamer_symbol: ".SPY261231C600",
                    underlying_symbol: "SPY",
                    expiration: "2026-12-31",
                    days_to_expiration: 17,
                    right: "call",
                    strike: "600",
                    multiplier: 100,
                    bid: "5.10",
                    ask: "5.20",
                    mid: "5.15",
                    last: "5.15",
                    spread: "0.10",
                    spread_pct: "1.94",
                    volume: "1200",
                    open_interest: "8400",
                    implied_volatility: "0.18",
                    delta: "0.51",
                    gamma: "0.04",
                    theta: "-0.12",
                    vega: "0.35",
                    intrinsic_value: "0.25",
                    extrinsic_value: "4.95",
                    breakeven_price: "605.21",
                    total_debit: "520",
                    estimated_open_fees: "1.15",
                    total_entry_cost: "521.15",
                    quote_fresh: true,
                    quote_executable: true,
                    quote_age_seconds: 0.8,
                    freshness_reasons: [],
                    affordable: false,
                    profile_eligible: false,
                    ineligible_reasons: ["debit_exceeds_max_premium"],
                  },
                  put: null,
                },
              ],
              available_capital: "100",
              max_debit_limit: "15",
              data_status: "dxlink_demo_events_8",
              pricing_notice: "Executable entry prices use current ASK quotes only.",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/selection/weights")) {
          return new Response(
            JSON.stringify({
              liquidity: "20",
              spread: "20",
              strategy_alignment: "20",
              delta_suitability: "15",
              affordability: "15",
              iv_suitability: "10",
              empirically_validated: false,
              validation_note: "Default heuristic weights.",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/selection/weights/calibrate")) {
          return new Response(
            JSON.stringify({
              weights: {
                liquidity: "25",
                spread: "25",
                strategy_alignment: "15",
                delta_suitability: "15",
                affordability: "10",
                iv_suitability: "10",
                empirically_validated: true,
                validation_note:
                  "Empirically calibrated on 12 historical multi-strike chain snapshots.",
              },
              empirically_validated: true,
              applied: true,
              snapshots_evaluated: 12,
              contracts_evaluated: 8,
              train_snapshots: 8,
              oos_snapshots: 4,
              baseline_oos_edge_pct: "-3.10",
              calibrated_oos_edge_pct: "2.45",
              validation_note:
                "Empirically calibrated on 12 historical multi-strike chain snapshots.",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/contracts/rank")) {
          return new Response(
            JSON.stringify({
              underlying_symbol: "F",
              evaluated_count: 10,
              eligible_count: 0,
              rejected_count: 10,
              rejection_counts: { premium_ceiling: 10 },
              weights: {
                liquidity: "20",
                spread: "20",
                strategy_alignment: "20",
                delta_suitability: "15",
                affordability: "15",
                iv_suitability: "10",
                empirically_validated: false,
                validation_note: "Default heuristic weights.",
              },
              ranked: [],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/kill-switch")) {
          return new Response(
            JSON.stringify({ active: false, reason: null, activated_at: null, note: "ok" }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/risk-profile")) {
          return new Response(
            JSON.stringify({
              id: "prof-1",
              version: 1,
              name: "Default",
              account_type: "cash",
              starting_capital: "100",
              max_premium_per_trade: "15",
              preferred_premium_min: "5",
              preferred_premium_max: "10",
              max_contracts: 1,
              max_loss_per_trade: "5",
              max_daily_loss: "7",
              max_trades_per_day: 1,
              max_open_positions: 1,
              max_consecutive_losses: 2,
              allow_overnight: false,
              allow_0dte: false,
              settled_cash_only: true,
              allowed_rights: ["call", "put"],
              min_dte: 14,
              max_dte: 30,
              allowed_underlyings: ["F", "SPY"],
              trading_start: "09:45",
              trading_end: "15:30",
              force_exit_time: "15:45",
              timezone: "America/New_York",
              commission_per_contract_open: "1.00",
              commission_per_contract_close: "0.00",
              fees_per_contract: "0.15",
              max_spread_pct: "10",
              max_quote_age_seconds: 5,
              updated_at: "2026-12-14T15:00:00Z",
              max_debit_note: "note",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/risk/validate")) {
          return new Response(
            JSON.stringify({
              approved: true,
              halt: false,
              estimated_debit: "10",
              estimated_fees: "1.15",
              total_cost: "11.15",
              max_possible_loss: "11.30",
              planned_loss: "4.30",
              stop_disclaimer: "Not guaranteed.",
              checks: [
                { name: "kill_switch", verdict: "pass", passed: true, message: "", details: {} },
              ],
              reasons: [],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    const { unmount: u1 } = render(<OptionsScannerPage />);
    await waitFor(() => {
      expect(screen.getByTestId("options-scanner-table")).toHaveTextContent("resistance_breakout");
    });
    u1();

    const { unmount: u2 } = render(<OptionsChainExplorerPage />);
    await waitFor(() => {
      expect(screen.getByTestId("options-chain-table")).toHaveTextContent("600.00");
    });
    u2();

    const { unmount: u3 } = render(<OptionsContractAnalysisPage />);
    await waitFor(() => {
      expect(screen.getByTestId("options-weights-validation-badge")).toHaveTextContent(
        "HEURISTIC DEFAULTS"
      );
    });
    await user.click(screen.getByRole("button", { name: /calibrate on historical chains/i }));
    await waitFor(() => {
      expect(screen.getByTestId("options-weights-validation-badge")).toHaveTextContent(
        "EMPIRICALLY VALIDATED"
      );
    });
    await user.click(await screen.findByRole("button", { name: /run contract selector/i }));
    await waitFor(() => {
      expect(screen.getByTestId("options-rank-report")).toHaveTextContent("premium_ceiling: 10");
    });
    u3();

    render(<OptionsRiskManagementPage />);
    await user.click(await screen.findByRole("button", { name: /run 13-check pre-trade validation/i }));
    await waitFor(() => {
      expect(screen.getByTestId("options-risk-verdict")).toHaveTextContent("APPROVED");
    });
  });

  it("enforces two-step preview + explicit confirmation on Options Trade Execution and isolates Paper Trading", async () => {
    const user = userEvent.setup();
    let submittedConfirmed = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/orders/preview")) {
          return new Response(
            JSON.stringify({
              trading_mode: "paper",
              occ_symbol: "F     261231C00011000",
              underlying_symbol: "F",
              option_right: "call",
              strike: "11",
              expiration_date: "2026-12-31",
              days_to_expiration: 16,
              action: "buy_to_open",
              quantity: 1,
              limit_price: "0.10",
              bid: "0.09",
              ask: "0.10",
              risk_validation: {
                approved: true,
                halt: false,
                estimated_debit: "10",
                estimated_fees: "1.15",
                total_cost: "11.15",
                max_possible_loss: "11.30",
                planned_loss: "4.30",
                stop_disclaimer: "Stop thresholds do not guarantee fill prices.",
                checks: [
                  {
                    name: "quote_freshness",
                    verdict: "pass",
                    passed: true,
                    message: "quote age 0.4s",
                    details: {},
                  },
                ],
                reasons: [],
              },
              preview_token: "signed.preview.tok",
              preview_expires_at: "2026-12-15T16:00:00Z",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/orders") && init?.method === "POST") {
          const parsed = JSON.parse(String(init.body)) as Record<string, unknown>;
          submittedConfirmed = Boolean(parsed.confirmed) && parsed.preview_token === "signed.preview.tok";
          return new Response(
            JSON.stringify({
              id: "ord-1",
              trading_mode: "paper",
              client_order_id: "opt-abc123",
              broker_order_id: null,
              occ_symbol: "F     261231C00011000",
              underlying_symbol: "F",
              option_right: "call",
              strike: "11",
              expiration_date: "2026-12-31",
              multiplier: 100,
              action: "buy_to_open",
              order_type: "limit",
              time_in_force: "day",
              quantity: 1,
              filled_quantity: 1,
              limit_price: "0.10",
              avg_fill_price: "0.10",
              estimated_fees: "1.15",
              realized_fees: "1.15",
              status: "filled",
              rejection_reason: null,
              profit_target_pct: "25",
              stop_threshold_pct: "30",
              underlying_invalidation_price: null,
              max_hold_minutes: 120,
              submitted_at: "2026-12-15T15:00:00Z",
              completed_at: "2026-12-15T15:00:00Z",
              created_at: "2026-12-15T15:00:00Z",
              updated_at: "2026-12-15T15:00:00Z",
              idempotent_replay: false,
            }),
            { status: 201 }
          );
        }
        if (url.endsWith("/api/options/paper/account")) {
          return new Response(
            JSON.stringify({
              id: "pa-1",
              starting_capital: "100",
              cash_balance: "88.85",
              settled_cash: "88.85",
              unsettled_proceeds: "0",
              reserved_cash: "0",
              available_settled_cash: "88.85",
              total_equity: "98.85",
              unrealized_pnl: "0",
              realized_pnl_today: "0",
              realized_pnl_total: "0",
              total_fees_paid: "1.15",
              slippage_bps: "25",
              open_positions_count: 1,
              working_orders_count: 0,
              trades_today: 1,
              reset_count: 0,
              last_settlement_date: "2026-12-15",
              isolation_note: "Options Paper Account is completely isolated from scalping paper bots.",
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    const { unmount } = render(<OptionsExecutionPage />);
    await user.click(screen.getByTestId("options-preview-order-btn"));

    const submitBtn = await screen.findByTestId("options-submit-order-btn");
    expect(submitBtn).toBeDisabled();

    await user.click(screen.getByTestId("options-confirm-order-checkbox"));
    expect(submitBtn).not.toBeDisabled();
    await user.click(submitBtn);

    await waitFor(() => {
      expect(screen.getByTestId("options-order-submitted-banner")).toHaveTextContent("opt-abc123");
    });
    expect(submittedConfirmed).toBe(true);
    unmount();

    render(<OptionsPaperPage />);
    await screen.findByText(/completely isolated from scalping paper bots/i);
    expect(screen.getByText("$98.85")).toBeInTheDocument();
  });

  it("subscribes to /api/options/stream SSE and applies live options_snapshot frames", async () => {
    const listeners: Record<string, ((ev: MessageEvent) => void)[]> = {};
    let openedUrl = "";
    class FakeEventSource {
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      closed = false;
      constructor(url: string, _opts?: EventSourceInit) {
        openedUrl = url;
      }
      addEventListener(type: string, cb: (ev: MessageEvent) => void) {
        listeners[type] = listeners[type] ?? [];
        listeners[type].push(cb);
      }
      close() {
        this.closed = true;
      }
    }
    vi.stubGlobal("EventSource", FakeEventSource);

    const baseOverview = {
      trading_mode: "paper",
      server_live_trading_enabled: false,
      connected: true,
      broker: "tastytrade",
      environment: "sandbox",
      broker_account_number: "5WP82027",
      account_type: "cash",
      brokerage_status: "active",
      last_validated_at: "2026-12-14T15:00:00Z",
      balances_as_of: "2026-12-14T15:01:00Z",
      account_equity: "100.00",
      cash_balance: "100.00",
      settled_cash_estimate: "100.00",
      derivative_buying_power: "100.00",
      open_positions: 0,
      realized_pnl_today: "0",
      unrealized_pnl: "0",
      fees_today: "0",
      trades_today: 0,
      win_rate: null,
      profit_factor: null,
      max_drawdown_pct: null,
      daily_loss_limit: "7",
      daily_risk_used: "0",
      max_trades_per_day: 1,
      market_status: "closed_holiday",
      data_connection_status: "dxlink_ready",
      kill_switch_active: false,
      kill_switch_reason: null,
      starting_capital: "100",
      notes: [],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(baseOverview), { status: 200 }))
    );

    render(<OptionsOverviewPage />);
    await screen.findByText(/Closed \(exchange holiday\)/i);
    expect(openedUrl).toContain("/api/options/stream");

    // Emit live SSE frame updating equity and stream badge
    const cbs = listeners.options_snapshot ?? [];
    expect(cbs.length).toBeGreaterThan(0);
    act(() => {
      for (const cb of cbs) {
        cb(
          new MessageEvent("options_snapshot", {
            data: JSON.stringify({
              ts: "2026-12-15T15:00:00Z",
              overview: { ...baseOverview, account_equity: "104.75", market_status: "open" },
            }),
          })
        );
      }
    });

    await waitFor(() => {
      expect(screen.getByText("$104.75")).toBeInTheDocument();
      expect(screen.getByText("LIVE SSE")).toBeInTheDocument();
      expect(screen.getByText("Regular session open")).toBeInTheDocument();
    });
  });

  it("renders dynamic Tradier credential fields with optional refresh token and clears secrets on submit", async () => {
    const user = userEvent.setup();
    const capturedConnects: Record<string, unknown>[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/brokers/supported")) {
          return new Response(
            JSON.stringify([
              {
                id: "tastytrade",
                display_name: "tastytrade",
                environments: ["sandbox", "production"],
                credential_fields: [
                  { name: "client_id", label: "OAuth Client ID", help: "", secret: false, multiline: false, required: true },
                  { name: "client_secret", label: "OAuth Client Secret", help: "", secret: true, multiline: false, required: true },
                  { name: "refresh_token", label: "Refresh Token", help: "", secret: true, multiline: true, required: true },
                ],
                setup_instructions: ["tastytrade step"],
                capabilities: {},
                security_notice: "Encrypted at rest.",
              },
              {
                id: "tradier",
                display_name: "Tradier",
                environments: ["sandbox", "production"],
                credential_fields: [
                  {
                    name: "client_id",
                    label: "Tradier Account ID (or OAuth Client ID)",
                    help: "e.g. VA000001",
                    secret: false,
                    multiline: false,
                    required: true,
                  },
                  {
                    name: "client_secret",
                    label: "API Access Token",
                    help: "Bearer token",
                    secret: true,
                    multiline: false,
                    required: true,
                  },
                  {
                    name: "refresh_token",
                    label: "OAuth Refresh Token (Optional)",
                    help: "Leave blank for personal Bearer token",
                    secret: true,
                    multiline: false,
                    required: false,
                  },
                ],
                setup_instructions: ["Copy Tradier Sandbox API Access Token"],
                capabilities: {},
                security_notice: "Encrypted at rest.",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/brokers") && (!init?.method || init.method === "GET")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/brokers/connect")) {
          capturedConnects.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return new Response(
            JSON.stringify({
              account: {
                id: "acct-trad-1",
                broker: "tradier",
                environment: "sandbox",
                label: "tradier-sandbox",
                status: "active",
                broker_account_number: "VA000001",
                account_type: "cash",
                trading_mode: "paper",
                live_enabled: false,
                key_hint: "0001",
                available_accounts: [],
                options_level: "2",
                last_validated_at: "2026-12-15T15:00:00Z",
                last_error: null,
                created_at: "2026-12-15T15:00:00Z",
              },
              warnings: [],
              security_notice: "Encrypted at rest.",
            }),
            { status: 201 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsBrokeragePage />);
    const brokerSelect = await screen.findByLabelText("Brokerage");
    await user.selectOptions(brokerSelect, "tradier");

    const acctInput = await screen.findByLabelText("Tradier Account ID (or OAuth Client ID)");
    const tokenInput = screen.getByLabelText("API Access Token") as HTMLInputElement;
    const optRefreshInput = screen.getByLabelText("OAuth Refresh Token (Optional)") as HTMLInputElement;
    expect(optRefreshInput.required).toBe(false);

    await user.type(acctInput, "VA000001");
    await user.type(tokenInput, "tradier-secret-bearer-token-12345");
    await user.click(screen.getByRole("button", { name: /Validate & Connect/i }));

    await waitFor(() => {
      expect(screen.getByText(/Connected tradier \(sandbox\)/i)).toBeInTheDocument();
    });
    expect(tokenInput.value).toBe("");
    expect(capturedConnects[0]?.broker).toBe("tradier");
    expect(capturedConnects[0]?.refresh_token).toBe("");
  });

  it("imports historical option chain quotes in Backtesting UI and renders Fee-Drag & 16:05 ET snapshots in Performance UI", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/strategies")) {
          return new Response(
            JSON.stringify([
              {
                id: "st-1",
                name: "VWAP Breakout & Retest",
                strategy_kind: "vwap_breakout_retest",
                active_version: 1,
                underlyings: ["F"],
                enabled_paper: true,
                enabled_live: false,
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/backtests")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/backtests/quote-coverage")) {
          return new Response(
            JSON.stringify([
              {
                underlying_symbol: "F",
                distinct_contracts: 4,
                quote_rows: 170,
                min_ts: "2026-12-15T14:30:00Z",
                max_ts: "2026-12-15T21:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/backtests/import-quotes") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              contracts_upserted: 2,
              quotes_upserted: 48,
              bars_derived: 12,
              skipped_invalid_rows: 1,
              underlyings: ["F"],
              min_ts: "2026-12-15T14:30:00Z",
              max_ts: "2026-12-15T15:30:00Z",
              rejection_reasons: { crossed_bid_ask: 1 },
            }),
            { status: 201 }
          );
        }
        if (url.endsWith("/api/options/backtests/tournament") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              data_quality: "qualified_historical_chains",
              is_approximation: false,
              data_quality_notice: "QUALIFIED HISTORICAL OPTIONS DATA",
              underlyings: ["F"],
              train_bar_count: 55,
              oos_bar_count: 25,
              purge_bars: 2,
              train_start_ts: "2026-12-15T14:30:00Z",
              train_end_ts: "2026-12-15T19:00:00Z",
              oos_start_ts: "2026-12-15T19:15:00Z",
              oos_end_ts: "2026-12-15T21:00:00Z",
              candidates_evaluated: 16,
              persisted_winner_run_id: "bt-win-1",
              entries: [
                {
                  rank: 1,
                  strategy_id: "st-1",
                  strategy_kind: "vwap_breakout_retest",
                  variant_label: "vwap_fee_aware_asymmetric",
                  parameters: { min_rvol: "1.25" },
                  exit_rules: {
                    profit_target_pct: "35",
                    stop_threshold_pct: "25",
                    max_hold_minutes: 120,
                  },
                  tournament_score: "8.40",
                  data_quality: "qualified_historical_chains",
                  is_approximation: false,
                  train_trades: 3,
                  train_net_pnl: "6.45",
                  train_expectancy: "2.15",
                  train_win_rate: "66.7",
                  oos_trades: 2,
                  oos_net_pnl: "5.70",
                  oos_expectancy: "2.85",
                  oos_win_rate: "100",
                  oos_profit_factor: null,
                  oos_max_drawdown_pct: "0",
                  oos_total_fees: "2.30",
                  oos_fee_drag_pct: "28.8",
                },
              ],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/strategies/st-1/promote-paper") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              id: "st-1",
              name: "VWAP Breakout & Retest",
              strategy_kind: "vwap_breakout_retest",
              active_version: 2,
              underlyings: ["F"],
              enabled_paper: true,
              enabled_live: false,
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/performance/rollup") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              id: "snap-1",
              trading_mode: "paper",
              snapshot_date: "2026-12-15",
              equity: "102.85",
              cash_balance: "102.85",
              realized_pnl_day: "2.85",
              unrealized_pnl: "0",
              fees_day: "1.15",
              trades_count: 1,
              win_rate: "100",
              profit_factor: null,
              max_drawdown_pct: "0",
              created_at: "2026-12-15T21:05:00Z",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/performance")) {
          return new Response(
            JSON.stringify({
              trading_mode: "paper",
              starting_capital: "100",
              current_equity: "102.85",
              net_pnl: "2.85",
              gross_pnl: "4.00",
              total_fees: "1.15",
              trades_count: 1,
              win_rate: "100",
              avg_return_pct: "25.56",
              avg_win: "2.85",
              avg_loss: null,
              profit_factor: null,
              expectancy: "2.85",
              sharpe_ratio: null,
              max_drawdown_pct: "0",
              by_underlying: { F: { trades: 1, win_rate: "100.0", net_pnl: "2.85" } },
              by_exit_reason: { profit_target: 1 },
              equity_curve: [],
              fee_drag: {
                avg_fee_per_trade: "1.15",
                fee_to_gross_win_pct: "28.75",
                fee_pct_of_starting_capital: "1.15",
                breakeven_win_rate_after_fees_pct: null,
              },
              by_strategy: [
                {
                  strategy_id: "st-1",
                  strategy_name: "VWAP Breakout & Retest",
                  trades: 1,
                  win_rate: "100.0",
                  gross_pnl: "4.00",
                  total_fees: "1.15",
                  net_pnl: "2.85",
                  expectancy: "2.85",
                  fee_drag_pct: "28.8",
                },
              ],
              daily_snapshots: [
                {
                  id: "snap-1",
                  trading_mode: "paper",
                  snapshot_date: "2026-12-15",
                  equity: "102.85",
                  cash_balance: "102.85",
                  realized_pnl_day: "2.85",
                  unrealized_pnl: "0",
                  fees_day: "1.15",
                  trades_count: 1,
                  win_rate: "100",
                  profit_factor: null,
                  max_drawdown_pct: "0",
                  created_at: "2026-12-15T21:05:00Z",
                },
              ],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    const { unmount } = render(<OptionsBacktestingPage />);
    await screen.findByTestId("quote-coverage-F");
    const textarea = screen.getByLabelText("Historical option quotes payload");
    await user.type(
      textarea,
      "occ_symbol,ts,bid,ask\nF261231C00011000,2026-12-15T14:35:00Z,0.11,0.12"
    );
    await user.click(screen.getByRole("button", { name: /Import Historical Chain Quotes/i }));
    await waitFor(() => {
      expect(screen.getByTestId("options-quote-import-summary")).toHaveTextContent("48");
    });

    await user.click(screen.getByTestId("options-run-tournament-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("options-tournament-card")).toHaveTextContent(
        "vwap_fee_aware_asymmetric"
      );
    });
    await user.click(screen.getByTestId("promote-paper-btn-1"));
    await waitFor(() => {
      expect(screen.getByTestId("options-tournament-promo-banner")).toHaveTextContent(
        "v2 in PAPER mode (LIVE remains disabled)"
      );
    });
    unmount();

    render(<OptionsPerformancePage />);
    await screen.findByTestId("options-fee-drag-card");
    expect(screen.getAllByText("28.8%").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("VWAP Breakout & Retest")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Snapshot Daily Rollup/i }));
    await waitFor(() => {
      expect(screen.getByText(/Rolled up PAPER performance snapshot/i)).toBeInTheDocument();
    });
  });

  it("renders Account Streamer & Auto-Reconciler health bar and runs manual reconciliation on Orders UI", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/orders") && (!init?.method || init.method === "GET")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/health")) {
          return new Response(
            JSON.stringify({
              status: "ok",
              options_live_trading_enabled: false,
              scalping_live_trading_enabled: false,
              market_status: "closed",
              cached_option_quotes: 101,
              last_dxlink_event_at: "2026-12-15T07:00:00Z",
              account_streamer_up: true,
              subscribed_accounts: ["5WP82027"],
              last_account_event_at: "2026-12-15T07:13:34Z",
              last_reconciled_at: "2026-12-15T07:14:00Z",
              position_discrepancies_count: 0,
              unresolved_unknown_orders_count: 0,
              required_confirmation_phrase: "I AUTHORIZE LIVE OPTIONS ORDERS",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/orders/reconcile") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              checked_at: "2026-12-15T07:15:00Z",
              orders_checked: 2,
              unknown_orders_resolved: 0,
              orders_updated: 0,
              unresolved_unknown_order_ids: [],
              positions_matched: 0,
              position_discrepancies: [],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsOrdersPage />);
    const bar = await screen.findByTestId("options-account-streamer-bar");
    expect(bar).toHaveTextContent("ACCOUNT STREAMER LIVE");
    expect(bar).toHaveTextContent("5WP82027");
    expect(bar).toHaveTextContent("Discrepancies: 0");

    await user.click(screen.getByTestId("options-reconcile-btn"));
    await waitFor(() => {
      expect(screen.getByText(/Orders checked:/i)).toBeInTheDocument();
    });
  });

  it("renders 8-gate Micro-Live Readiness Scorecard on Options Overview", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/options/overview")) {
          return new Response(
            JSON.stringify({
              trading_mode: "paper",
              server_live_trading_enabled: false,
              connected: true,
              broker: "tastytrade",
              environment: "sandbox",
              broker_account_number: "5WP82027",
              account_type: "cash",
              brokerage_status: "active",
              last_validated_at: "2026-12-15T14:00:00Z",
              balances_as_of: "2026-12-15T14:01:00Z",
              account_equity: "102.85",
              cash_balance: "102.85",
              settled_cash_estimate: "102.85",
              derivative_buying_power: "102.85",
              open_positions: 0,
              realized_pnl_today: "2.85",
              unrealized_pnl: "0",
              fees_today: "1.15",
              trades_today: 1,
              win_rate: "100",
              profit_factor: null,
              max_drawdown_pct: "0",
              daily_loss_limit: "7",
              daily_risk_used: "0",
              max_trades_per_day: 1,
              market_status: "open",
              data_connection_status: "dxlink_ready",
              kill_switch_active: false,
              kill_switch_reason: null,
              starting_capital: "100",
              notes: [],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/readiness")) {
          return new Response(
            JSON.stringify({
              evaluated_at: "2026-12-15T14:02:00Z",
              ready_for_live: false,
              soak_ready: false,
              passed_count: 4,
              total_count: 8,
              min_required_paper_trades: 20,
              completed_paper_trades: 3,
              paper_net_pnl: "8.55",
              paper_net_expectancy: "2.85",
              paper_profit_factor: "2.40",
              paper_fee_drag_pct: "28.8",
              worst_daily_paper_pnl: "2.85",
              max_daily_loss_limit: "7.00",
              gates: [
                {
                  name: "paper_trade_sample",
                  label: "RTH Paper Trade Sample",
                  category: "paper_soak",
                  passed: false,
                  current_value: "3 trades",
                  required_value: ">= 20 trades",
                  detail: "Completed 3 of 20 required closed paper options trades.",
                },
                {
                  name: "empirical_weights_calibrated",
                  label: "Empirical Contract-Scoring Weights",
                  category: "paper_soak",
                  passed: true,
                  current_value: "empirically_validated",
                  required_value: "empirically_validated",
                  detail: "Calibrated.",
                },
              ],
              blocking_reasons: ["paper_trade_sample: need >= 20 trades"],
              summary_note: "4/8 readiness gates passed — complete the RTH Paper Soak.",
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsOverviewPage />);
    const card = await screen.findByTestId("options-readiness-scorecard");
    expect(card).toHaveTextContent("PAPER SOAK IN PROGRESS");
    expect(card).toHaveTextContent("4/8 GATES PASSED");
    expect(card).toHaveTextContent("Paper Soak: 3/20 trades (15%)");
    expect(screen.getByTestId("readiness-gate-paper_trade_sample")).toHaveTextContent("3 trades");
  });

  it("onboards Interactive Brokers (IBKR) Client Portal account with optional Gateway URL in Brokerage UI", async () => {
    const user = userEvent.setup();
    const capturedConnects: Record<string, unknown>[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/brokers/supported")) {
          return new Response(
            JSON.stringify([
              {
                id: "tastytrade",
                display_name: "tastytrade",
                environments: ["sandbox", "production"],
                credential_fields: [
                  { name: "client_id", label: "OAuth Client ID", help: "", secret: false, multiline: false, required: true },
                  { name: "client_secret", label: "OAuth Client Secret", help: "", secret: true, multiline: false, required: true },
                  { name: "refresh_token", label: "Refresh Token", help: "", secret: true, multiline: true, required: true },
                ],
                setup_instructions: ["tastytrade step"],
                capabilities: {},
                security_notice: "Encrypted at rest.",
              },
              {
                id: "ibkr",
                display_name: "Interactive Brokers",
                environments: ["sandbox", "production"],
                credential_fields: [
                  {
                    name: "client_id",
                    label: "IBKR Account ID (or OAuth Client ID)",
                    help: "DU1234567 Paper",
                    secret: false,
                    multiline: false,
                    required: true,
                  },
                  {
                    name: "client_secret",
                    label: "Web API Bearer / Gateway Session Token",
                    help: "OAuth 2.0 Bearer token",
                    secret: true,
                    multiline: false,
                    required: true,
                  },
                  {
                    name: "refresh_token",
                    label: "Gateway Base URL or OAuth Refresh Token (Optional)",
                    help: "Optional https:// Gateway URL",
                    secret: true,
                    multiline: false,
                    required: false,
                  },
                ],
                setup_instructions: ["Choose Sandbox for an IBKR Paper Trading account (DUxxxxxxx)"],
                capabilities: {},
                security_notice: "Encrypted at rest.",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/brokers") && (!init?.method || init.method === "GET")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/brokers/connect")) {
          capturedConnects.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
          return new Response(
            JSON.stringify({
              account: {
                id: "acct-ibkr-1",
                broker: "ibkr",
                environment: "sandbox",
                label: "ibkr-sandbox",
                status: "active",
                broker_account_number: "DU1234567",
                account_type: "cash",
                trading_mode: "paper",
                live_enabled: false,
                key_hint: "4567",
                available_accounts: [],
                options_level: null,
                last_validated_at: "2026-12-15T15:00:00Z",
                last_error: null,
                created_at: "2026-12-15T15:00:00Z",
              },
              warnings: [],
              security_notice: "Encrypted at rest.",
            }),
            { status: 201 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsBrokeragePage />);
    const brokerSelect = await screen.findByLabelText("Brokerage");
    await user.selectOptions(brokerSelect, "ibkr");

    const acctInput = await screen.findByLabelText("IBKR Account ID (or OAuth Client ID)");
    const tokenInput = screen.getByLabelText(
      "Web API Bearer / Gateway Session Token"
    ) as HTMLInputElement;
    const gwInput = screen.getByLabelText(
      "Gateway Base URL or OAuth Refresh Token (Optional)"
    ) as HTMLInputElement;
    expect(gwInput.required).toBe(false);

    await user.type(acctInput, "DU1234567");
    await user.type(tokenInput, "ibkr-bearer-secret-token-7777");
    await user.type(gwInput, "https://host.containers.internal:5000");
    await user.click(screen.getByRole("button", { name: /Validate & Connect/i }));

    await waitFor(() => {
      expect(screen.getByText(/Connected ibkr \(sandbox\)/i)).toBeInTheDocument();
    });
    expect(tokenInput.value).toBe("");
    expect(gwInput.value).toBe("");
    expect(capturedConnects[0]?.broker).toBe("ibkr");
    expect(capturedConnects[0]?.client_id).toBe("DU1234567");
    expect(capturedConnects[0]?.refresh_token).toBe("https://host.containers.internal:5000");
  });

  it("renders Options ML Signal Drift, Brier Calibration & Automatic Rule-Only Fallback Monitor in Research UI", async () => {
    const user = userEvent.setup();
    let refreshCalled = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/options/research/features")) {
          return new Response(
            JSON.stringify(["vwap_distance_pct", "ema_9_20_spread_pct", "atr_pct", "relative_volume"]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/research/experiments")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/research/models")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/research/deployments")) {
          return new Response("[]", { status: 200 });
        }
        if (url.includes("/api/options/research/monitoring")) {
          if (url.includes("refresh_live_bars=true")) refreshCalled = true;
          return new Response(
            JSON.stringify([
              {
                model_id: "mod-opt-1",
                model_name: "Options Breakout Classifier",
                model_version: 2,
                task_type: "breakout_probability",
                target_environment: "paper",
                active: true,
                evaluated_at: "2026-12-15T15:00:00Z",
                status: "fallback_rules_only",
                fallback_to_rules_only: true,
                evaluation_samples: 84,
                realized_samples: 14,
                max_feature_psi: 0.4125,
                prediction_psi: 0.192,
                oos_brier_baseline: 0.184,
                realized_brier: 0.295,
                brier_ceiling: 0.244,
                feature_psi: { atr_pct: 0.4125, relative_volume: 0.281 },
                drifted_features: ["atr_pct", "relative_volume"],
                reasons: [
                  "feature_drift_high: max_psi=0.412 > 0.25 (atr_pct, relative_volume)",
                  "brier_calibration_degraded: realized=0.2950 > ceiling=0.2440",
                ],
              },
            ]),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsResearchPage />);
    const card = await screen.findByTestId("options-ml-monitoring-card");
    await waitFor(() => {
      expect(card).toHaveTextContent("RULE-ONLY FALLBACK ACTIVE");
    });
    expect(card).toHaveTextContent("Options Breakout Classifier v2");
    expect(card).toHaveTextContent("Max Feature PSI: 0.4125");
    expect(card).toHaveTextContent("atr_pct, relative_volume");

    await user.click(screen.getByRole("button", { name: /Re-Evaluate Drift/i }));
    await waitFor(() => {
      expect(refreshCalled).toBe(true);
    });
  });

  it("runs Champion/Challenger Pure-RTH ML Retrain and renders PAPER auto-promotion summary in Research UI", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/research/features")) {
          return new Response(
            JSON.stringify(["vwap_distance_pct", "ema_9_20_spread_pct", "atr_pct", "relative_volume"]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/research/experiments")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/research/models")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/research/deployments")) {
          return new Response("[]", { status: 200 });
        }
        if (url.includes("/api/options/research/monitoring")) {
          return new Response("[]", { status: 200 });
        }
        if (url.endsWith("/api/options/research/retrain-challenger") && init?.method === "POST") {
          return new Response(
            JSON.stringify({
              evaluated_at: "2026-12-15T22:00:00Z",
              task_type: "breakout_probability",
              underlyings: ["SPY", "QQQ", "IWM", "F"],
              sample_count: 540,
              champion_model_id: "mod-1",
              champion_model_name: "Options Breakout Classifier v3",
              champion_oos_brier: 0.1983,
              champion_fallback_active: false,
              winner_algorithm: "lightgbm",
              winner_model_id: "mod-2",
              winner_model_name: "Options Breakout Classifier",
              winner_model_version: 4,
              winner_oos_brier: 0.1812,
              winner_oos_accuracy: 0.642,
              winner_validated: true,
              promoted_to_paper: true,
              promotion_reason: "promoted_oos_brier_improved(0.1812<=0.1983-0.0020)",
              candidates: [
                {
                  algorithm: "lightgbm",
                  experiment_id: "exp-1",
                  oos_accuracy: 0.642,
                  oos_brier: 0.1812,
                  validated: true,
                },
              ],
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsResearchPage />);
    const btn = await screen.findByTestId("options-run-challenger-btn");
    await user.click(btn);
    const card = await screen.findByTestId("options-challenger-result");
    expect(card).toHaveTextContent("PROMOTED TO PAPER");
    expect(card).toHaveTextContent("lightgbm");
    expect(card).toHaveTextContent("0.1812");
  });

  it("renders Signal-to-Order Execution Funnel & Rejection Attribution on Options Strategies UI", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/options/strategies")) {
          return new Response("[]", { status: 200 });
        }
        if (url.includes("/api/options/signals/diagnostics")) {
          return new Response(
            JSON.stringify({
              evaluated_signals: 42,
              outcomes: {
                no_eligible_contract: 38,
                paper_order_submitted: 2,
                ml_vetoed: 1,
                risk_rejected: 1,
              },
              ml_statuses: { fallback_rules_only: 14, active: 28 },
              top_rejection_reasons: { max_loss_per_trade: 24, quote_freshness: 9 },
              by_underlying: { SLV: { paper_order_submitted: 2 } },
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/signals")) {
          return new Response(
            JSON.stringify([
              {
                id: "sig-opt-1",
                strategy_id: "st-1",
                strategy_version: 1,
                underlying_symbol: "SLV",
                direction: "call",
                occ_symbol: null,
                signal_quality: "0.82",
                underlying_price: "45.90",
                rationale: {
                  outcome: "no_eligible_contract",
                  ml_status: "fallback_rules_only",
                  rejection_counts: { max_loss_per_trade: 8 },
                },
                created_at: "2026-12-15T16:30:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 404 });
      })
    );

    render(<OptionsStrategiesPage />);
    const funnel = await screen.findByTestId("options-signal-funnel-card");
    expect(funnel).toHaveTextContent("Last 42 Signals");
    expect(funnel).toHaveTextContent("Portfolio Capped");
    expect(funnel).toHaveTextContent("max_loss_per_trade: 24");
    expect(screen.getByText(/Quality: 82%/i)).toBeInTheDocument();
    expect(screen.getByText(/\[max_loss_per_trade\(8\)\]/i)).toBeInTheDocument();
  });

  it("triggers on-demand Post-Close RTH Digest on Options Overview and saves Max Paper-Soak Trades in Account Config", async () => {
    const user = userEvent.setup();
    let digestPosted = false;
    let savedPaperCap: unknown = undefined;

    const sampleDigest = {
      session_date: "2026-12-15",
      generated_at: "2026-12-15T21:05:00Z",
      equity: "102.85",
      realized_pnl_day: "2.85",
      fees_day: "1.15",
      trades_day: 1,
      readiness_passed_count: 5,
      readiness_total_count: 8,
      ready_for_live: false,
      soak_ready: false,
      completed_paper_trades: 4,
      min_required_paper_trades: 20,
      paper_net_pnl: "8.55",
      paper_net_expectancy: "2.14",
      paper_fee_drag_pct: "26.5",
      blocking_reasons: ["paper_trade_sample: need >= 20 trades"],
      weights_empirically_validated: true,
      calibration_snapshots: 130,
      calibrated_oos_edge_pct: "3.42",
      ml_status: "healthy",
      ml_fallback_active: false,
      ml_max_feature_psi: 0.0083,
      ml_realized_brier: 0.1983,
      tournament_data_quality: "qualified_historical_chains",
      tournament_is_approximation: false,
      tournament_underlyings: ["F", "SOFI", "SLV", "XLF"],
      tournament_top_variant: "orb_asymmetric_rth",
      tournament_top_strategy_kind: "opening_range_breakout",
      tournament_top_oos_net_pnl: "4.60",
      tournament_top_oos_trades: 2,
      email_delivered: true,
    };

    const baseRiskProfile = {
      id: "rp-1",
      name: "Default options risk profile",
      version: 1,
      account_type: "cash",
      starting_capital: "100",
      max_premium_per_trade: "15",
      preferred_premium_min: "5",
      preferred_premium_max: "10",
      max_contracts: 1,
      max_loss_per_trade: "5",
      max_daily_loss: "7",
      max_trades_per_day: 1,
      max_paper_trades_per_day: null,
      max_open_positions: 1,
      max_consecutive_losses: 2,
      allow_overnight: false,
      allow_0dte: false,
      settled_cash_only: true,
      allowed_rights: ["call", "put"],
      min_dte: 14,
      max_dte: 30,
      allowed_underlyings: ["IWM", "SPY", "QQQ", "F", "SOFI"],
      trading_start: "09:45",
      trading_end: "15:30",
      force_exit_time: "15:45",
      timezone: "America/New_York",
      commission_per_contract_open: "1.00",
      commission_per_contract_close: "0.00",
      fees_per_contract: "0.15",
      max_spread_pct: "10",
      max_quote_age_seconds: 5,
      max_debit_note: "Max debit $15",
      updated_at: "2026-12-15T15:00:00Z",
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/options/overview")) {
          return new Response(
            JSON.stringify({
              trading_mode: "paper",
              server_live_trading_enabled: false,
              connected: true,
              broker: "tastytrade",
              environment: "sandbox",
              broker_account_number: "5WP82027",
              account_type: "cash",
              brokerage_status: "active",
              last_validated_at: "2026-12-15T14:00:00Z",
              balances_as_of: "2026-12-15T14:01:00Z",
              account_equity: "102.85",
              cash_balance: "102.85",
              settled_cash_estimate: "102.85",
              derivative_buying_power: "102.85",
              open_positions: 0,
              realized_pnl_today: "2.85",
              unrealized_pnl: "0",
              fees_today: "1.15",
              trades_today: 1,
              win_rate: "100",
              profit_factor: null,
              max_drawdown_pct: "0",
              daily_loss_limit: "7",
              daily_risk_used: "0",
              max_trades_per_day: 1,
              market_status: "after_hours",
              data_connection_status: "dxlink_ready",
              kill_switch_active: false,
              kill_switch_reason: null,
              starting_capital: "100",
              notes: [],
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/readiness")) {
          return new Response(
            JSON.stringify({
              evaluated_at: "2026-12-15T21:05:00Z",
              ready_for_live: false,
              soak_ready: false,
              passed_count: 5,
              total_count: 8,
              min_required_paper_trades: 20,
              completed_paper_trades: 4,
              paper_net_pnl: "8.55",
              paper_net_expectancy: "2.14",
              paper_profit_factor: "2.40",
              paper_fee_drag_pct: "26.5",
              worst_daily_paper_pnl: "2.85",
              max_daily_loss_limit: "7.00",
              gates: [],
              blocking_reasons: ["paper_trade_sample: need >= 20 trades"],
              summary_note: "5/8 readiness gates passed.",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/readiness/digests")) {
          return new Response(JSON.stringify(digestPosted ? [sampleDigest] : []), { status: 200 });
        }
        if (url.endsWith("/api/options/readiness/digest") && init?.method === "POST") {
          digestPosted = true;
          return new Response(JSON.stringify(sampleDigest), { status: 200 });
        }
        if (url.endsWith("/api/options/risk-profile") && (!init?.method || init.method === "GET")) {
          return new Response(JSON.stringify(baseRiskProfile), { status: 200 });
        }
        if (url.endsWith("/api/options/risk-profile") && init?.method === "PUT") {
          const parsed = JSON.parse(String(init.body)) as Record<string, unknown>;
          savedPaperCap = parsed.max_paper_trades_per_day;
          return new Response(
            JSON.stringify({
              ...baseRiskProfile,
              version: 2,
              max_paper_trades_per_day: savedPaperCap,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/options/watchlist")) {
          return new Response(JSON.stringify({ symbols: ["IWM", "F", "SOFI"] }), { status: 200 });
        }
        return new Response("{}", { status: 404 });
      })
    );

    const { unmount } = render(<OptionsOverviewPage />);
    const genBtn = await screen.findByTestId("options-generate-digest-btn");
    await user.click(genBtn);
    const banner = await screen.findByTestId("options-latest-digest-banner");
    expect(banner).toHaveTextContent("Post-Close RTH Digest (2026-12-15)");
    expect(banner).toHaveTextContent("qualified_historical_chains");
    expect(banner).toHaveTextContent("EMAIL SENT");
    expect(banner).toHaveTextContent("opening_range_breakout");
    unmount();

    render(<OptionsAccountConfigPage />);
    const paperCapInput = await screen.findByLabelText("Max Paper Trades");
    await user.clear(paperCapInput);
    await user.type(paperCapInput, "3");
    await user.click(screen.getByRole("button", { name: /Save Options Risk Configuration/i }));
    await waitFor(() => {
      expect(savedPaperCap).toBe(3);
    });
  });
});
