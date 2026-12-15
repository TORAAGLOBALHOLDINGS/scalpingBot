"use client";

import { AlertTriangle, Award, Database, Download, Play, Sparkles, Upload } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsBacktestRun,
  OptionsHistoricalQuoteImportResult,
  OptionsQuoteArchiveCoverage,
  OptionsStrategy,
  OptionsTournamentEntry,
  OptionsWalkForwardTournament,
} from "@/lib/options-types";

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
  const [coverage, setCoverage] = useState<OptionsQuoteArchiveCoverage[]>([]);
  const [importFormat, setImportFormat] = useState<"csv" | "jsonl">("csv");
  const [importPayload, setImportPayload] = useState("");
  const [importResult, setImportResult] = useState<OptionsHistoricalQuoteImportResult | null>(null);
  const [tournament, setTournament] = useState<OptionsWalkForwardTournament | null>(null);
  const [promoNotice, setPromoNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [st, bt, cov] = await Promise.all([
        apiFetch<OptionsStrategy[]>("/api/options/strategies"),
        apiFetch<OptionsBacktestRun[]>("/api/options/backtests"),
        apiFetch<OptionsQuoteArchiveCoverage[]>("/api/options/backtests/quote-coverage").catch(
          () => []
        ),
      ]);
      setStrategies(st);
      setRuns(bt);
      setCoverage(cov);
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

  const handleFilePick = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    setImportPayload(text);
    if (file.name.toLowerCase().endsWith(".jsonl") || file.name.toLowerCase().endsWith(".ndjson")) {
      setImportFormat("jsonl");
    } else {
      setImportFormat("csv");
    }
  };

  const handleImportQuotes = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!importPayload.trim()) return;
    setBusy(true);
    setError(null);
    setImportResult(null);
    try {
      const res = await apiFetch<OptionsHistoricalQuoteImportResult>(
        "/api/options/backtests/import-quotes",
        {
          method: "POST",
          body: JSON.stringify({
            format: importFormat,
            payload: importPayload,
            source: "ui_import",
            derive_underlying_bars: true,
          }),
        }
      );
      setImportResult(res);
      setImportPayload("");
      await load();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Historical option chain import failed."
      );
    } finally {
      setBusy(false);
    }
  };

  const handleRunTournament = async () => {
    setBusy(true);
    setError(null);
    setPromoNotice(null);
    try {
      const syms = underlyingsCsv
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const res = await apiFetch<OptionsWalkForwardTournament>(
        "/api/options/backtests/tournament",
        {
          method: "POST",
          body: JSON.stringify({
            underlyings: syms,
            start_date: startDate,
            end_date: endDate,
            min_dte: Number(minDte),
            max_dte: Number(maxDte),
            starting_capital: capital,
            slippage_bps: slippageBps,
            train_ratio: 0.7,
            purge_bars: 2,
            persist_winner_run: true,
            refresh_live_bars: refreshBars,
          }),
        }
      );
      setTournament(res);
      await load();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Walk-forward tournament execution failed."
      );
    } finally {
      setBusy(false);
    }
  };

  const handlePromoteToPaper = async (entry: OptionsTournamentEntry) => {
    if (!entry.strategy_id) return;
    setBusy(true);
    setError(null);
    setPromoNotice(null);
    try {
      const syms = underlyingsCsv
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const updated = await apiFetch<OptionsStrategy>(
        `/api/options/strategies/${entry.strategy_id}/promote-paper`,
        {
          method: "POST",
          body: JSON.stringify({
            variant_label: entry.variant_label,
            parameters: entry.parameters,
            exit_rules: entry.exit_rules,
            underlyings: syms.length > 0 ? syms : null,
          }),
        }
      );
      setPromoNotice(
        `Promoted ${updated.name} (${entry.variant_label}) to v${updated.active_version} in PAPER mode (LIVE remains disabled).`
      );
      await load();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to promote tournament variant."
      );
    } finally {
      setBusy(false);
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
          <CardTitle className="flex items-center gap-2 text-sm">
            <Database className="h-4 w-4 text-emerald-400" />
            Qualified Historical Option Chain Archive &amp; Importer
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          {coverage.length === 0 ? (
            <p className="text-slate-400">
              No archived option chain quotes in TimescaleDB yet. Import historical two-sided
              bid/ask CSV or JSONL archives below (or let <code>options-engine</code> archive live
              ATM quotes during regular trading hours) to unlock{" "}
              <Badge variant="emerald">qualified_historical_chains</Badge> backtests.
            </p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {coverage.map((c) => (
                <div
                  key={c.underlying_symbol}
                  data-testid={`quote-coverage-${c.underlying_symbol}`}
                  className="rounded border border-border bg-elevated/50 px-2.5 py-1.5 font-mono text-[11px]"
                >
                  <span className="font-semibold text-emerald-300">{c.underlying_symbol}</span>:{" "}
                  {c.quote_rows} quotes · {c.distinct_contracts} contracts (
                  {c.min_ts.slice(0, 10)} → {c.max_ts.slice(0, 10)})
                </div>
              ))}
            </div>
          )}

          {importResult && (
            <div
              data-testid="options-quote-import-summary"
              className="rounded border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-emerald-100"
            >
              Imported <strong>{importResult.quotes_upserted}</strong> two-sided option quotes
              across <strong>{importResult.contracts_upserted}</strong> contracts (
              {importResult.underlyings.join(", ") || "—"}); derived{" "}
              <strong>{importResult.bars_derived}</strong> 5m bars; skipped{" "}
              <strong>{importResult.skipped_invalid_rows}</strong> invalid/crossed rows.
            </div>
          )}

          <form onSubmit={handleImportQuotes} className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <select
                aria-label="Import format"
                value={importFormat}
                onChange={(e) => setImportFormat(e.target.value as "csv" | "jsonl")}
                className="rounded border border-border bg-elevated px-2 py-1"
              >
                <option value="csv">CSV (occ_symbol,ts,bid,ask,delta,iv,underlying_price)</option>
                <option value="jsonl">JSONL (one quote JSON object per line)</option>
              </select>
              <input
                type="file"
                accept=".csv,.jsonl,.ndjson,.json"
                onChange={(e) => void handleFilePick(e)}
                className="text-[11px] text-slate-400"
              />
            </div>
            <textarea
              aria-label="Historical option quotes payload"
              rows={3}
              value={importPayload}
              onChange={(e) => setImportPayload(e.target.value)}
              placeholder="occ_symbol,ts,bid,ask,delta,implied_volatility,underlying_price&#10;F261231C00011000,2026-12-15T14:35:00Z,0.11,0.12,0.51,0.33,11.05"
              className="w-full rounded border border-border bg-elevated p-2 font-mono text-[11px]"
            />
            <div className="flex justify-end">
              <Button
                type="submit"
                size="sm"
                variant="secondary"
                disabled={busy || importPayload.trim().length < 10}
              >
                <Upload className="h-3.5 w-3.5" /> Import Historical Chain Quotes
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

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
              <div className="flex flex-wrap gap-1.5">
                <Button type="submit" size="sm" disabled={busy}>
                  <Play className="h-3.5 w-3.5" /> Run Anti-Lookahead Backtest
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  data-testid="options-run-tournament-btn"
                  onClick={() => void handleRunTournament()}
                >
                  <Sparkles className="h-3.5 w-3.5" /> Run 4-Strategy Walk-Forward Tournament
                </Button>
              </div>
            </div>
          </form>
        </CardContent>
      </Card>

      {promoNotice && (
        <div
          data-testid="options-tournament-promo-banner"
          className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-200"
        >
          {promoNotice}
        </div>
      )}

      {tournament && (
        <Card data-testid="options-tournament-card">
          <CardHeader className="pb-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="flex items-center gap-2 text-sm">
                <Award className="h-4 w-4 text-violet-300" />
                Walk-Forward Strategy Tournament &amp; Fee-Aware Optimizer (
                {tournament.candidates_evaluated} variants · {tournament.train_bar_count} Train /{" "}
                {tournament.oos_bar_count} OOS bars · {tournament.purge_bars} embargo)
              </CardTitle>
              <Badge variant={tournament.is_approximation ? "amber" : "emerald"}>
                {tournament.data_quality}
              </Badge>
            </div>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div
              className={
                tournament.is_approximation
                  ? "flex items-start gap-2 rounded-lg border border-amber-500/50 bg-amber-500/15 px-3 py-2 text-amber-100"
                  : "rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-emerald-100"
              }
            >
              {tournament.is_approximation && (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
              )}
              <span>{tournament.data_quality_notice}</span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Rank</th>
                    <th className="py-2 pr-3">Strategy &amp; Variant</th>
                    <th className="py-2 pr-3">WF Score</th>
                    <th className="py-2 pr-3">Train (Trades / Exp)</th>
                    <th className="py-2 pr-3">OOS (Trades / Win%)</th>
                    <th className="py-2 pr-3">OOS Net P&amp;L / Exp</th>
                    <th className="py-2 pr-3">OOS Fee Drag</th>
                    <th className="py-2 pr-3">TP / SL / Hold</th>
                    <th className="py-2">Action (PAPER Only)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {tournament.entries.slice(0, 8).map((entry) => (
                    <tr key={entry.variant_label}>
                      <td className="py-2 pr-3 font-bold">#{entry.rank}</td>
                      <td className="py-2 pr-3">
                        <div className="text-slate-100">{entry.variant_label}</div>
                        <div className="text-[10px] text-slate-400">{entry.strategy_kind}</div>
                      </td>
                      <td className="py-2 pr-3">{entry.tournament_score}</td>
                      <td className="py-2 pr-3">
                        {entry.train_trades} / {money(entry.train_expectancy)}
                      </td>
                      <td className="py-2 pr-3">
                        {entry.oos_trades} /{" "}
                        {entry.oos_win_rate !== null
                          ? `${Number(entry.oos_win_rate).toFixed(0)}%`
                          : "—"}
                      </td>
                      <td className="py-2 pr-3">
                        {money(entry.oos_net_pnl)} / {money(entry.oos_expectancy)}
                      </td>
                      <td className="py-2 pr-3">
                        {entry.oos_fee_drag_pct !== null
                          ? `${Number(entry.oos_fee_drag_pct).toFixed(1)}%`
                          : "—"}
                      </td>
                      <td className="py-2 pr-3 text-[11px]">
                        +{String(entry.exit_rules.profit_target_pct ?? "—")}% / -
                        {String(entry.exit_rules.stop_threshold_pct ?? "—")}% /{" "}
                        {String(entry.exit_rules.max_hold_minutes ?? "—")}m
                      </td>
                      <td className="py-2">
                        {entry.strategy_id && (
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busy}
                            data-testid={`promote-paper-btn-${entry.rank}`}
                            onClick={() => void handlePromoteToPaper(entry)}
                          >
                            Promote to PAPER
                          </Button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      )}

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
