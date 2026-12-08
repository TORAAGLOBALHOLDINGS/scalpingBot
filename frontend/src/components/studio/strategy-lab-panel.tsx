"use client";

import {
  CheckCircle2,
  Code2,
  GitBranch,
  Play,
  Plus,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";
import React, { useState } from "react";
import { MiniEquitySvgChart } from "@/components/studio/studio-charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import {
  STARTER_PYTHON_STRATEGY,
  type StudioDataset,
  type StudioStrategy,
  type VisualGraphSpec,
  type VisualNode,
} from "@/lib/studio-types";

const NODE_PALETTE: Array<{
  type: VisualNode["type"];
  label: string;
  defaultParams: Record<string, unknown>;
}> = [
  { type: "market_data", label: "Market Data", defaultParams: { symbol: "BTC/USD", interval: "1m" } },
  { type: "indicator", label: "Technical Indicator", defaultParams: { indicator: "ema", period: 14 } },
  { type: "feature_filter", label: "Feature Filter", defaultParams: { min_value: 45, max_value: 72 } },
  { type: "ai_prediction", label: "AI Prediction Gate", defaultParams: { min_confidence: 0.55, enabled: true } },
  { type: "entry_condition", label: "Entry Condition", defaultParams: { combiner: "all", left_gt_right: true } },
  { type: "exit_condition", label: "Exit Condition", defaultParams: { max_hold_bars: 20, rsi_exit_above: 78 } },
  { type: "stop_loss", label: "Stop Loss", defaultParams: { mode: "fixed_pct", value: 0.25 } },
  { type: "take_profit", label: "Take Profit", defaultParams: { mode: "fixed_pct", value: 0.45 } },
  { type: "position_sizing", label: "Position Sizing", defaultParams: { mode: "capital_pct", capital_pct: 10, max_quote: 1000 } },
  { type: "risk_control", label: "Risk Control", defaultParams: { max_spread_bps: 8, max_daily_loss_quote: 150, cooldown_bars: 2 } },
];

export function StrategyLabPanel({
  isLight,
  defaultGraph,
  strategies,
  datasets,
  instruments,
  selectedProjectId,
  onRefresh,
}: {
  isLight: boolean;
  defaultGraph: VisualGraphSpec;
  strategies: StudioStrategy[];
  datasets: StudioDataset[];
  instruments: string[];
  selectedProjectId: string | null;
  onRefresh: () => Promise<void>;
}) {
  const [builderMode, setBuilderMode] = useState<"visual" | "python" | "genai">("visual");
  const [strategyCodeSlug, setStrategyCodeSlug] = useState("studio_alpha_scalper");
  const [strategyName, setStrategyName] = useState("Studio Alpha Scalper");
  const [supportedSymbol, setSupportedSymbol] = useState(instruments[0] || "BTC/USD");
  const [graph, setGraph] = useState<VisualGraphSpec>(defaultGraph);
  const [selectedNodeId, setSelectedNodeId] = useState<string>(defaultGraph.nodes[0]?.id || "");
  const [edgeSource, setEdgeSource] = useState("");
  const [edgeTarget, setEdgeTarget] = useState("");
  const [pythonCode, setPythonCode] = useState(STARTER_PYTHON_STRATEGY);
  const [genaiPrompt, setGenaiPrompt] = useState(
    "Create an ETH/USD momentum breakout strategy with RSI 50 filter, AI confidence 0.58, stop-loss 0.25%, and take-profit 0.50%"
  );
  const [genaiDraft, setGenaiDraft] = useState<Record<string, unknown> | null>(null);
  const [validationOut, setValidationOut] = useState<{
    valid: boolean;
    errors: string[];
    warnings: string[];
    unitTests: Array<{ name: string; passed: boolean; detail: string }>;
  } | null>(null);

  const [selectedStrategyId, setSelectedStrategyId] = useState<string>("");
  const [selectedDatasetId, setSelectedDatasetId] = useState<string>(datasets[0]?.id || "");
  const [btResult, setBtResult] = useState<{
    strategy_name: string;
    symbol: string;
    metrics: Record<string, string | number>;
    equity_curve: Array<{ ts: string; equity: string }>;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const cardSurface = isLight
    ? "border-slate-300 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  const selectedNode = graph.nodes.find((n) => n.id === selectedNodeId) || null;

  const addVisualNode = (type: VisualNode["type"]) => {
    const tpl = NODE_PALETTE.find((p) => p.type === type);
    if (!tpl) return;
    const newId = `${type}_${graph.nodes.length + 1}`;
    const nextNode: VisualNode = {
      id: newId,
      type,
      label: `${tpl.label} #${graph.nodes.length + 1}`,
      position: { x: 120 + (graph.nodes.length % 4) * 200, y: 80 + Math.floor(graph.nodes.length / 4) * 110 },
      params: { ...tpl.defaultParams },
    };
    setGraph((prev) => ({ ...prev, nodes: [...prev.nodes, nextNode] }));
    setSelectedNodeId(newId);
  };

  const removeVisualNode = (id: string) => {
    setGraph((prev) => ({
      nodes: prev.nodes.filter((n) => n.id !== id),
      edges: prev.edges.filter((e) => e.source !== id && e.target !== id),
    }));
  };

  const connectVisualEdge = () => {
    if (!edgeSource || !edgeTarget || edgeSource === edgeTarget) return;
    const exists = graph.edges.some((e) => e.source === edgeSource && e.target === edgeTarget);
    if (!exists) {
      setGraph((prev) => ({ ...prev, edges: [...prev.edges, { source: edgeSource, target: edgeTarget }] }));
    }
  };

  const updateSelectedNodeParam = (key: string, rawVal: string) => {
    if (!selectedNode) return;
    const num = Number(rawVal);
    const parsed = rawVal === "true" ? true : rawVal === "false" ? false : Number.isFinite(num) && rawVal.trim() !== "" ? num : rawVal;
    setGraph((prev) => ({
      ...prev,
      nodes: prev.nodes.map((n) =>
        n.id === selectedNode.id ? { ...n, params: { ...n.params, [key]: parsed } } : n
      ),
    }));
  };

  const handleValidate = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const method = builderMode === "python" ? "python" : "visual";
      const res = await apiFetch<{
        valid: boolean;
        report?: { errors?: string[]; warnings?: string[] };
        unit_tests?: Array<{ name: string; passed: boolean; detail: string }>;
        compiled_python_preview?: string | null;
        error?: string | null;
      }>("/api/studio/strategies/validate", {
        method: "POST",
        body: JSON.stringify({
          creation_method: method,
          graph_spec: graph,
          python_code: pythonCode,
          default_params: {},
        }),
      });
      setValidationOut({
        valid: res.valid,
        errors: res.report?.errors || (res.error ? [res.error] : []),
        warnings: res.report?.warnings || [],
        unitTests: res.unit_tests || [],
      });
      if (method === "visual" && res.compiled_python_preview) {
        setPythonCode(res.compiled_python_preview);
      }
      setFeedback(
        res.valid
          ? "Validation & security checks passed."
          : "Validation reported errors. Review details below."
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Validation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleGenAIDraft = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiFetch<{
        reply: string;
        artifacts?: {
          draft_strategy?: {
            symbol: string;
            graph_spec: VisualGraphSpec;
            python_code: string;
            entry_exit_explanation: { entry: string; exit: string };
            identified_risks: string[];
          };
        };
      }>("/api/studio/genai/chat", {
        method: "POST",
        body: JSON.stringify({
          capability: "strategy_generation",
          prompt: genaiPrompt,
          project_id: selectedProjectId,
        }),
      });
      const draft = res.artifacts?.draft_strategy;
      if (draft) {
        setGenaiDraft(draft as unknown as Record<string, unknown>);
        setGraph(draft.graph_spec);
        setPythonCode(draft.python_code);
        setSupportedSymbol(draft.symbol);
        setFeedback("GenAI draft loaded into Visual & Python editors. Validate and backtest before deploying.");
      } else {
        setFeedback(res.reply);
      }
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "GenAI draft generation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveStrategyVersion = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const saved = await apiFetch<StudioStrategy>("/api/studio/strategies", {
        method: "POST",
        body: JSON.stringify({
          code: strategyCodeSlug,
          name: strategyName,
          project_id: selectedProjectId,
          creation_method: builderMode,
          supported_instruments: [supportedSymbol],
          graph_spec: graph,
          python_code: pythonCode,
          default_params: {},
          risk_params: { stop_loss_pct: 0.25, take_profit_pct: 0.45 },
        }),
      });
      setSelectedStrategyId(saved.id);
      await onRefresh();
      setFeedback(`Saved immutable strategy ${saved.name} v${saved.version} (${saved.validation_status}).`);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Failed to save strategy version.");
    } finally {
      setBusy(false);
    }
  };

  const handleRunBacktest = async () => {
    const stratId = selectedStrategyId || strategies[0]?.id;
    const dsId = selectedDatasetId || datasets[0]?.id;
    if (!stratId || !dsId) {
      setFeedback("Save a strategy version and create/select a dataset before backtesting.");
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiFetch<{
        strategy_name: string;
        symbol: string;
        metrics: Record<string, string | number>;
        equity_curve: Array<{ ts: string; equity: string }>;
      }>(`/api/studio/strategies/${stratId}/backtest`, {
        method: "POST",
        body: JSON.stringify({
          dataset_id: dsId,
          initial_equity: "10000",
          capital_pct: "10",
          fee_rate: "0.0005",
          slippage_bps: "2",
        }),
      });
      setBtResult(res);
      setFeedback(`Backtest completed for ${res.strategy_name} on ${res.symbol} (HYPOTHETICAL).`);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Backtest failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Mode Switcher & Metadata Header */}
      <div className={`rounded-xl border p-4 ${cardSurface}`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant={builderMode === "visual" ? "default" : "secondary"}
              onClick={() => setBuilderMode("visual")}
            >
              <GitBranch className="mr-1.5 h-3.5 w-3.5" />
              Visual Strategy Builder
            </Button>
            <Button
              size="sm"
              variant={builderMode === "python" ? "default" : "secondary"}
              onClick={() => setBuilderMode("python")}
            >
              <Code2 className="mr-1.5 h-3.5 w-3.5" />
              Python Strategy Editor
            </Button>
            <Button
              size="sm"
              variant={builderMode === "genai" ? "default" : "secondary"}
              onClick={() => setBuilderMode("genai")}
            >
              <Sparkles className="mr-1.5 h-3.5 w-3.5" />
              AI Strategy Builder
            </Button>
          </div>
          <Badge variant="sky">Isolated Worker Execution</Badge>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          <div>
            <label className="mb-1 block text-xs text-slate-400">Strategy Code Slug</label>
            <Input
              value={strategyCodeSlug}
              onChange={(e) => setStrategyCodeSlug(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))}
              placeholder="studio_alpha_scalper"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Display Name</label>
            <Input
              value={strategyName}
              onChange={(e) => setStrategyName(e.target.value)}
              placeholder="Studio Alpha Scalper"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Supported Instrument</label>
            <select
              aria-label="Supported Instrument"
              value={supportedSymbol}
              onChange={(e) => setSupportedSymbol(e.target.value)}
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
      </div>

      {feedback && (
        <div className="rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-2.5 text-xs text-sky-200">
          {feedback}
        </div>
      )}

      {/* 1. VISUAL STRATEGY BUILDER */}
      {builderMode === "visual" && (
        <div className="grid gap-4 lg:grid-cols-3">
          <div className={`rounded-xl border p-4 lg:col-span-2 ${cardSurface}`}>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-semibold">Node-Graph DAG Workspace ({graph.nodes.length} nodes, {graph.edges.length} edges)</div>
              <div className="flex flex-wrap gap-1.5">
                {NODE_PALETTE.map((item) => (
                  <button
                    key={item.type}
                    type="button"
                    onClick={() => addVisualNode(item.type)}
                    className="inline-flex items-center gap-1 rounded border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-[11px] text-sky-300 hover:bg-sky-500/20"
                  >
                    <Plus className="h-3 w-3" />
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="grid gap-2.5 sm:grid-cols-2">
              {graph.nodes.map((node) => {
                const incoming = graph.edges.filter((e) => e.target === node.id).map((e) => e.source);
                const active = node.id === selectedNodeId;
                return (
                  <div
                    key={node.id}
                    onClick={() => setSelectedNodeId(node.id)}
                    className={`cursor-pointer rounded-lg border p-3 transition ${
                      active
                        ? "border-sky-400 bg-sky-500/10"
                        : "border-slate-700/70 bg-slate-900/50 hover:border-slate-500"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <Badge variant="neutral">{node.type}</Badge>
                      <button
                        type="button"
                        aria-label={`Delete ${node.id}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          removeVisualNode(node.id);
                        }}
                        className="text-slate-400 hover:text-rose-400"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <div className="mt-1.5 text-xs font-semibold text-slate-100">{node.label}</div>
                    <div className="mt-1 font-mono text-[10px] text-slate-400">
                      id: {node.id} {incoming.length > 0 ? `← [${incoming.join(", ")}]` : "(root)"}
                    </div>
                  </div>
                );
              })}
            </div>

            {/* Edge Connector */}
            <div className="mt-4 flex flex-wrap items-end gap-2 border-t border-slate-800 pt-3">
              <div className="flex-1">
                <label className="mb-1 block text-[11px] text-slate-400">From Node</label>
                <select
                  value={edgeSource}
                  onChange={(e) => setEdgeSource(e.target.value)}
                  className="w-full rounded border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
                >
                  <option value="">Select source...</option>
                  {graph.nodes.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.label} ({n.id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex-1">
                <label className="mb-1 block text-[11px] text-slate-400">To Node</label>
                <select
                  value={edgeTarget}
                  onChange={(e) => setEdgeTarget(e.target.value)}
                  className="w-full rounded border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
                >
                  <option value="">Select target...</option>
                  {graph.nodes.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.label} ({n.id})
                    </option>
                  ))}
                </select>
              </div>
              <Button size="sm" variant="secondary" onClick={connectVisualEdge}>
                Connect Nodes
              </Button>
            </div>
          </div>

          {/* Node Inspector */}
          <div className={`rounded-xl border p-4 ${cardSurface}`}>
            <div className="mb-2 text-sm font-semibold">Node Parameter Inspector</div>
            {selectedNode ? (
              <div className="space-y-3">
                <div className="text-xs text-slate-400">
                  Editing <span className="font-mono text-sky-400">{selectedNode.id}</span> ({selectedNode.type})
                </div>
                {Object.entries(selectedNode.params).map(([k, v]) => (
                  <div key={k}>
                    <label className="mb-1 block font-mono text-[11px] text-slate-400">{k}</label>
                    <Input
                      value={String(v)}
                      onChange={(e) => updateSelectedNodeParam(k, e.target.value)}
                    />
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-xs text-slate-400">Select a node on the canvas to configure parameters.</div>
            )}
          </div>
        </div>
      )}

      {/* 2. PYTHON STRATEGY EDITOR */}
      {builderMode === "python" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-2 flex items-center justify-between">
            <div>
              <div className="text-sm font-semibold">Secure Isolated Python Strategy Editor</div>
              <div className="text-xs text-slate-400">
                Interface: <code className="font-mono">def on_bar(bar, history, state, params):</code> · Allowed imports: math, statistics, decimal, typing, dataclasses.
              </div>
            </div>
            <Badge variant="emerald">AST + Subprocess Isolated</Badge>
          </div>
          <textarea
            aria-label="Python strategy code editor"
            value={pythonCode}
            onChange={(e) => setPythonCode(e.target.value)}
            rows={18}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-emerald-200 focus:border-sky-500 focus:outline-none"
          />
        </div>
      )}

      {/* 3. AI STRATEGY BUILDER */}
      {builderMode === "genai" && (
        <div className={`rounded-xl border p-4 ${cardSurface}`}>
          <div className="mb-2 text-sm font-semibold">Generative AI Strategy Draft Assistant</div>
          <div className="mb-3 text-xs text-slate-400">
            Describe desired instrument, regime, entry/exit indicators, and risk targets. Generated drafts require validation and backtesting prior to deployment.
          </div>
          <textarea
            aria-label="Natural language strategy description"
            value={genaiPrompt}
            onChange={(e) => setGenaiPrompt(e.target.value)}
            rows={4}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-3 text-xs text-slate-100"
          />
          <div className="mt-3 flex gap-2">
            <Button size="sm" onClick={handleGenAIDraft} disabled={busy}>
              <Wand2 className="mr-1.5 h-3.5 w-3.5" />
              Generate Draft Strategy & Unit Tests
            </Button>
          </div>
          {genaiDraft && (
            <div className="mt-4 space-y-2 rounded-lg border border-slate-700/70 bg-slate-900/60 p-3 text-xs">
              <div className="font-semibold text-sky-300">Draft Generated (Review Required)</div>
              <div>
                <strong>Entry:</strong>{" "}
                {((genaiDraft.entry_exit_explanation as Record<string, string>) || {}).entry}
              </div>
              <div>
                <strong>Exit:</strong>{" "}
                {((genaiDraft.entry_exit_explanation as Record<string, string>) || {}).exit}
              </div>
              <div className="flex gap-2 pt-1">
                <Button size="sm" variant="secondary" onClick={() => setBuilderMode("visual")}>
                  Inspect Visual DAG
                </Button>
                <Button size="sm" variant="secondary" onClick={() => setBuilderMode("python")}>
                  Inspect Generated Python & Tests
                </Button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Actions: Validate, Save Version, Backtest */}
      <div className={`rounded-xl border p-4 ${cardSurface}`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={handleValidate} disabled={busy}>
              <CheckCircle2 className="mr-1.5 h-3.5 w-3.5" />
              Validate & Run Unit Tests
            </Button>
            <Button size="sm" onClick={handleSaveStrategyVersion} disabled={busy}>
              Save Strategy Version
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Backtest Strategy Version"
              value={selectedStrategyId}
              onChange={(e) => setSelectedStrategyId(e.target.value)}
              className="rounded-lg border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
            >
              <option value="">Latest Saved Strategy</option>
              {strategies.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} v{s.version} ({s.creation_method})
                </option>
              ))}
            </select>
            <select
              aria-label="Backtest Dataset"
              value={selectedDatasetId}
              onChange={(e) => setSelectedDatasetId(e.target.value)}
              className="rounded-lg border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
            >
              <option value="">Select Dataset...</option>
              {datasets.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} v{d.version} ({d.symbol} · {d.row_count} bars)
                </option>
              ))}
            </select>
            <Button size="sm" variant="default" onClick={handleRunBacktest} disabled={busy}>
              <Play className="mr-1.5 h-3.5 w-3.5" />
              Backtest Strategy
            </Button>
          </div>
        </div>

        {validationOut && (
          <div className="mt-4 space-y-2 rounded-lg border border-slate-700/60 bg-slate-950/40 p-3 text-xs">
            <div className="flex items-center gap-2">
              <Badge variant={validationOut.valid ? "emerald" : "rose"}>
                {validationOut.valid ? "VALIDATED" : "INVALID"}
              </Badge>
              {validationOut.errors.map((e, idx) => (
                <span key={idx} className="text-rose-400">
                  {e}
                </span>
              ))}
            </div>
            {validationOut.unitTests.length > 0 && (
              <div className="grid gap-1.5 sm:grid-cols-2">
                {validationOut.unitTests.map((t) => (
                  <div
                    key={t.name}
                    className="flex items-center justify-between rounded border border-slate-800 px-2.5 py-1 font-mono text-[11px]"
                  >
                    <span>{t.name}</span>
                    <span className={t.passed ? "text-emerald-400" : "text-rose-400"}>
                      {t.passed ? "PASS" : `FAIL (${t.detail})`}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {btResult && (
          <div className="mt-4 space-y-3 border-t border-slate-800 pt-4">
            <div className="flex items-center justify-between">
              <div className="text-xs font-semibold">
                Backtest Report: {btResult.strategy_name} ({btResult.symbol})
              </div>
              <Badge variant="amber">HYPOTHETICAL SIMULATION</Badge>
            </div>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-6">
              {[
                ["Net P&L", `$${btResult.metrics.net_pnl}`],
                ["Win Rate", `${(Number(btResult.metrics.win_rate) * 100).toFixed(1)}%`],
                ["Profit Factor", String(btResult.metrics.profit_factor)],
                ["Max Drawdown", `${btResult.metrics.max_drawdown_pct}%`],
                ["Sharpe Ratio", String(btResult.metrics.sharpe_ratio)],
                ["Trades / Fees", `${btResult.metrics.trade_count} / $${btResult.metrics.total_fees_quote}`],
              ].map(([lbl, val]) => (
                <div key={lbl} className="rounded-lg border border-slate-800 bg-slate-900/50 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">{lbl}</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-slate-100">{val}</div>
                </div>
              ))}
            </div>
            <MiniEquitySvgChart points={btResult.equity_curve} />
          </div>
        )}
      </div>
    </div>
  );
}
