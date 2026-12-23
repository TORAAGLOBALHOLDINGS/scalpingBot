"use client";

import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Download,
  KeyRound,
  Laptop,
  LineChart,
  Lock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  UserCog,
} from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { QrCodeSvg } from "@/components/qr-code-svg";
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
  MfaEnableResponse,
  MfaSetupResponse,
  Mt5BridgeStatus,
  RiskProfile,
  SessionInfo,
  SupportedExchange,
} from "@/lib/types";
import { fmtDateTime, fmtPct, fmtSignedUsd, fmtUsd } from "@/lib/utils";

const DEFAULT_EXCHANGES: SupportedExchange[] = [
  {
    id: "coinbase",
    display_name: "Coinbase Advanced Trade",
    environments: ["production"],
    default_symbol: "BTC/USD",
    credential_fields: [
      {
        name: "api_key",
        label: "CDP API Key Name",
        help: "organizations/.../apiKeys/...",
        multiline: false,
      },
      {
        name: "api_secret",
        label: "CDP ECDSA Private Key",
        help: "PEM ECDSA or Ed25519 private key (write-only)",
        multiline: true,
      },
    ],
    setup_instructions: [
      "Sign in at portal.cdp.coinbase.com -> API keys -> Create API key.",
      "Enable VIEW and TRADE permissions only. Keep TRANSFER disabled.",
    ],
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
        help: "https://mt5-bridge:8443|50192834",
        multiline: false,
      },
      {
        name: "api_secret",
        label: "MT5 Bridge Bearer API Token",
        help: "High-entropy Bearer token (write-only)",
        multiline: false,
      },
    ],
    setup_instructions: [
      "Managed Container Flow (--profile mt5): open the browser MT5 Terminal UI (noVNC), log into your broker, enable Algo Trading, and click Link Active MT5 Session.",
      "External Host Flow: enter 'https://your-mt5-bridge-host|<mt5_account_login>' and your Bridge Bearer token.",
    ],
  },
];

export default function SettingsPage() {
  const { user, refreshUser, logout } = useAuth();

  // Exchange accounts & dynamic discovery
  const [supportedExchanges, setSupportedExchanges] =
    useState<SupportedExchange[]>(DEFAULT_EXCHANGES);
  const [exchangeId, setExchangeId] = useState("coinbase");
  const [accounts, setAccounts] = useState<ExchangeAccount[]>([]);
  const [balancesByAcct, setBalancesByAcct] = useState<Record<string, BalancesResponse>>({});
  const [env, setEnv] = useState<"production" | "sandbox">("production");
  const [label, setLabel] = useState("coinbase-primary");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [pendingDisconnect, setPendingDisconnect] = useState<ExchangeAccount | null>(null);
  const [mt5BridgeStatus, setMt5BridgeStatus] = useState<Mt5BridgeStatus | null>(null);
  const [mt5StatusBusy, setMt5StatusBusy] = useState(false);
  const [mt5LinkLabel, setMt5LinkLabel] = useState("mt5-gold-primary");
  const [mt5LinkEnv, setMt5LinkEnv] = useState<"sandbox" | "production">("sandbox");

  // Account-wide risk profile
  const [riskProfile, setRiskProfile] = useState<RiskProfile | null>(null);
  const [acctMaxDailyLoss, setAcctMaxDailyLoss] = useState("");
  const [acctMaxExposure, setAcctMaxExposure] = useState("");

  // Profile & notifications
  const [displayName, setDisplayName] = useState(user?.display_name ?? "");
  const [notifyKillSwitch, setNotifyKillSwitch] = useState(true);
  const [notifyDailyLoss, setNotifyDailyLoss] = useState(true);
  const [notifyBotHalt, setNotifyBotHalt] = useState(true);
  const [settingsSection, setSettingsSection] = useState<
    "all" | "exchange" | "risk" | "security" | "sessions"
  >("all");

  // Password & MFA
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [passwordTotpCode, setPasswordTotpCode] = useState("");
  const [mfaSetup, setMfaSetup] = useState<MfaSetupResponse | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [mfaDisablePassword, setMfaDisablePassword] = useState("");
  const [mfaDisableCode, setMfaDisableCode] = useState("");
  const [regenPassword, setRegenPassword] = useState("");
  const [regenTotpCode, setRegenTotpCode] = useState("");

  // GDPR Account Deletion Modal
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deletePassword, setDeletePassword] = useState("");
  const [deleteMfaCode, setDeleteMfaCode] = useState("");
  const [deleteConfirmPhrase, setDeleteConfirmPhrase] = useState("");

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
    try {
      const sup = await apiFetch<SupportedExchange[]>("/api/exchanges/supported");
      if (Array.isArray(sup) && sup.length > 0) {
        setSupportedExchanges(sup);
      }
    } catch {
      // keep default Coinbase spec fallback
    }
    try {
      const rp = await apiFetch<RiskProfile>("/api/users/me/risk-profile");
      setRiskProfile(rp);
      setAcctMaxDailyLoss(rp.max_daily_loss_quote ?? "");
      setAcctMaxExposure(rp.max_total_exposure_quote ?? "");
    } catch {
      // optional on unverified accounts or constrained mocks
    }
  }, []);

  useEffect(() => {
    void loadSettingsData();
  }, [loadSettingsData]);

  const loadMt5BridgeStatus = useCallback(async (showErrors = false) => {
    setMt5StatusBusy(true);
    try {
      const st = await apiFetch<Mt5BridgeStatus>("/api/exchanges/mt5-bridge/status");
      setMt5BridgeStatus(st);
      if (st.recommended_environment) {
        setMt5LinkEnv(st.recommended_environment);
      }
    } catch (err) {
      if (showErrors) {
        setError(
          err instanceof ApiClientError ? err.message : "Failed to inspect MT5 Bridge container."
        );
      }
    } finally {
      setMt5StatusBusy(false);
    }
  }, []);

  useEffect(() => {
    if (exchangeId === "mt5") {
      void loadMt5BridgeStatus(false);
    }
  }, [exchangeId, loadMt5BridgeStatus]);

  const handleLinkManagedMt5 = async () => {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<ConnectExchangeResponse>("/api/exchanges/mt5-bridge/link", {
        method: "POST",
        body: JSON.stringify({
          label: mt5LinkLabel.trim() || "mt5-gold-primary",
          environment: mt5LinkEnv,
          expected_account_login: mt5BridgeStatus?.account_login ?? undefined,
        }),
      });
      const warnSuffix = res.warnings.length > 0 ? ` (${res.warnings.join("; ")})` : "";
      setNotice(
        `Linked MT5 Terminal session "${res.account.label}" (Account …${res.account.key_hint ?? "encrypted"}) for Spot Gold & AI Trading${warnSuffix}.`
      );
      await loadSettingsData();
      await loadMt5BridgeStatus(false);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to link active MT5 Bridge container session."
      );
    } finally {
      setBusy(false);
    }
  };

  const activeExchangeSpec =
    supportedExchanges.find((ex) => ex.id === exchangeId) ?? DEFAULT_EXCHANGES[0];
  const keyField = activeExchangeSpec.credential_fields.find((f) => f.name === "api_key");
  const secretField = activeExchangeSpec.credential_fields.find((f) => f.name === "api_secret");
  const keyLabel =
    activeExchangeSpec.id === "coinbase" ? "CDP API Key Name" : (keyField?.label ?? "API Key");
  const secretLabel =
    activeExchangeSpec.id === "coinbase"
      ? "CDP ECDSA Private Key (PEM — write-only, cleared immediately after submit)"
      : `${secretField?.label ?? "API Secret"} (write-only)`;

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
          exchange: activeExchangeSpec.id,
          environment: env,
          label: label.trim(),
          api_key: keyToSubmit,
          api_secret: secretToSubmit,
        }),
      });
      const warnSuffix = res.warnings.length > 0 ? ` (${res.warnings.join("; ")})` : "";
      setNotice(
        `Connected ${activeExchangeSpec.display_name} account "${res.account.label}" (${res.account.key_hint ?? "encrypted"})${warnSuffix}.`
      );
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to connect exchange key.");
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

  const handleConfirmDisconnect = async () => {
    if (!pendingDisconnect) return;
    const accountId = pendingDisconnect.id;
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const res = await apiFetch<{ message: string; next_step?: string }>(
        `/api/exchanges/${accountId}`,
        { method: "DELETE" }
      );
      setPendingDisconnect(null);
      setNotice(`${res.message}. ${res.next_step ?? ""}`);
      await loadSettingsData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to disconnect account.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveRiskProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const updated = await apiFetch<RiskProfile>("/api/users/me/risk-profile", {
        method: "PUT",
        body: JSON.stringify({
          max_daily_loss_quote: acctMaxDailyLoss.trim() || null,
          max_total_exposure_quote: acctMaxExposure.trim() || null,
        }),
      });
      setRiskProfile(updated);
      setNotice("Account-wide cross-bot risk limits saved.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update risk profile.");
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
          ...(user?.mfa_enabled ? { totp_code: passwordTotpCode.trim() } : {}),
        }),
      });
      setCurrentPassword("");
      setNewPassword("");
      setPasswordTotpCode("");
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
    setRecoveryCodes([]);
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
      const res = await apiFetch<MfaEnableResponse>("/api/auth/mfa/enable", {
        method: "POST",
        body: JSON.stringify({ code: mfaCode.trim() }),
      });
      setMfaSetup(null);
      setMfaCode("");
      setRecoveryCodes(res.recovery_codes ?? []);
      await refreshUser();
      setNotice(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Invalid TOTP code.");
    } finally {
      setBusy(false);
    }
  };

  const handleRegenerateRecoveryCodes = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await apiFetch<MfaEnableResponse>("/api/auth/mfa/recovery-codes", {
        method: "POST",
        body: JSON.stringify({
          password: regenPassword,
          code: regenTotpCode.trim(),
        }),
      });
      setRegenPassword("");
      setRegenTotpCode("");
      setRecoveryCodes(res.recovery_codes ?? []);
      await refreshUser();
      setNotice(res.message);
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to regenerate recovery codes."
      );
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
      setRecoveryCodes([]);
      await refreshUser();
      setNotice(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to disable MFA.");
    } finally {
      setBusy(false);
    }
  };

  const handleExportMyData = async () => {
    setError(null);
    setBusy(true);
    try {
      const payload = await apiFetch<Record<string, unknown>>("/api/users/me/export");
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json;charset=utf-8;",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "scalper_account_export.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setNotice("Account archive exported (zero API secrets included).");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to export account archive.");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteAccount = async () => {
    setError(null);
    setBusy(true);
    try {
      await apiFetch("/api/users/me", {
        method: "DELETE",
        body: JSON.stringify({
          password: deletePassword,
          ...(user?.mfa_enabled ? { mfa_code: deleteMfaCode.trim() } : {}),
          confirm_phrase: deleteConfirmPhrase.trim(),
        }),
      });
      setShowDeleteModal(false);
      await logout();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Account deletion failed.");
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
          Connect restricted non-custodial exchange API keys, configure TOTP 2FA &amp; recovery
          codes, enforce account-wide risk caps, and manage active sessions.
        </p>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      {/* Unified Credential & Brokerage Vault Launchpad */}
      <div
        data-testid="settings-vault-directory"
        className="grid grid-cols-1 gap-3 md:grid-cols-3"
      >
        <div className="rounded-xl border border-sky-500/35 bg-sky-500/10 p-3.5 text-xs">
          <div className="flex items-center justify-between font-semibold text-sky-200">
            <span className="flex items-center gap-1.5">
              <KeyRound className="h-3.5 w-3.5 text-sky-400" />
              Spot, Equities &amp; Gold Venue Vault
            </span>
            <Badge variant="sky">Here</Badge>
          </div>
          <p className="mt-1 text-[11px] text-slate-300">
            Coinbase Advanced Trade, Alpaca U.S. Equities &amp; MetaTrader 5 (XAU/USD) HTTPS Bridge.
          </p>
        </div>

        <Link
          href="/dashboard/options/brokerage"
          className="group rounded-xl border border-violet-500/30 bg-violet-500/5 p-3.5 text-xs transition hover:border-violet-400/60 hover:bg-violet-500/10"
        >
          <div className="flex items-center justify-between font-semibold text-violet-200">
            <span className="flex items-center gap-1.5">
              <LineChart className="h-3.5 w-3.5 text-violet-400" />
              Options Brokerage Vault
            </span>
            <ArrowUpRight className="h-3.5 w-3.5 text-violet-300 transition group-hover:translate-x-0.5" />
          </div>
          <p className="mt-1 text-[11px] text-slate-400">
            Isolated tastytrade, Tradier &amp; Interactive Brokers OAuth/gateway credentials.
          </p>
        </Link>

        <Link
          href="/dashboard/ai-providers"
          className="group rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-3.5 text-xs transition hover:border-emerald-400/60 hover:bg-emerald-500/10"
        >
          <div className="flex items-center justify-between font-semibold text-emerald-200">
            <span className="flex items-center gap-1.5">
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
              AI Provider LLM Vault &amp; Budgets
            </span>
            <ArrowUpRight className="h-3.5 w-3.5 text-emerald-300 transition group-hover:translate-x-0.5" />
          </div>
          <p className="mt-1 text-[11px] text-slate-400">
            Encrypted OpenAI &amp; Google Gemini API keys, model discovery, and daily/monthly USD caps.
          </p>
        </Link>
      </div>

      {/* Section Filter Tabs */}
      <div
        role="tablist"
        aria-label="Settings sections"
        className="flex flex-wrap gap-1.5 border-b border-border pb-3"
      >
        {[
          { id: "all" as const, label: "All Sections" },
          { id: "exchange" as const, label: "Exchange & MT5 Vault" },
          { id: "risk" as const, label: "Cross-Bot Risk Caps" },
          { id: "security" as const, label: "Profile, 2FA & Password" },
          { id: "sessions" as const, label: "Sessions & Data Privacy" },
        ].map((tab) => {
          const active = settingsSection === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => setSettingsSection(tab.id)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                active
                  ? "border border-sky-500/40 bg-sky-500/20 text-sky-300"
                  : "bg-surface text-slate-400 hover:bg-elevated hover:text-slate-100"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Non-Custodial Exchange API Connection */}
      {(settingsSection === "all" || settingsSection === "exchange") && (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 text-sky-400" />
            {activeExchangeSpec.display_name} API Connection (Non-Custodial)
          </CardTitle>
          <div className="flex flex-wrap items-center gap-2">
            {exchangeId !== "mt5" && supportedExchanges.some((ex) => ex.id === "mt5") && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => {
                  setExchangeId("mt5");
                  setEnv("sandbox");
                  setLabel("mt5-gold-primary");
                }}
              >
                <Laptop className="h-3.5 w-3.5 text-amber-300" />
                MT5 Terminal UI &amp; Gold Bridge
              </Button>
            )}
            <Badge variant="emerald">AES-256-GCM Envelope Encrypted</Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-5 text-xs">
          {activeExchangeSpec.id === "mt5" && (
            <div
              data-testid="mt5-bridge-launchpad"
              className="space-y-3.5 rounded-xl border border-amber-500/35 bg-amber-500/10 p-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2 font-semibold text-amber-200">
                    <Laptop className="h-4 w-4 text-amber-300" />
                    Managed MT5 Desktop UI (noVNC) &amp; Container Bridge Host
                  </div>
                  <p className="mt-1 text-[11px] text-slate-300">
                    Sign into any MetaTrader 5 broker directly inside the browser-streamed MT5
                    terminal, enable <strong>Algo Trading</strong>, and link the live session in
                    one click for Spot Gold (<code>XAU/USD</code>) bots and the Gold AI Agent.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {mt5BridgeStatus?.novnc_url && (
                    <a
                      href={mt5BridgeStatus.novnc_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 text-xs font-semibold text-amber-100 transition hover:bg-amber-500/30"
                    >
                      Open MT5 Terminal UI (noVNC)
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </a>
                  )}
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    disabled={mt5StatusBusy}
                    onClick={() => void loadMt5BridgeStatus(true)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    {mt5StatusBusy ? "Probing…" : "Refresh Terminal Status"}
                  </Button>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={mt5BridgeStatus?.reachable ? "emerald" : "amber"}>
                  Bridge:{" "}
                  {mt5BridgeStatus?.reachable
                    ? "Reachable"
                    : mt5BridgeStatus?.configured
                      ? "Offline (--profile mt5)"
                      : "Unconfigured"}
                </Badge>
                <Badge variant={mt5BridgeStatus?.ipc_connected ? "emerald" : "neutral"}>
                  Wine IPC: {mt5BridgeStatus?.ipc_connected ? "Connected" : "Waiting"}
                </Badge>
                <Badge variant={mt5BridgeStatus?.logged_in ? "sky" : "neutral"}>
                  {mt5BridgeStatus?.logged_in
                    ? `Account ${mt5BridgeStatus.account_login} @ ${mt5BridgeStatus.broker_server ?? "MT5"}`
                    : "No Broker Logged In"}
                </Badge>
                {mt5BridgeStatus?.logged_in && (
                  <Badge
                    variant={
                      mt5BridgeStatus.trade_allowed &&
                      mt5BridgeStatus.trade_expert &&
                      !mt5BridgeStatus.investor_mode
                        ? "emerald"
                        : "rose"
                    }
                  >
                    {mt5BridgeStatus.investor_mode
                      ? "Investor Read-Only"
                      : mt5BridgeStatus.trade_allowed && mt5BridgeStatus.trade_expert
                        ? "Algo Trading Enabled"
                        : "Enable Algo Trading in MT5 Toolbar"}
                  </Badge>
                )}
              </div>

              {mt5BridgeStatus?.logged_in && (
                <div className="grid gap-3 rounded-lg border border-border bg-surface/80 p-3 sm:grid-cols-4">
                  <div>
                    <div className="text-[11px] text-slate-400">Detected Balance / Margin</div>
                    <div className="font-mono font-semibold text-white">
                      {mt5BridgeStatus.balance ?? "0.00"} {mt5BridgeStatus.currency ?? "USD"}{" "}
                      <span className="text-[11px] font-normal text-slate-400">
                        (Free: {mt5BridgeStatus.free_margin ?? "0.00"} · 1:
                        {mt5BridgeStatus.leverage ?? 1})
                      </span>
                    </div>
                  </div>
                  <div>
                    <label
                      htmlFor="mt5-link-label"
                      className="block text-[11px] font-medium text-slate-300"
                    >
                      Vault Account Label
                    </label>
                    <Input
                      id="mt5-link-label"
                      value={mt5LinkLabel}
                      onChange={(e) => setMt5LinkLabel(e.target.value)}
                      placeholder="mt5-gold-primary"
                    />
                  </div>
                  <div>
                    <label
                      htmlFor="mt5-link-env"
                      className="block text-[11px] font-medium text-slate-300"
                    >
                      Account Mode
                    </label>
                    <Select
                      id="mt5-link-env"
                      value={mt5LinkEnv}
                      onChange={(e) =>
                        setMt5LinkEnv(e.target.value as "sandbox" | "production")
                      }
                    >
                      <option value="sandbox">Sandbox (MT5 Demo Server)</option>
                      <option value="production">Production (Live Broker Server)</option>
                    </Select>
                  </div>
                  <div className="flex items-end">
                    <Button
                      type="button"
                      disabled={
                        busy ||
                        !mt5BridgeStatus.trade_allowed ||
                        !mt5BridgeStatus.trade_expert ||
                        mt5BridgeStatus.investor_mode
                      }
                      onClick={() => void handleLinkManagedMt5()}
                      className="w-full"
                    >
                      Link Active MT5 Session
                    </Button>
                  </div>
                </div>
              )}

              {mt5BridgeStatus?.error && (
                <p className="text-[11px] text-amber-200/90">{mt5BridgeStatus.error}</p>
              )}
            </div>
          )}
          <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 p-3.5 leading-relaxed text-amber-100">
            <div className="mb-1 flex items-center gap-1.5 font-semibold text-amber-200">
              <ShieldCheck className="h-4 w-4 text-amber-400" />
              Mandatory Least-Privilege API Key Policy
            </div>
            Grant <strong>View</strong> and <strong>Trade</strong> permissions only. Keep{" "}
            <strong>Transfer / Withdrawal permissions DISABLED</strong> — Scalper inspects exchange{" "}
            <code className="font-mono">key_permissions</code> and automatically rejects any key
            with <code className="font-mono">can_transfer == true</code>. Never enter wallet seed
            phrases. API secrets are write-only, encrypted server-side, and never returned to the
            browser.
          </div>

          {activeExchangeSpec.setup_instructions.length > 0 && (
            <ol className="list-inside list-decimal space-y-1 rounded-lg border border-border bg-elevated/40 p-3 text-[11px] text-slate-300">
              {activeExchangeSpec.setup_instructions.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          )}

          <form onSubmit={handleConnectExchange} className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-4">
              <div className="space-y-1.5">
                <label htmlFor="cb-exchange" className="text-xs font-medium text-slate-300">
                  Exchange
                </label>
                <Select
                  id="cb-exchange"
                  value={exchangeId}
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setExchangeId(nextId);
                    const nextSpec = supportedExchanges.find((s) => s.id === nextId);
                    if (nextSpec?.environments[0]) {
                      setEnv(nextSpec.environments[0] as "production" | "sandbox");
                    }
                  }}
                >
                  {supportedExchanges.map((ex) => (
                    <option key={ex.id} value={ex.id}>
                      {ex.display_name}
                    </option>
                  ))}
                </Select>
              </div>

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
                  Environment
                </label>
                <Select
                  id="cb-env"
                  value={env}
                  onChange={(e) => setEnv(e.target.value as "production" | "sandbox")}
                >
                  {activeExchangeSpec.environments.map((ev) => (
                    <option key={ev} value={ev}>
                      {ev === "production" ? "Production (Live Key)" : "Sandbox"}
                    </option>
                  ))}
                </Select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="cb-key" className="text-xs font-medium text-slate-300">
                  {keyLabel}
                </label>
                <Input
                  id="cb-key"
                  required
                  autoComplete="off"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={
                    activeExchangeSpec.id === "mt5"
                      ? "https://mt5-bridge:8443|50192834"
                      : "organizations/.../apiKeys/..."
                  }
                  className="font-mono text-xs"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="cb-secret" className="text-xs font-medium text-slate-300">
                {secretLabel}
              </label>
              <textarea
                id="cb-secret"
                required
                rows={activeExchangeSpec.id === "mt5" ? 2 : 4}
                value={apiSecret}
                onChange={(e) => setApiSecret(e.target.value)}
                placeholder={
                  activeExchangeSpec.id === "mt5"
                    ? "Enter your MT5 Bridge Bearer API Token (sealed at rest with AES-256-GCM)"
                    : "-----BEGIN EC PRIVATE KEY-----\n...\n-----END EC PRIVATE KEY-----"
                }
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
                            Withdraw/Transfer:{" "}
                            {a.transfer_enabled ? "ENABLED (BLOCKED)" : "DISABLED"}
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
                              onClick={() => setPendingDisconnect(a)}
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
      )}

      {/* Account-Wide Cross-Bot Risk Profile */}
      {(settingsSection === "all" || settingsSection === "risk") && (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            Account-Wide Cross-Bot Risk Limits
          </CardTitle>
          {riskProfile && (
            <div className="flex flex-wrap items-center gap-3 font-mono text-xs text-slate-400">
              <span>
                Open Exposure:{" "}
                <strong className="text-slate-200">
                  {fmtUsd(riskProfile.current_exposure_quote)}
                </strong>
              </span>
              <span>
                Today&apos;s Realized:{" "}
                <strong className="text-slate-200">
                  {fmtSignedUsd(riskProfile.realized_pnl_today_quote)}
                </strong>
              </span>
            </div>
          )}
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSaveRiskProfile} className="grid gap-4 text-xs sm:grid-cols-3">
            <div className="space-y-1.5">
              <label htmlFor="rp-daily-loss" className="font-medium text-slate-300">
                Max Account Daily Loss (USD, optional)
              </label>
              <Input
                id="rp-daily-loss"
                type="number"
                min="1"
                step="1"
                placeholder="No cross-bot cap"
                value={acctMaxDailyLoss}
                onChange={(e) => setAcctMaxDailyLoss(e.target.value)}
                className="font-mono"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="rp-exposure" className="font-medium text-slate-300">
                Max Total Open Exposure (USD, optional)
              </label>
              <Input
                id="rp-exposure"
                type="number"
                min="1"
                step="1"
                placeholder="No cross-bot cap"
                value={acctMaxExposure}
                onChange={(e) => setAcctMaxExposure(e.target.value)}
                className="font-mono"
              />
            </div>

            <div className="flex items-end">
              <Button
                type="submit"
                size="sm"
                disabled={busy}
                data-testid="save-risk-profile-btn"
              >
                Save Account Risk Caps
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
      )}

      {/* Account Profile & Security Grid */}
      {(settingsSection === "all" || settingsSection === "security") && (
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

        {/* TOTP MFA, Recovery Codes & Password */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Lock className="h-4 w-4 text-sky-400" />
              Two-Factor Authentication (TOTP) &amp; Password
            </CardTitle>
            <Badge variant={user?.mfa_enabled ? "emerald" : "amber"}>
              {user?.mfa_enabled
                ? `2FA Enabled (${user.mfa_recovery_codes_remaining ?? 0} recovery codes)`
                : "2FA Not Enabled"}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-5 text-xs">
            {recoveryCodes.length > 0 && (
              <div
                data-testid="mfa-recovery-codes"
                className="space-y-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3.5"
              >
                <div className="font-semibold text-amber-200">
                  Save Your 8 Single-Use Recovery Codes Now
                </div>
                <p className="text-[11px] text-amber-100/90">
                  Each recovery code works once for sign-in, password rotation, or disabling 2FA if
                  your authenticator device is lost. These codes are hashed in the database and will
                  not be shown again.
                </p>
                <div className="grid grid-cols-2 gap-1.5 rounded bg-surface p-2.5 font-mono text-xs text-emerald-300 sm:grid-cols-4">
                  {recoveryCodes.map((rc) => (
                    <span key={rc} className="select-all">
                      {rc}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {!user?.mfa_enabled ? (
              <div className="space-y-3 rounded-lg border border-border bg-elevated/50 p-3.5">
                <div className="font-semibold text-slate-200">Authenticator App (TOTP)</div>
                {!mfaSetup ? (
                  <Button size="sm" variant="secondary" disabled={busy} onClick={handleMfaSetup}>
                    Generate TOTP Secret
                  </Button>
                ) : (
                  <form onSubmit={handleMfaEnable} className="space-y-3">
                    <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center">
                      <QrCodeSvg value={mfaSetup.otpauth_uri} />
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="text-slate-300">
                          Scan with Google Authenticator, 1Password, or Authy, or enter Base32
                          secret manually:
                        </div>
                        <code className="block break-all rounded bg-surface p-2 font-mono text-sky-300">
                          {mfaSetup.secret}
                        </code>
                      </div>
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
              <div className="space-y-3">
                <form
                  onSubmit={handleRegenerateRecoveryCodes}
                  className="space-y-2.5 rounded-lg border border-border bg-elevated/50 p-3.5"
                >
                  <div className="font-semibold text-slate-200">
                    Regenerate Single-Use Recovery Codes
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <Input
                      type="password"
                      required
                      placeholder="Current password"
                      value={regenPassword}
                      onChange={(e) => setRegenPassword(e.target.value)}
                    />
                    <Input
                      required
                      pattern="\d{6}"
                      maxLength={6}
                      placeholder="6-digit TOTP"
                      value={regenTotpCode}
                      onChange={(e) => setRegenTotpCode(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                  <Button type="submit" size="sm" variant="secondary" disabled={busy}>
                    Regenerate 8 Recovery Codes
                  </Button>
                </form>

                <form
                  onSubmit={handleMfaDisable}
                  className="space-y-2.5 rounded-lg border border-border bg-elevated/50 p-3.5"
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
                      pattern="(\d{6}|[A-Za-z0-9]{4}-?[A-Za-z0-9]{4})"
                      maxLength={9}
                      placeholder="TOTP or XXXX-XXXX"
                      value={mfaDisableCode}
                      onChange={(e) => setMfaDisableCode(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                  <Button type="submit" size="sm" variant="danger" disabled={busy}>
                    Disable 2FA
                  </Button>
                </form>
              </div>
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
              {user?.mfa_enabled && (
                <Input
                  required
                  pattern="(\d{6}|[A-Za-z0-9]{4}-?[A-Za-z0-9]{4})"
                  maxLength={9}
                  placeholder="6-digit TOTP or recovery code"
                  value={passwordTotpCode}
                  onChange={(e) => setPasswordTotpCode(e.target.value)}
                  className="font-mono"
                />
              )}
              <Button type="submit" size="sm" variant="secondary" disabled={busy}>
                Rotate Password
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>
      )}

      {/* Active Sessions */}
      {(settingsSection === "all" || settingsSection === "sessions") && (
      <>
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

      {/* Data Portability & Crypto-Shredding Account Deletion */}
      <Card className="border-rose-500/25">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-rose-400" />
            Data Portability &amp; Permanent Account Deletion
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center justify-between gap-4 text-xs">
          <p className="max-w-2xl text-slate-400">
            Download a full JSON archive of your account profile, bots, orders, trades, and audit
            history (API ciphertexts are never exported), or permanently delete your account and
            crypto-shred all stored exchange credential envelopes.
          </p>
          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={busy}
              data-testid="export-my-data-btn"
              onClick={() => void handleExportMyData()}
            >
              <Download className="h-3.5 w-3.5" />
              Export My Data (JSON)
            </Button>
            <Button
              type="button"
              size="sm"
              variant="dangerSolid"
              disabled={busy}
              data-testid="open-delete-account-btn"
              onClick={() => setShowDeleteModal(true)}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Delete My Account
            </Button>
          </div>
        </CardContent>
      </Card>
      </>
      )}

      {/* Disconnect Exchange Key Confirmation Modal */}
      <ConfirmDialog
        open={pendingDisconnect !== null}
        title="Disconnect & Revoke Exchange API Key?"
        description={`This immediately wipes the encrypted API key envelope for "${pendingDisconnect?.label ?? ""}" from Scalper. Also revoke the API key inside your exchange portal.`}
        confirmLabel="Confirm Disconnect"
        busy={busy}
        onConfirm={() => void handleConfirmDisconnect()}
        onCancel={() => setPendingDisconnect(null)}
      />

      {/* Delete Account Confirmation Modal */}
      <ConfirmDialog
        open={showDeleteModal}
        title="Permanently Delete Account & Crypto-Shred Keys"
        description="All stored exchange API ciphertexts and wrapped data keys will be overwritten and deleted, all sessions revoked, and your account permanently removed. Active live bots or open live positions must be closed first."
        confirmLabel="Permanently Delete Account"
        busy={busy}
        confirmDisabled={
          !deletePassword || deleteConfirmPhrase.trim() !== "DELETE MY ACCOUNT"
        }
        onConfirm={() => void handleDeleteAccount()}
        onCancel={() => setShowDeleteModal(false)}
      >
        <div className="space-y-2.5">
          <Input
            type="password"
            placeholder="Current password"
            value={deletePassword}
            onChange={(e) => setDeletePassword(e.target.value)}
          />
          {user?.mfa_enabled && (
            <Input
              placeholder="6-digit TOTP or XXXX-XXXX recovery code"
              value={deleteMfaCode}
              onChange={(e) => setDeleteMfaCode(e.target.value)}
              className="font-mono"
            />
          )}
          <Input
            placeholder='Type "DELETE MY ACCOUNT" to confirm'
            value={deleteConfirmPhrase}
            onChange={(e) => setDeleteConfirmPhrase(e.target.value)}
            className="font-mono"
          />
        </div>
      </ConfirmDialog>
    </div>
  );
}
