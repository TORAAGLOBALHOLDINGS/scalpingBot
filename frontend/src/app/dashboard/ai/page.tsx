"use client";

import {
  AlertTriangle,
  BarChart3,
  BrainCircuit,
  CheckCircle2,
  Clock,
  Cpu,
  History,
  RefreshCw,
  Sparkles,
  TrendingUp,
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
  ModelStatusResponse,
  ModelVersionInfo,
  PredictionsResponse,
  RetrainJobResponse,
} from "@/lib/types";
import { fmtDateTime, fmtPct, fmtSignedUsd, pnlColorClass } from "@/lib/utils";

interface ReliabilityBin {
  count: number;
  bin_low: number;
  bin_high: number;
  empirical_rate: number;
  mean_predicted: number;
}

interface FoldMetricsView {
  sample_count?: number;
  positive_count?: number;
  positive_rate?: number;
  roc_auc?: number | null;
  pr_auc?: number | null;
  log_loss?: number | null;
  brier_score?: number | null;
  climatology_brier?: number | null;
  ece?: number | null;
  threshold?: number;
  threshold_accuracy?: number | null;
  threshold_pass_rate?: number | null;
  threshold_precision?: number | null;
  reliability_curve?: ReliabilityBin[];
}

function statusBadgeVariant(status: ModelVersionInfo["status"]) {
  if (status === "active") return "emerald" as const;
  if (status === "rejected") return "rose" as const;
  if (status === "candidate") return "sky" as const;
  return "neutral" as const;
}

function fmtNum(v: unknown, digits = 4): string {
  return typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "—";
}

function ModelSummaryCard({
  title,
  model,
  selected,
  onSelect,
}: {
  title: string;
  model: ModelVersionInfo | null;
  selected: boolean;
  onSelect: (m: ModelVersionInfo) => void;
}) {
  const testMetrics = (model?.metrics?.test ?? {}) as FoldMetricsView;
  const gate = (model?.metrics?.promotion_gate ?? {}) as Record<string, unknown>;
  const reasons = Array.isArray(gate.reasons) ? (gate.reasons as string[]) : [];

  return (
    <Card className={selected ? "border-sky-500/50" : undefined}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Cpu className="h-4 w-4 text-sky-400" />
          {title}
        </CardTitle>
        <div className="flex items-center gap-2">
          {model ? (
            <>
              <Badge variant={statusBadgeVariant(model.status)}>
                {model.status} · v{model.version}
              </Badge>
              <Button size="sm" variant="secondary" onClick={() => onSelect(model)}>
                {selected ? "Inspecting" : "Inspect Metrics"}
              </Button>
            </>
          ) : (
            <Badge variant="neutral">None Registered</Badge>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        {!model ? (
          <p className="py-4 text-slate-400">
            No trained model artifact in this slot yet. Train a model via CLI (`scalper.cli
            train-model`) or the admin training panel below.
          </p>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3 rounded-lg border border-border bg-elevated/60 p-3 font-mono">
              <div>
                <div className="text-[11px] text-slate-400">Algorithm / Calibrator</div>
                <div className="text-slate-100">
                  {model.algorithm} ({model.calibration ?? "none"})
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">JSON Artifact SHA-256</div>
                <div className="text-slate-300" title={model.artifact_sha256}>
                  {model.artifact_sha256.slice(0, 16)}…
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">Out-of-Sample ROC-AUC</div>
                <div className="font-semibold text-white">{fmtNum(testMetrics.roc_auc)}</div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">Test Brier / ECE</div>
                <div className="text-slate-200">
                  {fmtNum(testMetrics.brier_score)} / {fmtNum(testMetrics.ece)}
                </div>
              </div>
            </div>

            <div className="font-mono text-[11px] text-slate-400">
              Purged Test Window: {fmtDateTime(model.test_start)} → {fmtDateTime(model.test_end)}
            </div>

            {reasons.length > 0 && (
              <div
                className={`space-y-1 rounded border p-2.5 text-[11px] ${
                  gate.passed === true
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                    : "border-amber-500/30 bg-amber-500/10 text-amber-200"
                }`}
              >
                <div className="font-semibold">
                  Promotion Gate ({gate.passed === true ? "PASSED" : "HELD BACK"}):
                </div>
                <ul className="list-disc pl-4">
                  {reasons.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function ModelDeepInspector({ model }: { model: ModelVersionInfo }) {
  const trainM = (model.metrics?.train ?? {}) as FoldMetricsView;
  const valM = (model.metrics?.val ?? {}) as FoldMetricsView;
  const testM = (model.metrics?.test ?? {}) as FoldMetricsView;
  const purged = (model.metrics?.purged_split ?? {}) as Record<string, unknown>;
  const econ = (model.metrics?.economic_test ?? {}) as Record<string, unknown>;
  const importancesRaw = (model.metrics?.feature_importances ?? {}) as Record<string, number>;

  const sortedImportances = Object.entries(importancesRaw)
    .filter(([, v]) => typeof v === "number" && Number.isFinite(v))
    .sort((a, b) => b[1] - a[1]);
  const maxImp = sortedImportances[0]?.[1] || 1;

  const reliabilityBins = Array.isArray(testM.reliability_curve)
    ? testM.reliability_curve
    : [];

  const folds: Array<{ label: string; window: string; m: FoldMetricsView }> = [
    {
      label: "Train (60%)",
      window: `${fmtDateTime(model.train_start)} → ${fmtDateTime(model.train_end)}`,
      m: trainM,
    },
    {
      label: "Validation (20% · Calibrator Fit)",
      window: `${fmtDateTime(model.val_start)} → ${fmtDateTime(model.val_end)}`,
      m: valM,
    },
    {
      label: "Purged Test (20% · Out-of-Sample Gate)",
      window: `${fmtDateTime(model.test_start)} → ${fmtDateTime(model.test_end)}`,
      m: testM,
    },
  ];

  return (
    <Card data-testid="model-deep-inspector">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BarChart3 className="h-4 w-4 text-sky-400" />
          Training &amp; Evaluation Metrics Inspector — {model.name} v{model.version}
        </CardTitle>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={statusBadgeVariant(model.status)}>{model.status}</Badge>
          <Badge variant="sky">
            {model.algorithm} · {model.calibration ?? "uncalibrated"}
          </Badge>
          <span className="font-mono text-xs text-slate-400">
            Trained {fmtDateTime(model.created_at)}
          </span>
        </div>
      </CardHeader>
      <CardContent className="space-y-6 text-xs">
        {/* Fold Comparison Table */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold text-slate-200">
              Chronological Purged &amp; Embargoed Fold Metrics
            </div>
            <div className="font-mono text-[11px] text-slate-400">
              Embargo: {String(purged.embargo_bars ?? 15)} bars · Purged Train:{" "}
              {String(purged.purged_train_samples ?? 0)} · Purged Val:{" "}
              {String(purged.purged_val_samples ?? 0)}
            </div>
          </div>

          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full text-left font-mono text-xs">
              <thead className="bg-elevated/80 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-3 py-2">Fold</th>
                  <th className="px-3 py-2 text-right">Samples</th>
                  <th className="px-3 py-2 text-right">Positives</th>
                  <th className="px-3 py-2 text-right">ROC-AUC</th>
                  <th className="px-3 py-2 text-right">PR-AUC</th>
                  <th className="px-3 py-2 text-right">Log Loss</th>
                  <th className="px-3 py-2 text-right">Brier (vs Clim.)</th>
                  <th className="px-3 py-2 text-right">ECE</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {folds.map((f) => (
                  <tr key={f.label} className="hover:bg-elevated/40">
                    <td className="px-3 py-2.5">
                      <div className="font-sans font-medium text-slate-200">{f.label}</div>
                      <div className="text-[10px] text-slate-400">{f.window}</div>
                    </td>
                    <td className="px-3 py-2.5 text-right text-slate-200">
                      {f.m.sample_count?.toLocaleString() ?? "—"}
                    </td>
                    <td className="px-3 py-2.5 text-right text-slate-300">
                      {f.m.positive_count?.toLocaleString() ?? "—"} (
                      {f.m.positive_rate != null ? fmtPct(f.m.positive_rate, 1, true) : "—"})
                    </td>
                    <td className="px-3 py-2.5 text-right font-semibold text-white">
                      {fmtNum(f.m.roc_auc)}
                    </td>
                    <td className="px-3 py-2.5 text-right text-slate-300">
                      {fmtNum(f.m.pr_auc)}
                    </td>
                    <td className="px-3 py-2.5 text-right text-slate-300">
                      {fmtNum(f.m.log_loss)}
                    </td>
                    <td className="px-3 py-2.5 text-right text-slate-200">
                      {fmtNum(f.m.brier_score)}{" "}
                      <span className="text-slate-400">({fmtNum(f.m.climatology_brier)})</span>
                    </td>
                    <td className="px-3 py-2.5 text-right text-sky-300">{fmtNum(f.m.ece)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Held-Out Economic Lift + Calibration Reliability Curve + Feature Importances */}
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-4">
            {/* Economic Evaluation on Held-Out Test Set */}
            <div className="space-y-2 rounded-lg border border-border bg-elevated/50 p-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-1.5 font-semibold text-slate-200">
                  <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
                  Out-of-Sample Economic Filter Evaluation
                </div>
                <Badge variant="amber">Hypothetical Test Fold</Badge>
              </div>
              <div className="grid grid-cols-3 gap-3 pt-1 font-mono">
                <div>
                  <div className="text-[11px] text-slate-400">Unfiltered Baseline</div>
                  <div className={pnlColorClass(econ.baseline_net_pnl as string | undefined)}>
                    {fmtSignedUsd(econ.baseline_net_pnl as string | undefined)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {String(econ.baseline_trades ?? 0)} trades
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">AI-Filtered Net P&amp;L</div>
                  <div className={pnlColorClass(econ.filtered_net_pnl as string | undefined)}>
                    {fmtSignedUsd(econ.filtered_net_pnl as string | undefined)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {String(econ.filtered_trades ?? 0)} trades
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Net P&amp;L Lift</div>
                  <div
                    className={`font-bold ${pnlColorClass(econ.net_pnl_lift as string | undefined)}`}
                  >
                    {fmtSignedUsd(econ.net_pnl_lift as string | undefined)}
                  </div>
                  <div className="text-[10px] text-slate-400">after fees &amp; slippage</div>
                </div>
              </div>
            </div>

            {/* Calibration Reliability Diagram */}
            <div className="space-y-2.5 rounded-lg border border-border bg-elevated/50 p-4">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-slate-200">
                  Test Calibration Reliability Curve
                </span>
                <span className="font-mono text-[11px] text-slate-400">
                  Predicted (sky) vs Empirical Win % (emerald)
                </span>
              </div>

              {reliabilityBins.length === 0 ? (
                <p className="text-slate-400">No reliability curve bins recorded.</p>
              ) : (
                <div className="space-y-2.5 font-mono">
                  {reliabilityBins.map((b) => (
                    <div key={`${b.bin_low}-${b.bin_high}`} className="space-y-1">
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="text-slate-300">
                          Bin {(b.bin_low * 100).toFixed(0)}–{(b.bin_high * 100).toFixed(0)}% (n=
                          {b.count})
                        </span>
                        <span className="text-slate-300">
                          Pred{" "}
                          <strong className="text-sky-300">
                            {(b.mean_predicted * 100).toFixed(1)}%
                          </strong>{" "}
                          · Actual{" "}
                          <strong className="text-emerald-300">
                            {(b.empirical_rate * 100).toFixed(1)}%
                          </strong>
                        </span>
                      </div>
                      <div className="space-y-1">
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                          <div
                            className="h-full bg-sky-400"
                            style={{ width: `${Math.min(100, b.mean_predicted * 100)}%` }}
                          />
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                          <div
                            className="h-full bg-emerald-400"
                            style={{ width: `${Math.min(100, b.empirical_rate * 100)}%` }}
                          />
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Top Feature Importances */}
          <div className="space-y-2.5 rounded-lg border border-border bg-elevated/50 p-4">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-slate-200">
                Feature Importances ({sortedImportances.length} features)
              </span>
              <span className="font-mono text-[11px] text-slate-400">
                Label: TP {String(model.label_spec?.take_profit_pct ?? "—")}% / SL{" "}
                {String(model.label_spec?.stop_loss_pct ?? "—")}% /{" "}
                {String(model.label_spec?.horizon_bars ?? "—")}x
                {String(model.label_spec?.candle_interval ?? "1m")}
              </span>
            </div>

            {sortedImportances.length === 0 ? (
              <p className="text-slate-400">No feature importance vector recorded.</p>
            ) : (
              <div className="max-h-80 space-y-2 overflow-y-auto pr-1 font-mono">
                {sortedImportances.map(([feat, weight]) => (
                  <div key={feat} className="space-y-0.5">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="text-slate-200">{feat}</span>
                      <span className="text-slate-400">{(weight * 100).toFixed(2)}%</span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                      <div
                        className="h-full bg-sky-400/90"
                        style={{ width: `${Math.min(100, (weight / maxImp) * 100)}%` }}
                      />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </CardContent>
    </Card>
  );
}

export default function AIInsightsPage() {
  const { user } = useAuth();
  const [statusData, setStatusData] = useState<ModelStatusResponse | null>(null);
  const [versions, setVersions] = useState<ModelVersionInfo[]>([]);
  const [selectedModel, setSelectedModel] = useState<ModelVersionInfo | null>(null);
  const [predictions, setPredictions] = useState<PredictionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [retraining, setRetraining] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [retrainMsg, setRetrainMsg] = useState<string | null>(null);

  // Admin retrain inputs
  const [candleInterval, setCandleInterval] = useState<"1m" | "5m">("1m");
  const [lookbackDays, setLookbackDays] = useState("30");
  const [algorithm, setAlgorithm] = useState<"xgboost" | "logreg">("xgboost");
  const [calibration, setCalibration] = useState<"auto" | "isotonic" | "sigmoid">("auto");
  const [tpPct, setTpPct] = useState("0.30");
  const [slPct, setSlPct] = useState("0.20");
  const [horizonBars, setHorizonBars] = useState("15");
  const [makerFeeRate, setMakerFeeRate] = useState("0.0000");
  const [takerFeeRate, setTakerFeeRate] = useState("0.0005");
  const [threshold, setThreshold] = useState("0.55");
  const [candidateOnly, setCandidateOnly] = useState(true);

  const loadAi = useCallback(async (preferModelId?: string) => {
    setError(null);
    setLoading(true);
    try {
      const [st, preds, history] = await Promise.all([
        apiFetch<ModelStatusResponse>("/api/ai/model-status"),
        apiFetch<PredictionsResponse>("/api/ai/predictions?limit=50"),
        apiFetch<ModelVersionInfo[]>("/api/ai/models?limit=25").catch(() => []),
      ]);
      setStatusData(st);
      setPredictions(preds);
      setVersions(history);

      const target =
        (preferModelId ? history.find((m) => m.id === preferModelId) : null) ??
        st.active_model ??
        st.latest_version ??
        history[0] ??
        null;
      setSelectedModel((prev) =>
        preferModelId ? target : (prev && history.find((m) => m.id === prev.id)) ?? target
      );
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load AI model status.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAi();
  }, [loadAi]);

  useEffect(() => {
    if (!retraining) {
      setElapsedSec(0);
      return;
    }
    const started = Date.now();
    const id = setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - started) / 100) / 10);
    }, 200);
    return () => clearInterval(id);
  }, [retraining]);

  const handleRetrain = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setRetrainMsg(null);
    setRetraining(true);
    try {
      // POST /api/ai/retrain returns 202 RetrainJobResponse (or direct ModelVersionInfo in mocks)
      const submitted = await apiFetch<RetrainJobResponse | ModelVersionInfo>("/api/ai/retrain", {
        method: "POST",
        body: JSON.stringify({
          symbol: "BTC/USD",
          candle_interval: candleInterval,
          lookback_days: Number(lookbackDays),
          algorithm,
          calibration,
          take_profit_pct: tpPct,
          stop_loss_pct: slPct,
          horizon_bars: Number(horizonBars),
          maker_fee_rate: makerFeeRate,
          taker_fee_rate: takerFeeRate,
          confidence_threshold: threshold,
          candidate_only: candidateOnly,
          auto_promote: true,
        }),
      });
      let trained: ModelVersionInfo | null = null;
      if ("job_id" in submitted) {
        let job = submitted;
        for (
          let poll = 0;
          (job.status === "pending" || job.status === "running") && poll < 300;
          poll += 1
        ) {
          await new Promise((resolve) => setTimeout(resolve, 800));
          job = await apiFetch<RetrainJobResponse>(`/api/ai/jobs/${job.job_id}`);
        }
        if (job.status === "failed") {
          throw new Error(job.error || "Model training job failed.");
        }
        if (!job.model_version) {
          throw new Error("Model training is still queued in worker; refresh in a moment.");
        }
        trained = job.model_version;
      } else {
        trained = submitted;
      }
      const promoted = trained.status === "active";
      const testAuc = (trained.metrics?.test as FoldMetricsView | undefined)?.roc_auc;
      setRetrainMsg(
        `Trained ${trained.name} v${trained.version} (${trained.status.toUpperCase()}${
          typeof testAuc === "number" ? ` · Test ROC-AUC ${testAuc.toFixed(4)}` : ""
        }) — ${
          promoted
            ? "passed promotion gate and activated."
            : "evaluated and held back by out-of-sample promotion gate."
        }`
      );
      setSelectedModel(trained);
      await loadAi(trained.id);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Model training failed."
      );
    } finally {
      setRetraining(false);
    }
  };

  const regime = statusData?.market_regime;
  const stats = predictions?.stats ?? statusData?.recent_prediction_stats;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">
            AI Signal Filter &amp; Market Regime Insights
          </h1>
          <p className="text-xs text-slate-400">
            Calibrated cost-aware triple-barrier probability model. Decision-support filter only —
            risk controls and hard stops retain unconditional veto authority.
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={() => void loadAi()} disabled={loading}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      <ErrorBanner message={error} />

      {retraining && (
        <div
          role="status"
          className="flex items-center justify-between rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-3 text-xs text-sky-200"
        >
          <div className="flex items-center gap-2.5">
            <RefreshCw className="h-4 w-4 animate-spin text-sky-400" />
            <span>
              <strong>Walk-Forward Training in Progress:</strong> Building 19-feature streaming
              matrix ({lookbackDays}d BTC/USD {candleInterval}), fitting {algorithm.toUpperCase()} +{" "}
              {calibration} calibration, and running purged net-of-fee promotion gate…
            </span>
          </div>
          <span className="font-mono font-semibold text-sky-300">
            <Clock className="mr-1 inline h-3.5 w-3.5" />
            {elapsedSec.toFixed(1)}s
          </span>
        </div>
      )}

      {retrainMsg && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          <span>{retrainMsg}</span>
        </div>
      )}

      {/* Risk Warnings */}
      {statusData && statusData.risk_warnings.length > 0 && (
        <div className="space-y-2 rounded-lg border border-amber-500/35 bg-amber-500/10 p-4 text-xs text-amber-200">
          <div className="flex items-center gap-2 font-semibold">
            <AlertTriangle className="h-4 w-4 text-amber-400" />
            AI &amp; Market Regime Warnings
          </div>
          <ul className="list-disc space-y-1 pl-5">
            {statusData.risk_warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Current Market Regime & Realized Calibration Strip */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Current Market Regime
            </CardTitle>
            <Badge
              variant={
                regime?.trend === "uptrend"
                  ? "emerald"
                  : regime?.trend === "downtrend"
                    ? "rose"
                    : "sky"
              }
            >
              {regime?.trend ?? "unknown"}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-1 font-mono text-xs">
            <div className="text-lg font-bold uppercase text-white">
              Vol: {regime?.volatility_regime ?? "unknown"}
            </div>
            <div className="text-slate-400">
              ATR: {regime?.atr_pct != null ? fmtPct(regime.atr_pct, 3, false) : "—"} · RSI(14):{" "}
              {regime?.rsi_14 != null ? regime.rsi_14.toFixed(1) : "—"}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Latest Model Confidence
            </CardTitle>
            <Badge variant="sky">P(Net TP &gt; Costs)</Badge>
          </CardHeader>
          <CardContent className="space-y-1 font-mono">
            <div className="text-2xl font-bold text-white">
              {regime?.latest_model_confidence != null
                ? fmtPct(regime.latest_model_confidence, 1, true)
                : "—"}
            </div>
            <div className="text-xs text-slate-400">
              1h Realized Vol (ann.):{" "}
              {regime?.realized_vol_1h != null ? fmtPct(regime.realized_vol_1h, 1, true) : "—"}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Recent Prediction Accuracy
            </CardTitle>
            <Badge variant="neutral">{stats?.realized_count ?? 0} Scored</Badge>
          </CardHeader>
          <CardContent className="space-y-1 font-mono">
            <div className="text-2xl font-bold text-white">
              {stats?.recent_accuracy != null ? fmtPct(stats.recent_accuracy, 1, true) : "—"}
            </div>
            <div className="text-xs text-slate-400">
              Passed Precision:{" "}
              {stats?.passed_precision != null ? fmtPct(stats.passed_precision, 1, true) : "—"}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Live Brier Calibration
            </CardTitle>
            <Badge variant="neutral">{stats?.total_predictions ?? 0} Total</Badge>
          </CardHeader>
          <CardContent className="space-y-1 font-mono">
            <div className="text-2xl font-bold text-white">
              {stats?.brier_score != null ? stats.brier_score.toFixed(4) : "—"}
            </div>
            <div className="text-xs text-slate-400">
              Empirical Win Rate:{" "}
              {stats?.empirical_win_rate != null ? fmtPct(stats.empirical_win_rate, 1, true) : "—"}
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Admin Retrain Control */}
      {user?.role === "admin" && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-sky-400" />
              Admin Walk-Forward Model Training (Purged + Embargoed)
            </CardTitle>
            <Badge variant="sky">Admin Only</Badge>
          </CardHeader>
          <CardContent>
            <form onSubmit={handleRetrain} className="space-y-4">
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <div className="grid grid-cols-2 gap-2">
                  <div className="space-y-1.5">
                    <label htmlFor="ml-int" className="text-xs font-medium text-slate-300">
                      Candle
                    </label>
                    <Select
                      id="ml-int"
                      value={candleInterval}
                      onChange={(e) => setCandleInterval(e.target.value as "1m" | "5m")}
                    >
                      <option value="1m">1m</option>
                      <option value="5m">5m</option>
                    </Select>
                  </div>
                  <div className="space-y-1.5">
                    <label htmlFor="ml-days" className="text-xs font-medium text-slate-300">
                      Days
                    </label>
                    <Input
                      id="ml-days"
                      type="number"
                      min="1"
                      max="365"
                      step="1"
                      value={lookbackDays}
                      onChange={(e) => setLookbackDays(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="ml-algo" className="text-xs font-medium text-slate-300">
                    Algorithm
                  </label>
                  <Select
                    id="ml-algo"
                    value={algorithm}
                    onChange={(e) => setAlgorithm(e.target.value as "xgboost" | "logreg")}
                  >
                    <option value="xgboost">XGBoost (Pure JSON Booster)</option>
                    <option value="logreg">L2 Logistic Regression</option>
                  </Select>
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="ml-cal" className="text-xs font-medium text-slate-300">
                    Validation Calibration
                  </label>
                  <Select
                    id="ml-cal"
                    value={calibration}
                    onChange={(e) =>
                      setCalibration(e.target.value as "auto" | "isotonic" | "sigmoid")
                    }
                  >
                    <option value="auto">Auto (Best Val Brier)</option>
                    <option value="isotonic">Isotonic Regression</option>
                    <option value="sigmoid">Platt Sigmoid</option>
                  </Select>
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="ml-thr" className="text-xs font-medium text-slate-300">
                    Eval Confidence Threshold
                  </label>
                  <Input
                    id="ml-thr"
                    type="number"
                    min="0.05"
                    max="0.95"
                    step="0.01"
                    value={threshold}
                    onChange={(e) => setThreshold(e.target.value)}
                    className="font-mono"
                  />
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="ml-tp" className="text-xs font-medium text-slate-300">
                    Barrier Take-Profit (%)
                  </label>
                  <Input
                    id="ml-tp"
                    type="number"
                    min="0.05"
                    max="10"
                    step="0.05"
                    value={tpPct}
                    onChange={(e) => setTpPct(e.target.value)}
                    className="font-mono"
                  />
                </div>

                <div className="space-y-1.5">
                  <label htmlFor="ml-sl" className="text-xs font-medium text-slate-300">
                    Barrier Stop-Loss (%)
                  </label>
                  <Input
                    id="ml-sl"
                    type="number"
                    min="0.05"
                    max="10"
                    step="0.05"
                    value={slPct}
                    onChange={(e) => setSlPct(e.target.value)}
                    className="font-mono"
                  />
                </div>

                <div className="grid grid-cols-3 gap-2">
                  <div className="space-y-1.5">
                    <label htmlFor="ml-hor" className="text-xs font-medium text-slate-300">
                      Horizon
                    </label>
                    <Input
                      id="ml-hor"
                      type="number"
                      min="2"
                      max="240"
                      value={horizonBars}
                      onChange={(e) => setHorizonBars(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label htmlFor="ml-maker-fee" className="text-xs font-medium text-slate-300">
                      Maker Fee
                    </label>
                    <Input
                      id="ml-maker-fee"
                      type="number"
                      min="0"
                      max="0.05"
                      step="0.0001"
                      value={makerFeeRate}
                      onChange={(e) => setMakerFeeRate(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                  <div className="space-y-1.5">
                    <label htmlFor="ml-taker-fee" className="text-xs font-medium text-slate-300">
                      Taker Fee
                    </label>
                    <Input
                      id="ml-taker-fee"
                      type="number"
                      min="0"
                      max="0.05"
                      step="0.0001"
                      value={takerFeeRate}
                      onChange={(e) => setTakerFeeRate(e.target.value)}
                      className="font-mono"
                    />
                  </div>
                </div>

                <div className="flex items-end">
                  <Button
                    type="submit"
                    className="w-full"
                    disabled={retraining}
                    data-testid="train-model-btn"
                  >
                    {retraining ? `Training (${elapsedSec.toFixed(1)}s)…` : "Train & Evaluate Candidate"}
                  </Button>
                </div>
              </div>

              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={candidateOnly}
                  onChange={(e) => setCandidateOnly(e.target.checked)}
                  className="rounded border-slate-600"
                />
                <span>
                  Meta-label candidate strategy bars only (requires longer history so &gt;= 30 signals
                  populate purged folds)
                </span>
              </label>
            </form>
          </CardContent>
        </Card>
      )}

      {/* Active & Latest Model Registry Cards */}
      <div className="grid gap-6 lg:grid-cols-2">
        <ModelSummaryCard
          title="Active Promoted Model"
          model={statusData?.active_model ?? null}
          selected={
            !!selectedModel && selectedModel.id === statusData?.active_model?.id
          }
          onSelect={setSelectedModel}
        />
        <ModelSummaryCard
          title="Latest Trained Version"
          model={statusData?.latest_version ?? null}
          selected={
            !!selectedModel && selectedModel.id === statusData?.latest_version?.id
          }
          onSelect={setSelectedModel}
        />
      </div>

      {/* Deep Evaluation Metrics, Calibration Curve & Feature Importances */}
      {selectedModel && <ModelDeepInspector model={selectedModel} />}

      {/* Model Training & Version History */}
      {versions.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <History className="h-4 w-4 text-sky-400" />
              Training Run &amp; Model Version Registry ({versions.length})
            </CardTitle>
            <span className="text-xs text-slate-400">Click any row to inspect fold metrics</span>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-3">Version</th>
                    <th className="pb-2.5 pr-3">Trained At</th>
                    <th className="pb-2.5 pr-3">Status</th>
                    <th className="pb-2.5 pr-3">Algo / Calib</th>
                    <th className="pb-2.5 pr-3 text-right">Test Samples</th>
                    <th className="pb-2.5 pr-3 text-right">Test ROC-AUC</th>
                    <th className="pb-2.5 pr-3 text-right">Test Brier</th>
                    <th className="pb-2.5 pr-3 text-right">Test ECE</th>
                    <th className="pb-2.5 text-right">Test Net Lift</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {versions.map((mv) => {
                    const tm = (mv.metrics?.test ?? {}) as FoldMetricsView;
                    const ec = (mv.metrics?.economic_test ?? {}) as Record<string, unknown>;
                    const isSelected = selectedModel?.id === mv.id;
                    return (
                      <tr
                        key={mv.id}
                        onClick={() => setSelectedModel(mv)}
                        className={`cursor-pointer transition-colors ${
                          isSelected ? "bg-sky-500/10" : "hover:bg-elevated/50"
                        }`}
                      >
                        <td className="py-2.5 pr-3 font-semibold text-white">v{mv.version}</td>
                        <td className="py-2.5 pr-3 text-slate-300">
                          {fmtDateTime(mv.created_at)}
                        </td>
                        <td className="py-2.5 pr-3">
                          <Badge variant={statusBadgeVariant(mv.status)}>{mv.status}</Badge>
                        </td>
                        <td className="py-2.5 pr-3 text-slate-300">
                          {mv.algorithm} ({mv.calibration ?? "none"})
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-300">
                          {tm.sample_count?.toLocaleString() ?? "—"}
                        </td>
                        <td className="py-2.5 pr-3 text-right font-semibold text-white">
                          {fmtNum(tm.roc_auc)}
                        </td>
                        <td className="py-2.5 pr-3 text-right text-slate-300">
                          {fmtNum(tm.brier_score)}
                        </td>
                        <td className="py-2.5 pr-3 text-right text-sky-300">{fmtNum(tm.ece)}</td>
                        <td
                          className={`py-2.5 text-right font-semibold ${pnlColorClass(
                            ec.net_pnl_lift as string | undefined
                          )}`}
                        >
                          {fmtSignedUsd(ec.net_pnl_lift as string | undefined)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Recent Predictions Log */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <BrainCircuit className="h-4 w-4 text-sky-400" />
            Recent Signal Predictions &amp; Ex-Post Outcomes
          </CardTitle>
        </CardHeader>
        <CardContent>
          {!predictions || predictions.items.length === 0 ? (
            <p className="py-8 text-center text-xs text-slate-400">
              No AI signal predictions logged yet. Enable the AI filter on a bot or run an
              AI-filtered backtest.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-4">Timestamp</th>
                    <th className="pb-2.5 pr-4 text-right">Calibrated Prob</th>
                    <th className="pb-2.5 pr-4 text-right">Threshold</th>
                    <th className="pb-2.5 pr-4">Filter Decision</th>
                    <th className="pb-2.5">Ex-Post Triple-Barrier Outcome</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {predictions.items.map((p) => (
                    <tr key={p.id}>
                      <td className="py-2.5 pr-4 text-slate-300">{fmtDateTime(p.ts)}</td>
                      <td className="py-2.5 pr-4 text-right font-semibold text-white">
                        {fmtPct(p.probability, 1, true)}
                      </td>
                      <td className="py-2.5 pr-4 text-right text-slate-400">
                        {fmtPct(p.threshold, 1, true)}
                      </td>
                      <td className="py-2.5 pr-4">
                        <Badge variant={p.passed ? "emerald" : "rose"}>
                          {p.passed ? "Passed" : "Blocked"}
                        </Badge>
                      </td>
                      <td className="py-2.5">
                        {p.realized_label === null ? (
                          <Badge variant="neutral">Pending Horizon</Badge>
                        ) : p.realized_label === 1 ? (
                          <Badge variant="emerald">Net Profitable (1)</Badge>
                        ) : (
                          <Badge variant="rose">Stopped / Cost Loss (0)</Badge>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
