"use client";

import { AlertTriangle, BrainCircuit, Cpu, RefreshCw, Sparkles } from "lucide-react";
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
} from "@/lib/types";
import { fmtDateTime, fmtPct } from "@/lib/utils";

function ModelCard({
  title,
  model,
}: {
  title: string;
  model: ModelVersionInfo | null;
}) {
  const testMetrics = (model?.metrics?.test ?? {}) as Record<string, unknown>;
  const gate = (model?.metrics?.promotion_gate ?? {}) as Record<string, unknown>;
  const reasons = Array.isArray(gate.reasons) ? (gate.reasons as string[]) : [];

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Cpu className="h-4 w-4 text-sky-400" />
          {title}
        </CardTitle>
        {model ? (
          <Badge
            variant={
              model.status === "active"
                ? "emerald"
                : model.status === "rejected"
                  ? "rose"
                  : "amber"
            }
          >
            {model.status} · v{model.version}
          </Badge>
        ) : (
          <Badge variant="neutral">None Registered</Badge>
        )}
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        {!model ? (
          <p className="py-4 text-slate-400">
            No trained model artifact in this slot yet. Train a model via CLI (`scalper-engine
            train-model`) or the admin retrain trigger.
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
                <div className="font-semibold text-white">
                  {typeof testMetrics.roc_auc === "number"
                    ? testMetrics.roc_auc.toFixed(4)
                    : "—"}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-slate-400">Test Brier / ECE</div>
                <div className="text-slate-200">
                  {typeof testMetrics.brier_score === "number"
                    ? testMetrics.brier_score.toFixed(4)
                    : "—"}{" "}
                  /{" "}
                  {typeof testMetrics.ece === "number" ? testMetrics.ece.toFixed(4) : "—"}
                </div>
              </div>
            </div>

            <div className="font-mono text-[11px] text-slate-400">
              Purged Test Window: {fmtDateTime(model.test_start)} → {fmtDateTime(model.test_end)}
            </div>

            {reasons.length > 0 && (
              <div className="space-y-1 rounded border border-amber-500/30 bg-amber-500/10 p-2.5 text-[11px] text-amber-200">
                <div className="font-semibold">Promotion Gate Notes:</div>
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

export default function AIInsightsPage() {
  const { user } = useAuth();
  const [statusData, setStatusData] = useState<ModelStatusResponse | null>(null);
  const [predictions, setPredictions] = useState<PredictionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [retraining, setRetraining] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retrainMsg, setRetrainMsg] = useState<string | null>(null);

  // Admin retrain inputs
  const [lookbackDays, setLookbackDays] = useState("14");
  const [algorithm, setAlgorithm] = useState<"xgboost" | "logreg">("xgboost");
  const [calibration, setCalibration] = useState<"auto" | "isotonic" | "sigmoid">("auto");

  const loadAi = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const [st, preds] = await Promise.all([
        apiFetch<ModelStatusResponse>("/api/ai/model-status"),
        apiFetch<PredictionsResponse>("/api/ai/predictions?limit=50"),
      ]);
      setStatusData(st);
      setPredictions(preds);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load AI model status.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAi();
  }, [loadAi]);

  const handleRetrain = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setRetrainMsg(null);
    setRetraining(true);
    try {
      const res = await apiFetch<{ promoted: boolean; model_version: ModelVersionInfo }>(
        "/api/ai/retrain",
        {
          method: "POST",
          body: JSON.stringify({
            symbol: "BTC/USD",
            candle_interval: "1m",
            lookback_days: Number(lookbackDays),
            algorithm,
            calibration,
            auto_promote: true,
          }),
        }
      );
      setRetrainMsg(
        `Trained v${res.model_version.version} (${res.model_version.status})${
          res.promoted ? " — promoted to active model." : " — held back by promotion gate."
        }`
      );
      await loadAi();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Model training failed.");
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
      {retrainMsg && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          {retrainMsg}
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
              ATR: {regime?.atr_pct != null ? fmtPct(regime.atr_pct, 3, true) : "—"} · RSI(14):{" "}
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

      {/* Active & Latest Model Registry Cards */}
      <div className="grid gap-6 lg:grid-cols-2">
        <ModelCard
          title="Active Promoted Model"
          model={statusData?.active_model ?? null}
        />
        <ModelCard
          title="Latest Trained Version"
          model={statusData?.latest_version ?? null}
        />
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
            <form onSubmit={handleRetrain} className="grid gap-4 sm:grid-cols-4">
              <div className="space-y-1.5">
                <label htmlFor="ml-days" className="text-xs font-medium text-slate-300">
                  Lookback Window (Days)
                </label>
                <Input
                  id="ml-days"
                  type="number"
                  min="1"
                  max="365"
                  value={lookbackDays}
                  onChange={(e) => setLookbackDays(e.target.value)}
                  className="font-mono"
                />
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

              <div className="flex items-end">
                <Button type="submit" className="w-full" disabled={retraining}>
                  {retraining ? "Training…" : "Train & Evaluate Candidate"}
                </Button>
              </div>
            </form>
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
