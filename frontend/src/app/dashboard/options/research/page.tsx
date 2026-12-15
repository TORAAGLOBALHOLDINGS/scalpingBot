"use client";

import { Activity, BrainCircuit, RefreshCw, Rocket, Sparkles } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsChampionChallengerResult,
  OptionsGenAiResponse,
  OptionsMlExperiment,
  OptionsMlModel,
  OptionsMlModelHealth,
  OptionsModelDeployment,
} from "@/lib/options-types";

export default function OptionsResearchPage() {
  const [features, setFeatures] = useState<string[]>([]);
  const [selectedFeatures, setSelectedFeatures] = useState<string[]>([]);
  const [experiments, setExperiments] = useState<OptionsMlExperiment[]>([]);
  const [models, setModels] = useState<OptionsMlModel[]>([]);
  const [deployments, setDeployments] = useState<OptionsModelDeployment[]>([]);
  const [monitoring, setMonitoring] = useState<OptionsMlModelHealth[]>([]);
  const [challengerRes, setChallengerRes] = useState<OptionsChampionChallengerResult | null>(null);

  const [expName, setExpName] = useState("Options Breakout Classifier");
  const [taskType, setTaskType] = useState("breakout_probability");
  const [algorithm, setAlgorithm] = useState("logistic_regression");
  const [underlyingsCsv, setUnderlyingsCsv] = useState("SPY,QQQ,IWM,F");
  const [cvSplits, setCvSplits] = useState("4");
  const [purgeBars, setPurgeBars] = useState("3");
  const [refreshBars, setRefreshBars] = useState(true);

  const [reportType, setReportType] = useState("market_summary");
  const [prompt, setPrompt] = useState(
    "Summarize watchlist regimes, fee drag, and active risk warnings."
  );
  const [genaiOut, setGenaiOut] = useState<OptionsGenAiResponse | null>(null);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [feats, exps, mods, deps, mon] = await Promise.all([
        apiFetch<string[]>("/api/options/research/features"),
        apiFetch<OptionsMlExperiment[]>("/api/options/research/experiments"),
        apiFetch<OptionsMlModel[]>("/api/options/research/models"),
        apiFetch<OptionsModelDeployment[]>("/api/options/research/deployments"),
        apiFetch<OptionsMlModelHealth[]>("/api/options/research/monitoring").catch(() => []),
      ]);
      setFeatures(feats);
      setSelectedFeatures((prev) => (prev.length > 0 ? prev : feats.slice(0, 6)));
      setExperiments(exps);
      setModels(mods);
      setDeployments(deps);
      setMonitoring(Array.isArray(mon) ? mon : []);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options research.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleFeature = (f: string) => {
    setSelectedFeatures((prev) =>
      prev.includes(f) ? prev.filter((x) => x !== f) : [...prev, f]
    );
  };

  const trainModel = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const syms = underlyingsCsv
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const exp = await apiFetch<OptionsMlExperiment>("/api/options/research/experiments", {
        method: "POST",
        body: JSON.stringify({
          name: expName,
          task_type: taskType,
          algorithm,
          underlyings: syms,
          features: selectedFeatures,
          cv_splits: Number(cvSplits),
          purge_bars: Number(purgeBars),
          register_model: true,
          refresh_live_bars: refreshBars,
        }),
      });
      setNotice(`Trained & registered '${exp.name}' (${exp.algorithm}) with purged walk-forward CV.`);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Experiment training failed.");
    } finally {
      setBusy(false);
    }
  };

  const deployPaper = async (modelId: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch<OptionsModelDeployment>(`/api/options/research/models/${modelId}/deploy`, {
        method: "POST",
        body: JSON.stringify({
          target_environment: "paper",
          approval_note: "Deployed to Options Paper Trading from Research Lab",
        }),
      });
      setNotice("Deployed model to Options Paper Trading (advisory signal scorer only).");
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Model deployment failed.");
    } finally {
      setBusy(false);
    }
  };

  const askGenAi = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<OptionsGenAiResponse>("/api/options/genai/query", {
        method: "POST",
        body: JSON.stringify({ report_type: reportType, prompt }),
      });
      setGenaiOut(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "GenAI query failed.");
    } finally {
      setBusy(false);
    }
  };

  const refreshDriftMonitoring = async () => {
    setBusy(true);
    setError(null);
    try {
      const mon = await apiFetch<OptionsMlModelHealth[]>(
        "/api/options/research/monitoring?refresh_live_bars=true"
      );
      setMonitoring(Array.isArray(mon) ? mon : []);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Drift monitoring evaluation failed.");
    } finally {
      setBusy(false);
    }
  };

  const runChampionChallenger = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const syms = underlyingsCsv
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const res = await apiFetch<OptionsChampionChallengerResult>(
        "/api/options/research/retrain-challenger",
        {
          method: "POST",
          body: JSON.stringify({
            name: expName,
            task_type: taskType,
            underlyings: syms,
            features: selectedFeatures,
            cv_splits: Number(cvSplits),
            purge_bars: Number(purgeBars),
            auto_deploy_paper: true,
            refresh_live_bars: refreshBars,
          }),
        }
      );
      setChallengerRes(res);
      setNotice(
        res.promoted_to_paper
          ? `Promoted Challenger '${res.winner_model_name} v${res.winner_model_version}' (${res.winner_algorithm}, OOS Brier ${res.winner_oos_brier}) to PAPER mode.`
          : `Evaluated ${res.candidates.length} challengers — retained incumbent PAPER champion (${res.promotion_reason}).`
      );
      await load();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Champion/Challenger retraining failed."
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-bold tracking-tight">
          Options AI/ML Research &amp; Grounded Generative AI
        </h1>
        <p className="text-xs text-slate-400">
          Purged walk-forward time-series validation, out-of-sample model registry, paper
          deployment, and read-only grounded GenAI insights. Neither ML confidence nor GenAI can
          bypass deterministic OptionsRiskEngine controls or authorize live orders.
        </p>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-sm flex items-center gap-1.5">
              <BrainCircuit className="h-4 w-4 text-violet-300" /> Train Purged Walk-Forward ML
              Experiment
            </CardTitle>
          </CardHeader>
          <CardContent>
            <form onSubmit={trainModel} className="space-y-3 text-xs">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-slate-400">Experiment / Model Name</label>
                  <input
                    value={expName}
                    onChange={(e) => setExpName(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                    required
                  />
                </div>
                <div>
                  <label className="block text-slate-400">Underlyings (CSV)</label>
                  <input
                    value={underlyingsCsv}
                    onChange={(e) => setUnderlyingsCsv(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-slate-400">Prediction Task</label>
                  <select
                    value={taskType}
                    onChange={(e) => setTaskType(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                  >
                    <option value="breakout_probability">Breakout Probability</option>
                    <option value="directional_movement">Directional Movement</option>
                    <option value="regime_classification">Market Regime Classification</option>
                    <option value="volatility_forecasting">Volatility Forecasting</option>
                    <option value="entry_quality_scoring">Entry Quality Scoring</option>
                    <option value="contract_ranking">Contract Ranking Quality</option>
                  </select>
                </div>
                <div>
                  <label className="block text-slate-400">Algorithm</label>
                  <select
                    value={algorithm}
                    onChange={(e) => setAlgorithm(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                  >
                    <option value="logistic_regression">Logistic Regression</option>
                    <option value="random_forest">Random Forest</option>
                    <option value="xgboost">XGBoost</option>
                    <option value="lightgbm">LightGBM / HistGBDT</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-slate-400">Walk-Forward Folds</label>
                  <input
                    type="number"
                    min={2}
                    max={10}
                    value={cvSplits}
                    onChange={(e) => setCvSplits(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                  />
                </div>
                <div>
                  <label className="block text-slate-400">Purge Gap (bars)</label>
                  <input
                    type="number"
                    min={1}
                    max={20}
                    value={purgeBars}
                    onChange={(e) => setPurgeBars(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                  />
                </div>
              </div>

              <div>
                <div className="mb-1 text-slate-400">
                  Causal Intraday Features ({selectedFeatures.length} selected)
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {features.map((f) => {
                    const active = selectedFeatures.includes(f);
                    return (
                      <button
                        type="button"
                        key={f}
                        onClick={() => toggleFeature(f)}
                        className={`rounded px-2 py-1 font-mono text-[11px] border ${
                          active
                            ? "border-violet-500/50 bg-violet-500/20 text-violet-100"
                            : "border-border bg-elevated text-slate-400"
                        }`}
                      >
                        {f}
                      </button>
                    );
                  })}
                </div>
              </div>

              <label className="flex items-center gap-1.5 text-slate-300">
                <input
                  type="checkbox"
                  checked={refreshBars}
                  onChange={(e) => setRefreshBars(e.target.checked)}
                />
                Stream latest DXLink 5m history before training
              </label>

              <div className="flex flex-wrap gap-2">
                <Button type="submit" size="sm" disabled={busy}>
                  <BrainCircuit className="h-3.5 w-3.5" /> Train &amp; Register Model
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  data-testid="options-run-challenger-btn"
                  onClick={() => void runChampionChallenger()}
                >
                  <Rocket className="h-3.5 w-3.5" /> Run Champion/Challenger Retrain
                </Button>
              </div>
              {challengerRes && (
                <div
                  data-testid="options-challenger-result"
                  className="rounded-lg border border-violet-500/35 bg-violet-500/10 p-2.5 font-mono text-[11px] text-violet-100"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="font-semibold">
                      Winner: {challengerRes.winner_model_name} v{challengerRes.winner_model_version} (
                      {challengerRes.winner_algorithm})
                    </span>
                    <Badge variant={challengerRes.promoted_to_paper ? "emerald" : "neutral"}>
                      {challengerRes.promoted_to_paper ? "PROMOTED TO PAPER" : "INCUMBENT RETAINED"}
                    </Badge>
                  </div>
                  <div className="mt-1 text-slate-300">
                    Samples: {challengerRes.sample_count} | OOS Brier:{" "}
                    {challengerRes.winner_oos_brier} | OOS Acc:{" "}
                    {(challengerRes.winner_oos_accuracy * 100).toFixed(1)}% | Reason:{" "}
                    {challengerRes.promotion_reason}
                  </div>
                </div>
              )}
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-sm flex items-center gap-1.5">
              <Sparkles className="h-4 w-4 text-amber-300" /> Read-Only Grounded GenAI Assistant
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <form onSubmit={askGenAi} className="space-y-2.5">
              <div>
                <label className="block text-slate-400">Report / Query Mode</label>
                <select
                  value={reportType}
                  onChange={(e) => setReportType(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                >
                  <option value="market_summary">Market &amp; Watchlist Summary</option>
                  <option value="trade_explanation">Latest Trade Explanation</option>
                  <option value="strategy_analysis">Strategy &amp; Affordability Analysis</option>
                  <option value="performance_report">Performance Report</option>
                  <option value="risk_warnings">Risk Posture &amp; Warnings</option>
                  <option value="history_query">Natural-Language History Query</option>
                </select>
              </div>
              <div>
                <label className="block text-slate-400">Natural-Language Question</label>
                <textarea
                  rows={2}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated p-2"
                />
              </div>
              <Button type="submit" size="sm" variant="secondary" disabled={busy}>
                <Sparkles className="h-3.5 w-3.5" /> Generate Grounded Analysis
              </Button>
            </form>

            {genaiOut && (
              <div
                data-testid="options-genai-response"
                className="rounded-lg border border-border bg-elevated/50 p-3 space-y-2"
              >
                <div className="text-[10px] font-mono uppercase text-amber-300">
                  Authority: {genaiOut.order_authority}
                </div>
                <pre className="whitespace-pre-wrap font-sans text-xs text-slate-200">
                  {genaiOut.answer}
                </pre>
                <div className="space-y-1 border-t border-border pt-2 text-[11px] text-amber-200/90">
                  {genaiOut.risk_warnings.map((w, idx) => (
                    <div key={idx}>• {w}</div>
                  ))}
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      <Card data-testid="options-ml-monitoring-card">
        <CardHeader className="flex flex-row items-center justify-between gap-2">
          <CardTitle className="text-sm flex items-center gap-1.5">
            <Activity className="h-4 w-4 text-sky-300" /> Deployed ML Drift, Brier Calibration
            &amp; Automatic Rule-Only Fallback Monitor
          </CardTitle>
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => void refreshDriftMonitoring()}
          >
            <RefreshCw className="h-3.5 w-3.5" /> Re-Evaluate Drift
          </Button>
        </CardHeader>
        <CardContent>
          {monitoring.length === 0 ? (
            <p className="text-xs text-slate-400">
              Train or deploy an Options ML model to monitor feature PSI, prediction PSI, realized
              Brier calibration, and automatic rule-only fallback status.
            </p>
          ) : (
            <div className="space-y-2.5">
              {monitoring.map((h) => {
                const badgeVariant =
                  h.status === "healthy"
                    ? "emerald"
                    : h.status === "fallback_rules_only"
                      ? "rose"
                      : h.status === "warning"
                        ? "amber"
                        : "neutral";
                const statusLabel =
                  h.status === "fallback_rules_only"
                    ? "RULE-ONLY FALLBACK ACTIVE"
                    : h.status === "healthy"
                      ? "ML SCORER HEALTHY"
                      : h.status === "warning"
                        ? "DRIFT WARNING"
                        : "AWAITING SAMPLES";
                return (
                  <div
                    key={`${h.model_id}-${h.target_environment}`}
                    data-testid={`ml-health-${h.model_id}`}
                    className="rounded-lg border border-border bg-elevated/40 p-3 text-xs space-y-1.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">
                          {h.model_name} v{h.model_version}
                        </span>
                        <Badge variant="sky">{h.task_type}</Badge>
                        <Badge variant={h.active ? "emerald" : "neutral"}>
                          {h.active ? `${h.target_environment.toUpperCase()} DEPLOYED` : "CANDIDATE"}
                        </Badge>
                        <Badge variant={badgeVariant}>{statusLabel}</Badge>
                      </div>
                      <span className="font-mono text-[11px] text-slate-400">
                        Window: {h.evaluation_samples} bars · Realized: {h.realized_samples} samples
                      </span>
                    </div>
                    <div className="grid gap-2 font-mono text-[11px] text-slate-300 sm:grid-cols-4">
                      <div>Max Feature PSI: {h.max_feature_psi.toFixed(4)} (cap 0.25)</div>
                      <div>Prediction PSI: {h.prediction_psi.toFixed(4)} (cap 0.25)</div>
                      <div>
                        Realized Brier:{" "}
                        {h.realized_brier !== null ? h.realized_brier.toFixed(4) : "—"} (cap{" "}
                        {h.brier_ceiling.toFixed(4)})
                      </div>
                      <div>Baseline OOS Brier: {h.oos_brier_baseline.toFixed(4)}</div>
                    </div>
                    {h.drifted_features.length > 0 && (
                      <div className="text-[11px] text-amber-200">
                        Drifted features:{" "}
                        <span className="font-mono">{h.drifted_features.join(", ")}</span>
                      </div>
                    )}
                    {h.reasons.length > 0 && (
                      <div className="text-[11px] text-rose-200">
                        {h.fallback_to_rules_only
                          ? "Auto-fallback active (options-engine using deterministic rule-only signal quality): "
                          : "Monitor notice: "}
                        <span className="font-mono">{h.reasons.join(" · ")}</span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">
            Options Model Registry &amp; Comparison ({models.length} models, {deployments.length}{" "}
            deployments, {experiments.length} experiments)
          </CardTitle>
        </CardHeader>
        <CardContent>
          {models.length === 0 ? (
            <p className="text-xs text-slate-400">No Options ML models registered yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Model</th>
                    <th className="py-2 pr-3">Task</th>
                    <th className="py-2 pr-3">Algorithm</th>
                    <th className="py-2 pr-3">OOS Accuracy</th>
                    <th className="py-2 pr-3">OOS Brier</th>
                    <th className="py-2 pr-3">Validation</th>
                    <th className="py-2">Deploy</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {models.map((m) => (
                    <tr key={m.id}>
                      <td className="py-2 pr-3">
                        {m.name} v{m.version}
                      </td>
                      <td className="py-2 pr-3">{m.task_type}</td>
                      <td className="py-2 pr-3">{m.algorithm}</td>
                      <td className="py-2 pr-3">
                        {(Number(m.oos_accuracy) * 100).toFixed(1)}%
                      </td>
                      <td className="py-2 pr-3">{Number(m.oos_brier).toFixed(4)}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={m.validated ? "emerald" : "amber"}>
                          {m.validated ? "OOS VALIDATED" : "REVIEW"}
                        </Badge>
                      </td>
                      <td className="py-2">
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={busy}
                          onClick={() => void deployPaper(m.id)}
                        >
                          <Rocket className="h-3 w-3" /> Deploy to Paper
                        </Button>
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
