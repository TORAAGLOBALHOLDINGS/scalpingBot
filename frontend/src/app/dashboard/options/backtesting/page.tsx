"use client";

import { AlertTriangle, Download, Play } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsBacktestRun, OptionsStrategy } from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

export default function OptionsBacktestingPage() {
  const [strategies, setStrategies] = useState<OptionsStrategy[]>([]);
  const [runs, setRuns] = useState<OptionsBacktestRun[]>([]);
  const [activeRun, setActiveRun] = useState<OptionsBacktestRun | null>(null);
  const [strategyId, setStrategyId] = useState("");
  const [underlyingsCsv, setUnderlyingsCsv] = useState("F,SPY,QQQ");
  const [startDate, setStartDate] = useState("2026-12-01");
  const [endDate, setEndDate] = useState("2026-12-15");
  const [minDte, setMinDte] = useState("14");
  const [maxDte, setMaxDte] = useState("30");
  const [capital, setCapital] = useState("1000");
  const [slippageBps, setSlippageBps] = useState("25");
  const [refreshBars, setRefreshBars] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [st, bt] = await Promise.all([
        apiFetch<OptionsStrategy[]>("/api/options/strategies"),
        apiFetch<OptionsBacktestRun[]>("/api/options/backtests"),
      ]);
      setStrategies(st);
      setRuns(bt);
      if (st.length > 0 && !strategyId) setStrategyId(st[0].id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options backtests.");
    }
  }, [strategyId]);

  useEffect(() => {
    void load();
  }, [load]);

  const runBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const syms = underlyingsCsv
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const res = await apiFetch<OptionsBacktestRun>("/api/options/backtests", {
        method: "POST",
        body: JSON.stringify({
          strategy_id: strategyId || null,
          underlyings: syms,
          start_date: startDate,
          end_date: endDate,
          min_dte: Number(minDte),
          max_dte: Number(maxDte),
          starting_capital: capital,
          slippage_bps: slippageBps,
          refresh_live_bars: refreshBars,
        }),
      });
      setActiveRun(res);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Backtest execution failed.");
    } finally {
      setBusy(false);
    }
  };

  const inspectRun = async (id: string) => {
    setError(null);
    try {
      setActiveRun(await apiFetch<OptionsBacktestRun>(`/api/options/backtests/${id}`));
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load backtest details.");
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-bold tracking-tight">Options Strategy Backtesting</h1>
        <p className="text-xs text-slate-400">
          Chronological anti-lookahead bar execution with bid/ask spread, commissions, clearing
          fees, and slippage. Runs without recorded historical option chain archives are prominently
          labeled as synthetic approximations.
        </p>
      </div>

      <ErrorBanner message={error} />

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Configure Backtest Run</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={runBacktest} className="grid gap-3 sm:grid-cols-4 text-xs">
            <div>
              <label className="block text-slate-400">Strategy</label>
              <select
                value={strategyId}
                onChange={(e) => setStrategyId(e.target.value)}
                className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
              >
                {strategies.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} (v{s.active_version})
                  </option>
                ))}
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
            <div>
              <label className="block text-slate-400">Start Date</label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
              />
            </div>
            <div>
              <label className="block text-slate-400">End Date</label>
              <input
                type="date"
                value={endDate}
                onChange={(e) => setEndDate(e.target.value)}
                className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
              />
            </div>
            <div>
              <label className="block text-slate-400">Min / Max DTE</label>
              <div className="mt-1 flex gap-1.5">
                <input
                  type="number"
                  value={minDte}
                  onChange={(e) => setMinDte(e.target.value)}
                  className="w-1/2 rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                />
                <input
                  type="number"
                  value={maxDte}
                  onChange={(e) => setMaxDte(e.target.value)}
                  className="w-1/2 rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                />
              </div>
            </div>
            <div>
              <label className="block text-slate-400">Starting Capital ($)</label>
              <input
                type="number"
                value={capital}
                onChange={(e) => setCapital(e.target.value)}
                className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
              />
            </div>
            <div>
              <label className="block text-slate-400">Slippage (bps)</label>
              <input
                type="number"
                value={slippageBps}
                onChange={(e) => setSlippageBps(e.target.value)}
                className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
              />
            </div>
            <div className="flex flex-col justify-end gap-1.5">
              <label className="flex items-center gap-1.5 text-[11px] text-slate-300">
                <input
                  type="checkbox"
                  checked={refreshBars}
                  onChange={(e) => setRefreshBars(e.target.checked)}
                />
                Pull latest DXLink 5m bars
              </label>
              <Button type="submit" size="sm" disabled={busy}>
                <Play className="h-3.5 w-3.5" /> Run Anti-Lookahead Backtest
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {activeRun && (
        <Card data-testid="options-backtest-result">
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-sm">
                Backtest Report — {activeRun.strategy_kind} v{activeRun.strategy_version} (
                {activeRun.underlyings.join(", ")})
              </CardTitle>
              <div className="flex items-center gap-2">
                <Badge variant={activeRun.is_approximation ? "amber" : "emerald"}>
                  {activeRun.data_quality}
                </Badge>
                <a
                  href={`/api/options/backtests/${activeRun.id}/export?fmt=csv`}
                  className="inline-flex items-center gap-1 rounded border border-border bg-elevated px-2 py-1 text-xs text-slate-200 hover:border-violet-500/40"
                >
                  <Download className="h-3 w-3" /> CSV
                </a>
                <a
                  href={`/api/options/backtests/${activeRun.id}/export?fmt=json`}
                  className="inline-flex items-center gap-1 rounded border border-border bg-elevated px-2 py-1 text-xs text-slate-200 hover:border-violet-500/40"
                >
                  <Download className="h-3 w-3" /> JSON
                </a>
              </div>
            </div>
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            <div
              data-testid="options-backtest-quality-banner"
              className={
                activeRun.is_approximation
                  ? "flex items-start gap-2 rounded-lg border border-amber-500/50 bg-amber-500/15 px-3.5 py-2.5 text-amber-100"
                  : "rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3.5 py-2.5 text-emerald-100"
              }
            >
              {activeRun.is_approximation && (
                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300 mt-0.5" />
              )}
              <span>{activeRun.data_quality_notice}</span>
            </div>

            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5 font-mono">
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Trades / Win Rate</div>
                <div>
                  {activeRun.trades_count} /{" "}
                  {activeRun.win_rate !== null ? `${Number(activeRun.win_rate).toFixed(1)}%` : "—"}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Net P&amp;L / Ending Eq</div>
                <div>
                  {money(activeRun.net_pnl)} / {money(activeRun.ending_equity)}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Profit Factor / Expectancy</div>
                <div>
                  {activeRun.profit_factor
                    ? Number(activeRun.profit_factor).toFixed(2)
                    : "—"}{" "}
                  / {money(activeRun.expectancy)}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Max DD / Sharpe</div>
                <div>
                  {Number(activeRun.max_drawdown_pct).toFixed(2)}% /{" "}
                  {activeRun.sharpe_ratio ? Number(activeRun.sharpe_ratio).toFixed(2) : "—"}
                </div>
              </div>
              <div className="rounded border border-border bg-elevated/40 p-2">
                <div className="text-[10px] text-slate-500">Fees / Slippage</div>
                <div>
                  {money(activeRun.total_fees)} / {money(activeRun.total_slippage)}
                </div>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Strategy Version Comparison ({runs.length} runs)</CardTitle>
        </CardHeader>
        <CardContent>
          {runs.length === 0 ? (
            <p className="text-xs text-slate-400">No options backtest runs executed yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Strategy</th>
                    <th className="py-2 pr-3">Data Quality</th>
                    <th className="py-2 pr-3">Dates</th>
                    <th className="py-2 pr-3">Trades</th>
                    <th className="py-2 pr-3">Win Rate</th>
                    <th className="py-2 pr-3">Net P&amp;L</th>
                    <th className="py-2 pr-3">Max DD</th>
                    <th className="py-2">Inspect</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {runs.map((r) => (
                    <tr key={r.id}>
                      <td className="py-2 pr-3">
                        {r.strategy_kind} v{r.strategy_version}
                      </td>
                      <td className="py-2 pr-3">
                        <Badge variant={r.is_approximation ? "amber" : "emerald"}>
                          {r.is_approximation ? "APPROXIMATION" : "QUALIFIED"}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3">
                        {r.start_date} → {r.end_date}
                      </td>
                      <td className="py-2 pr-3">{r.trades_count}</td>
                      <td className="py-2 pr-3">
                        {r.win_rate !== null ? `${Number(r.win_rate).toFixed(1)}%` : "—"}
                      </td>
                      <td className="py-2 pr-3">{money(r.net_pnl)}</td>
                      <td className="py-2 pr-3">{Number(r.max_drawdown_pct).toFixed(2)}%</td>
                      <td className="py-2">
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => void inspectRun(r.id)}
                        >
                          View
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
