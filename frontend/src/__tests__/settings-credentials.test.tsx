import { render, screen, waitFor } from "@testing-library/react";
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

    await user.type(keyInput, "organizations/org1/apiKeys/key9f2a");
    await user.type(
      secretInput,
      "-----BEGIN EC PRIVATE KEY-----FAKEKEYMATERIAL123456-----END EC PRIVATE KEY-----"
    );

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
});
