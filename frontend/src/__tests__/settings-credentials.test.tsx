import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SettingsPage from "@/app/dashboard/settings/page";

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "u-1",
      email: "trader@example.com",
      display_name: "Trader",
      role: "user",
      email_verified: true,
      mfa_enabled: false,
      preferences: {},
      created_at: "2026-12-07T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

describe("SettingsPage non-custodial credential handling", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_settings; path=/";
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("enforces least-privilege guidance and immediately clears write-only API secrets after submit", async () => {
    const user = userEvent.setup();
    let submittedSecret = "";

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/users/me/sessions")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges/connect")) {
          const body = JSON.parse(String(init?.body ?? "{}"));
          submittedSecret = body.api_secret;
          return new Response(
            JSON.stringify({
              account: {
                id: "acct-1",
                exchange: "coinbase",
                environment: "production",
                label: body.label,
                status: "active",
                key_hint: "9f2a",
                can_view: true,
                can_trade: true,
                transfer_enabled: false,
                portfolio_id: "port-1",
                fee_tier: { maker_rate: "0.004", taker_rate: "0.006", tier_name: "Intro" },
                last_validated_at: "2026-12-07T01:00:00Z",
                last_error: null,
                created_at: "2026-12-07T01:00:00Z",
              },
              warnings: [],
              security_notice: "View + Trade only",
            }),
            { status: 201 }
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    render(<SettingsPage />);

    expect(
      screen.getByText(/Transfer \/ Withdrawal permissions DISABLED/i)
    ).toBeInTheDocument();

    const keyInput = screen.getByLabelText(/CDP API Key Name/i) as HTMLInputElement;
    const secretInput = screen.getByLabelText(/CDP ECDSA Private Key/i) as HTMLTextAreaElement;

    fireEvent.change(keyInput, { target: { value: "organizations/org1/apiKeys/key9f2a" } });
    fireEvent.change(secretInput, {
      target: {
        value: "-----BEGIN EC PRIVATE KEY-----FAKEKEYMATERIAL123456-----END EC PRIVATE KEY-----",
      },
    });

    const submitBtn = screen.getByRole("button", {
      name: /Validate Permissions & Encrypt Credentials/i,
    });
    await user.click(submitBtn);

    await waitFor(() => {
      expect(submittedSecret).toContain("BEGIN EC PRIVATE KEY");
    });

    // Inputs must be wiped immediately and never written to browser storage
    expect(keyInput.value).toBe("");
    expect(secretInput.value).toBe("");
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("renders the MT5 Terminal UI launchpad and 1-click links the active container session", async () => {
    const user = userEvent.setup();
    let linkPayload: Record<string, unknown> | null = null;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/api/users/me/sessions")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.endsWith("/api/exchanges/supported")) {
          return new Response(
            JSON.stringify([
              {
                id: "coinbase",
                display_name: "Coinbase Advanced Trade",
                environments: ["production"],
                default_symbol: "BTC/USD",
                credential_fields: [
                  { name: "api_key", label: "CDP API Key Name", help: "", multiline: false },
                  { name: "api_secret", label: "CDP ECDSA Private Key", help: "", multiline: true },
                ],
                setup_instructions: [],
              },
              {
                id: "mt5",
                display_name: "MetaTrader 5 Bridge (Spot Gold XAU/USD)",
                environments: ["sandbox", "production"],
                default_symbol: "XAU/USD",
                credential_fields: [
                  {
                    name: "api_key",
                    label: "Bridge URL & MT5 Login (https://bridge-host|login)",
                    help: "",
                    multiline: false,
                  },
                  {
                    name: "api_secret",
                    label: "MT5 Bridge Bearer API Token",
                    help: "",
                    multiline: false,
                  },
                ],
                setup_instructions: [],
              },
            ]),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/exchanges/mt5-bridge/status")) {
          return new Response(
            JSON.stringify({
              configured: true,
              reachable: true,
              bridge_url: "https://mt5-bridge:8443",
              novnc_url: "http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale",
              terminal_running: true,
              ipc_connected: true,
              novnc_ready: true,
              logged_in: true,
              account_login: "50192834",
              broker_server: "MetaQuotes-Demo",
              currency: "USD",
              balance: "10000.00",
              free_margin: "9850.00",
              leverage: 100,
              trade_allowed: true,
              trade_expert: true,
              investor_mode: false,
              is_demo: true,
              recommended_environment: "sandbox",
              error: null,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/exchanges/mt5-bridge/link")) {
          linkPayload = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              account: {
                id: "mt5-acct-1",
                exchange: "mt5",
                environment: "sandbox",
                label: String(linkPayload?.label ?? "mt5-gold-primary"),
                status: "active",
                key_hint: "2834",
                can_view: true,
                can_trade: true,
                transfer_enabled: false,
                portfolio_id: "50192834",
                fee_tier: {
                  maker_rate: "0.00005",
                  taker_rate: "0.00005",
                  tier_name: "mt5_container_bridge",
                },
                last_validated_at: "2026-12-22T20:00:00Z",
                last_error: null,
                created_at: "2026-12-22T20:00:00Z",
              },
              warnings: [],
              security_notice: "View + Trade only",
            }),
            { status: 201 }
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    render(<SettingsPage />);

    const quickMt5Btn = await screen.findByRole("button", {
      name: /MT5 Terminal UI & Gold Bridge/i,
    });
    await user.click(quickMt5Btn);

    expect(await screen.findByTestId("mt5-bridge-launchpad")).toBeInTheDocument();
    expect(await screen.findByText(/Account 50192834 @ MetaQuotes-Demo/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open MT5 Terminal UI \(noVNC\)/i })).toHaveAttribute(
      "href",
      "http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale"
    );

    const linkBtn = screen.getByRole("button", { name: /Link Active MT5 Session/i });
    await user.click(linkBtn);

    await waitFor(() => {
      expect(linkPayload).toEqual({
        label: "mt5-gold-primary",
        environment: "sandbox",
        expected_account_login: "50192834",
      });
    });
    expect(await screen.findByText(/Linked MT5 Terminal session/i)).toBeInTheDocument();
  });
});
