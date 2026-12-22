"use client";

import {
  CheckCircle2,
  DollarSign,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Zap,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import type {
  AIConnectionTestResult,
  AIProviderCard,
  AIProviderId,
  AIProvidersOverview,
  AIUsageHistoryResponse,
  AIUsageRecord,
} from "@/lib/ai-provider-types";
import { ApiClientError, apiFetch } from "@/lib/api";
import { fmtDateTime } from "@/lib/utils";

interface AIProviderSettingsPanelProps {
  isLight?: boolean;
}

export function AIProviderSettingsPanel({ isLight = false }: AIProviderSettingsPanelProps) {
  const [overview, setOverview] = useState<AIProvidersOverview | null>(null);
  const [usageItems, setUsageItems] = useState<AIUsageRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Write-only API key inputs (cleared immediately after save/rotate)
  const [keyDrafts, setKeyDrafts] = useState<Record<AIProviderId, string>>({
    openai: "",
    gemini: "",
  });
  const [modelDrafts, setModelDrafts] = useState<Record<AIProviderId, string>>({
    openai: "",
    gemini: "",
  });
  const [busyProvider, setBusyProvider] = useState<AIProviderId | null>(null);
  const [pendingDelete, setPendingDelete] = useState<AIProviderCard | null>(null);

  // Global governance & budget settings state
  const [defaultProvider, setDefaultProvider] = useState<AIProviderId>("openai");
  const [defaultModel, setDefaultModel] = useState("");
  const [fallbackEnabled, setFallbackEnabled] = useState(false);
  const [fallbackProvider, setFallbackProvider] = useState<AIProviderId>("gemini");
  const [fallbackModel, setFallbackModel] = useState("");
  const [temperature, setTemperature] = useState("0.20");
  const [maxTokens, setMaxTokens] = useState("2048");
  const [timeoutSec, setTimeoutSec] = useState("30");
  const [maxRpm, setMaxRpm] = useState("20");
  const [dailyBudgetUsd, setDailyBudgetUsd] = useState("5.00");
  const [monthlyBudgetUsd, setMonthlyBudgetUsd] = useState("50.00");
  const [analysisFreqSec, setAnalysisFreqSec] = useState("300");
  const [savingSettings, setSavingSettings] = useState(false);

  const loadState = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, usage] = await Promise.all([
        apiFetch<AIProvidersOverview>("/api/ai/providers"),
        apiFetch<AIUsageHistoryResponse>("/api/ai/providers/usage?limit=20").catch(() => null),
      ]);
      setOverview(ov);
      if (usage) setUsageItems(usage.items);

      const nextModels: Record<AIProviderId, string> = { openai: "", gemini: "" };
      for (const card of ov.providers) {
        nextModels[card.provider] =
          card.selected_model || card.available_models[0]?.id || "";
      }
      setModelDrafts(nextModels);

      const s = ov.settings;
      setDefaultProvider(s.default_provider);
      setDefaultModel(s.default_model || "");
      setFallbackEnabled(s.fallback_enabled);
      setFallbackProvider(
        s.fallback_provider || (s.default_provider === "openai" ? "gemini" : "openai")
      );
      setFallbackModel(s.fallback_model || "");
      setTemperature(s.temperature);
      setMaxTokens(String(s.max_output_tokens));
      setTimeoutSec(String(s.request_timeout_seconds));
      setMaxRpm(String(s.max_requests_per_minute));
      setDailyBudgetUsd(s.daily_budget_usd);
      setMonthlyBudgetUsd(s.monthly_budget_usd);
      setAnalysisFreqSec(String(s.default_analysis_frequency_seconds));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load AI Provider Settings.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadState();
  }, [loadState]);

  const handleSaveCredential = async (card: AIProviderCard) => {
    const rawKey = keyDrafts[card.provider].trim();
    const selModel = modelDrafts[card.provider].trim() || null;
    if (!card.configured && !rawKey) {
      setError(`Enter an API key for ${card.display_name} before saving.`);
      return;
    }
    setBusyProvider(card.provider);
    setError(null);
    setNotice(null);
    try {
      if (!card.configured || !card.credential_id) {
        await apiFetch<AIProviderCard>("/api/ai/providers/credentials", {
          method: "POST",
          body: JSON.stringify({
            provider: card.provider,
            api_key: rawKey,
            selected_model: selModel,
          }),
        });
      } else {
        await apiFetch<AIProviderCard>(`/api/ai/providers/credentials/${card.credential_id}`, {
          method: "PUT",
          body: JSON.stringify({
            ...(rawKey ? { api_key: rawKey } : {}),
            selected_model: selModel,
          }),
        });
      }
      // Immediately scrub plaintext secret from React state
      setKeyDrafts((prev) => ({ ...prev, [card.provider]: "" }));
      setNotice(
        rawKey
          ? `${card.display_name} API key encrypted via KeyRing (AES-256-GCM) and saved.`
          : `${card.display_name} selected model updated.`
      );
      await loadState();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save credential.");
    } finally {
      setBusyProvider(null);
    }
  };

  const handleTestConnection = async (provider: AIProviderId) => {
    setBusyProvider(provider);
    setError(null);
    setNotice(null);
    try {
      const res = await apiFetch<AIConnectionTestResult>(`/api/ai/providers/${provider}/test`, {
        method: "POST",
      });
      if (res.ok) {
        setNotice(`${res.message} (${res.latency_ms} ms)`);
      } else {
        setError(res.message);
      }
      await loadState();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Connection test failed.");
    } finally {
      setBusyProvider(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!pendingDelete?.credential_id) return;
    const target = pendingDelete;
    setBusyProvider(target.provider);
    setPendingDelete(null);
    setError(null);
    setNotice(null);
    try {
      await apiFetch(`/api/ai/providers/credentials/${target.credential_id}`, {
        method: "DELETE",
      });
      setKeyDrafts((prev) => ({ ...prev, [target.provider]: "" }));
      setNotice(`${target.display_name} credential crypto-shredded and deleted.`);
      await loadState();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to delete credential.");
    } finally {
      setBusyProvider(null);
    }
  };

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingSettings(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch("/api/ai/providers/settings", {
        method: "PUT",
        body: JSON.stringify({
          default_provider: defaultProvider,
          default_model: defaultModel.trim() || null,
          fallback_enabled: fallbackEnabled,
          fallback_provider: fallbackEnabled ? fallbackProvider : null,
          fallback_model: fallbackEnabled ? fallbackModel.trim() || null : null,
          temperature,
          max_output_tokens: Number(maxTokens),
          request_timeout_seconds: Number(timeoutSec),
          max_requests_per_minute: Number(maxRpm),
          daily_budget_usd: dailyBudgetUsd,
          monthly_budget_usd: monthlyBudgetUsd,
          default_analysis_frequency_seconds: Number(analysisFreqSec),
        }),
      });
      setNotice("AI model, rate-limit, fallback, and USD spend-limit settings saved.");
      await loadState();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update AI settings.");
    } finally {
      setSavingSettings(false);
    }
  };

  const cardSurface = isLight
    ? "rounded-xl border border-slate-300 bg-white p-4 text-slate-900"
    : "rounded-xl border border-border bg-surface p-4 text-slate-100";

  const statusBadgeVariant = (st: string) => {
    if (st === "connected") return "emerald" as const;
    if (st === "pending_validation") return "amber" as const;
    if (st === "invalid" || st === "error") return "rose" as const;
    return "neutral" as const;
  };

  const allModelsByProvider: Record<AIProviderId, string[]> = {
    openai:
      overview?.providers.find((p) => p.provider === "openai")?.available_models.map((m) => m.id) ||
      [],
    gemini:
      overview?.providers.find((p) => p.provider === "gemini")?.available_models.map((m) => m.id) ||
      [],
  };

  return (
    <div className="space-y-5" data-testid="ai-provider-settings-panel">
      {/* Security & Non-Custodial Vault Banner */}
      <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-xs">
        <div className="flex items-start gap-2.5">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
          <div>
            <div className="font-semibold text-emerald-300">
              AES-256-GCM Envelope-Encrypted AI Provider Vault (Zero Plaintext Exposure)
            </div>
            <p className="mt-0.5 text-slate-300">
              API keys are encrypted per-record via <code className="font-mono">KeyRing</code>,
              never returned to the browser after saving, never logged, and never granted direct
              broker or order-execution authority. Provider failures or timeouts never trigger
              trading signals.
            </p>
          </div>
        </div>
        {overview && (
          <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
            <Badge variant="sky">
              Today Spend: ${Number(overview.spend.daily_spent_usd).toFixed(4)} / $
              {overview.settings.daily_budget_usd}
            </Badge>
            <Badge variant="amber">
              Month Spend: ${Number(overview.spend.monthly_spent_usd).toFixed(4)} / $
              {overview.settings.monthly_budget_usd}
            </Badge>
          </div>
        )}
      </div>

      {error && <ErrorBanner message={error} />}
      {notice && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-300"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {/* Provider Configuration Cards: OpenAI & Google Gemini */}
      <div className="grid gap-4 lg:grid-cols-2">
        {(
          overview?.providers || [
            {
              provider: "openai" as const,
              display_name: "OpenAI",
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
            {
              provider: "gemini" as const,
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
          ]
        ).map((card) => {
          const isBusy = busyProvider === card.provider;
          const isDefault = overview?.settings.default_provider === card.provider;
          return (
            <div
              key={card.provider}
              data-testid={`provider-card-${card.provider}`}
              className={cardSurface}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-700/40 pb-3">
                <div className="flex items-center gap-2">
                  <KeyRound className="h-4 w-4 text-sky-400" />
                  <h2 className="text-sm font-bold">{card.display_name}</h2>
                  {isDefault && <Badge variant="sky">Default</Badge>}
                </div>
                <div className="flex items-center gap-1.5">
                  <Badge variant={card.configured ? "emerald" : "neutral"}>
                    {card.configured ? "Configured" : "Not Configured"}
                  </Badge>
                  <Badge variant={statusBadgeVariant(card.status)}>
                    {card.status.replace(/_/g, " ")}
                  </Badge>
                </div>
              </div>

              <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                <div>
                  <span className="text-slate-400">Masked Key: </span>
                  <span
                    className="font-mono font-semibold"
                    data-testid={`key-hint-${card.provider}`}
                  >
                    {card.key_hint || "—"}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Active Model: </span>
                  <span className="font-mono">{card.selected_model || "—"}</span>
                </div>
                <div>
                  <span className="text-slate-400">Last Connected: </span>
                  <span>{card.last_tested_at ? fmtDateTime(card.last_tested_at) : "Never"}</span>
                </div>
                <div>
                  <span className="text-slate-400">Last Updated: </span>
                  <span>{card.updated_at ? fmtDateTime(card.updated_at) : "—"}</span>
                </div>
              </div>

              {card.last_error && (
                <div className="mt-2.5 rounded border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-300">
                  {card.last_error}
                </div>
              )}

              <div className="mt-3.5 space-y-3">
                <div>
                  <label
                    htmlFor={`api-key-${card.provider}`}
                    className="mb-1 block text-xs font-medium text-slate-300"
                  >
                    {card.configured
                      ? `Replace / Rotate ${card.display_name} API Key (Write-Only)`
                      : `Enter ${card.display_name} API Key (Write-Only)`}
                  </label>
                  <Input
                    id={`api-key-${card.provider}`}
                    type="password"
                    autoComplete="off"
                    placeholder={
                      card.provider === "openai"
                        ? "Enter OpenAI secret key (never displayed after save)"
                        : "Enter Google Gemini API key (sent via x-goog-api-key header)"
                    }
                    value={keyDrafts[card.provider]}
                    onChange={(e) =>
                      setKeyDrafts((prev) => ({ ...prev, [card.provider]: e.target.value }))
                    }
                  />
                </div>

                <div>
                  <label
                    htmlFor={`model-select-${card.provider}`}
                    className="mb-1 block text-xs font-medium text-slate-300"
                  >
                    Selected {card.display_name} Model ({card.available_models.length} discovered)
                  </label>
                  {card.available_models.length > 0 ? (
                    <Select
                      id={`model-select-${card.provider}`}
                      value={modelDrafts[card.provider]}
                      onChange={(e) =>
                        setModelDrafts((prev) => ({ ...prev, [card.provider]: e.target.value }))
                      }
                    >
                      {card.available_models.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.display_name} (${m.input_cost_per_1m_usd}/1M in · $
                          {m.output_cost_per_1m_usd}/1M out)
                        </option>
                      ))}
                    </Select>
                  ) : (
                    <Input
                      id={`model-select-${card.provider}`}
                      placeholder="Save key & click Test Connection to discover live models"
                      value={modelDrafts[card.provider]}
                      onChange={(e) =>
                        setModelDrafts((prev) => ({ ...prev, [card.provider]: e.target.value }))
                      }
                    />
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <Button
                    size="sm"
                    disabled={isBusy || loading}
                    data-testid={`save-key-${card.provider}`}
                    onClick={() => void handleSaveCredential(card)}
                  >
                    {card.configured ? "Update Credential" : "Save Credential"}
                  </Button>

                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={!card.configured || isBusy || loading}
                    data-testid={`test-conn-${card.provider}`}
                    onClick={() => void handleTestConnection(card.provider)}
                  >
                    <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${isBusy ? "animate-spin" : ""}`} />
                    Test Connection
                  </Button>

                  {card.configured && (
                    <Button
                      size="sm"
                      variant="danger"
                      disabled={isBusy || loading}
                      data-testid={`delete-key-${card.provider}`}
                      onClick={() => setPendingDelete(card)}
                    >
                      <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                      Delete Credential
                    </Button>
                  )}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* Model, Fallback, Rate-Limit & USD Spending Governance */}
      <form onSubmit={handleSaveSettings} className={cardSurface}>
        <div className="mb-3 flex items-center justify-between border-b border-slate-700/40 pb-2.5">
          <div className="flex items-center gap-2">
            <Zap className="h-4 w-4 text-amber-400" />
            <h3 className="text-sm font-bold">
              Default Model, Explicit Fallback & AI Spending Limits
            </h3>
          </div>
          <Badge variant={fallbackEnabled ? "amber" : "neutral"}>
            Fallback: {fallbackEnabled ? `Enabled (${fallbackProvider})` : "Disabled (Strict)"}
          </Badge>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <label htmlFor="ai-default-provider" className="mb-1 block text-xs text-slate-400">
              Default AI Provider
            </label>
            <Select
              id="ai-default-provider"
              value={defaultProvider}
              onChange={(e) => {
                const next = e.target.value as AIProviderId;
                setDefaultProvider(next);
                if (fallbackProvider === next) {
                  setFallbackProvider(next === "openai" ? "gemini" : "openai");
                }
              }}
            >
              <option value="openai">OpenAI</option>
              <option value="gemini">Google Gemini</option>
            </Select>
          </div>

          <div>
            <label htmlFor="ai-default-model" className="mb-1 block text-xs text-slate-400">
              Default AI Model
            </label>
            {allModelsByProvider[defaultProvider].length > 0 ? (
              <Select
                id="ai-default-model"
                value={defaultModel}
                onChange={(e) => setDefaultModel(e.target.value)}
              >
                <option value="">Use provider card selected model</option>
                {allModelsByProvider[defaultProvider].map((mid) => (
                  <option key={mid} value={mid}>
                    {mid}
                  </option>
                ))}
              </Select>
            ) : (
              <Input
                id="ai-default-model"
                placeholder="Discovered after Test Connection"
                value={defaultModel}
                onChange={(e) => setDefaultModel(e.target.value)}
              />
            )}
          </div>

          <div>
            <label htmlFor="ai-daily-budget" className="mb-1 block text-xs text-slate-400">
              Daily AI Spending Limit (USD)
            </label>
            <Input
              id="ai-daily-budget"
              type="number"
              step="0.01"
              min="0"
              value={dailyBudgetUsd}
              onChange={(e) => setDailyBudgetUsd(e.target.value)}
            />
          </div>

          <div>
            <label htmlFor="ai-monthly-budget" className="mb-1 block text-xs text-slate-400">
              Monthly AI Spending Limit (USD)
            </label>
            <Input
              id="ai-monthly-budget"
              type="number"
              step="0.01"
              min="0"
              value={monthlyBudgetUsd}
              onChange={(e) => setMonthlyBudgetUsd(e.target.value)}
            />
          </div>

          <div>
            <label htmlFor="ai-max-tokens" className="mb-1 block text-xs text-slate-400">
              Max Output Tokens / Request
            </label>
            <Input
              id="ai-max-tokens"
              type="number"
              min="64"
              max="32768"
              value={maxTokens}
              onChange={(e) => setMaxTokens(e.target.value)}
            />
          </div>

          <div>
            <label htmlFor="ai-max-rpm" className="mb-1 block text-xs text-slate-400">
              Max Requests / Minute
            </label>
            <Input
              id="ai-max-rpm"
              type="number"
              min="1"
              max="600"
              value={maxRpm}
              onChange={(e) => setMaxRpm(e.target.value)}
            />
          </div>

          <div>
            <label htmlFor="ai-timeout-sec" className="mb-1 block text-xs text-slate-400">
              Analysis Timeout (seconds)
            </label>
            <Input
              id="ai-timeout-sec"
              type="number"
              min="5"
              max="180"
              value={timeoutSec}
              onChange={(e) => setTimeoutSec(e.target.value)}
            />
          </div>

          <div>
            <label htmlFor="ai-freq-sec" className="mb-1 block text-xs text-slate-400">
              Default Analysis Frequency (seconds)
            </label>
            <Input
              id="ai-freq-sec"
              type="number"
              min="15"
              max="86400"
              value={analysisFreqSec}
              onChange={(e) => setAnalysisFreqSec(e.target.value)}
            />
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-700/40 bg-slate-900/30 p-3 text-xs">
          <label className="flex items-center gap-2 font-medium">
            <input
              type="checkbox"
              checked={fallbackEnabled}
              onChange={(e) => setFallbackEnabled(e.target.checked)}
            />
            <span>
              Enable Explicit Fallback Provider on Timeout / Rate-Limit (Never switches silently
              when unchecked)
            </span>
          </label>

          {fallbackEnabled && (
            <div className="flex flex-wrap items-center gap-2">
              <Select
                aria-label="Fallback AI Provider"
                value={fallbackProvider}
                onChange={(e) => setFallbackProvider(e.target.value as AIProviderId)}
              >
                <option value="gemini" disabled={defaultProvider === "gemini"}>
                  Google Gemini
                </option>
                <option value="openai" disabled={defaultProvider === "openai"}>
                  OpenAI
                </option>
              </Select>
              <Input
                aria-label="Fallback AI Model"
                placeholder="Optional fallback model override"
                value={fallbackModel}
                onChange={(e) => setFallbackModel(e.target.value)}
              />
            </div>
          )}
        </div>

        <div className="mt-4 flex justify-end">
          <Button type="submit" size="sm" disabled={savingSettings}>
            Save Model & Budget Settings
          </Button>
        </div>
      </form>

      {/* Token & Cost Ledger */}
      <div className={cardSurface}>
        <div className="mb-2.5 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <DollarSign className="h-4 w-4 text-emerald-400" />
            <h3 className="text-sm font-bold">Recent AI Provider Usage & Cost Audit</h3>
          </div>
          {overview && (
            <span className="font-mono text-xs text-slate-400">
              {overview.spend.daily_tokens.toLocaleString()} tokens today ·{" "}
              {overview.spend.monthly_requests} calls this month
            </span>
          )}
        </div>
        {usageItems.length === 0 ? (
          <p className="text-xs text-slate-400">
            No AI provider calls recorded yet. Save an API key and click Test Connection to verify.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-700/50 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-1.5 pr-3">Time</th>
                  <th className="py-1.5 pr-3">Provider</th>
                  <th className="py-1.5 pr-3">Model</th>
                  <th className="py-1.5 pr-3">Operation</th>
                  <th className="py-1.5 pr-3">Tokens</th>
                  <th className="py-1.5 pr-3">Est. Cost</th>
                  <th className="py-1.5 pr-3">Latency</th>
                  <th className="py-1.5">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60 font-mono">
                {usageItems.map((u) => (
                  <tr key={u.id}>
                    <td className="py-1.5 pr-3">{fmtDateTime(u.created_at)}</td>
                    <td className="py-1.5 pr-3">{u.provider}</td>
                    <td className="py-1.5 pr-3">{u.model}</td>
                    <td className="py-1.5 pr-3">{u.operation}</td>
                    <td className="py-1.5 pr-3">{u.total_tokens}</td>
                    <td className="py-1.5 pr-3">${Number(u.estimated_cost_usd).toFixed(6)}</td>
                    <td className="py-1.5 pr-3">{u.latency_ms} ms</td>
                    <td className="py-1.5">
                      <Badge variant={u.status === "succeeded" ? "emerald" : "rose"}>
                        {u.status}
                        {u.used_fallback ? " (fallback)" : ""}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <ConfirmDialog
        open={pendingDelete !== null}
        title={`Delete ${pendingDelete?.display_name ?? ""} API Credential?`}
        description="This permanently crypto-shreds the encrypted AES-256-GCM data key and removes the saved API key. Any agents assigned to this provider will pause until a new key is configured."
        confirmLabel="Crypto-Shred & Delete"
        variant="dangerSolid"
        onCancel={() => setPendingDelete(null)}
        onConfirm={() => void handleConfirmDelete()}
      />
    </div>
  );
}
