import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  __resetAuthRefreshStateForTests,
  ApiClientError,
  apiFetch,
  readCsrfCookie,
  SESSION_EXPIRED_EVENT,
  streamUrl,
} from "@/lib/api";
import {
  fmtBps,
  fmtBtc,
  fmtPct,
  fmtSignedUsd,
  fmtUsd,
  pnlColorClass,
} from "@/lib/utils";

describe("apiFetch cookie + CSRF security invariants", () => {
  beforeEach(() => {
    __resetAuthRefreshStateForTests();
    document.cookie = "sc_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("bootstraps sc_csrf when missing and injects X-CSRF-Token on mutating requests without touching Web Storage", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/auth/csrf")) {
        document.cookie = "sc_csrf=test_csrf_token_123; path=/";
        return new Response(JSON.stringify({ message: "ok" }), { status: 200 });
      }
      const headers = new Headers(init?.headers);
      expect(init?.credentials).toBe("include");
      expect(headers.get("X-CSRF-Token")).toBe("test_csrf_token_123");
      expect(headers.get("Content-Type")).toBe("application/json");
      return new Response(JSON.stringify({ id: "bot-1" }), { status: 201 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const res = await apiFetch<{ id: string }>("/api/bots", {
      method: "POST",
      body: JSON.stringify({ name: "BTC Paper" }),
    });

    expect(res.id).toBe("bot-1");
    expect(readCsrfCookie()).toBe("test_csrf_token_123");
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("transparently refreshes once on 401 and retries the original request", async () => {
    document.cookie = "sc_csrf=csrf_abc; path=/";
    let meCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/users/me")) {
        meCalls += 1;
        if (meCalls === 1) {
          return new Response(
            JSON.stringify({ error: { code: "unauthorized", message: "Expired" } }),
            { status: 401 }
          );
        }
        return new Response(JSON.stringify({ id: "u-1", email: "a@b.com" }), {
          status: 200,
        });
      }
      if (url.endsWith("/api/auth/refresh")) {
        return new Response(JSON.stringify({ user: { id: "u-1" } }), { status: 200 });
      }
      throw new Error(`Unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = await apiFetch<{ id: string; email: string }>("/api/users/me");
    expect(user.email).toBe("a@b.com");
    expect(meCalls).toBe(2);
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("parses structured backend ApiError payloads", async () => {
    document.cookie = "sc_csrf=csrf_abc; path=/";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(
          JSON.stringify({
            error: {
              code: "live_trading_disabled",
              message: "Live trading is disabled by default.",
            },
          }),
          { status: 403 }
        );
      })
    );

    await expect(
      apiFetch("/api/bots/123/confirm-live", {
        method: "POST",
        body: JSON.stringify({}),
      })
    ).rejects.toMatchObject({
      name: "ApiClientError",
      status: 403,
      code: "live_trading_disabled",
      message: "Live trading is disabled by default.",
    } satisfies Partial<ApiClientError>);
  });

  it("builds SSE stream URLs and formats fixed-point decimals accurately", () => {
    expect(streamUrl({ symbol: "BTC/USD", interval_ms: "1000" })).toBe(
      "/api/stream?symbol=BTC%2FUSD&interval_ms=1000"
    );
    expect(fmtUsd("104250.5")).toBe("$104,250.50");
    expect(fmtSignedUsd("-42.125", 2)).toBe("-$42.13");
    expect(fmtSignedUsd("18.40", 2)).toBe("+$18.40");
    expect(fmtBtc("0.01542")).toBe("0.01542 BTC");
    expect(fmtPct("0.625", 1, true)).toBe("62.5%");
    expect(fmtBps("1.85")).toBe("1.85 bps");
    expect(pnlColorClass("12.00")).toBe("text-emerald-400");
    expect(pnlColorClass("-0.01")).toBe("text-rose-400");
    expect(pnlColorClass("0")).toBe("text-slate-300");
  });

  it("deduplicates concurrent 401 refreshes and emits SESSION_EXPIRED_EVENT when refresh fails", async () => {
    document.cookie = "sc_csrf=csrf_abc; path=/";
    let refreshCalls = 0;
    let firstWave = true;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/api/auth/refresh")) {
          refreshCalls += 1;
          firstWave = false;
          return new Response(JSON.stringify({ user: { id: "u-1" } }), { status: 200 });
        }
        if (firstWave) {
          return new Response(JSON.stringify({ error: { code: "unauthenticated" } }), {
            status: 401,
          });
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      })
    );

    const [a, b, c] = await Promise.all([
      apiFetch<{ ok: boolean }>("/api/bots"),
      apiFetch<{ ok: boolean }>("/api/trades"),
      apiFetch<{ ok: boolean }>("/api/risk/status"),
    ]);
    expect(a.ok && b.ok && c.ok).toBe(true);
    expect(refreshCalls).toBe(1);

    // Now test terminal 401 refresh failure dispatches SESSION_EXPIRED_EVENT
    __resetAuthRefreshStateForTests();
    let expiredFired = 0;
    const listener = () => {
      expiredFired += 1;
    };
    window.addEventListener(SESSION_EXPIRED_EVENT, listener);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: { code: "session_invalid" } }), { status: 401 }))
    );
    try {
      await expect(apiFetch("/api/users/me")).rejects.toMatchObject({ status: 401 });
      expect(expiredFired).toBe(1);
    } finally {
      window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
    }
  });
});
