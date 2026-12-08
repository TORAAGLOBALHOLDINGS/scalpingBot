"use client";

import {
  Activity,
  Archive,
  CheckCircle2,
  Moon,
  Pause,
  Play,
  Rocket,
  RotateCcw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Square,
  Sun,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { HorizontalBarChart } from "@/components/studio/studio-charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import { EQUITY_TICKERS, inferVenueForSymbol } from "@/lib/instruments-fallback";
import type {
  StudioDeployment,
  StudioMonitoringSnapshot,
  StudioOverviewResponse,
  StudioRegisteredModel,
  StudioStrategy,
  StudioTheme,
} from "@/lib/studio-types";

const LIFECYCLE_STAGES = [
  "draft",
  "training",
  "evaluated",
  "registered",
  "approved",
  "deployed",
  "archived",
] as const;

export function RegistryDeployMonitorPanel({
  mode,
  isLight,
  theme,
  onToggleTheme,
  overview,
  models,
  strategies,
  deployments,
  instruments,
  selectedProjectId,
  onRefresh,
  onNavigateTab,
}: {
  mode: "genai" | "registry" | "deployments" | "monitoring" | "settings";
  isLight: boolean;
  theme: StudioTheme;
  onToggleTheme: (next: StudioTheme) => void;
  overview: StudioOverviewResponse | null;
  models: StudioRegisteredModel[];
  strategies: StudioStrategy[];
  deployments: StudioDeployment[];
  instruments: string[];
  selectedProjectId: string | null;
  onRefresh: () => Promise<void>;
  onNavigateTab: (tab: "strategy-lab" | "ml-studio") => void;
}) {
  // GenAI state
  const [genaiCapability, setGenaiCapability] = useState("research_assistance");
  const [genaiInput, setGenaiInput] = useState(
    "Summarize my datasets, experiments, and propose a BTC/USD model training and paper deployment workflow"
  );
  const [genaiHistory, setGenaiHistory] = useState<
    Array<{
      role: "user" | "assistant";
      content: string;
      blocked?: boolean;
      tool_calls?: Array<{ tool: string; records_found: number }>;
      artifacts?: Record<string, unknown>;
    }>
  >([]);

  // Registry state
  const [approvalNotes, setApprovalNotes] = useState(
    "Validated purged chronological split, calibration ECE, and positive net-of-cost OOS backtest."
  );

  // Deployment Center state
  const [depName, setDepName] = useState("BTC Alpha Paper Deployment");
  const [depModelId, setDepModelId] = useState(models[0]?.id || "");
  const [depStrategySource, setDepStrategySource] = useState<string>("builtin:ema_scalper");
  const [depSymbol, setDepSymbol] = useState(instruments[0] || "BTC/USD");
  const [depMode, setDepMode] = useState<"paper" | "sandbox" | "live">("paper");
  const [depFreq, setDepFreq] = useState<"1m" | "5m" | "on_signal">("1m");
  const [depCapital, setDepCapital] = useState("1000");
  const [depSlPct, setDepSlPct] = useState("0.25");
  const [depTpPct, setDepTpPct] = useState("0.45");
  const [depDailyLoss, setDepDailyLoss] = useState("100");
  const [livePhrase, setLivePhrase] = useState("");
  const [liveAck, setLiveAck] = useState(false);
  const [precheckOut, setPrecheckOut] = useState<{
    passed: boolean;
    checks: Array<{ name: string; passed: boolean; detail: string }>;
  } | null>(null);

  // Monitoring state
  const [monDeploymentId, setMonDeploymentId] = useState<string>(deployments[0]?.id || "");
  const [snapshot, setSnapshot] = useState<StudioMonitoringSnapshot | null>(null);
  const [maxFeaturePsi, setMaxFeaturePsi] = useState("0.25");
  const [maxPredPsi, setMaxPredPsi] = useState("0.25");
  const [minConfMean, setMinConfMean] = useState("0.45");
  const [maxLatencyMs, setMaxLatencyMs] = useState("250");
  const [autoSuspend, setAutoSuspend] = useState(false);

  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const cardSurface = isLight
    ? "border-slate-300 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  const loadMonitoringSnapshot = useCallback(
    async (targetId?: string) => {
      const id = targetId || monDeploymentId || deployments[0]?.id;
      if (!id) return;
      try {
        const snap = await apiFetch<StudioMonitoringSnapshot>(`/api/studio/monitoring/${id}`);
        setSnapshot(snap);
        setMaxFeaturePsi(String(snap.alerts.thresholds.max_feature_psi));
        setMaxPredPsi(String(snap.alerts.thresholds.max_prediction_psi));
        setMinConfMean(String(snap.alerts.thresholds.min_confidence_mean));
        setMaxLatencyMs(String(snap.alerts.thresholds.max_latency_ms));
        setAutoSuspend(snap.alerts.thresholds.auto_suspend_on_breach);
      } catch {
        // ignore if no deployments yet
      }
    },
    [monDeploymentId, deployments]
  );

  useEffect(() => {
    if (mode === "monitoring" && (monDeploymentId || deployments[0]?.id)) {
      void loadMonitoringSnapshot();
    }
  }, [mode, monDeploymentId, deployments, loadMonitoringSnapshot]);

  // ---------------- GenAI Actions
  const handleSendGenAI = async () => {
    if (!genaiInput.trim()) return;
    const promptText = genaiInput;
    setBusy(true);
    setFeedback(null);
    setGenaiHistory((prev) => [...prev, { role: "user", content: promptText }]);
    try {
      const res = await apiFetch<{
        reply: string;
        blocked: boolean;
        tool_calls: Array<{ tool: string; records_found: number }>;
        artifacts: Record<string, unknown>;
      }>("/api/studio/genai/chat", {
        method: "POST",
        body: JSON.stringify({
          capability: genaiCapability,
          prompt: promptText,
          project_id: selectedProjectId,
        }),
      });
      setGenaiHistory((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.reply,
          blocked: res.blocked,
          tool_calls: res.tool_calls,
          artifacts: res.artifacts,
        },
      ]);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "GenAI request failed.");
    } finally {
      setBusy(false);
    }
  };

  // ---------------- Registry Actions
  const handleTransitionModel = async (
    modelId: string,
    targetStage: "approved" | "archived"
  ) => {
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await apiFetch<StudioRegisteredModel>(
        `/api/studio/models/${modelId}/lifecycle`,
        {
          method: "POST",
          body: JSON.stringify({
            target_stage: targetStage,
            notes: approvalNotes,
          }),
        }
      );
      await onRefresh();
      setFeedback(
        `Model ${updated.name} v${updated.version} transitioned to '${updated.lifecycle_stage}'.`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Lifecycle transition failed.");
    } finally {
      setBusy(false);
    }
  };

  // ---------------- Deployment Actions
  const buildDeploymentPayload = () => {
    const mId = depModelId || models[0]?.id;
    const isStudioStrat = depStrategySource.startsWith("studio:");
    return {
      name: depName,
      registered_model_id: mId,
      studio_strategy_id: isStudioStrat ? depStrategySource.slice(7) : null,
      builtin_strategy_code: isStudioStrat ? null : depStrategySource.replace("builtin:", ""),
      project_id: selectedProjectId,
      exchange: inferVenueForSymbol(depSymbol),
      symbol: depSymbol,
      mode: depMode,
      inference_frequency: depFreq,
      capital_allocation_quote: depCapital,
      risk_parameters: {
        stop_loss_pct: depSlPct,
        take_profit_pct: depTpPct,
        max_daily_loss_quote: depDailyLoss,
        max_drawdown_pct: "10",
      },
      confirmation_phrase: depMode === "live" ? livePhrase : null,
      acknowledge_loss_risk: depMode === "live" ? liveAck : false,
    };
  };

  const handlePrecheck = async () => {
    if (!depModelId && !models[0]?.id) {
      setFeedback("Register a model version before running deployment pre-checks.");
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiFetch<{
        passed: boolean;
        checks: Array<{ name: string; passed: boolean; detail: string }>;
      }>("/api/studio/deployments/precheck", {
        method: "POST",
        body: JSON.stringify(buildDeploymentPayload()),
      });
      setPrecheckOut(res);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Pre-deployment check failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleDeploy = async () => {
    if (!depModelId && !models[0]?.id) {
      setFeedback("Register a model version before deploying.");
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const created = await apiFetch<StudioDeployment>("/api/studio/deployments", {
        method: "POST",
        body: JSON.stringify(buildDeploymentPayload()),
      });
      setMonDeploymentId(created.id);
      await onRefresh();
      setFeedback(
        `Deployed '${created.name}' (${created.mode.toUpperCase()}) on ${created.exchange}:${created.symbol}.`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Deployment failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleControlDeployment = async (
    id: string,
    action: "stop" | "pause" | "restart"
  ) => {
    setBusy(true);
    try {
      await apiFetch(`/api/studio/deployments/${id}/control`, {
        method: "POST",
        body: JSON.stringify({ action, reason: `User requested ${action} from Studio UI` }),
      });
      await onRefresh();
      if (mode === "monitoring") {
        await loadMonitoringSnapshot(id);
      }
      setFeedback(`Deployment action '${action}' completed.`);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Control action failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleRollbackDeployment = async (id: string) => {
    setBusy(true);
    setFeedback(null);
    try {
      const updated = await apiFetch<StudioDeployment>(
        `/api/studio/deployments/${id}/rollback`,
        {
          method: "POST",
          body: JSON.stringify({ reason: "Manual rollback from Studio UI" }),
        }
      );
      await onRefresh();
      if (mode === "monitoring") {
        await loadMonitoringSnapshot(id);
      }
      setFeedback(
        `Rolled back deployment '${updated.name}' to model ${updated.registered_model_id.slice(0, 8)} (independent RiskEngine controls preserved).`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Rollback failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveAlertThresholds = async () => {
    const id = monDeploymentId || deployments[0]?.id;
    if (!id) return;
    setBusy(true);
    try {
      const snap = await apiFetch<StudioMonitoringSnapshot>(
        `/api/studio/monitoring/${id}/alerts`,
        {
          method: "PUT",
          body: JSON.stringify({
            max_feature_psi: Number(maxFeaturePsi),
            max_prediction_psi: Number(maxPredPsi),
            min_confidence_mean: Number(minConfMean),
            max_latency_ms: Number(maxLatencyMs),
            max_error_rate: 0.05,
            auto_suspend_on_breach: autoSuspend,
          }),
        }
      );
      setSnapshot(snap);
      await onRefresh();
      setFeedback("Updated monitoring alert thresholds and re-evaluated drift.");
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Failed to save alert thresholds.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      {feedback && (
        <div className="rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-2.5 text-xs text-sky-200">
          {feedback}
        </div>
      )}

      {/* ==================== 1. GENAI STUDIO ==================== */}
      {mode === "genai" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-sky-400" />
              <span className="text-sm font-semibold">
                GenAI Studio — Grounded Quantitative Assistant
              </span>
            </div>
            <Badge variant="emerald">
              <ShieldCheck className="mr-1 h-3 w-3" />
              Zero Credential / Shell / Risk-Override Access
            </Badge>
          </div>

          <div className="mb-3 flex flex-wrap gap-1.5">
            {[
              ["research_assistance", "Research Assistance"],
              ["strategy_generation", "Strategy Generation"],
              ["pipeline_generation", "ML Pipeline Generation"],
              ["code_assistance", "Code Assistance"],
              ["experiment_analysis", "Experiment Analysis"],
              ["workflow_generation", "Workflow Generation"],
            ].map(([cap, label]) => (
              <Button
                key={cap}
                size="sm"
                variant={genaiCapability === cap ? "default" : "secondary"}
                onClick={() => setGenaiCapability(cap)}
              >
                {label}
              </Button>
            ))}
          </div>

          <div className="flex gap-2">
            <Input
              aria-label="GenAI Studio prompt"
              value={genaiInput}
              onChange={(e) => setGenaiInput(e.target.value)}
              placeholder="Ask about your experiments, generate a draft strategy, or design an ML pipeline..."
            />
            <Button size="sm" onClick={handleSendGenAI} disabled={busy}>
              <Send className="mr-1.5 h-3.5 w-3.5" />
              Ask Assistant
            </Button>
          </div>

          <div className="mt-4 space-y-3">
            {genaiHistory.map((msg, idx) => (
              <div
                key={idx}
                className={`rounded-lg border p-3 text-xs ${
                  msg.role === "user"
                    ? "border-slate-700 bg-slate-900/40"
                    : msg.blocked
                      ? "border-rose-500/40 bg-rose-500/10"
                      : "border-sky-500/30 bg-slate-950/60"
                }`}
              >
                <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold uppercase text-slate-400">{msg.role}</span>
                  {msg.tool_calls && msg.tool_calls.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {msg.tool_calls.map((tc) => (
                        <Badge key={tc.tool} variant="neutral">
                          {tc.tool} ({tc.records_found})
                        </Badge>
                      ))}
                    </div>
                  )}
                </div>
                <div className="whitespace-pre-wrap leading-relaxed">{msg.content}</div>
                {msg.artifacts && Boolean(msg.artifacts.draft_strategy) && (
                  <div className="mt-2">
                    <Button size="sm" variant="secondary" onClick={() => onNavigateTab("strategy-lab")}>
                      Open Strategy Lab to Review & Backtest
                    </Button>
                  </div>
                )}
                {msg.artifacts && Boolean(msg.artifacts.draft_pipeline) && (
                  <div className="mt-2">
                    <Button size="sm" variant="secondary" onClick={() => onNavigateTab("ml-studio")}>
                      Configure in ML Studio
                    </Button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ==================== 2. MODEL REGISTRY ==================== */}
      {mode === "registry" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-sm font-semibold">Immutable Model Registry & Lifecycle Governance</div>
              <div className="text-xs text-slate-400">
                Lifecycle: {LIFECYCLE_STAGES.join(" → ")}
              </div>
            </div>
            <Badge variant="sky">{models.length} Registered Version(s)</Badge>
          </div>

          <div className="mb-3">
            <label className="mb-1 block text-xs text-slate-400">Governance / Approval Audit Note</label>
            <Input value={approvalNotes} onChange={(e) => setApprovalNotes(e.target.value)} />
          </div>

          {models.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-400">
              No models registered yet. Promote a completed experiment from Experiment Tracking.
            </div>
          ) : (
            <div className="space-y-3">
              {models.map((m) => {
                const valMetrics =
                  ((m.evaluation_metrics?.val as Record<string, unknown>) || {});
                return (
                  <div
                    key={m.id}
                    className="rounded-lg border border-slate-800 bg-slate-900/50 p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-bold text-slate-100">
                          {m.name} v{m.version}
                        </span>
                        <Badge variant="sky">{m.model_type}</Badge>
                        <Badge
                          variant={
                            m.lifecycle_stage === "approved" || m.lifecycle_stage === "deployed"
                              ? "emerald"
                              : m.lifecycle_stage === "archived"
                                ? "rose"
                                : "amber"
                          }
                        >
                          {m.lifecycle_stage.toUpperCase()}
                        </Badge>
                        <Badge
                          variant={m.approval_status === "approved" ? "emerald" : "neutral"}
                        >
                          approval: {m.approval_status}
                        </Badge>
                      </div>

                      <div className="flex gap-2">
                        {m.lifecycle_stage === "registered" && (
                          <Button
                            size="sm"
                            variant="default"
                            onClick={() => handleTransitionModel(m.id, "approved")}
                            disabled={busy}
                          >
                            <CheckCircle2 className="mr-1 h-3.5 w-3.5" />
                            Approve Model
                          </Button>
                        )}
                        {m.lifecycle_stage !== "archived" && (
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => handleTransitionModel(m.id, "archived")}
                            disabled={busy}
                          >
                            <Archive className="mr-1 h-3.5 w-3.5" />
                            Archive
                          </Button>
                        )}
                      </div>
                    </div>

                    <div className="mt-2 grid gap-2 font-mono text-[11px] text-slate-300 sm:grid-cols-4">
                      <div>Dataset: {m.dataset_version_label}</div>
                      <div>
                        Val Metric:{" "}
                        {m.task_type === "classification"
                          ? `ROC-AUC=${String(valMetrics.roc_auc ?? "—")}`
                          : `RMSE=${String(valMetrics.rmse ?? "—")}`}
                      </div>
                      <div>
                        OOS Net P&L: ${String(m.trading_metrics?.net_pnl_after_costs ?? "0")}
                      </div>
                      <div>Instruments: {m.supported_instruments.join(", ")}</div>
                    </div>
                    <div className="mt-1 font-mono text-[10px] text-slate-400">
                      Artifact SHA-256: {m.artifact_sha256.slice(0, 20)}… · Immutable Manifest:{" "}
                      {m.immutable_hash.slice(0, 20)}… · Code: {m.code_version}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* ==================== 3. DEPLOYMENT CENTER ==================== */}
      {mode === "deployments" && (
        <div className="space-y-4">
          <div className={`rounded-xl border p-4 ${cardSurface}`}>
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Rocket className="h-4 w-4 text-emerald-400" />
                <span className="text-sm font-semibold">
                  Model & Strategy Deployment Center (Paper · Sandbox · Gated Live)
                </span>
              </div>
              <Badge variant="emerald">7-Gate Pre-Deployment Validation</Badge>
            </div>

            <div className="grid gap-3 sm:grid-cols-4">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Deployment Name</label>
                <Input value={depName} onChange={(e) => setDepName(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Model Version</label>
                <select
                  aria-label="Deployment Model Version"
                  value={depModelId}
                  onChange={(e) => setDepModelId(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="">Latest Registered Model</option>
                  {models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name} v{m.version} ({m.lifecycle_stage})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Strategy Version</label>
                <select
                  aria-label="Deployment Strategy"
                  value={depStrategySource}
                  onChange={(e) => setDepStrategySource(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="builtin:ema_scalper">Built-in: ema_scalper v1</option>
                  <option value="builtin:crypto_momentum">Built-in: crypto_momentum v1</option>
                  <option value="builtin:equity_session_momentum">
                    Built-in: equity_session_momentum v1
                  </option>
                  {strategies.map((s) => (
                    <option key={s.id} value={`studio:${s.id}`}>
                      Studio: {s.name} v{s.version} ({s.validation_status})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Instrument</label>
                <select
                  aria-label="Deployment Instrument"
                  value={depSymbol}
                  onChange={(e) => {
                    const nextSym = e.target.value;
                    setDepSymbol(nextSym);
                    const base = nextSym.split("/")[0] || "";
                    if (
                      EQUITY_TICKERS.has(base) &&
                      (depStrategySource === "builtin:ema_scalper" ||
                        depStrategySource === "builtin:crypto_momentum")
                    ) {
                      setDepStrategySource("builtin:equity_session_momentum");
                    } else if (
                      !EQUITY_TICKERS.has(base) &&
                      depStrategySource === "builtin:equity_session_momentum"
                    ) {
                      setDepStrategySource("builtin:ema_scalper");
                    }
                  }}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  {instruments.map((sym) => (
                    <option key={sym} value={sym}>
                      {sym}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="mt-3 grid gap-3 sm:grid-cols-6">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Trading Mode</label>
                <select
                  aria-label="Deployment Mode"
                  value={depMode}
                  onChange={(e) => setDepMode(e.target.value as "paper" | "sandbox" | "live")}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="paper">Paper Trading</option>
                  <option value="sandbox">Exchange Sandbox</option>
                  <option value="live">Live Exchange (Approval Required)</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Inference Freq</label>
                <select
                  value={depFreq}
                  onChange={(e) => setDepFreq(e.target.value as "1m" | "5m" | "on_signal")}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="1m">1m bar close</option>
                  <option value="5m">5m bar close</option>
                  <option value="on_signal">On strategy signal</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Capital ($)</label>
                <Input value={depCapital} onChange={(e) => setDepCapital(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Stop Loss %</label>
                <Input value={depSlPct} onChange={(e) => setDepSlPct(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Take Profit %</label>
                <Input value={depTpPct} onChange={(e) => setDepTpPct(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Daily Loss Cap ($)</label>
                <Input value={depDailyLoss} onChange={(e) => setDepDailyLoss(e.target.value)} />
              </div>
            </div>

            {depMode === "live" && (
              <div className="mt-3 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs">
                <div className="font-semibold text-rose-300">
                  Live Deployment Explicit Risk Approval Gate
                </div>
                <div className="mt-1 text-slate-300">
                  Requires APPROVED model version, active exchange account,{" "}
                  <code className="font-mono">SCALPER_LIVE_TRADING_ENABLED=true</code>, approved
                  instrument, and exact confirmation phrase{" "}
                  <code className="font-mono">I ACCEPT LIVE TRADING RISK</code>.
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-3">
                  <Input
                    value={livePhrase}
                    onChange={(e) => setLivePhrase(e.target.value)}
                    placeholder="Type I ACCEPT LIVE TRADING RISK"
                    className="max-w-xs"
                  />
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={liveAck}
                      onChange={(e) => setLiveAck(e.target.checked)}
                    />
                    I acknowledge real capital loss risk
                  </label>
                </div>
              </div>
            )}

            <div className="mt-3 flex gap-2">
              <Button size="sm" variant="secondary" onClick={handlePrecheck} disabled={busy}>
                Run Pre-Deployment Validation
              </Button>
              <Button size="sm" onClick={handleDeploy} disabled={busy}>
                <Rocket className="mr-1.5 h-3.5 w-3.5" />
                Deploy Model & Strategy
              </Button>
            </div>

            {precheckOut && (
              <div className="mt-3 grid gap-1.5 rounded-lg border border-slate-800 bg-slate-950/50 p-3 text-xs sm:grid-cols-2">
                {precheckOut.checks.map((c) => (
                  <div key={c.name} className="flex items-start justify-between gap-2">
                    <span className="font-mono">{c.name}</span>
                    <span className={c.passed ? "text-emerald-400" : "text-rose-400"}>
                      {c.passed ? "PASS" : `FAIL: ${c.detail}`}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Active & Historical Deployments */}
          <div className={`rounded-xl border p-4 ${cardSurface}`}>
            <div className="mb-3 text-sm font-semibold">Deployments, Controls & Rollback</div>
            {deployments.length === 0 ? (
              <div className="text-xs text-slate-400">No Studio deployments created yet.</div>
            ) : (
              <div className="space-y-3">
                {deployments.map((d) => (
                  <div
                    key={d.id}
                    className="rounded-lg border border-slate-800 bg-slate-900/50 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-bold">{d.name}</span>
                        <Badge variant="sky">
                          {d.exchange}:{d.symbol}
                        </Badge>
                        <Badge variant={d.mode === "live" ? "rose" : "amber"}>
                          {d.mode.toUpperCase()}
                        </Badge>
                        <Badge variant={d.status === "active" ? "emerald" : "neutral"}>
                          {d.status}
                        </Badge>
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {d.status === "active" && (
                          <>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => handleControlDeployment(d.id, "pause")}
                            >
                              <Pause className="mr-1 h-3 w-3" />
                              Pause
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              onClick={() => handleControlDeployment(d.id, "stop")}
                            >
                              <Square className="mr-1 h-3 w-3" />
                              Stop
                            </Button>
                          </>
                        )}
                        {d.status !== "active" && (
                          <Button
                            size="sm"
                            variant="default"
                            onClick={() => handleControlDeployment(d.id, "restart")}
                          >
                            <Play className="mr-1 h-3 w-3" />
                            Restart
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => handleRollbackDeployment(d.id)}
                        >
                          <RotateCcw className="mr-1 h-3 w-3" />
                          Roll Back Model
                        </Button>
                      </div>
                    </div>
                    <div className="mt-2 max-h-20 overflow-auto rounded bg-slate-950 p-2 font-mono text-[10px] text-slate-400">
                      {d.logs.map((l, idx) => (
                        <div key={idx}>{l}</div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ==================== 4. MODEL MONITORING ==================== */}
      {mode === "monitoring" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-sky-400" />
              <span className="text-sm font-semibold">
                Deployed Model Monitoring — Latency, PSI Drift & Independent Risk Guard
              </span>
            </div>
            <div className="flex items-center gap-2">
              <select
                value={monDeploymentId}
                onChange={(e) => setMonDeploymentId(e.target.value)}
                className="rounded-lg border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
              >
                {deployments.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} ({d.symbol} · {d.status})
                  </option>
                ))}
              </select>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => loadMonitoringSnapshot()}
                disabled={busy}
              >
                Refresh Telemetry
              </Button>
            </div>
          </div>

          {!snapshot ? (
            <div className="py-6 text-center text-xs text-slate-400">
              Deploy a model to Paper or Sandbox mode to monitor live inference latency and feature drift.
            </div>
          ) : (
            <div className="space-y-4">
              {/* Independent Risk Control Banner */}
              <div className="flex items-center justify-between rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-emerald-400" />
                  <span>{snapshot.independent_risk_controls.note}</span>
                </div>
                <Badge variant="emerald">RiskEngine Active</Badge>
              </div>

              {snapshot.alerts.active_breaches.length > 0 && (
                <div className="space-y-1 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs">
                  <div className="flex items-center gap-1.5 font-semibold text-rose-300">
                    <ShieldAlert className="h-4 w-4" />
                    Active Drift / Telemetry Breaches ({snapshot.alerts.active_breaches.length})
                  </div>
                  {snapshot.alerts.active_breaches.map((b) => (
                    <div key={b.code} className="text-rose-200">
                      [{b.severity.toUpperCase()}] {b.message}
                    </div>
                  ))}
                </div>
              )}

              {/* Telemetry KPIs */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-6">
                {[
                  ["Predictions / hr", String(snapshot.telemetry.predictions_per_hour)],
                  ["Latency (ms)", `${snapshot.telemetry.inference_latency_ms} ms`],
                  ["Mean Confidence", String(snapshot.telemetry.mean_confidence)],
                  ["Max Feature PSI", String(snapshot.drift.max_feature_psi)],
                  ["Prediction PSI", String(snapshot.drift.prediction_psi)],
                  ["Trading Net P&L", `$${snapshot.trading_performance.net_pnl_quote}`],
                ].map(([lbl, val]) => (
                  <div key={lbl} className="rounded-lg border border-slate-800 bg-slate-900/50 p-2.5">
                    <div className="text-[10px] uppercase text-slate-400">{lbl}</div>
                    <div className="mt-0.5 font-mono text-sm font-semibold">{val}</div>
                  </div>
                ))}
              </div>

              <div className="grid gap-4 lg:grid-cols-2">
                <div>
                  <div className="mb-2 text-xs font-semibold">
                    Feature Drift (Population Stability Index — PSI)
                  </div>
                  <HorizontalBarChart
                    maxValue={0.5}
                    items={snapshot.drift.feature_distributions.map((f) => ({
                      label: f.feature,
                      value: f.psi,
                      badge: f.status,
                      tone:
                        f.status === "critical"
                          ? "rose"
                          : f.status === "watch"
                            ? "amber"
                            : "emerald",
                    }))}
                  />
                </div>

                <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-900/40 p-3 text-xs">
                  <div className="font-semibold">Configurable Drift & Latency Alert Policy</div>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">Max Feature PSI</label>
                      <Input value={maxFeaturePsi} onChange={(e) => setMaxFeaturePsi(e.target.value)} />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">Max Prediction PSI</label>
                      <Input value={maxPredPsi} onChange={(e) => setMaxPredPsi(e.target.value)} />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">Min Mean Confidence</label>
                      <Input value={minConfMean} onChange={(e) => setMinConfMean(e.target.value)} />
                    </div>
                    <div>
                      <label className="mb-1 block text-[11px] text-slate-400">Max Latency (ms)</label>
                      <Input value={maxLatencyMs} onChange={(e) => setMaxLatencyMs(e.target.value)} />
                    </div>
                  </div>
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={autoSuspend}
                      onChange={(e) => setAutoSuspend(e.target.checked)}
                    />
                    Auto-suspend model deployment on alert breach (keeps independent risk caps intact)
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" onClick={handleSaveAlertThresholds} disabled={busy}>
                      Save Alert Policy
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => handleControlDeployment(snapshot.deployment_id, "pause")}
                    >
                      Suspend Deployment
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => handleRollbackDeployment(snapshot.deployment_id)}
                    >
                      Roll Back Model
                    </Button>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* ==================== 5. STUDIO SETTINGS ==================== */}
      {mode === "settings" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-3 text-sm font-semibold">
            AI Trading Studio Workbench Settings, Quotas & Runtime Capabilities
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="space-y-3 rounded-lg border border-slate-800 bg-slate-900/40 p-3 text-xs">
              <div className="font-semibold">Workbench Appearance</div>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  variant={theme === "dark" ? "default" : "secondary"}
                  onClick={() => onToggleTheme("dark")}
                >
                  <Moon className="mr-1.5 h-3.5 w-3.5" />
                  Dark Trading Theme
                </Button>
                <Button
                  size="sm"
                  variant={theme === "light" ? "default" : "secondary"}
                  onClick={() => onToggleTheme("light")}
                >
                  <Sun className="mr-1.5 h-3.5 w-3.5" />
                  Light Research Theme
                </Button>
              </div>
            </div>

            <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-900/40 p-3 text-xs">
              <div className="font-semibold">Isolated Code Sandbox & Security Policy</div>
              <div>
                Worker Timeout:{" "}
                <span className="font-mono">
                  {overview?.capabilities.runtime_flags.sandbox_timeout_s ?? 8}s
                </span>{" "}
                · Memory Quota:{" "}
                <span className="font-mono">
                  {overview?.capabilities.runtime_flags.sandbox_max_mem_mb ?? 384} MB
                </span>
              </div>
              <div>
                Allowed Python Imports:{" "}
                <code className="font-mono">math, statistics, decimal, typing, dataclasses</code>
              </div>
              <div>
                Live Trading Global Flag:{" "}
                <Badge
                  variant={
                    overview?.capabilities.runtime_flags.live_trading_enabled ? "rose" : "emerald"
                  }
                >
                  {overview?.capabilities.runtime_flags.live_trading_enabled
                    ? "ENABLED"
                    : "LOCKED OFF (SAFE DEFAULT)"}
                </Badge>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
