"use client";

import { Download, Filter, History, RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner, HypotheticalBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import { FALLBACK_PHASE1_INSTRUMENTS } from "@/lib/instruments-fallback";
import type {
  BotSummary,
  InstrumentInfo,
  TradeOutcome,
  TradeRecord,
  TradingMode,
} from "@/lib/types";
import {
  fmtBtc,
  fmtDateTime,
  fmtPct,
  fmtSignedUsd,
  fmtUsd,
  pnlColorClass,
} from "@/lib/utils";

export default function TradeHistoryPage() {
  const [trades, setTrades] = useState<TradeRecord[]>([]);
  const [bots, setBots] = useState<BotSummary[]>([]);
  const [instruments, setInstruments] = useState<InstrumentInfo[]>(FALLBACK_PHASE1_INSTRUMENTS);
  const [symbolFilter, setSymbolFilter] = useState<string>("");
  const [modeFilter, setModeFilter] = useState<string>("");
  const [botFilter, setBotFilter] = useState<string>("");
  const [outcomeFilter, setOutcomeFilter] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadTrades = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const usp = new URLSearchParams({ limit: "200" });
      if (symbolFilter) usp.set("symbol", symbolFilter);
      if (modeFilter) usp.set("mode", modeFilter);
      if (botFilter) usp.set("bot_id", botFilter);
      if (outcomeFilter) usp.set("outcome", outcomeFilter);

      const [tradeRows, botRows, instRows] = await Promise.all([
        apiFetch<TradeRecord[]>(`/api/trades?${usp.toString()}`),
        apiFetch<BotSummary[]>("/api/bots"),
        apiFetch<InstrumentInfo[]>("/api/instruments").catch(() => FALLBACK_PHASE1_INSTRUMENTS),
      ]);
      setTrades(tradeRows);
      setBots(botRows);
      if (instRows.length > 0) setInstruments(instRows);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load trade ledger.");
    } finally {
      setLoading(false);
    }
  }, [symbolFilter, modeFilter, botFilter, outcomeFilter]);

  useEffect(() => {
    void loadTrades();
  }, [loadTrades]);

  const handleExportCsv = async () => {
    setError(null);
    setExporting(true);
    try {
      const usp = new URLSearchParams({ limit: "2000" });
      if (symbolFilter) usp.set("symbol", symbolFilter);
      if (modeFilter) usp.set("mode", modeFilter);
      if (botFilter) usp.set("bot_id", botFilter);
      if (outcomeFilter) usp.set("outcome", outcomeFilter);

      const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";
      const res = await fetch(`${apiBase}/api/trades/export.csv?${usp.toString()}`, {
        method: "GET",
        credentials: "include",
      });
      if (!res.ok) {
        throw new Error(`CSV export failed (${res.status})`);
      }
      const csvText = await res.text();
      const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `scalper_trades_${modeFilter || "all"}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to export trades CSV.");
    } finally {
      setExporting(false);
    }
  };

  const totalNet = trades.reduce((acc, t) => acc + Number(t.net_pnl || 0), 0);
  const totalGross = trades.reduce((acc, t) => acc + Number(t.gross_pnl || 0), 0);
  const totalFees = trades.reduce((acc, t) => acc + Number(t.fees_quote || 0), 0);

  const bannerMode: TradingMode =
    modeFilter === "live" ? "live" : modeFilter === "sandbox" ? "sandbox" : "paper";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">
            Confirmed-Fill Trade Ledger
          </h1>
          <p className="text-xs text-slate-400">
            Closed round-trip BTC/USD trades derived strictly from confirmed fills with exact fee
            attribution.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            data-testid="export-trades-csv-btn"
            onClick={() => void handleExportCsv()}
            disabled={exporting}
          >
            <Download className="h-3.5 w-3.5" />
            {exporting ? "Exporting…" : "Export CSV"}
          </Button>
          <Button size="sm" variant="secondary" onClick={() => void loadTrades()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>

      <HypotheticalBanner mode={bannerMode} />
      <ErrorBanner message={error} />

      {/* Filter Bar & Ledger Summary */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Filter className="h-4 w-4 text-sky-400" />
            Ledger Filters
          </CardTitle>
          <div className="flex flex-wrap items-center gap-4 font-mono text-xs">
            <span>
              Rows: <strong className="text-white">{trades.length}</strong>
            </span>
            <span>
              Gross:{" "}
              <strong className={pnlColorClass(totalGross)}>{fmtSignedUsd(totalGross)}</strong>
            </span>
            <span>
              Fees: <strong className="text-slate-300">{fmtUsd(totalFees)}</strong>
            </span>
            <span>
              Net: <strong className={pnlColorClass(totalNet)}>{fmtSignedUsd(totalNet)}</strong>
            </span>
          </div>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-4">
          <div className="space-y-1.5">
            <label htmlFor="filter-symbol" className="text-xs font-medium text-slate-300">
              Instrument
            </label>
            <Select
              id="filter-symbol"
              data-testid="filter-symbol"
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
            >
              <option value="">All Instruments</option>
              {instruments.map((inst) => (
                <option key={inst.instrument_id} value={inst.symbol}>
                  {inst.symbol} ({inst.exchange})
                </option>
              ))}
            </Select>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="filter-mode" className="text-xs font-medium text-slate-300">
              Execution Mode
            </label>
            <Select
              id="filter-mode"
              value={modeFilter}
              onChange={(e) => setModeFilter(e.target.value)}
            >
              <option value="">All Modes (Hypothetical + Live)</option>
              <option value="paper">Paper (Hypothetical)</option>
              <option value="sandbox">Sandbox Preview (Hypothetical)</option>
              <option value="live">Live Exchange</option>
            </Select>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="filter-bot" className="text-xs font-medium text-slate-300">
              Bot
            </label>
            <Select
              id="filter-bot"
              value={botFilter}
              onChange={(e) => setBotFilter(e.target.value)}
            >
              <option value="">All Bots</option>
              {bots.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.mode})
                </option>
              ))}
            </Select>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="filter-outcome" className="text-xs font-medium text-slate-300">
              Outcome
            </label>
            <Select
              id="filter-outcome"
              value={outcomeFilter}
              onChange={(e) => setOutcomeFilter(e.target.value as TradeOutcome | "")}
            >
              <option value="">All Outcomes</option>
              <option value="win">Win (Net &gt; 0)</option>
              <option value="loss">Loss (Net &lt; 0)</option>
              <option value="breakeven">Breakeven</option>
            </Select>
          </div>
        </CardContent>
      </Card>

      {/* Trade Table */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <History className="h-4 w-4 text-sky-400" />
            Trade History ({trades.length})
          </CardTitle>
        </CardHeader>
        <CardContent>
          {trades.length === 0 ? (
            <p className="py-10 text-center text-xs text-slate-400">
              No closed trades match the selected filters.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-3">Trade ID</th>
                    <th className="pb-2.5 pr-3">Instrument</th>
                    <th className="pb-2.5 pr-3">Mode</th>
                    <th className="pb-2.5 pr-3">Exit Time</th>
                    <th className="pb-2.5 pr-3">Strategy</th>
                    <th className="pb-2.5 pr-3 text-right">Size</th>
                    <th className="pb-2.5 pr-3 text-right">Entry</th>
                    <th className="pb-2.5 pr-3 text-right">Exit</th>
                    <th className="pb-2.5 pr-3 text-right">Fees</th>
                    <th className="pb-2.5 pr-3 text-right">Gross P&amp;L</th>
                    <th className="pb-2.5 pr-3 text-right">Net P&amp;L</th>
                    <th className="pb-2.5 pr-3">Exit Reason</th>
                    <th className="pb-2.5">Outcome</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {trades.map((t) => (
                    <tr key={t.id} className="hover:bg-elevated/40">
                      <td className="py-2.5 pr-3 text-slate-400" title={t.id}>
                        {t.id.slice(0, 8)}
                      </td>
                      <td className="py-2.5 pr-3 font-semibold text-white">{t.symbol}</td>
                      <td className="py-2.5 pr-3">
                        <Badge variant={t.hypothetical ? "amber" : "rose"}>
                          {t.mode} {t.hypothetical ? "· HYPO" : "· LIVE"}
                        </Badge>
                      </td>
                      <td className="py-2.5 pr-3 text-slate-300">{fmtDateTime(t.exit_time)}</td>
                      <td className="py-2.5 pr-3 text-slate-300">{t.strategy_code}</td>
                      <td className="py-2.5 pr-3 text-right text-slate-200">
                        {fmtBtc(t.quantity)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-300">
                        {fmtUsd(t.entry_price)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-300">
                        {fmtUsd(t.exit_price)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-400">
                        {fmtUsd(t.fees_quote)}
                      </td>
                      <td className={`py-2.5 pr-3 text-right ${pnlColorClass(t.gross_pnl)}`}>
                        {fmtSignedUsd(t.gross_pnl)}
                      </td>
                      <td
                        className={`py-2.5 pr-3 text-right font-semibold ${pnlColorClass(t.net_pnl)}`}
                      >
                        {fmtSignedUsd(t.net_pnl)} ({fmtPct(t.return_pct)})
                      </td>
                      <td className="py-2.5 pr-3 text-slate-300">{t.exit_reason}</td>
                      <td className="py-2.5">
                        <Badge
                          variant={
                            t.outcome === "win"
                              ? "emerald"
                              : t.outcome === "loss"
                                ? "rose"
                                : "neutral"
                          }
                        >
                          {t.outcome}
                        </Badge>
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
