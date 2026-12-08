import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import BotsAndBacktestPage from "@/app/dashboard/bots/page";
import { LIVE_CONFIRMATION_PHRASE } from "@/lib/types";

const SAMPLE_BOT = {
  id: "bot-live-test",
  name: "BTC Sandbox Runner",
  exchange: "coinbase",
  symbol: "BTC/USD",
  strategy_code: "ema_scalper",
  mode: "sandbox",
  status: "stopped",
  status_reason: null,
  hypothetical: true,
  active_config_version: 1,
  live_confirmed_at: null,
  started_at: null,
  stopped_at: null,
  created_at: "2026-12-07T00:00:00Z",
  disclaimer: "HYPOTHETICAL SIMULATION",
  exchange_account_id: "acct-1",
  active_config: {
    id: "cfg-1",
    version: 1,
    candle_interval: "1m",
    strategy_params: { entry_liquidity: "maker" },
    capital_per_trade_pct: "5",
    max_position_quote: "500",
    max_open_positions: 1,
    take_profit_pct: "0.60",
    stop_loss_pct: "0.35",
    max_daily_loss_quote: "100",
    max_drawdown_pct: "5",
    max_spread_bps: "10",
    max_slippage_bps: "10",
    min_ai_confidence: "0.60",
    use_ai_filter: false,
    max_trades_per_day: 20,
    loss_streak_cooldown_n: 3,
    cooldown_minutes: 30,
    max_hold_minutes: 45,
    created_at: "2026-12-07T00:00:00Z",
  },
  paper_session: null,
  open_position: null,
};

describe("BotsAndBacktestPage triple-gated live confirmation UI", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_bots; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps live promotion button disabled until exact risk phrase and checkbox are both provided", async () => {
    const user = userEvent.setup();
    let confirmCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/bots")) {
          return new Response(JSON.stringify([SAMPLE_BOT]), { status: 200 });
        }
        if (url.endsWith(`/api/bots/${SAMPLE_BOT.id}`)) {
          return new Response(JSON.stringify(SAMPLE_BOT), { status: 200 });
        }
        if (url.includes("/api/backtests")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith(`/api/bots/${SAMPLE_BOT.id}/confirm-live`)) {
          confirmCalls += 1;
          const payload = JSON.parse(String(init?.body ?? "{}"));
          expect(payload.confirmation_phrase).toBe(LIVE_CONFIRMATION_PHRASE);
          expect(payload.acknowledge_loss_risk).toBe(true);
          return new Response(
            JSON.stringify({ ...SAMPLE_BOT, mode: "live", hypothetical: false }),
            { status: 200 }
          );
        }
        throw new Error(`Unhandled fetch ${url}`);
      })
    );

    render(<BotsAndBacktestPage />);

    const confirmBtn = await screen.findByTestId("confirm-live-btn");
    expect(confirmBtn).toBeDisabled();

    const phraseInput = screen.getByPlaceholderText(LIVE_CONFIRMATION_PHRASE);
    await user.type(phraseInput, "wrong phrase");
    expect(confirmBtn).toBeDisabled();

    await user.clear(phraseInput);
    await user.type(phraseInput, LIVE_CONFIRMATION_PHRASE);
    // Still disabled until checkbox is ticked
    expect(confirmBtn).toBeDisabled();

    const lossCheckbox = screen.getByRole("checkbox", {
      name: /real funds on my coinbase account are at risk of loss/i,
    });
    await user.click(lossCheckbox);
    expect(confirmBtn).not.toBeDisabled();

    await user.click(confirmBtn);
    await waitFor(() => {
      expect(confirmCalls).toBe(1);
    });
  });

  it("warns when take-profit is below 1.5x fee-tier round-trip cost and applies viable target preset", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/bots")) {
          return new Response(JSON.stringify([SAMPLE_BOT]), { status: 200 });
        }
        if (url.endsWith(`/api/bots/${SAMPLE_BOT.id}`)) {
          return new Response(JSON.stringify(SAMPLE_BOT), { status: 200 });
        }
        if (url.includes("/api/backtests")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(
            JSON.stringify([
              {
                id: "acct-1",
                exchange: "coinbase",
                environment: "production",
                label: "Main Coinbase",
                status: "active",
                key_hint: "9f2a",
                can_trade: true,
                transfer_enabled: false,
                fee_tier: {
                  maker_rate: "0.004",
                  taker_rate: "0.006",
                  tier_name: "Advanced 1",
                },
                last_validated_at: "2026-12-07T00:00:00Z",
                last_error: null,
                created_at: "2026-12-07T00:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        throw new Error(`Unhandled fetch ${url}`);
      })
    );

    render(<BotsAndBacktestPage />);

    const banner = await screen.findByTestId("fee-viability-banner");
    await waitFor(() => {
      expect(banner).toHaveTextContent("Advanced 1");
      expect(banner).toHaveTextContent("Below 1.5x round-trip cost");
    });

    const presetBtn = screen.getByTestId("apply-viable-tp-btn");
    await user.click(presetBtn);

    await waitFor(() => {
      expect(banner).toHaveTextContent("Viable net-positive edge target");
    });
    const tpInput = screen.getByLabelText("Take Profit (%)") as HTMLInputElement;
    expect(Number(tpInput.value)).toBeGreaterThanOrEqual(1.55);
    const intervalSelect = screen.getByLabelText("Candle") as HTMLSelectElement;
    expect(intervalSelect.value).toBe("5m");
  });
});
