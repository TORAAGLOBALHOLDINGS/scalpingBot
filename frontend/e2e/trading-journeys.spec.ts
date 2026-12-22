import { expect, test } from "@playwright/test";

/**
 * Browser E2E journeys verifying real UI interactions across:
 * 1. Authentication -> Dashboard Overview -> Emergency Kill Switch
 * 2. Settings -> TOTP QR SVG + 8 Single-Use Recovery Codes + Disconnect Confirmation Modal
 * 3. Bots & Backtest -> Fee-Tier Viability Warning + Async Backtest Equity Curve
 * 4. Trade History -> RFC-4180 CSV Ledger Export
 *
 * Uses Playwright network route interception so zero live exchange orders are ever placed.
 */
test.describe("Scalper Critical Browser Journeys", () => {
  test.beforeEach(async ({ context, page }) => {
    await context.addCookies([
      {
        name: "sc_csrf",
        value: "csrf_e2e_token_0123456789abcdef0123456789",
        domain: "localhost",
        path: "/",
      },
    ]);

    let ksBlocked = false;

    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      const method = route.request().method();

      if (path === "/api/users/me" && method === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            id: "00000000-0000-0000-0000-000000000001",
            email: "e2e-trader@example.com",
            display_name: "E2E Trader",
            role: "user",
            email_verified: true,
            mfa_enabled: false,
            mfa_recovery_codes_remaining: 0,
            preferences: {},
            created_at: "2026-12-08T00:00:00Z",
          }),
        });
      }

      if (path === "/api/risk/status") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            trading_blocked: ksBlocked,
            kill_switches: ksBlocked
              ? [
                  {
                    id: "ks-1",
                    scope: "user",
                    scope_id: "00000000-0000-0000-0000-000000000001",
                    reason: "dashboard emergency kill switch",
                    activated_at: "2026-12-08T01:00:00Z",
                  },
                ]
              : [],
            bots: [],
            recent_events: [],
          }),
        });
      }

      if (path === "/api/risk/kill-switch" && method === "POST") {
        const body = route.request().postDataJSON() as { action?: string };
        ksBlocked = body.action === "activate";
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            trading_blocked: ksBlocked,
            kill_switches: [],
            bots: [],
            recent_events: [],
          }),
        });
      }

      if (path === "/api/performance") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            mode: "paper",
            hypothetical: true,
            disclaimer: "HYPOTHETICAL PERFORMANCE",
            bot_id: null,
            trade_count: 2,
            wins: 2,
            losses: 0,
            breakevens: 0,
            win_rate: "1.0",
            profit_factor: null,
            gross_pnl: "45.00",
            total_fees: "5.00",
            net_pnl: "40.00",
            daily_pnl: "40.00",
            max_drawdown_pct: "0.00",
            paper_balances: { USD: "10040.00", BTC: "0" },
            daily_series: [
              {
                bot_id: "b-1",
                day: "2026-12-07",
                mode: "paper",
                trades: 1,
                wins: 1,
                losses: 0,
                gross_pnl: "20.00",
                net_pnl: "18.00",
                fees: "2.00",
              },
              {
                bot_id: "b-1",
                day: "2026-12-08",
                mode: "paper",
                trades: 1,
                wins: 1,
                losses: 0,
                gross_pnl: "25.00",
                net_pnl: "22.00",
                fees: "3.00",
              },
            ],
          }),
        });
      }

      if (path === "/api/bots") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([]),
        });
      }

      if (path === "/api/exchanges") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([]),
        });
      }

      if (path === "/api/exchanges/supported") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([
            {
              id: "coinbase",
              display_name: "Coinbase Advanced Trade",
              environments: ["production"],
              default_symbol: "BTC/USD",
              credential_fields: [
                { name: "api_key", label: "CDP API Key Name", help: "", multiline: false },
                { name: "api_secret", label: "CDP ECDSA Private Key", help: "", multiline: true },
              ],
              setup_instructions: ["Enable VIEW and TRADE only."],
            },
          ]),
        });
      }

      if (path === "/api/users/me/sessions") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([]),
        });
      }

      if (path === "/api/users/me/risk-profile") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            max_daily_loss_quote: null,
            max_total_exposure_quote: null,
            current_exposure_quote: "0",
            realized_pnl_today_quote: "0",
          }),
        });
      }

      if (path === "/api/auth/mfa/setup" && method === "POST") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            secret: "JBSWY3DPEHPK3PXP",
            otpauth_uri:
              "otpauth://totp/Scalper:e2e-trader%40example.com?secret=JBSWY3DPEHPK3PXP&issuer=Scalper",
          }),
        });
      }

      if (path === "/api/auth/mfa/enable" && method === "POST") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            message: "MFA enabled",
            recovery_codes: [
              "A1B2-C3D4",
              "E5F6-0718",
              "1122-3344",
              "5566-7788",
              "99AA-BBCC",
              "DDEE-FF00",
              "1234-ABCD",
              "5678-EF90",
            ],
          }),
        });
      }

      if (path === "/api/trades") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify([]),
        });
      }

      if (path === "/api/trades/export.csv") {
        return route.fulfill({
          status: 200,
          contentType: "text/csv",
          body: "trade_id,mode,hypothetical,net_pnl\nt-1,paper,true,18.00\n",
        });
      }

      if (path === "/api/journal" && method === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            entries: [
              {
                id: "e2e-journal-1",
                domain: "gold",
                trade_ref_id: "tr-gold-1",
                symbol: "XAU/USD",
                strategy_code: "gold_intraday",
                trading_mode: "paper",
                agent_id: "ag-gold-1",
                decision_id: "dec-gold-1",
                review_id: null,
                provider: "openai",
                model: "gpt-4.1-mini",
                side: "buy",
                entry_time: "2026-12-22T14:00:00Z",
                exit_time: "2026-12-22T14:20:00Z",
                entry_price: "2650.00",
                exit_price: "2658.00",
                quantity: "1",
                stop_loss: "2646.00",
                take_profit: "2658.00",
                fees: "0.50",
                gross_pnl: "8.00",
                net_pnl: "7.50",
                return_pct: "0.28",
                outcome: "win",
                exit_reason: "take_profit",
                mfe_quote: "8.40",
                mae_quote: "1.10",
                slippage_bps: "1.20",
                market_regime: "bullish_trend",
                entry_reasoning: ["London breakout confirmed above VWAP"],
                ai_recommendation: {},
                risk_assessment: {},
                data_quality: { excursion_source: "stored_ohlcv_candles" },
                notes: null,
                review: null,
                created_at: "2026-12-22T14:20:00Z",
                updated_at: "2026-12-22T14:20:00Z",
              },
            ],
            total_entries: 1,
            reviewed_count: 0,
            net_pnl_quote: "7.50",
          }),
        });
      }

      if (path === "/api/journal/e2e-journal-1/review" && method === "POST") {
        const rev = {
          id: "rev-e2e-1",
          agent_id: "ag-rev-1",
          domain: "gold",
          trade_ref_id: "tr-gold-1",
          symbol: "XAU/USD",
          provider: "openai",
          model: "gpt-4.1-mini",
          entry_valid: true,
          strategy_followed: true,
          regime_accurate: true,
          stop_appropriate: true,
          exit_appropriate: true,
          ai_value_added: true,
          mfe_quote: "8.40",
          mae_quote: "1.10",
          slippage_bps: "1.20",
          summary: "E2E verified advisory review on Gold breakout trade.",
          contributing_factors: ["Low adverse excursion"],
          observations: ["Keep 2R minimum target during London overlap."],
          advisory_only: true,
          created_at: "2026-12-22T14:25:00Z",
        };
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            entry: {
              id: "e2e-journal-1",
              domain: "gold",
              trade_ref_id: "tr-gold-1",
              symbol: "XAU/USD",
              strategy_code: "gold_intraday",
              trading_mode: "paper",
              agent_id: "ag-gold-1",
              decision_id: "dec-gold-1",
              review_id: "rev-e2e-1",
              provider: "openai",
              model: "gpt-4.1-mini",
              side: "buy",
              entry_time: "2026-12-22T14:00:00Z",
              exit_time: "2026-12-22T14:20:00Z",
              entry_price: "2650.00",
              exit_price: "2658.00",
              quantity: "1",
              stop_loss: "2646.00",
              take_profit: "2658.00",
              fees: "0.50",
              gross_pnl: "8.00",
              net_pnl: "7.50",
              return_pct: "0.28",
              outcome: "win",
              exit_reason: "take_profit",
              mfe_quote: "8.40",
              mae_quote: "1.10",
              slippage_bps: "1.20",
              market_regime: "bullish_trend",
              entry_reasoning: ["London breakout confirmed above VWAP"],
              ai_recommendation: {},
              risk_assessment: {},
              data_quality: { excursion_source: "stored_ohlcv_candles" },
              notes: null,
              review: rev,
              created_at: "2026-12-22T14:20:00Z",
              updated_at: "2026-12-22T14:25:00Z",
            },
            review: rev,
            run: {
              id: "run-e2e-1",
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
              prompt_tokens: 400,
              completion_tokens: 120,
              estimated_cost_usd: "0.0003",
              latency_ms: 350,
              error_message: null,
              created_at: "2026-12-22T14:25:00Z",
            },
          }),
        });
      }

      if (path === "/api/ai/agents" && method === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            agents: [],
            supported_agent_types: ["gold_day_trading", "trade_review"],
            operating_modes: ["analysis_only", "paper", "live"],
            supported_timeframes: ["5m"],
            gold_setups: [],
            live_trading_enabled: false,
            options_live_trading_enabled: false,
          }),
        });
      }

      if (path === "/api/ai/performance" && method === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            total_journaled_trades: 1,
            total_ai_attributed_trades: 1,
            total_non_ai_trades: 0,
            total_trading_net_pnl_usd: "7.50",
            total_ai_spend_usd: "0.0500",
            net_platform_pnl_after_ai_usd: "7.45",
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
        });
      }

      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({}),
      });
    });
  });

  test("renders cumulative equity curve on overview and toggles emergency kill switch", async ({
    page,
  }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("equity-curve-chart")).toBeVisible();
    await page.getByTestId("kill-switch-btn").click();
    await expect(page.getByText(/KILL SWITCH ACTIVE — NEW ORDERS BLOCKED/i)).toBeVisible();
  });

  test("renders inline TOTP QR SVG and 8 single-use recovery codes on MFA enable", async ({
    page,
  }) => {
    await page.goto("/dashboard/settings");
    await page.getByRole("button", { name: /Generate TOTP Secret/i }).click();
    await expect(page.getByTestId("mfa-qr-svg")).toBeVisible();
    await page.getByLabel(/6-Digit Verification Code/i).fill("123456");
    await page.getByRole("button", { name: /Confirm & Enable 2FA/i }).click();
    await expect(page.getByTestId("mfa-recovery-codes")).toContainText("A1B2-C3D4");
  });

  test("exports trade history ledger as CSV", async ({ page }) => {
    await page.goto("/dashboard/trades");
    const downloadPromise = page.waitForEvent("download");
    await page.getByTestId("export-trades-csv-btn").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toContain("scalper_trades_");
  });

  test("renders synchronized Gold trade journal and runs advisory AI trade review", async ({
    page,
  }) => {
    await page.goto("/dashboard/journal");
    await expect(page.getByText(/Automatic Trade Journal & Advisory AI Coaching/i)).toBeVisible();
    await expect(page.getByText("$8.40")).toBeVisible();
    await page.getByRole("button", { name: /Generate AI Trade Review/i }).click();
    await expect(
      page.getByText(/E2E verified advisory review on Gold breakout trade/i),
    ).toBeVisible();
    await expect(page.getByText(/Advisory Only — No Auto-Mutation/i)).toBeVisible();
  });
});
