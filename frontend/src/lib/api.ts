/**
 * Cookie-authenticated API client with automatic double-submit CSRF protection and
 * transparent 401 access-cookie refresh.
 *
 * Security invariants:
 * - Zero tokens or exchange API credentials are ever stored in localStorage or sessionStorage.
 * - All session tokens live in HttpOnly cookies managed by the backend.
 */

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

export class ApiClientError extends Error {
  status: number;
  code: string;
  extra?: Record<string, unknown>;

  constructor(
    status: number,
    code: string,
    message: string,
    extra?: Record<string, unknown>
  ) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

export function readCsrfCookie(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(/(?:^|;\s*)sc_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

export async function ensureCsrfToken(): Promise<string | null> {
  const existing = readCsrfCookie();
  if (existing) return existing;
  await fetch(`${API_BASE}/api/auth/csrf`, {
    method: "GET",
    credentials: "include",
  });
  return readCsrfCookie();
}

let refreshInFlight: Promise<boolean> | null = null;

async function tryRefreshSession(): Promise<boolean> {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    try {
      const csrf = await ensureCsrfToken();
      const headers: Record<string, string> = {};
      if (csrf) headers["X-CSRF-Token"] = csrf;
      const res = await fetch(`${API_BASE}/api/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers,
      });
      return res.ok;
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
  allowRefresh = true
): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const isMutating = method === "POST" || method === "PATCH" || method === "PUT" || method === "DELETE";

  const headers = new Headers(init.headers ?? {});
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (isMutating) {
    const csrf = await ensureCsrfToken();
    if (csrf) {
      headers.set("X-CSRF-Token", csrf);
    }
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    method,
    headers,
    credentials: "include",
  });

  if (
    res.status === 401 &&
    allowRefresh &&
    !path.startsWith("/api/auth/login") &&
    !path.startsWith("/api/auth/refresh") &&
    !path.startsWith("/api/auth/register")
  ) {
    const refreshed = await tryRefreshSession();
    if (refreshed) {
      return apiFetch<T>(path, init, false);
    }
  }

  if (!res.ok) {
    let code = "http_error";
    let message = `Request failed (${res.status})`;
    let extra: Record<string, unknown> | undefined;
    try {
      const payload = await res.json();
      const errObj = payload?.error ?? payload;
      if (typeof errObj?.code === "string") code = errObj.code;
      if (typeof errObj?.message === "string") message = errObj.message;
      else if (typeof payload?.detail === "string") message = payload.detail;
      else if (Array.isArray(payload?.detail)) {
        message = payload.detail
          .map((d: { msg?: string; loc?: unknown[] }) => d.msg ?? JSON.stringify(d))
          .join("; ");
      }
      if (errObj && typeof errObj === "object") extra = errObj;
    } catch {
      // non-JSON error body
    }
    throw new ApiClientError(res.status, code, message, extra);
  }

  if (res.status === 204) {
    return undefined as T;
  }
  return (await res.json()) as T;
}

export function streamUrl(params: Record<string, string | undefined> = {}): string {
  const usp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v) usp.set(k, v);
  }
  const qs = usp.toString();
  return `${API_BASE}/api/stream${qs ? `?${qs}` : ""}`;
}
