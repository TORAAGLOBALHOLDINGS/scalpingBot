import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import BotsAndBacktestPage from "@/app/dashboard/bots/page";
import InstrumentsPage from "@/app/dashboard/instruments/page";
import {
  FALLBACK_PHASE1_INSTRUMENTS,
  FALLBACK_STRATEGIES,
} from "@/lib/instruments-fallback";

describe("Multi-Instrument Dashboard Browser, Strategy Selector & Cross-Asset Comparison", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_multi_inst_0123456789abcdef; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("browses Phase 1 instruments, inspects SOL/USD contract specs, and compares cross-instrument P&L", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/instruments")) {
          return new Response(JSON.stringify(FALLBACK_PHASE1_INSTRUMENTS), { status: 200 });
        }
        if (url.includes("/api/performance/by-instrument")) {
          return new Response(
            JSON.stringify([
              {
                symbol: "BTC/USD",
                exchange: "coinbase",
                asset_class: "crypto",
                instrument_type: "crypto_spot",
                mode: "paper",
                hypothetical: true,
                trade_count: 4,
                wins: 3,
                losses: 1,
                breakevens: 0,
                win_rate: "0.75",
                profit_factor: "2.4",
                gross_pnl: "64.00",
                total_fees: "8.00",
                net_pnl: "56.00",
                open_positions: 0,
              },
              {
                symbol: "ETH/USD",
                exchange: "coinbase",
                asset_class: "crypto",
                instrument_type: "crypto_spot",
                mode: "paper",
                hypothetical: true,
                trade_count: 2,
                wins: 2,
                losses: 0,
                breakevens: 0,
                win_rate: "1.0",
                profit_factor: null,
                gross_pnl: "31.00",
                total_fees: "3.00",
                net_pnl: "28.00",
                open_positions: 1,
              },
            ]),
            { status: 200 }
          );
        }
        if (url.includes("/api/options/scanner")) {
          return new Response(
            JSON.stringify({
              data_status: "dxlink_persistent_redis",
              scanned_at: "2026-12-15T21:00:00Z",
              items: [
                {
                  symbol: "IWM",
                  underlying_price: "238.40",
                  bid: "238.39",
                  ask: "238.41",
                  daily_change_pct: "0.85",
                  vwap: "237.60",
                  ema_9: "238.20",
                  ema_20: "237.90",
                  relative_volume: "1.42",
                  atr_14: "0.95",
                  support_level: "236.80",
                  resistance_level: "238.25",
                  market_direction: "bullish",
                  trend_strength: 78,
                  breakout_signal: "resistance_breakout",
                  market_regime: "trending_up",
                  bars_count: 78,
                  as_of: "2026-12-15T21:00:00Z",
                  data_source: "dxlink",
                },
              ],
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify([]), { status: 200 });
      })
    );

    render(<InstrumentsPage />);

    const table = await screen.findByTestId("instruments-table");
    expect(table).toHaveTextContent("BTC/USD");
    expect(table).toHaveTextContent("ETH/USD");
    expect(table).toHaveTextContent("SOL/USD");

    const optCard = await screen.findByTestId("market-intel-options-scanner-card");
    expect(optCard).toHaveTextContent("IWM");
    expect(optCard).toHaveTextContent("resistance_breakout");

    // Click SOL/USD row -> contract inspector shows 0.001 SOL lot size and 3 dp precision
    await user.click(screen.getByText("Solana / US Dollar"));
    const detailCard = screen.getByTestId("instrument-detail-card");
    expect(detailCard).toHaveTextContent("SOL/USD Contract Spec");
    expect(detailCard).toHaveTextContent("coinbase:SOL/USD");
    expect(detailCard).toHaveTextContent("3 dp / 2 dp");
    expect(detailCard).toHaveTextContent("crypto_momentum");

    // Cross-instrument comparison renders both BTC/USD (+$56.00) and ETH/USD (+$28.00)
    expect(screen.getByText("+$56.00")).toBeInTheDocument();
    expect(screen.getByText("+$28.00")).toBeInTheDocument();
  });

  it("allows selecting ETH/USD and crypto_momentum when creating a multi-instrument paper bot", async () => {
    const user = userEvent.setup();
    let createdPayload: Record<string, unknown> | null = null;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/bots") && method === "GET") {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/bots") && method === "POST") {
          createdPayload = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              id: "bot-eth-1",
              name: createdPayload?.name ?? "ETH Bot",
              exchange: "coinbase",
              symbol: "ETH/USD",
              strategy_code: "crypto_momentum",
              mode: "paper",
              status: "stopped",
              status_reason: null,
              hypothetical: true,
              active_config_version: 1,
              live_confirmed_at: null,
              started_at: null,
              stopped_at: null,
              created_at: "2026-12-08T00:00:00Z",
              disclaimer: "HYPOTHETICAL",
              exchange_account_id: null,
              active_config: null,
              paper_session: null,
              open_position: null,
            }),
            { status: 201 }
          );
        }
        if (url.endsWith("/api/bots/bot-eth-1")) {
          return new Response(
            JSON.stringify({
              id: "bot-eth-1",
              name: "ETH Momentum Bot",
              exchange: "coinbase",
              symbol: "ETH/USD",
              strategy_code: "crypto_momentum",
              mode: "paper",
              status: "stopped",
              status_reason: null,
              hypothetical: true,
              active_config_version: 1,
              live_confirmed_at: null,
              started_at: null,
              stopped_at: null,
              created_at: "2026-12-08T00:00:00Z",
              disclaimer: "HYPOTHETICAL",
              exchange_account_id: null,
              active_config: null,
              paper_session: null,
              open_position: null,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/instruments/strategies")) {
          return new Response(JSON.stringify(FALLBACK_STRATEGIES), { status: 200 });
        }
        if (url.endsWith("/api/instruments")) {
          return new Response(JSON.stringify(FALLBACK_PHASE1_INSTRUMENTS), { status: 200 });
        }
        if (url.includes("/api/backtests")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    render(<BotsAndBacktestPage />);

    const instSelect = await screen.findByTestId("bot-instrument-select");
    const stratSelect = screen.getByTestId("bot-strategy-select");

    await user.selectOptions(instSelect, "ETH/USD");
    await user.selectOptions(stratSelect, "crypto_momentum");
    await user.click(screen.getByRole("button", { name: /Create Paper \/ Sandbox Bot/i }));

    await waitFor(() => {
      expect(createdPayload).not.toBeNull();
    });
    expect(createdPayload).toMatchObject({
      exchange: "coinbase",
      symbol: "ETH/USD",
      strategy_code: "crypto_momentum",
    });
  });
});
