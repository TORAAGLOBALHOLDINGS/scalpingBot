"use client";

import { RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsPerformanceReport, OptionsTradingMode } from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

export default function OptionsPerformancePage() {
  const [mode, setMode] = useState<OptionsTradingMode>("paper");
  const [rep, setRep] = useState<OptionsPerformanceReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setRep(await apiFetch<OptionsPerformanceReport>(`/api/options/performance?mode=${mode}`));
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to load options performance."
      );
    }
  }, [mode]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Performance Analytics</h1>
          <p className="text-xs text-slate-400">
            Dedicated Options P&amp;L, expectancy, profit factor, Sharpe ratio, fee drag, and
            drawdown analytics (isolated from Scalping trade history).
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value as OptionsTradingMode)}
            className="rounded-md border border-border bg-elevated px-2.5 py-1.5 text-xs"
          >
            <option value="paper">PAPER Ledger</option>
            <option value="live">LIVE Ledger</option>
          </select>
          <Button size="sm" variant="secondary" onClick={() => void load()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />

      {rep && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 font-mono">
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Current Equity</div>
              <div className="mt-0.5 text-base font-semibold">{money(rep.current_equity)}</div>
              <div className="text-[10px] text-slate-500">
                Start: {money(rep.starting_capital)}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Net P&amp;L / Fees</div>
              <div className="mt-0.5 text-base font-semibold">
                {money(rep.net_pnl)} / {money(rep.total_fees)}
              </div>
              <div className="text-[10px] text-slate-500">Gross: {money(rep.gross_pnl)}</div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Trades / Win Rate</div>
              <div className="mt-0.5 text-base font-semibold">
                {rep.trades_count} /{" "}
                {rep.win_rate !== null ? `${Number(rep.win_rate).toFixed(1)}%` : "—"}
              </div>
              <div className="text-[10px] text-slate-500">
                Expectancy: {money(rep.expectancy)}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Profit Factor / Max DD</div>
              <div className="mt-0.5 text-base font-semibold">
                {rep.profit_factor ? Number(rep.profit_factor).toFixed(2) : "—"} /{" "}
                {Number(rep.max_drawdown_pct).toFixed(2)}%
              </div>
              <div className="text-[10px] text-slate-500">
                Sharpe: {rep.sharpe_ratio ? Number(rep.sharpe_ratio).toFixed(2) : "—"}
              </div>
            </div>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <Card>
              <CardHeader>
                <CardTitle className="text-sm">Performance by Underlying</CardTitle>
              </CardHeader>
              <CardContent className="text-xs font-mono space-y-1.5">
                {Object.keys(rep.by_underlying).length === 0 ? (
                  <p className="font-sans text-slate-400">No closed trades in {mode} mode yet.</p>
                ) : (
                  Object.entries(rep.by_underlying).map(([sym, b]) => (
                    <div
                      key={sym}
                      className="flex items-center justify-between rounded border border-border bg-elevated/40 px-3 py-1.5"
                    >
                      <span className="font-semibold">{sym}</span>
                      <span>
                        {b.trades} trade(s) | WR {b.win_rate}% | Net ${b.net_pnl}
                      </span>
                    </div>
                  ))
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-sm">Exit Reason Distribution</CardTitle>
              </CardHeader>
              <CardContent className="text-xs font-mono space-y-1.5">
                {Object.keys(rep.by_exit_reason).length === 0 ? (
                  <p className="font-sans text-slate-400">No exit events recorded yet.</p>
                ) : (
                  Object.entries(rep.by_exit_reason).map(([reason, cnt]) => (
                    <div
                      key={reason}
                      className="flex items-center justify-between rounded border border-border bg-elevated/40 px-3 py-1.5"
                    >
                      <span>{reason}</span>
                      <span>{cnt}</span>
                    </div>
                  ))
                )}
              </CardContent>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
