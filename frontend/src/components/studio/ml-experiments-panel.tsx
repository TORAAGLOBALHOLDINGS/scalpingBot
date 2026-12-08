"use client";

import {
  Award,
  Cpu,
  FlaskConical,
  GitCompare,
  Play,
  Square,
} from "lucide-react";
import React, { useState } from "react";
import {
  HorizontalBarChart,
  ReliabilityCurveChart,
} from "@/components/studio/studio-charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import type {
  StudioAlgorithmCapability,
  StudioDataset,
  StudioExperiment,
  StudioFeatureSet,
  StudioProject,
  StudioRegisteredModel,
} from "@/lib/studio-types";

export function MlExperimentsPanel({
  mode,
  isLight,
  projects,
  datasets,
  featureSets,
  experiments,
  algorithms,
  instruments,
  selectedProjectId,
  onSelectProject,
  onRefresh,
}: {
  mode: "ml-studio" | "experiments";
  isLight: boolean;
  projects: StudioProject[];
  datasets: StudioDataset[];
  featureSets: StudioFeatureSet[];
  experiments: StudioExperiment[];
  algorithms: StudioAlgorithmCapability[];
  instruments: string[];
  selectedProjectId: string | null;
  onSelectProject: (id: string) => void;
  onRefresh: () => Promise<void>;
}) {
  // Project creation state
  const [projName, setProjName] = useState("BTC Short-Horizon Alpha");
  const [projSymbol, setProjSymbol] = useState(instruments[0] || "BTC/USD");

  // Training / HPO configurator state
  const [datasetId, setDatasetId] = useState(datasets[0]?.id || "");
  const [featureSetId, setFeatureSetId] = useState(featureSets[0]?.id || "");
  const [runName, setRunName] = useState("xgb_triple_barrier_v1");
  const [runType, setRunType] = useState<"training" | "hpo">("training");
  const [modelType, setModelType] = useState<
    "logreg" | "random_forest" | "xgboost" | "lightgbm" | "pytorch_mlp"
  >("xgboost");
  const [taskType, setTaskType] = useState<"classification" | "regression">("classification");
  const [tpPct, setTpPct] = useState("0.35");
  const [slPct, setSlPct] = useState("0.22");
  const [horizonBars, setHorizonBars] = useState("15");
  const [trainFrac, setTrainFrac] = useState("0.60");
  const [valFrac, setValFrac] = useState("0.20");
  const [probThreshold, setProbThreshold] = useState("0.55");
  const [hpoTrials, setHpoTrials] = useState("6");
  const [hpoObjective, setHpoObjective] = useState("val_roc_auc");
  const [syncWait, setSyncWait] = useState(false);

  // Experiment tracking & comparison state
  const [selectedExpIds, setSelectedExpIds] = useState<string[]>([]);
  const [focusedExpId, setFocusedExpId] = useState<string>(experiments[0]?.id || "");
  const [comparison, setComparison] = useState<{
    selection_policy: string;
    recommended_candidate_experiment_id: string | null;
    runs: Array<Record<string, unknown>>;
  } | null>(null);
  const [registerModelName, setRegisterModelName] = useState("btc_studio_alpha");

  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const cardSurface = isLight
    ? "border-slate-300 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  const handleCreateProject = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const created = await apiFetch<StudioProject>("/api/studio/projects", {
        method: "POST",
        body: JSON.stringify({
          name: projName,
          symbol: projSymbol,
          model_type: modelType,
        }),
      });
      onSelectProject(created.id);
      await onRefresh();
      setFeedback(`Created ML Project '${created.name}' (${created.symbol}).`);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Failed to create ML project.");
    } finally {
      setBusy(false);
    }
  };

  const handleStartTraining = async () => {
    const pId = selectedProjectId || projects[0]?.id;
    const dId = datasetId || datasets[0]?.id;
    const fId = featureSetId || featureSets[0]?.id;
    if (!pId || !dId || !fId) {
      setFeedback("Create/select an ML Project, Dataset, and Feature Set first.");
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const url = `/api/studio/experiments${syncWait ? "?wait=true" : ""}`;
      const exp = await apiFetch<StudioExperiment>(url, {
        method: "POST",
        body: JSON.stringify({
          project_id: pId,
          dataset_id: dId,
          feature_set_id: fId,
          run_name: runName,
          run_type: runType,
          model_type: modelType,
          task_type: taskType,
          target_spec: {
            label_mode: "triple_barrier",
            take_profit_pct: tpPct,
            stop_loss_pct: slPct,
            horizon_bars: Number(horizonBars),
          },
          training_config: {
            train_frac: Number(trainFrac),
            val_frac: Number(valFrac),
            probability_threshold: Number(probThreshold),
            calibration: "auto",
          },
          hpo_spec:
            runType === "hpo"
              ? { n_trials: Number(hpoTrials), objective: hpoObjective }
              : {},
        }),
      });
      setFocusedExpId(exp.id);
      await onRefresh();
      setFeedback(
        `Experiment '${exp.run_name}' (${exp.model_type}) ${exp.status === "completed" ? "completed" : "dispatched to isolated worker queue"}.`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Failed to start experiment.");
    } finally {
      setBusy(false);
    }
  };

  const handleCancelJob = async (expId: string) => {
    setBusy(true);
    try {
      await apiFetch(`/api/studio/experiments/${expId}/cancel`, { method: "POST" });
      await onRefresh();
      setFeedback("Cancellation requested for experiment job.");
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Cancel failed.");
    } finally {
      setBusy(false);
    }
  };

  const toggleCompareSelection = (id: string) => {
    setSelectedExpIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const handleCompareRuns = async () => {
    const ids = selectedExpIds.length > 0 ? selectedExpIds : experiments.slice(0, 3).map((e) => e.id);
    if (ids.length === 0) return;
    setBusy(true);
    try {
      const res = await apiFetch<{
        selection_policy: string;
        recommended_candidate_experiment_id: string | null;
        runs: Array<Record<string, unknown>>;
      }>("/api/studio/experiments/compare", {
        method: "POST",
        body: JSON.stringify({ experiment_ids: ids }),
      });
      setComparison(res);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Comparison failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleRegisterFromExperiment = async (expId: string) => {
    setBusy(true);
    setFeedback(null);
    try {
      const reg = await apiFetch<StudioRegisteredModel>("/api/studio/models/register", {
        method: "POST",
        body: JSON.stringify({
          experiment_id: expId,
          name: registerModelName,
        }),
      });
      await onRefresh();
      setFeedback(
        `Registered immutable model ${reg.name} v${reg.version} (hash=${reg.immutable_hash.slice(0, 12)}).`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Model registration failed.");
    } finally {
      setBusy(false);
    }
  };

  const focusedExp =
    experiments.find((e) => e.id === focusedExpId) || experiments[0] || null;

  return (
    <div className="space-y-5">
      {feedback && (
        <div className="rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-2.5 text-xs text-sky-200">
          {feedback}
        </div>
      )}

      {mode === "ml-studio" && (
        <>
          {/* 1. ML Project Manager */}
          <div className={`rounded-xl border p-4 ${cardSurface}`}>
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <Cpu className="h-4 w-4 text-sky-400" />
                <span className="text-sm font-semibold">ML Project Workspace</span>
              </div>
              <Badge variant="sky">{projects.length} Project(s)</Badge>
            </div>
            <div className="grid gap-3 sm:grid-cols-4">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Active Project</label>
                <select
                  aria-label="Active ML Project"
                  value={selectedProjectId || ""}
                  onChange={(e) => onSelectProject(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="">Select Project...</option>
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.symbol})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">New Project Name</label>
                <Input value={projName} onChange={(e) => setProjName(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Primary Instrument</label>
                <select
                  value={projSymbol}
                  onChange={(e) => setProjSymbol(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  {instruments.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex items-end">
                <Button size="sm" onClick={handleCreateProject} disabled={busy}>
                  Create ML Project
                </Button>
              </div>
            </div>
          </div>

          {/* 2. Algorithm, Chronological Split & Optuna/TPE HPO Configurator */}
          <div className={`rounded-xl border p-4 ${cardSurface}`}>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-semibold">
                Model Training & Chronological Hyperparameter Optimization
              </div>
              <Badge variant="emerald">Purged Train / Val / Locked-Test Split</Badge>
            </div>

            <div className="grid gap-3 sm:grid-cols-4">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Run Name</label>
                <Input value={runName} onChange={(e) => setRunName(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Dataset Version</label>
                <select
                  aria-label="Training Dataset"
                  value={datasetId}
                  onChange={(e) => setDatasetId(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="">Latest Dataset</option>
                  {datasets.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name} v{d.version} ({d.symbol} · {d.row_count} bars)
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Feature Set Version</label>
                <select
                  aria-label="Training Feature Set"
                  value={featureSetId}
                  onChange={(e) => setFeatureSetId(e.target.value)}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="">Latest Feature Set</option>
                  {featureSets.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.name} v{f.version} ({f.feature_names.length} cols)
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Algorithm</label>
                <select
                  aria-label="ML Algorithm"
                  value={modelType}
                  onChange={(e) =>
                    setModelType(
                      e.target.value as
                        | "logreg"
                        | "random_forest"
                        | "xgboost"
                        | "lightgbm"
                        | "pytorch_mlp"
                    )
                  }
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  {algorithms.map((a) => (
                    <option key={a.model_type} value={a.model_type}>
                      {a.display_name} ({a.engine})
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="mt-3 grid gap-3 sm:grid-cols-6">
              <div>
                <label className="mb-1 block text-xs text-slate-400">Task Type</label>
                <select
                  value={taskType}
                  onChange={(e) => setTaskType(e.target.value as "classification" | "regression")}
                  className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
                >
                  <option value="classification">Classification (Triple-Barrier)</option>
                  <option value="regression">Regression (Fwd Return bps)</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Target TP %</label>
                <Input value={tpPct} onChange={(e) => setTpPct(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Target SL %</label>
                <Input value={slPct} onChange={(e) => setSlPct(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Horizon Bars</label>
                <Input value={horizonBars} onChange={(e) => setHorizonBars(e.target.value)} />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Train / Val Split</label>
                <div className="flex gap-1">
                  <Input value={trainFrac} onChange={(e) => setTrainFrac(e.target.value)} />
                  <Input value={valFrac} onChange={(e) => setValFrac(e.target.value)} />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Prob Threshold</label>
                <Input value={probThreshold} onChange={(e) => setProbThreshold(e.target.value)} />
              </div>
            </div>

            {/* HPO Toggle */}
            <div className="mt-3 flex flex-wrap items-end justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/40 p-3">
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-2 text-xs font-semibold">
                  <input
                    type="checkbox"
                    checked={runType === "hpo"}
                    onChange={(e) => setRunType(e.target.checked ? "hpo" : "training")}
                  />
                  Enable Chronological Hyperparameter Optimization (Optuna / TPE)
                </label>
                {runType === "hpo" && (
                  <>
                    <div className="flex items-center gap-1.5 text-xs">
                      <span className="text-slate-400">Trials:</span>
                      <Input
                        value={hpoTrials}
                        onChange={(e) => setHpoTrials(e.target.value)}
                        className="w-20"
                      />
                    </div>
                    <select
                      value={hpoObjective}
                      onChange={(e) => setHpoObjective(e.target.value)}
                      className="rounded border border-border bg-elevated px-2 py-1.5 text-xs text-slate-100"
                    >
                      <option value="val_roc_auc">Maximize Val ROC-AUC</option>
                      <option value="val_pr_auc">Maximize Val PR-AUC</option>
                      <option value="val_brier">Minimize Val Brier Score</option>
                    </select>
                  </>
                )}
              </div>

              <div className="flex items-center gap-3">
                <label className="flex items-center gap-1.5 text-xs text-slate-400">
                  <input
                    type="checkbox"
                    checked={syncWait}
                    onChange={(e) => setSyncWait(e.target.checked)}
                  />
                  Await completion inline
                </label>
                <Button size="sm" onClick={handleStartTraining} disabled={busy}>
                  <Play className="mr-1.5 h-3.5 w-3.5" />
                  {runType === "hpo" ? "Start HPO Job" : "Start Training Job"}
                </Button>
              </div>
            </div>
          </div>
        </>
      )}

      {/* 3. Training Progress, Experiment Tracking & Deep Evaluation Inspector */}
      <div className={`rounded-xl border p-4 ${cardSurface}`}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FlaskConical className="h-4 w-4 text-amber-400" />
            <span className="text-sm font-semibold">
              Experiment Runs, Chronological Evaluation & Candidate Registration
            </span>
          </div>
          <div className="flex items-center gap-2">
            <Input
              value={registerModelName}
              onChange={(e) => setRegisterModelName(e.target.value)}
              placeholder="Registry model name"
              className="w-44"
            />
            <Button size="sm" variant="secondary" onClick={handleCompareRuns} disabled={busy}>
              <GitCompare className="mr-1.5 h-3.5 w-3.5" />
              Compare Runs
            </Button>
          </div>
        </div>

        {experiments.length === 0 ? (
          <div className="py-6 text-center text-xs text-slate-400">
            No experiments recorded yet. Start a training or HPO job in ML Studio.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th className="py-2 pr-2">Cmp</th>
                  <th className="py-2 pr-3">Run / Algorithm</th>
                  <th className="py-2 pr-3">Status / Progress</th>
                  <th className="py-2 pr-3">Val (Selection)</th>
                  <th className="py-2 pr-3">Locked OOS Test</th>
                  <th className="py-2 pr-3">OOS Net P&L (After Costs)</th>
                  <th className="py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {experiments.map((e) => {
                  const valPrimary =
                    e.task_type === "classification"
                      ? `AUC: ${e.val_metrics?.roc_auc ?? "—"}`
                      : `RMSE: ${e.val_metrics?.rmse ?? "—"}`;
                  const testPrimary =
                    e.task_type === "classification"
                      ? `AUC: ${e.test_metrics?.roc_auc ?? "—"}`
                      : `RMSE: ${e.test_metrics?.rmse ?? "—"}`;
                  return (
                    <tr
                      key={e.id}
                      onClick={() => setFocusedExpId(e.id)}
                      className={`cursor-pointer border-b border-slate-800/50 ${
                        focusedExp?.id === e.id ? "bg-sky-500/10" : ""
                      }`}
                    >
                      <td className="py-2 pr-2" onClick={(ev) => ev.stopPropagation()}>
                        <input
                          type="checkbox"
                          checked={selectedExpIds.includes(e.id)}
                          onChange={() => toggleCompareSelection(e.id)}
                        />
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-semibold">{e.run_name}</div>
                        <div className="font-mono text-[10px] text-slate-400">
                          {e.model_type} · {e.run_type} · {e.task_type}
                        </div>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge
                          variant={
                            e.status === "completed"
                              ? "emerald"
                              : e.status === "failed"
                                ? "rose"
                                : "amber"
                          }
                        >
                          {e.status} ({e.progress_pct}%)
                        </Badge>
                      </td>
                      <td className="py-2 pr-3 font-mono">{valPrimary}</td>
                      <td className="py-2 pr-3 font-mono">{testPrimary}</td>
                      <td className="py-2 pr-3 font-mono">
                        ${String(e.trading_metrics?.net_pnl_after_costs ?? "0")} (
                        {String(e.trading_metrics?.trade_count ?? 0)} trades)
                      </td>
                      <td className="flex gap-1.5 py-2" onClick={(ev) => ev.stopPropagation()}>
                        {(e.status === "pending" || e.status === "running") && (
                          <Button size="sm" variant="danger" onClick={() => handleCancelJob(e.id)}>
                            <Square className="mr-1 h-3 w-3" />
                            Cancel
                          </Button>
                        )}
                        {e.status === "completed" && (
                          <Button
                            size="sm"
                            variant="default"
                            onClick={() => handleRegisterFromExperiment(e.id)}
                          >
                            <Award className="mr-1 h-3 w-3" />
                            Register Model
                          </Button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* Multi-Run Comparison Matrix */}
        {comparison && (
          <div className="mt-4 rounded-lg border border-sky-500/30 bg-slate-950/50 p-3 text-xs">
            <div className="font-semibold text-sky-300">Experiment Comparison Matrix</div>
            <div className="mb-2 text-[11px] text-slate-400">{comparison.selection_policy}</div>
            <div className="grid gap-2 sm:grid-cols-3">
              {comparison.runs.map((r) => {
                const rec = r.experiment_id === comparison.recommended_candidate_experiment_id;
                return (
                  <div
                    key={String(r.experiment_id)}
                    className={`rounded border p-2.5 ${
                      rec ? "border-emerald-500/50 bg-emerald-500/10" : "border-slate-800"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-semibold">{String(r.run_name)}</span>
                      {rec && <Badge variant="emerald">Best Val Candidate</Badge>}
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-slate-300">
                      {String(r.selection_metric_name)}: {String(r.selection_metric_value ?? "—")}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Deep Evaluation & Logs for Focused Experiment */}
        {focusedExp && (
          <div className="mt-4 grid gap-4 border-t border-slate-800 pt-4 lg:grid-cols-2">
            <div className="space-y-3">
              <div className="text-xs font-semibold">
                Prediction Metrics vs Actual OOS Trading Economics ({focusedExp.run_name})
              </div>
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="rounded border border-slate-800 bg-slate-900/50 p-2.5">
                  <div className="text-[10px] uppercase text-sky-300">
                    Statistical Prediction Metrics (Locked Test)
                  </div>
                  <div className="mt-1 space-y-0.5 font-mono text-[11px]">
                    {focusedExp.task_type === "classification" ? (
                      <>
                        <div>ROC-AUC: {String(focusedExp.test_metrics?.roc_auc ?? "—")}</div>
                        <div>Brier / ECE: {String(focusedExp.test_metrics?.brier_score ?? "—")} / {String(focusedExp.test_metrics?.ece ?? "—")}</div>
                        <div>F1 / Precision: {String(focusedExp.test_metrics?.f1_score ?? "—")} / {String(focusedExp.test_metrics?.precision ?? "—")}</div>
                        {Boolean(focusedExp.test_metrics?.confusion_matrix) && (
                          <div>
                            Confusion: TP={(focusedExp.test_metrics.confusion_matrix as Record<string, number>).tp} FP={(focusedExp.test_metrics.confusion_matrix as Record<string, number>).fp} TN={(focusedExp.test_metrics.confusion_matrix as Record<string, number>).tn} FN={(focusedExp.test_metrics.confusion_matrix as Record<string, number>).fn}
                          </div>
                        )}
                      </>
                    ) : (
                      <>
                        <div>RMSE: {String(focusedExp.test_metrics?.rmse ?? "—")}</div>
                        <div>MAE: {String(focusedExp.test_metrics?.mae ?? "—")}</div>
                        <div>Dir Acc: {String(focusedExp.test_metrics?.directional_accuracy ?? "—")}</div>
                      </>
                    )}
                  </div>
                </div>

                <div className="rounded border border-slate-800 bg-slate-900/50 p-2.5">
                  <div className="text-[10px] uppercase text-emerald-300">
                    OOS Trading Economics (Net of Fees & Slippage)
                  </div>
                  <div className="mt-1 space-y-0.5 font-mono text-[11px]">
                    <div>Net P&L: ${String(focusedExp.trading_metrics?.net_pnl_after_costs ?? "0")}</div>
                    <div>Win Rate / PF: {((Number(focusedExp.trading_metrics?.win_rate || 0)) * 100).toFixed(1)}% / {String(focusedExp.trading_metrics?.profit_factor ?? "0")}</div>
                    <div>Max DD / Sharpe: {String(focusedExp.trading_metrics?.max_drawdown_pct ?? "0")}% / {String(focusedExp.trading_metrics?.sharpe_ratio ?? "0")}</div>
                    <div>Fees / Slippage: ${String(focusedExp.trading_metrics?.fee_impact_quote ?? "0")} / ${String(focusedExp.trading_metrics?.slippage_impact_quote ?? "0")}</div>
                  </div>
                </div>
              </div>

              {focusedExp.task_type === "classification" &&
                Array.isArray(focusedExp.test_metrics?.reliability_curve) && (
                  <ReliabilityCurveChart
                    bins={
                      focusedExp.test_metrics.reliability_curve as Array<{
                        bin_low: number;
                        bin_high: number;
                        count: number;
                        mean_predicted: number;
                        empirical_rate: number;
                      }>
                    }
                  />
                )}
            </div>

            <div className="space-y-3">
              <div className="text-xs font-semibold">Top Feature Importances & Worker Job Logs</div>
              <HorizontalBarChart
                items={Object.entries(focusedExp.feature_importances || {})
                  .slice(0, 6)
                  .map(([label, value]) => ({ label, value: Number(value) }))}
              />

              {focusedExp.hpo_trials.length > 0 && (
                <div className="rounded border border-slate-800 bg-slate-950/50 p-2 font-mono text-[10px]">
                  <div className="mb-1 font-sans text-xs font-semibold text-amber-300">
                    HPO Trial History ({focusedExp.hpo_trials.length} trials)
                  </div>
                  {focusedExp.hpo_trials.map((t) => (
                    <div key={t.trial_number} className="flex justify-between py-0.5">
                      <span>Trial #{t.trial_number} ({t.sampler})</span>
                      <span>{t.objective_name}={t.objective_value} ({t.duration_ms}ms)</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="max-h-36 overflow-auto rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[10px] text-slate-300">
                {focusedExp.logs.map((line, i) => (
                  <div key={i}>{line}</div>
                ))}
                {focusedExp.error && <div className="text-rose-400">ERROR: {focusedExp.error}</div>}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
