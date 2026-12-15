"use client";

import { CalendarCheck2, RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsPerformanceReport,
  OptionsPerformanceSnapshot,
  OptionsTradingMode,
} from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

function pct(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `${n.toFixed(1)}%` : v;
}

export default function OptionsPerformancePage() {
  const [mode, setMode] = useState<OptionsTradingMode>("paper");
  const [rep, setRep] = useState<OptionsPerformanceReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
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

  const triggerDailyRollup = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const snap = await apiFetch<OptionsPerformanceSnapshot>(
        `/api/options/performance/rollup?mode=${mode}`,
        { method: "POST" }
      );
      setStatus(
        `Rolled up ${snap.trading_mode.toUpperCase()} performance snapshot for ${snap.snapshot_date} (equity ${money(snap.equity)}).`
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Daily snapshot rollup failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Performance Analytics</h1>
          <p className="text-xs text-slate-400">
            Dedicated Options P&amp;L, expectancy, profit factor, Sharpe ratio, commission/fee-drag
            attribution, and automated 16:05 ET post-close snapshot ledger.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="Performance ledger mode"
            value={mode}
            onChange={(e) => setMode(e.target.value as OptionsTradingMode)}
            className="rounded-md border border-border bg-elevated px-2.5 py-1.5 text-xs"
          >
            <option value="paper">PAPER Ledger</option>
            <option value="live">LIVE Ledger</option>
          </select>
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            onClick={() => void triggerDailyRollup()}
          >
            <CalendarCheck2 className="h-3.5 w-3.5" /> Snapshot Daily Rollup
          </Button>
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => void load()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />
      {status && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-200">
          {status}
        </div>
      )}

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

          {rep.fee_drag && (
            <Card data-testid="options-fee-drag-card">
              <CardHeader>
                <CardTitle className="text-sm">
                  Commission &amp; Clearing Fee-Drag Attribution
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 font-mono text-xs">
                  <div className="rounded border border-border bg-elevated/40 p-2.5">
                    <div className="text-[10px] text-slate-500">Avg Round-Trip Fee / Trade</div>
                    <div className="mt-0.5 text-sm">{money(rep.fee_drag.avg_fee_per_trade)}</div>
                  </div>
                  <div className="rounded border border-border bg-elevated/40 p-2.5">
                    <div className="text-[10px] text-slate-500">Fees % of Gross Wins</div>
                    <div className="mt-0.5 text-sm">
                      {pct(rep.fee_drag.fee_to_gross_win_pct)}
                    </div>
                  </div>
                  <div className="rounded border border-border bg-elevated/40 p-2.5">
                    <div className="text-[10px] text-slate-500">Fees % of Starting Capital</div>
                    <div className="mt-0.5 text-sm">
                      {pct(rep.fee_drag.fee_pct_of_starting_capital)}
                    </div>
                  </div>
                  <div className="rounded border border-border bg-elevated/40 p-2.5">
                    <div className="text-[10px] text-slate-500">Break-Even Win Rate (Net)</div>
                    <div className="mt-0.5 text-sm">
                      {pct(rep.fee_drag.breakeven_win_rate_after_fees_pct)}
                    </div>
                  </div>
                </div>
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader>
              <CardTitle className="text-sm">
                Per-Strategy Expectancy &amp; Fee-Drag Attribution
              </CardTitle>
            </CardHeader>
            <CardContent className="text-xs">
              {!rep.by_strategy || rep.by_strategy.length === 0 ? (
                <p className="text-slate-400">No closed strategy trades in {mode} mode yet.</p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                      <tr>
                        <th className="py-2 pr-3">Strategy</th>
                        <th className="py-2 pr-3">Trades</th>
                        <th className="py-2 pr-3">Win Rate</th>
                        <th className="py-2 pr-3">Gross P&amp;L</th>
                        <th className="py-2 pr-3">Fees</th>
                        <th className="py-2 pr-3">Fee Drag</th>
                        <th className="py-2 pr-3">Expectancy</th>
                        <th className="py-2">Net P&amp;L</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border font-mono">
                      {rep.by_strategy.map((s) => (
                        <tr key={s.strategy_id ?? "manual"}>
                          <td className="py-2 pr-3 font-sans font-medium">{s.strategy_name}</td>
                          <td className="py-2 pr-3">{s.trades}</td>
                          <td className="py-2 pr-3">{s.win_rate}%</td>
                          <td className="py-2 pr-3">{money(s.gross_pnl)}</td>
                          <td className="py-2 pr-3">{money(s.total_fees)}</td>
                          <td className="py-2 pr-3">
                            {s.fee_drag_pct ? `${s.fee_drag_pct}%` : "—"}
                          </td>
                          <td className="py-2 pr-3">{money(s.expectancy)}</td>
                          <td className="py-2">{money(s.net_pnl)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>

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

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between text-sm">
                <span>Daily Post-Market Performance Snapshots (16:05 ET / 13:05 ET Early Close)</span>
                <Badge variant="sky">{rep.daily_snapshots?.length ?? 0} days</Badge>
              </CardTitle>
            </CardHeader>
            <CardContent className="text-xs">
              {!rep.daily_snapshots || rep.daily_snapshots.length === 0 ? (
                <p className="text-slate-400">
                  No daily snapshots persisted yet. <code>options-engine</code> snapshots daily at
                  16:05 ET (or click <strong>Snapshot Daily Rollup</strong> above).
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                      <tr>
                        <th className="py-2 pr-3">Date</th>
                        <th className="py-2 pr-3">Equity</th>
                        <th className="py-2 pr-3">Cash</th>
                        <th className="py-2 pr-3">Day Realized</th>
                        <th className="py-2 pr-3">Unrealized</th>
                        <th className="py-2 pr-3">Day Fees</th>
                        <th className="py-2 pr-3">Total Trades</th>
                        <th className="py-2">Max DD</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border font-mono">
                      {rep.daily_snapshots.map((s) => (
                        <tr key={s.id}>
                          <td className="py-2 pr-3">{s.snapshot_date}</td>
                          <td className="py-2 pr-3">{money(s.equity)}</td>
                          <td className="py-2 pr-3">{money(s.cash_balance)}</td>
                          <td className="py-2 pr-3">{money(s.realized_pnl_day)}</td>
                          <td className="py-2 pr-3">{money(s.unrealized_pnl)}</td>
                          <td className="py-2 pr-3">{money(s.fees_day)}</td>
                          <td className="py-2 pr-3">{s.trades_count}</td>
                          <td className="py-2">{Number(s.max_drawdown_pct).toFixed(2)}%</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
