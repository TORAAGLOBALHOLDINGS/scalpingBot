import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DashboardOverviewPage from "@/app/dashboard/page";
import { __resetAuthRefreshStateForTests } from "@/lib/api";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard",
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

describe("DashboardOverviewPage simulated Paper & Sandbox wallet rendering", () => {
  beforeEach(() => {
    __resetAuthRefreshStateForTests();
    document.cookie = "sc_csrf=csrf_dash; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders USD_total, USD_available, and BTC_total in Paper and Sandbox modes instead of placeholder dashes", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/bots")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.includes("/api/performance?mode=paper")) {
          return new Response(
            JSON.stringify({
              mode: "paper",
              hypothetical: true,
              disclaimer: "HYPOTHETICAL PERFORMANCE",
              bot_id: null,
              trade_count: 2,
              wins: 2,
              losses: 0,
              breakevens: 0,
              win_rate: "1",
              profit_factor: null,
              gross_pnl: "25.00",
              total_fees: "1.50",
              net_pnl: "23.50",
              daily_pnl: "23.50",
              max_drawdown_pct: "0.40",
              paper_balances: {
                USD_available: "9523.50",
                USD_total: "10023.50",
                BTC_available: "0.005",
                BTC_total: "0.005",
              },
              daily_series: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/performance?mode=sandbox")) {
          return new Response(
            JSON.stringify({
              mode: "sandbox",
              hypothetical: true,
              disclaimer: "HYPOTHETICAL PERFORMANCE",
              bot_id: null,
              trade_count: 1,
              wins: 1,
              losses: 0,
              breakevens: 0,
              win_rate: "1",
              profit_factor: null,
              gross_pnl: "10.00",
              total_fees: "0.50",
              net_pnl: "9.50",
              daily_pnl: "9.50",
              max_drawdown_pct: "0.10",
              paper_balances: {
                USD_available: "4909.50",
                USD_total: "5009.50",
                BTC_available: "0.002",
                BTC_total: "0.002",
              },
              daily_series: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/exchanges")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    render(<DashboardOverviewPage />);

    await waitFor(() => {
      expect(screen.getByText("$10,023.50")).toBeInTheDocument();
    });
    expect(screen.getByText(/Avail USD: \$9,523\.50/i)).toBeInTheDocument();
    expect(screen.getByText(/0\.005 BTC/i)).toBeInTheDocument();

    // Switch to Sandbox tab -> also renders simulated sandbox balances
    await user.click(screen.getByRole("tab", { name: /sandbox/i }));
    await waitFor(() => {
      expect(screen.getByText("$5,009.50")).toBeInTheDocument();
    });
    expect(screen.getByText(/Avail USD: \$4,909\.50/i)).toBeInTheDocument();
    expect(screen.getByText(/0\.002 BTC/i)).toBeInTheDocument();
  });
});
