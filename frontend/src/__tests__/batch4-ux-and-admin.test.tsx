import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminOperationsPage from "@/app/dashboard/admin/page";
import SettingsPage from "@/app/dashboard/settings/page";
import TradeHistoryPage from "@/app/dashboard/trades/page";
import { EquityCurveChart } from "@/components/equity-curve-chart";
import { encodeQrMatrix } from "@/lib/qrcode";

let mockRole: "user" | "admin" = "user";

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "u-b4",
      email: "trader@example.com",
      display_name: "Batch4 Trader",
      role: mockRole,
      email_verified: true,
      mfa_enabled: false,
      mfa_recovery_codes_remaining: 0,
      preferences: {},
      created_at: "2026-12-08T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("Batch 4 UX, QR MFA, Equity Curve, CSV Export, Confirmation Modals & Admin Ops", () => {
  beforeEach(() => {
    mockRole = "user";
    document.cookie = "sc_csrf=csrf_batch4_token_0123456789abcdef; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("encodes a valid ISO/IEC 18004 QR matrix with 7x7 finder patterns", () => {
    const matrix = encodeQrMatrix(
      "otpauth://totp/Scalper:trader@example.com?secret=JBSWY3DPEHPK3PXP&issuer=Scalper"
    );
    expect(matrix.length).toBeGreaterThanOrEqual(21);
    expect(matrix.length % 4).toBe(1);
    // Top-left finder corners and center must be dark
    expect(matrix[0][0]).toBe(true);
    expect(matrix[0][6]).toBe(true);
    expect(matrix[6][0]).toBe(true);
    expect(matrix[3][3]).toBe(true);
  });

  it("renders inline TOTP QR SVG, 8 single-use recovery codes, and disconnect confirmation modal in Settings", async () => {
    const user = userEvent.setup();
    let disconnectCalled = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/users/me/sessions")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(
            JSON.stringify([
              {
                id: "acct-99",
                exchange: "coinbase",
                environment: "production",
                label: "cb-live",
                status: "active",
                key_hint: "1a2b",
                can_view: true,
                can_trade: true,
                transfer_enabled: false,
                portfolio_id: "p-1",
                fee_tier: { maker_rate: "0.004", taker_rate: "0.006", tier_name: "Intro" },
                last_validated_at: "2026-12-08T00:00:00Z",
                last_error: null,
                created_at: "2026-12-08T00:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/exchanges/supported")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/users/me/risk-profile")) {
          return new Response(
            JSON.stringify({
              max_daily_loss_quote: "250",
              max_total_exposure_quote: "1500",
              current_exposure_quote: "0",
              realized_pnl_today_quote: "0",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/auth/mfa/setup") && method === "POST") {
          return new Response(
            JSON.stringify({
              secret: "JBSWY3DPEHPK3PXP",
              otpauth_uri:
                "otpauth://totp/Scalper:trader@example.com?secret=JBSWY3DPEHPK3PXP&issuer=Scalper",
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/auth/mfa/enable") && method === "POST") {
          return new Response(
            JSON.stringify({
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
            { status: 200 }
          );
        }
        if (url.endsWith("/api/exchanges/acct-99") && method === "DELETE") {
          disconnectCalled = true;
          return new Response(JSON.stringify({ message: "Disconnected" }), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    render(<SettingsPage />);

    // 1. Disconnect Key requires explicit modal confirmation
    const disconnectBtn = await screen.findByRole("button", { name: /Disconnect Key/i });
    await user.click(disconnectBtn);
    expect(disconnectCalled).toBe(false);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Confirm Disconnect/i }));
    await waitFor(() => {
      expect(disconnectCalled).toBe(true);
    });

    // 2. MFA Setup renders inline SVG QR code and Enable displays 8 recovery codes
    await user.click(screen.getByRole("button", { name: /Generate TOTP Secret/i }));
    expect(await screen.findByTestId("mfa-qr-svg")).toBeInTheDocument();
    await user.type(screen.getByLabelText(/6-Digit Verification Code/i), "123456");
    await user.click(screen.getByRole("button", { name: /Confirm & Enable 2FA/i }));
    const codesBox = await screen.findByTestId("mfa-recovery-codes");
    expect(codesBox).toHaveTextContent("A1B2-C3D4");
    expect(codesBox).toHaveTextContent("5678-EF90");
  });

  it("renders EquityCurveChart and triggers CSV trade history download", async () => {
    const user = userEvent.setup();
    let csvRequested = false;

    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:scalper-csv");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/trades/export.csv")) {
          csvRequested = true;
          return new Response("trade_id,net_pnl\nt1,12.50\n", {
            status: 200,
            headers: { "Content-Type": "text/csv" },
          });
        }
        if (url.includes("/api/trades")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/bots")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    render(
      <div>
        <EquityCurveChart
          title="Backtest Equity"
          points={[
            { label: "2026-12-07", value: 10000, drawdownPct: 0 },
            { label: "2026-12-08", value: 10125, drawdownPct: 0.4 },
          ]}
        />
        <TradeHistoryPage />
      </div>
    );

    expect(screen.getByTestId("equity-curve-chart")).toHaveTextContent("Peak DD:");
    await user.click(await screen.findByTestId("export-trades-csv-btn"));
    await waitFor(() => {
      expect(csvRequested).toBe(true);
    });
  });

  it("renders AdminOperationsPage telemetry, Redis lease holders, and global kill-switch modal", async () => {
    mockRole = "admin";
    const user = userEvent.setup();
    let globalKsPosted = false;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/admin/overview")) {
          return new Response(
            JSON.stringify({
              checked_at: "2026-12-08T06:00:00Z",
              app_env: "paper",
              live_trading_enabled: false,
              engine_alive: true,
              engine_heartbeat_at: "2026-12-08T06:00:00Z",
              worker_alive: true,
              worker_heartbeat_at: "2026-12-08T06:00:00Z",
              engine_leases: { "BTC/USD": "engine-replica-1:9001" },
              global_kill_switch_active: false,
              global_kill_switch_reason: null,
              users_total: 3,
              users_verified: 3,
              users_mfa_enabled: 2,
              bots_total: 4,
              bots_by_status: { running: 2, halted: 0 },
              bots_by_mode: { paper: 4 },
              jobs_by_status: { pending: 0, running: 1 },
              active_model_version: "btc_scalper_meta:v2 (xgboost)",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/admin/users")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.includes("/api/admin/audit-logs")) {
          return new Response(
            JSON.stringify([
              {
                id: "al-1",
                user_id: "u-1",
                action: "mfa_enabled",
                entity_type: "user",
                entity_id: "u-1",
                ip_address: "127.0.0.1",
                request_id: "req-1",
                details: { recovery_codes_issued: 8 },
                created_at: "2026-12-08T05:59:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/risk/kill-switch") && method === "POST") {
          globalKsPosted = true;
          return new Response(
            JSON.stringify({
              trading_blocked: true,
              kill_switches: [],
              bots: [],
              recent_events: [],
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      })
    );

    render(<AdminOperationsPage />);

    expect(await screen.findByText(/engine-replica-1:9001/i)).toBeInTheDocument();
    expect(screen.getByText("mfa_enabled")).toBeInTheDocument();

    await user.click(screen.getByTestId("admin-global-ks-btn"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Confirm Global Halt/i }));
    await waitFor(() => {
      expect(globalKsPosted).toBe(true);
    });
  });
});
