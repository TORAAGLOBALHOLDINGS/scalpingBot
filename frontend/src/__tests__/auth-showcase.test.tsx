import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import LoginPage from "@/app/login/page";
import RegisterPage from "@/app/register/page";

const replaceMock = vi.fn();
const refreshUserMock = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: replaceMock, push: vi.fn() }),
}));

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: null,
    loading: false,
    refreshUser: refreshUserMock,
    logout: vi.fn(),
  }),
}));

describe("LoginPage & RegisterPage Interactive Platform Showcase", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_auth_showcase; path=/";
    replaceMock.mockReset();
    refreshUserMock.mockReset();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders interactive 4-pillar capability tabs and 5 workspaces on LoginPage and handles 2FA sign-in", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ok: true }), { status: 200 }))
    );

    render(<LoginPage />);

    const showcase = screen.getByTestId("auth-platform-showcase");
    expect(showcase).toHaveTextContent("MULTI-DOMAIN QUANT SUITE");
    expect(screen.getByTestId("auth-workspaces-strip")).toHaveTextContent("Options Trading");
    expect(screen.getByTestId("auth-workspaces-strip")).toHaveTextContent("AI/ML Research Lab");

    // Default tab is Options Day Trading showing tastytrade, Tradier, and IBKR
    expect(screen.getByTestId("auth-pillar-panel-options")).toHaveTextContent("tastytrade");
    expect(screen.getByTestId("auth-pillar-panel-options")).toHaveTextContent("Tradier");
    expect(screen.getByTestId("auth-pillar-panel-options")).toHaveTextContent(
      "Interactive Brokers"
    );

    // Switch through Crypto & Equities, AI Studio & MLOps, and Security & Ledger tabs
    await user.click(screen.getByTestId("auth-pillar-tab-scalping"));
    expect(screen.getByTestId("auth-pillar-panel-scalping")).toHaveTextContent(
      "Coinbase Advanced Trade"
    );
    expect(screen.getByTestId("auth-pillar-panel-scalping")).toHaveTextContent("Alpaca Markets");

    await user.click(screen.getByTestId("auth-pillar-tab-mlops"));
    expect(screen.getByTestId("auth-pillar-panel-mlops")).toHaveTextContent(
      "Champion vs. Challenger"
    );

    await user.click(screen.getByTestId("auth-pillar-tab-security"));
    expect(screen.getByTestId("auth-pillar-panel-security")).toHaveTextContent(
      "AES-256-GCM KeyRing"
    );

    // Expand TOTP / recovery code field and sign in
    await user.click(screen.getByRole("button", { name: /Have 2FA enabled\?/i }));
    await user.type(screen.getByLabelText("Email Address"), "trader@example.com");
    await user.type(screen.getByLabelText("Password"), "Correct-Horse-Battery-9");
    await user.type(
      screen.getByLabelText(/6-Digit Authenticator Code or Recovery Code/i),
      "123456"
    );
    await user.click(screen.getByRole("button", { name: /^Sign In$/i }));

    await waitFor(() => {
      expect(refreshUserMock).toHaveBeenCalledTimes(1);
      expect(replaceMock).toHaveBeenCalledWith("/dashboard");
    });
  });

  it("renders 4-stage onboarding roadmap on RegisterPage and enforces risk acknowledgement before registering", async () => {
    const user = userEvent.setup();
    const fetchSpy = vi.fn(
      async () =>
        new Response(
          JSON.stringify({ message: "Verification token dispatched to trader@example.com." }),
          { status: 202 }
        )
    );
    vi.stubGlobal("fetch", fetchSpy);

    render(<RegisterPage />);

    expect(screen.getByTestId("auth-onboarding-roadmap")).toHaveTextContent(
      "STEP 01 — Verify Email & Enable TOTP 2FA"
    );
    expect(screen.getByTestId("auth-onboarding-roadmap")).toHaveTextContent(
      "STEP 04 — Pass 8-Gate Readiness Before Any Live Order"
    );
    expect(screen.getByTestId("register-included-environments")).toHaveTextContent(
      "Isolated Options Paper Ledger"
    );

    await user.type(screen.getByLabelText("Email Address"), "trader@example.com");
    await user.type(
      screen.getByLabelText(/Password \(minimum 12 characters\)/i),
      "Correct-Horse-Battery-9"
    );

    // Submitting without checking risk acknowledgement blocks network call
    await user.click(screen.getByRole("button", { name: /Create Account/i }));
    expect(
      screen.getByText(/Please acknowledge the non-custodial trading risk disclosure/i)
    ).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();

    // Check disclosure and submit
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /Create Account/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Verification token dispatched to trader@example.com\./i)
      ).toBeInTheDocument();
    });
  });
});
