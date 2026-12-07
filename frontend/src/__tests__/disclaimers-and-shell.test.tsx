import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DashboardShell } from "@/components/dashboard-shell";
import { HypotheticalBanner } from "@/components/ui/alert";

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard",
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}));

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "u-1",
      email: "trader@example.com",
      display_name: "Trader",
      role: "user",
      email_verified: true,
      mfa_enabled: true,
      preferences: {},
      created_at: "2026-12-07T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("HypotheticalBanner & DashboardShell emergency controls", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_shell; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("labels paper, sandbox, and backtest modes as HYPOTHETICAL and never guarantees profits", () => {
    const { rerender } = render(<HypotheticalBanner mode="paper" />);
    expect(screen.getByText(/HYPOTHETICAL PAPER TRADING/i)).toBeInTheDocument();
    expect(screen.getByText(/do not imply or guarantee future profits/i)).toBeInTheDocument();

    rerender(<HypotheticalBanner mode="sandbox" />);
    expect(
      screen.getByText(/HYPOTHETICAL SANDBOX \(COINBASE ORDER PREVIEW\)/i)
    ).toBeInTheDocument();

    rerender(<HypotheticalBanner mode="backtest" />);
    expect(screen.getByText(/HYPOTHETICAL BACKTEST PERFORMANCE/i)).toBeInTheDocument();

    rerender(<HypotheticalBanner mode="live" />);
    expect(screen.getByText(/LIVE EXCHANGE EXECUTION/i)).toBeInTheDocument();
    expect(screen.getByText(/profits are never guaranteed/i)).toBeInTheDocument();
  });

  it("activates and clears the emergency kill switch from DashboardShell", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/risk/status")) {
        return new Response(
          JSON.stringify({
            trading_blocked: false,
            kill_switches: [],
            bots: [],
            recent_events: [],
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/api/risk/kill-switch")) {
        const body = JSON.parse(String(init?.body ?? "{}"));
        const blocked = body.action === "activate";
        return new Response(
          JSON.stringify({
            trading_blocked: blocked,
            kill_switches: blocked
              ? [
                  {
                    id: "ks-1",
                    scope: "user",
                    scope_id: "u-1",
                    reason: body.reason,
                    activated_at: "2026-12-07T01:00:00Z",
                  },
                ]
              : [],
            bots: [],
            recent_events: [],
          }),
          { status: 200 }
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <DashboardShell>
        <div>Child Content</div>
      </DashboardShell>
    );

    await waitFor(() => {
      expect(screen.getByText(/RISK ENGINE ARMED/i)).toBeInTheDocument();
    });

    const ksBtn = screen.getByTestId("kill-switch-btn");
    expect(ksBtn).toHaveTextContent(/Emergency Kill Switch/i);

    await user.click(ksBtn);

    await waitFor(() => {
      expect(
        screen.getByText(/KILL SWITCH ACTIVE — NEW ORDERS BLOCKED/i)
      ).toBeInTheDocument();
    });
    expect(ksBtn).toHaveTextContent(/Clear Kill Switch/i);
  });
});
