import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AIProviderSettingsPage from "@/app/dashboard/ai-providers/page";

describe("AIProviderSettingsPage non-custodial key vault & spend governance", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_ai_prov; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("saves write-only OpenAI key (immediately scrubbing input), tests connection, updates fallback & budgets, and deletes credential", async () => {
    const user = userEvent.setup();

    let openaiConfigured = false;
    let openaiStatus = "not_configured";
    let openaiHint: string | null = null;
    let openaiModels: Array<{
      id: string;
      display_name: string;
      provider: "openai";
      supports_structured_outputs: boolean;
      supports_temperature: boolean;
      context_window: number;
      input_cost_per_1m_usd: string;
      output_cost_per_1m_usd: string;
    }> = [];
    let savedSettingsPayload: Record<string, unknown> | null = null;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();

      if (url.endsWith("/api/ai/providers") && method === "GET") {
        return new Response(
          JSON.stringify({
            providers: [
              {
                provider: "openai",
                display_name: "OpenAI",
                configured: openaiConfigured,
                credential_id: openaiConfigured ? "cred-oai-1" : null,
                status: openaiStatus,
                key_hint: openaiHint,
                selected_model: openaiModels[0]?.id || null,
                available_models: openaiModels,
                last_tested_at: openaiStatus === "connected" ? "2026-12-22T18:00:00Z" : null,
                updated_at: openaiConfigured ? "2026-12-22T18:00:00Z" : null,
                last_error: null,
              },
              {
                provider: "gemini",
                display_name: "Google Gemini",
                configured: false,
                credential_id: null,
                status: "not_configured",
                key_hint: null,
                selected_model: null,
                available_models: [],
                last_tested_at: null,
                updated_at: null,
                last_error: null,
              },
            ],
            settings: {
              default_provider: "openai",
              default_model: openaiModels[0]?.id || null,
              fallback_enabled: Boolean(savedSettingsPayload?.fallback_enabled),
              fallback_provider: (savedSettingsPayload?.fallback_provider as string) || null,
              fallback_model: null,
              temperature: "0.20",
              max_output_tokens: 2048,
              request_timeout_seconds: 30,
              max_requests_per_minute: 20,
              daily_budget_usd: (savedSettingsPayload?.daily_budget_usd as string) || "5.00",
              monthly_budget_usd: (savedSettingsPayload?.monthly_budget_usd as string) || "50.00",
              default_analysis_frequency_seconds: 300,
              updated_at: "2026-12-22T18:00:00Z",
            },
            spend: {
              daily_spent_usd: "0.012500",
              monthly_spent_usd: "0.420000",
              daily_budget_remaining_usd: "4.987500",
              monthly_budget_remaining_usd: "49.580000",
              daily_requests: 3,
              monthly_requests: 41,
              daily_tokens: 4200,
              monthly_tokens: 89000,
            },
          }),
          { status: 200 }
        );
      }

      if (url.includes("/api/ai/providers/usage") && method === "GET") {
        return new Response(
          JSON.stringify({
            spend: {
              daily_spent_usd: "0.012500",
              monthly_spent_usd: "0.420000",
              daily_budget_remaining_usd: "4.987500",
              monthly_budget_remaining_usd: "49.580000",
              daily_requests: 3,
              monthly_requests: 41,
              daily_tokens: 4200,
              monthly_tokens: 89000,
            },
            items: [],
          }),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/ai/providers/credentials") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}"));
        expect(body.provider).toBe("openai");
        expect(body.api_key).toBe("sk-test-secret-9f2a");
        openaiConfigured = true;
        openaiStatus = "pending_validation";
        openaiHint = "••••9f2a";
        return new Response(
          JSON.stringify({
            provider: "openai",
            display_name: "OpenAI",
            configured: true,
            credential_id: "cred-oai-1",
            status: openaiStatus,
            key_hint: openaiHint,
            selected_model: null,
            available_models: [],
            last_tested_at: null,
            updated_at: "2026-12-22T18:00:00Z",
            last_error: null,
          }),
          { status: 201 }
        );
      }

      if (url.endsWith("/api/ai/providers/openai/test") && method === "POST") {
        openaiStatus = "connected";
        openaiModels = [
          {
            id: "gpt-4.1-mini",
            display_name: "gpt-4.1-mini",
            provider: "openai",
            supports_structured_outputs: true,
            supports_temperature: true,
            context_window: 1047576,
            input_cost_per_1m_usd: "0.40",
            output_cost_per_1m_usd: "1.60",
          },
        ];
        return new Response(
          JSON.stringify({
            ok: true,
            provider: "openai",
            latency_ms: 142,
            discovered_models: openaiModels,
            default_recommended_model: "gpt-4.1-mini",
            error_code: null,
            message: "Connected to OpenAI (1 compatible models discovered).",
          }),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/ai/providers/settings") && method === "PUT") {
        savedSettingsPayload = JSON.parse(String(init?.body || "{}"));
        return new Response(JSON.stringify({ ...savedSettingsPayload }), { status: 200 });
      }

      if (url.endsWith("/api/ai/providers/credentials/cred-oai-1") && method === "DELETE") {
        openaiConfigured = false;
        openaiStatus = "not_configured";
        openaiHint = null;
        openaiModels = [];
        return new Response(JSON.stringify({ deleted: true, provider: "openai" }), {
          status: 200,
        });
      }

      throw new Error(`Unexpected fetch: ${method} ${url}`);
    });

    vi.stubGlobal("fetch", fetchMock);

    render(<AIProviderSettingsPage />);

    await waitFor(() => {
      expect(screen.getByTestId("provider-card-openai")).toBeInTheDocument();
      expect(screen.getByTestId("provider-card-gemini")).toBeInTheDocument();
    });

    // Enter write-only OpenAI key & save
    const oaiInput = screen.getByLabelText(/Enter OpenAI API Key/i) as HTMLInputElement;
    await user.type(oaiInput, "sk-test-secret-9f2a");
    await user.click(screen.getByTestId("save-key-openai"));

    // Verify input is immediately scrubbed to empty string and masked hint renders
    await waitFor(() => {
      expect(screen.getByTestId("key-hint-openai")).toHaveTextContent("••••9f2a");
    });
    const rotatedInput = screen.getByLabelText(/Replace \/ Rotate OpenAI API Key/i) as HTMLInputElement;
    expect(rotatedInput.value).toBe("");

    // Test connection -> discovers gpt-4.1-mini
    await user.click(screen.getByTestId("test-conn-openai"));
    await waitFor(() => {
      expect(screen.getByText(/Connected to OpenAI/i)).toBeInTheDocument();
      expect(screen.getAllByText(/gpt-4\.1-mini/i).length).toBeGreaterThan(0);
    });

    // Enable explicit fallback & update daily spending cap
    await user.click(screen.getByLabelText(/Enable Explicit Fallback Provider/i));
    const dailyInput = screen.getByLabelText(/Daily AI Spending Limit/i);
    await user.clear(dailyInput);
    await user.type(dailyInput, "12.50");
    await user.click(screen.getByRole("button", { name: /Save Model & Budget Settings/i }));

    await waitFor(() => {
      expect(savedSettingsPayload?.fallback_enabled).toBe(true);
      expect(savedSettingsPayload?.fallback_provider).toBe("gemini");
      expect(savedSettingsPayload?.daily_budget_usd).toBe("12.50");
    });

    // Delete credential via confirmation dialog
    await user.click(screen.getByTestId("delete-key-openai"));
    await user.click(screen.getByRole("button", { name: /Crypto-Shred & Delete/i }));

    await waitFor(() => {
      expect(screen.getByTestId("key-hint-openai")).toHaveTextContent("—");
    });
  });
});
