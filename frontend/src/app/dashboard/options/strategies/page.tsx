"use client";

import { Copy, Play, Plus, RefreshCw, Save, Square } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsSignal,
  OptionsSignalDiagnostics,
  OptionsStrategy,
  OptionsStrategyKind,
  OptionsStrategyVersion,
} from "@/lib/options-types";

export default function OptionsStrategiesPage() {
  const [strategies, setStrategies] = useState<OptionsStrategy[]>([]);
  const [signals, setSignals] = useState<OptionsSignal[]>([]);
  const [diagnostics, setDiagnostics] = useState<OptionsSignalDiagnostics | null>(null);
  const [selected, setSelected] = useState<OptionsStrategy | null>(null);
  const [versions, setVersions] = useState<OptionsStrategyVersion[]>([]);
  const [paramsJson, setParamsJson] = useState("{}");
  const [exitJson, setExitJson] = useState("{}");
  const [timeframe, setTimeframe] = useState("5m");
  const [underlyingsCsv, setUnderlyingsCsv] = useState("IWM,SPY,QQQ,F,SOFI");

  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<OptionsStrategyKind>("opening_range_breakout");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [strats, sigs, diag] = await Promise.all([
        apiFetch<OptionsStrategy[]>("/api/options/strategies"),
        apiFetch<OptionsSignal[]>("/api/options/signals?limit=30"),
        apiFetch<OptionsSignalDiagnostics>("/api/options/signals/diagnostics?limit=200").catch(
          () => null
        ),
      ]);
      setStrategies(strats);
      setSignals(sigs);
      if (diag && typeof diag.evaluated_signals === "number") setDiagnostics(diag);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options strategies.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const selectStrategy = async (s: OptionsStrategy) => {
    setSelected(s);
    setParamsJson(JSON.stringify(s.parameters, null, 2));
    setExitJson(JSON.stringify(s.exit_rules, null, 2));
    setTimeframe(s.timeframe);
    setUnderlyingsCsv(s.underlyings.join(","));
    try {
      setVersions(
        await apiFetch<OptionsStrategyVersion[]>(`/api/options/strategies/${s.id}/versions`)
      );
    } catch {
      setVersions([]);
    }
  };

  const togglePaper = async (s: OptionsStrategy) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const endpoint = s.enabled_paper ? "disable" : "enable";
      const updated = await apiFetch<OptionsStrategy>(`/api/options/strategies/${s.id}/${endpoint}`, {
        method: "POST",
        body: JSON.stringify({ mode: "paper" }),
      });
      setNotice(
        `${updated.name} ${updated.enabled_paper ? "enabled" : "disabled"} in Options Paper Engine.`
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to toggle strategy.");
    } finally {
      setBusy(false);
    }
  };

  const cloneStrategy = async (s: OptionsStrategy) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const cloned = await apiFetch<OptionsStrategy>(`/api/options/strategies/${s.id}/clone`, {
        method: "POST",
        body: JSON.stringify({ new_name: `${s.name} (Clone v${s.active_version})` }),
      });
      setNotice(`Cloned '${cloned.name}' as an isolated experimental strategy (Live disabled).`);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Clone failed.");
    } finally {
      setBusy(false);
    }
  };

  const evaluateNow = async (s: OptionsStrategy) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const emitted = await apiFetch<OptionsSignal[]>(`/api/options/strategies/${s.id}/evaluate`, {
        method: "POST",
      });
      setNotice(
        `Evaluated ${s.name} across ${s.underlyings.length} underlying(s): ${emitted.length} signal(s) emitted.`
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Strategy evaluation failed.");
    } finally {
      setBusy(false);
    }
  };

  const saveVersion = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selected) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const parsedParams = JSON.parse(paramsJson) as Record<string, unknown>;
      const parsedExits = JSON.parse(exitJson) as Record<string, unknown>;
      const syms = underlyingsCsv
        .split(",")
        .map((x) => x.trim().toUpperCase())
        .filter(Boolean);
      const updated = await apiFetch<OptionsStrategy>(`/api/options/strategies/${selected.id}`, {
        method: "PUT",
        body: JSON.stringify({
          timeframe,
          underlyings: syms,
          parameters: parsedParams,
          exit_rules: parsedExits,
          notes: "Updated via Options Strategy Workbench",
        }),
      });
      setNotice(`Saved immutable version v${updated.active_version} for ${updated.name}.`);
      await load();
      await selectStrategy(updated);
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Invalid JSON or strategy update failed."
      );
    } finally {
      setBusy(false);
    }
  };

  const createExperimental = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await apiFetch<OptionsStrategy>("/api/options/strategies", {
        method: "POST",
        body: JSON.stringify({
          name: newName.trim(),
          strategy_kind: newKind,
          description: "Custom experimental options strategy (Paper-only until validated).",
          timeframe: "5m",
        }),
      });
      setNewName("");
      setNotice(`Created experimental strategy '${created.name}' (Live auto-deploy blocked).`);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Create strategy failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Trading Strategy Engine</h1>
          <p className="text-xs text-slate-400">
            Independent parameters, versioned rules, timeframes, and metrics. Experimental
            strategies are strictly blocked from live trading deployment.
          </p>
        </div>
        <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </Button>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        {strategies.map((s) => (
          <Card key={s.id} data-testid={`options-strategy-card-${s.strategy_kind}`}>
            <CardHeader className="pb-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="text-sm">{s.name}</CardTitle>
                <div className="flex items-center gap-1.5">
                  <Badge variant="neutral">v{s.active_version}</Badge>
                  <Badge variant="sky">{s.timeframe}</Badge>
                  {s.is_experimental && <Badge variant="amber">EXPERIMENTAL</Badge>}
                  <Badge variant={s.enabled_paper ? "emerald" : "neutral"}>
                    {s.enabled_paper ? "PAPER ON" : "PAPER OFF"}
                  </Badge>
                </div>
              </div>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <p className="text-slate-400">{s.description}</p>
              <div className="grid grid-cols-4 gap-2 rounded border border-border bg-elevated/40 p-2 font-mono">
                <div>
                  <div className="text-[10px] text-slate-500">Signals</div>
                  <div>{s.metrics.signals_count}</div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">Trades</div>
                  <div>{s.metrics.trades_count}</div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">Win Rate</div>
                  <div>
                    {s.metrics.win_rate !== null
                      ? `${Number(s.metrics.win_rate).toFixed(0)}%`
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-slate-500">Net P&amp;L</div>
                  <div>${Number(s.metrics.net_pnl).toFixed(2)}</div>
                </div>
              </div>
              <div className="flex flex-wrap gap-1.5">
                <Button
                  size="sm"
                  variant={s.enabled_paper ? "secondary" : "default"}
                  disabled={busy}
                  onClick={() => void togglePaper(s)}
                >
                  {s.enabled_paper ? (
                    <>
                      <Square className="h-3 w-3" /> Disable Paper
                    </>
                  ) : (
                    <>
                      <Play className="h-3 w-3" /> Enable Paper
                    </>
                  )}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void selectStrategy(s)}
                >
                  Edit Rules
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void cloneStrategy(s)}
                >
                  <Copy className="h-3 w-3" /> Clone
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void evaluateNow(s)}
                >
                  Scan Now
                </Button>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>

      {selected && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">
              Edit Strategy Parameters — {selected.name} (Active v{selected.active_version})
            </CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 lg:grid-cols-2 text-xs">
            <form onSubmit={saveVersion} className="space-y-3">
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-slate-400">Timeframe</label>
                  <select
                    value={timeframe}
                    onChange={(e) => setTimeframe(e.target.value)}
                    className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                  >
                    <option value="1m">1m</option>
                    <option value="5m">5m</option>
                    <option value="15m">15m</option>
                  </select>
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
              <div>
                <label className="block text-slate-400">Parameters (JSON)</label>
                <textarea
                  rows={5}
                  value={paramsJson}
                  onChange={(e) => setParamsJson(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated p-2 font-mono"
                />
              </div>
              <div>
                <label className="block text-slate-400">Exit Rules (JSON)</label>
                <textarea
                  rows={4}
                  value={exitJson}
                  onChange={(e) => setExitJson(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated p-2 font-mono"
                />
              </div>
              <Button type="submit" size="sm" disabled={busy}>
                <Save className="h-3.5 w-3.5" /> Save New Immutable Version
              </Button>
            </form>
            <div>
              <div className="mb-2 font-semibold text-slate-300">
                Immutable Version History ({versions.length})
              </div>
              <div className="space-y-2 max-h-72 overflow-y-auto">
                {versions.map((v) => (
                  <div
                    key={v.id}
                    className="rounded border border-border bg-elevated/40 p-2.5 font-mono text-[11px]"
                  >
                    <div className="font-semibold text-violet-200">
                      v{v.version} — {v.notes || "Version snapshot"}
                    </div>
                    <div className="text-slate-400">{JSON.stringify(v.parameters)}</div>
                  </div>
                ))}
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Create Experimental Options Strategy</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={createExperimental} className="flex flex-wrap items-end gap-2 text-xs">
            <div>
              <label className="block text-slate-400" htmlFor="new-strat-name">
                Strategy Name
              </label>
              <input
                id="new-strat-name"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="e.g. Fast 5m ORB"
                className="mt-1 rounded border border-border bg-elevated px-2.5 py-1.5"
              />
            </div>
            <div>
              <label className="block text-slate-400" htmlFor="new-strat-kind">
                Base Engine
              </label>
              <select
                id="new-strat-kind"
                value={newKind}
                onChange={(e) => setNewKind(e.target.value as OptionsStrategyKind)}
                className="mt-1 rounded border border-border bg-elevated px-2.5 py-1.5"
              >
                <option value="vwap_breakout_retest">VWAP Breakout &amp; Retest</option>
                <option value="opening_range_breakout">Opening Range Breakout</option>
                <option value="momentum_pullback">Momentum Pullback</option>
                <option value="trend_continuation">Trend Continuation</option>
                <option value="custom">Custom Parameterized</option>
              </select>
            </div>
            <Button type="submit" size="sm" variant="secondary" disabled={busy}>
              <Plus className="h-3.5 w-3.5" /> Create Experimental Strategy
            </Button>
          </form>
        </CardContent>
      </Card>

      {diagnostics && diagnostics.evaluated_signals > 0 && (
        <Card data-testid="options-signal-funnel-card">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">
              Signal-to-Order Execution Funnel &amp; Rejection Attribution (Last{" "}
              {diagnostics.evaluated_signals} Signals)
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="grid grid-cols-2 gap-2 font-mono sm:grid-cols-6">
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Orders Submitted</div>
                <div className="text-emerald-300 font-semibold">
                  {diagnostics.outcomes.paper_order_submitted ?? 0}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Portfolio Capped</div>
                <div className="text-slate-200">
                  {diagnostics.outcomes.portfolio_limit_reached ?? 0}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">No Eligible Contract</div>
                <div className="text-amber-200">
                  {diagnostics.outcomes.no_eligible_contract ?? 0}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">ML Vetoed</div>
                <div>{diagnostics.outcomes.ml_vetoed ?? 0}</div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Risk Rejected</div>
                <div className="text-rose-300">{diagnostics.outcomes.risk_rejected ?? 0}</div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">ML Rule-Only Fallbacks</div>
                <div className="text-sky-300">
                  {diagnostics.ml_statuses.fallback_rules_only ?? 0}
                </div>
              </div>
            </div>
            {Object.keys(diagnostics.top_rejection_reasons).length > 0 && (
              <div>
                <div className="mb-1 text-[11px] text-slate-400">
                  Top Contract &amp; Pre-Trade Risk Rejection Filters:
                </div>
                <div className="flex flex-wrap gap-1.5 font-mono text-[11px]">
                  {Object.entries(diagnostics.top_rejection_reasons).map(([reason, count]) => (
                    <Badge key={reason} variant="neutral">
                      {reason}: {count}
                    </Badge>
                  ))}
                </div>
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {signals.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">Recent Options Strategy Signals ({signals.length})</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1.5 text-xs font-mono">
            {signals.slice(0, 12).map((sg) => {
              const rawQ = Number(sg.signal_quality);
              const qPct = rawQ > 1.0 ? rawQ : rawQ * 100;
              const outcome = String(sg.rationale?.outcome ?? "manual_scan");
              const mlStatus = String(sg.rationale?.ml_status ?? "");
              const portfolioBlockReason = sg.rationale?.portfolio_block_reason
                ? String(sg.rationale.portfolio_block_reason)
                : null;
              const rejCounts = sg.rationale?.rejection_counts as
                | Record<string, number>
                | undefined;
              const topRej =
                rejCounts && Object.keys(rejCounts).length > 0
                  ? Object.entries(rejCounts)
                      .slice(0, 2)
                      .map(([k, v]) => `${k}(${v})`)
                      .join(", ")
                  : portfolioBlockReason;
              return (
                <div
                  key={sg.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-border bg-elevated/40 px-3 py-1.5"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      {sg.underlying_symbol} →{" "}
                      <strong
                        className={sg.direction === "call" ? "text-emerald-300" : "text-rose-300"}
                      >
                        {sg.direction.toUpperCase()}
                      </strong>{" "}
                      @ ${Number(sg.underlying_price).toFixed(2)} (Quality: {qPct.toFixed(0)}%)
                    </span>
                    <Badge
                      variant={
                        outcome === "paper_order_submitted"
                          ? "emerald"
                          : outcome === "risk_rejected"
                            ? "rose"
                            : "neutral"
                      }
                    >
                      {outcome}
                    </Badge>
                    {mlStatus === "fallback_rules_only" && (
                      <Badge variant="amber">rule-only fallback</Badge>
                    )}
                    {topRej && <span className="text-[11px] text-amber-200/90">[{topRej}]</span>}
                  </div>
                  <span className="text-[11px] text-slate-500">
                    {new Date(sg.created_at).toLocaleString()}
                  </span>
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
