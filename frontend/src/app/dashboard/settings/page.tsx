"use client";

import {
  CheckCircle2,
  KeyRound,
  Laptop,
  Lock,
  RefreshCw,
  ShieldCheck,
  Trash2,
  UserCog,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  BalancesResponse,
  ConnectExchangeResponse,
  ExchangeAccount,
  MfaSetupResponse,
  SessionInfo,
} from "@/lib/types";
import { fmtDateTime, fmtPct } from "@/lib/utils";

export default function SettingsPage() {
  const { user, refreshUser, logout } = useAuth();

  // Exchange accounts
  const [accounts, setAccounts] = useState<ExchangeAccount[]>([]);
  const [balancesByAcct, setBalancesByAcct] = useState<Record<string, BalancesResponse>>({});
  const [env, setEnv] = useState<"production" | "sandbox">("production");
  const [label, setLabel] = useState("coinbase-primary");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");

  // Profile & notifications
  const [displayName, setDisplayName] = useState(user?.display_name ?? "");
  const [notifyKillSwitch, setNotifyKillSwitch] = useState(true);
  const [notifyDailyLoss, setNotifyDailyLoss] = useState(true);
  const [notifyBotHalt, setNotifyBotHalt] = useState(true);

  // Password & MFA
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [mfaSetup, setMfaSetup] = useState<MfaSetupResponse | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [mfaDisablePassword, setMfaDisablePassword] = useState("");
  const [mfaDisableCode, setMfaDisableCode] = useState("");

  // Active sessions
  const [sessions, setSessions] = useState<SessionInfo[]>([]);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!user) return;
    setDisplayName(user.display_name ?? "");
    const prefs = user.preferences ?? {};
    setNotifyKillSwitch(prefs.alert_on_kill_switch !== false);
    setNotifyDailyLoss(prefs.alert_on_daily_loss !== false);
    setNotifyBotHalt(prefs.alert_on_bot_halt !== false);
  }, [user]);

  const loadSettingsData = useCallback(async () => {
    try {
      const sess = await apiFetch<SessionInfo[]>("/api/users/me/sessions");
      setSessions(sess);
    } catch {
      // ignore
    }
    try {
      const accts = await apiFetch<ExchangeAccount[]>("/api/exchanges");
      setAccounts(accts);
    } catch {
      setAccounts([]);
    }
  }, []);

  useEffect(() => {
    void loadSettingsData();
  }, [loadSettingsData]);

  const handleConnectExchange = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);
    const keyToSubmit = apiKey.trim();
    const secretToSubmit = apiSecret;
    // Clear sensitive inputs from component memory immediately upon submit
    setApiKey("");
    setApiSecret("");
    try {
      const res = await apiFetch<ConnectExchangeResponse>("/api/exchanges/connect", {
        method: "POST",
        body: JSON.stringify({
          exchange: "coinbase",
          environment: env,
          label: label.trim(),
          api_key: keyToSubmit,
          api_secret: secretToSubmit,
        }),
      });
      const warnSuffix = res.warnings.length > 0 ? ` (${res.warnings.join("; ")})` : "";
      setNotice(
        `Connected Coinbase account "${res.account.label}" (${res.account.key_hint ?? "encrypted"})${warnSuffix}.`
      );
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to connect Coinbase key.");
    } finally {
      setBusy(false);
    }
  };

  const handleFetchBalances = async (accountId: string) => {
    setError(null);
    setBusy(true);
    try {
      const bal = await apiFetch<BalancesResponse>(`/api/exchanges/${accountId}/balances`);
      setBalancesByAcct((prev) => ({ ...prev, [accountId]: bal }));
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to read exchange balances.");
    } finally {
      setBusy(false);
    }
  };

  const handleRevalidate = async (accountId: string) => {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<ConnectExchangeResponse>(
        `/api/exchanges/${accountId}/validate`,
        { method: "POST" }
      );
      setNotice(`Re-validated "${res.account.label}" — status: ${res.account.status}.`);
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Key validation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleDisconnect = async (accountId: string) => {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string; next_step?: string }>(
        `/api/exchanges/${accountId}`,
        { method: "DELETE" }
      );
      setNotice(`${res.message}. ${res.next_step ?? ""}`);
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to disconnect account.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      await apiFetch("/api/users/me", {
        method: "PATCH",
        body: JSON.stringify({
          display_name: displayName.trim() || null,
          preferences: {
            alert_on_kill_switch: notifyKillSwitch,
            alert_on_daily_loss: notifyDailyLoss,
            alert_on_bot_halt: notifyBotHalt,
          },
        }),
      });
      await refreshUser();
      setNotice("Profile and risk notification preferences saved.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update profile.");
    } finally {
      setBusy(false);
    }
  };

  const handleResendVerification = async () => {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/auth/resend-verification", {
        method: "POST",
      });
      setNotice(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Could not resend verification.");
    } finally {
      setBusy(false);
    }
  };

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/users/me/password", {
        method: "POST",
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
      setCurrentPassword("");
      setNewPassword("");
      setNotice(res.message);
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Password change failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleMfaSetup = async () => {
    setError(null);
    setBusy(true);
    try {
      const res = await apiFetch<MfaSetupResponse>("/api/auth/mfa/setup", { method: "POST" });
      setMfaSetup(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "MFA setup failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleMfaEnable = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/auth/mfa/enable", {
        method: "POST",
        body: JSON.stringify({ code: mfaCode.trim() }),
      });
      setMfaSetup(null);
      setMfaCode("");
      await refreshUser();
      setNotice(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Invalid TOTP code.");
    } finally {
      setBusy(false);
    }
  };

  const handleMfaDisable = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/auth/mfa/disable", {
        method: "POST",
        body: JSON.stringify({
          password: mfaDisablePassword,
          code: mfaDisableCode.trim(),
        }),
      });
      setMfaDisablePassword("");
      setMfaDisableCode("");
      await refreshUser();
      setNotice(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to disable MFA.");
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeSession = async (sessionId: string) => {
    setError(null);
    setBusy(true);
    try {
      await apiFetch(`/api/users/me/sessions/${sessionId}`, { method: "DELETE" });
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to revoke session.");
    } finally {
      setBusy(false);
    }
  };

  const handleLogoutAll = async () => {
    setBusy(true);
    try {
      await apiFetch("/api/auth/logout-all", { method: "POST" });
      await logout();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold tracking-tight text-white">
          Exchange Credentials, Account &amp; Security Settings
        </h1>
        <p className="text-xs text-slate-400">
          Connect restricted non-custodial Coinbase Advanced Trade API keys, configure TOTP 2FA,
          and manage active sessions.
        </p>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      {/* Coinbase API Connection */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-sky-400" />
            Coinbase Advanced Trade API Connection (Non-Custodial)
          </CardTitle>
          <Badge variant="emerald">AES-256-GCM Envelope Encrypted</Badge>
        </CardHeader>
        <CardContent className="space-y-5 text-xs">
          <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-3.5 leading-relaxed text-amber-100">
            <div className="mb-1 flex items-center gap-1.5 font-semibold text-amber-200">
              <ShieldCheck className="h-4 w-4 text-amber-400" />
              Mandatory Least-Privilege API Key Policy
            </div>
            Grant <strong>View</strong> and <strong>Trade</strong> permissions only. Keep{" "}
            <strong>Transfer / Withdrawal permissions DISABLED</strong> — Scalper inspects Coinbase{" "}
            <code className="font-mono">key_permissions</code> and automatically rejects any key
            with <code className="font-mono">can_transfer == true</code>. Never enter wallet seed
            phrases. API secrets are write-only, encrypted server-side, and never returned to the
            browser.
          </div>

          <form onSubmit={handleConnectExchange} className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-3">
              <div className="space-y-1.5">
                <label htmlFor="cb-label" className="text-xs font-medium text-slate-300">
                  Account Label
                </label>
                <Input
                  id="cb-label"
                  required
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="coinbase-primary"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="cb-env" className="text-xs font-medium text-slate-300">
                  Coinbase Environment
                </label>
                <Select
                  id="cb-env"
                  value={env}
                  onChange={(e) => setEnv(e.target.value as "production" | "sandbox")}
                >
                  <option value="production">Production (api.coinbase.com)</option>
                  <option value="sandbox">Static Sandbox (api-sandbox.coinbase.com)</option>
                </Select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="cb-key" className="text-xs font-medium text-slate-300">
                  CDP API Key Name
                </label>
                <Input
                  id="cb-key"
                  required
                  autoComplete="off"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="organizations/.../apiKeys/..."
                  className="font-mono text-xs"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="cb-secret" className="text-xs font-medium text-slate-300">
                CDP ECDSA Private Key (PEM — write-only, cleared immediately after submit)
              </label>
              <textarea
                id="cb-secret"
                required
                rows={4}
                value={apiSecret}
                onChange={(e) => setApiSecret(e.target.value)}
                placeholder="-----BEGIN EC PRIVATE KEY-----&#10;...&#10;-----END EC PRIVATE KEY-----"
                className="w-full rounded-lg border border-border bg-elevated p-3 font-mono text-xs text-slate-100 placeholder:text-slate-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
              />
            </div>

            <Button type="submit" disabled={busy}>
              Validate Permissions &amp; Encrypt Credentials
            </Button>
          </form>

          {/* Connected Accounts List */}
          <div className="space-y-3 border-t border-border pt-4">
            <div className="font-semibold text-slate-200">
              Connected Exchange Accounts ({accounts.length})
            </div>
            {accounts.length === 0 ? (
              <p className="text-slate-400">No exchange API keys connected.</p>
            ) : (
              accounts.map((a) => {
                const bal = balancesByAcct[a.id];
                return (
                  <div
                    key={a.id}
                    className="space-y-3 rounded-lg border border-border bg-elevated/60 p-4"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-white">{a.label}</span>
                          <Badge variant={a.status === "active" ? "emerald" : "rose"}>
                            {a.status}
                          </Badge>
                          <Badge variant="sky">{a.environment}</Badge>
                          {a.key_hint && (
                            <span className="font-mono text-slate-400">Key …{a.key_hint}</span>
                          )}
                        </div>
                        <div className="flex flex-wrap gap-3 font-mono text-[11px] text-slate-400">
                          <span>View: {a.can_view ? "YES" : "NO"}</span>
                          <span>Trade: {a.can_trade ? "YES" : "NO"}</span>
                          <span className="text-emerald-300">
                            Withdraw/Transfer: {a.transfer_enabled ? "ENABLED (BLOCKED)" : "DISABLED"}
                          </span>
                          {a.fee_tier && (
                            <span>
                              Fees: maker {fmtPct(a.fee_tier.maker_rate, 2, true)} / taker{" "}
                              {fmtPct(a.fee_tier.taker_rate, 2, true)}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {a.status === "active" && (
                          <>
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={busy}
                              onClick={() => void handleFetchBalances(a.id)}
                            >
                              Read Live Balances
                            </Button>
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={busy}
                              onClick={() => void handleRevalidate(a.id)}
                            >
                              <RefreshCw className="h-3.5 w-3.5" />
                              Re-validate
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={busy}
                              onClick={() => void handleDisconnect(a.id)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              Disconnect Key
                            </Button>
                          </>
                        )}
                      </div>
                    </div>

                    {bal && (
                      <div className="grid gap-2 border-t border-border pt-3 font-mono sm:grid-cols-3">
                        {bal.balances.map((b) => (
                          <div
                            key={b.asset}
                            className="rounded border border-border bg-surface px-3 py-2"
                          >
                            <div className="text-[11px] text-slate-400">{b.asset} (Exchange)</div>
                            <div className="font-semibold text-white">Total: {b.total}</div>
                            <div className="text-[11px] text-slate-400">
                              Avail: {b.available} · Hold: {b.hold}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </CardContent>
      </Card>

      {/* Account Profile & Security Grid */}
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Profile & Notifications */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <UserCog className="h-4 w-4 text-sky-400" />
              Account &amp; Notification Preferences
            </CardTitle>
            {user?.email_verified ? (
              <Badge variant="emerald">
                <CheckCircle2 className="h-3 w-3" />
                Verified
              </Badge>
            ) : (
              <Button size="sm" variant="secondary" onClick={() => void handleResendVerification()}>
                Resend Verification
              </Button>
            )}
          </CardHeader>
          <CardContent>
            <form onSubmit={handleSaveProfile} className="space-y-4 text-xs">
              <div className="space-y-1.5">
                <label htmlFor="prof-email" className="font-medium text-slate-300">
                  Email
                </label>
                <Input id="prof-email" value={user?.email ?? ""} disabled />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="prof-name" className="font-medium text-slate-300">
                  Display Name
                </label>
                <Input
                  id="prof-name"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                />
              </div>

              <div className="space-y-2 rounded-lg border border-border bg-elevated/50 p-3">
                <div className="font-semibold text-slate-200">Risk &amp; Execution Alerts</div>
                <label className="flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={notifyKillSwitch}
                    onChange={(e) => setNotifyKillSwitch(e.target.checked)}
                  />
                  <span>Alert when emergency kill switch activates</span>
                </label>
                <label className="flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={notifyDailyLoss}
                    onChange={(e) => setNotifyDailyLoss(e.target.checked)}
                  />
                  <span>Alert when daily loss or max drawdown circuit breaker trips</span>
                </label>
                <label className="flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={notifyBotHalt}
                    onChange={(e) => setNotifyBotHalt(e.target.checked)}
                  />
                  <span>Alert on exchange reconciliation drift / bot halt</span>
                </label>
              </div>

              <Button type="submit" disabled={busy}>
                Save Preferences
              </Button>
            </form>
          </CardContent>
        </Card>

        {/* TOTP MFA & Password */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Lock className="h-4 w-4 text-sky-400" />
              Two-Factor Authentication (TOTP) &amp; Password
            </CardTitle>
            <Badge variant={user?.mfa_enabled ? "emerald" : "amber"}>
              {user?.mfa_enabled ? "2FA Enabled" : "2FA Not Enabled"}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-5 text-xs">
            {!user?.mfa_enabled ? (
              <div className="space-y-3 rounded-lg border border-border bg-elevated/50 p-3.5">
                <div className="font-semibold text-slate-200">Authenticator App (TOTP)</div>
                {!mfaSetup ? (
                  <Button size="sm" variant="secondary" disabled={busy} onClick={handleMfaSetup}>
                    Generate TOTP Secret
                  </Button>
                ) : (
                  <form onSubmit={handleMfaEnable} className="space-y-3">
                    <div>
                      <div className="text-slate-400">Base32 Secret:</div>
                      <code className="block break-all rounded bg-surface p-2 font-mono text-sky-300">
                        {mfaSetup.secret}
                      </code>
                    </div>
                    <div className="space-y-1">
                      <label htmlFor="mfa-enable-code" className="text-slate-300">
                        6-Digit Verification Code
                      </label>
                      <Input
                        id="mfa-enable-code"
                        required
                        pattern="\d{6}"
                        maxLength={6}
                        value={mfaCode}
                        onChange={(e) => setMfaCode(e.target.value)}
                        placeholder="123456"
                        className="font-mono"
                      />
                    </div>
                    <Button type="submit" size="sm" disabled={busy}>
                      Confirm &amp; Enable 2FA
                    </Button>
                  </form>
                )}
              </div>
            ) : (
              <form
                onSubmit={handleMfaDisable}
                className="space-y-3 rounded-lg border border-border bg-elevated/50 p-3.5"
              >
                <div className="font-semibold text-slate-200">Disable TOTP 2FA</div>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    type="password"
                    required
                    placeholder="Current password"
                    value={mfaDisablePassword}
                    onChange={(e) => setMfaDisablePassword(e.target.value)}
                  />
                  <Input
                    required
                    pattern="\d{6}"
                    maxLength={6}
                    placeholder="6-digit TOTP"
                    value={mfaDisableCode}
                    onChange={(e) => setMfaDisableCode(e.target.value)}
                    className="font-mono"
                  />
                </div>
                <Button type="submit" size="sm" variant="danger" disabled={busy}>
                  Disable 2FA
                </Button>
              </form>
            )}

            <form onSubmit={handleChangePassword} className="space-y-3 border-t border-border pt-4">
              <div className="font-semibold text-slate-200">Change Password</div>
              <Input
                type="password"
                required
                placeholder="Current password"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
              />
              <Input
                type="password"
                minLength={12}
                required
                placeholder="New password (minimum 12 chars)"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
              />
              <Button type="submit" size="sm" variant="secondary" disabled={busy}>
                Rotate Password
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>

      {/* Active Sessions */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Laptop className="h-4 w-4 text-sky-400" />
            Active Cookie Sessions ({sessions.length})
          </CardTitle>
          <Button size="sm" variant="danger" disabled={busy} onClick={() => void handleLogoutAll()}>
            Sign Out All Devices
          </Button>
        </CardHeader>
        <CardContent>
          {sessions.length === 0 ? (
            <p className="text-xs text-slate-400">No active sessions listed.</p>
          ) : (
            <div className="space-y-2 text-xs">
              {sessions.map((s) => (
                <div
                  key={s.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-elevated/50 px-3.5 py-2.5"
                >
                  <div className="space-y-0.5 font-mono">
                    <div className="flex items-center gap-2 text-slate-200">
                      <span>{s.ip_address ?? "local"}</span>
                      {s.current && <Badge variant="emerald">Current Session</Badge>}
                    </div>
                    <div className="text-[11px] text-slate-400">
                      {s.user_agent ?? "Browser"} · Created {fmtDateTime(s.created_at)}
                    </div>
                  </div>
                  {!s.current && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void handleRevokeSession(s.id)}
                    >
                      Revoke
                    </Button>
                  )}
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
