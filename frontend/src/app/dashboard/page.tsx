"use client";

import {
  ArrowUpRight,
  Bot as BotIcon,
  Play,
  RefreshCw,
  Square,
  TrendingUp,
  Wallet,
} from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { EquityCurveChart } from "@/components/equity-curve-chart";
import { ErrorBanner, HypotheticalBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  BalancesResponse,
  BotSummary,
  ExchangeAccount,
  InstrumentPerformanceRow,
  PerformanceSummary,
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

const MODES: TradingMode[] = ["paper", "sandbox", "live"];

function statusVariant(status: BotSummary["status"]) {
  if (status === "running") return "emerald" as const;
  if (status === "halted" || status === "error") return "rose" as const;
  if (status === "starting") return "sky" as const;
  return "neutral" as const;
}

export default function DashboardOverviewPage() {
  const [mode, setMode] = useState<TradingMode>("paper");
  const [perf, setPerf] = useState<PerformanceSummary | null>(null);
  const [bots, setBots] = useState<BotSummary[]>([]);
  const [accounts, setAccounts] = useState<ExchangeAccount[]>([]);
  const [exchangeBalances, setExchangeBalances] = useState<BalancesResponse | null>(null);
  const [instrumentPerf, setInstrumentPerf] = useState<InstrumentPerformanceRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyBotId, setBusyBotId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const [perfData, botsData] = await Promise.all([
        apiFetch<PerformanceSummary>(`/api/performance?mode=${mode}`),
        apiFetch<BotSummary[]>("/api/bots"),
      ]);
      setPerf(perfData);
      setBots(botsData);

      try {
        const byInst = await apiFetch<InstrumentPerformanceRow[]>(
          `/api/performance/by-instrument?mode=${mode}`
        );
        setInstrumentPerf(byInst);
      } catch {
        setInstrumentPerf([]);
      }

      try {
        const accts = await apiFetch<ExchangeAccount[]>("/api/exchanges");
        setAccounts(accts);
        const activeAcct = accts.find((a) => a.status === "active");
        if (activeAcct && mode === "live") {
          const bal = await apiFetch<BalancesResponse>(
            `/api/exchanges/${activeAcct.id}/balances`
          );
          setExchangeBalances(bal);
        } else {
          setExchangeBalances(null);
        }
      } catch {
        // User may not have verified email or connected exchange yet
        setAccounts([]);
        setExchangeBalances(null);
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load overview metrics.");
    } finally {
      setLoading(false);
    }
  }, [mode]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleToggleBot = async (bot: BotSummary) => {
    setError(null);
    setBusyBotId(bot.id);
    try {
      const endpoint =
        bot.status === "running" || bot.status === "starting"
          ? `/api/bots/${bot.id}/stop`
          : `/api/bots/${bot.id}/start`;
      await apiFetch(endpoint, { method: "POST", body: JSON.stringify({}) });
      await loadData();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Bot action failed.");
    } finally {
      setBusyBotId(null);
    }
  };

  const paperUsd = perf?.paper_balances?.USD_total ?? perf?.paper_balances?.USD ?? null;
  const paperUsdAvail = perf?.paper_balances?.USD_available ?? paperUsd;
  const paperBtc = perf?.paper_balances?.BTC_total ?? perf?.paper_balances?.BTC ?? null;
  const liveUsdRow = exchangeBalances?.balances.find((b) => b.asset === "USD");
  const liveBtcRow = exchangeBalances?.balances.find((b) => b.asset === "BTC");
  const liveUsd = liveUsdRow?.total ?? null;
  const liveUsdAvail = liveUsdRow?.available ?? null;
  const liveBtc = liveBtcRow?.total ?? null;

  const cumulativeDailyCurve = useMemo(() => {
    if (!perf || perf.daily_series.length === 0) return [];
    const byDay = new Map<string, number>();
    for (const row of perf.daily_series) {
      byDay.set(row.day, (byDay.get(row.day) ?? 0) + Number(row.net_pnl || 0));
    }
    const sortedDays = Array.from(byDay.entries()).sort(([a], [b]) => a.localeCompare(b));
    let running = 0;
    let peak = 0;
    return sortedDays.map(([day, net]) => {
      running += net;
      if (running > peak) peak = running;
      return {
        label: day,
        value: Number(running.toFixed(2)),
      };
    });
  }, [perf]);

  return (
    <div className="space-y-6">
      {/* Header & mode selector */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">Portfolio &amp; P&amp;L Overview</h1>
          <p className="text-xs text-slate-400">
            Net-after-cost performance (exchange fees, spread, and slippage accounted in exact
            fixed-point decimals).
          </p>
        </div>

        <div className="flex items-center gap-2">
          <div
            role="tablist"
            aria-label="Execution mode"
            className="inline-flex rounded-lg border border-border bg-surface p-1"
          >
            {MODES.map((m) => (
              <button
                key={m}
                type="button"
                role="tab"
                aria-selected={mode === m}
                onClick={() => setMode(m)}
                className={`rounded-md px-3 py-1 text-xs font-semibold uppercase tracking-wider transition-colors ${
                  mode === m
                    ? m === "live"
                      ? "bg-rose-500/20 text-rose-200 border border-rose-500/40"
                      : "bg-sky-500/20 text-sky-200 border border-sky-500/30"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {m}
              </button>
            ))}
          </div>

          <Button size="sm" variant="secondary" onClick={() => void loadData()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>

      <HypotheticalBanner mode={mode} />
      <ErrorBanner message={error} />

      {/* Primary KPI Grid */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Card>
          <CardHeader className="py-3">
            <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
              <Wallet className="h-3.5 w-3.5 text-sky-400" />
              {mode === "live" ? "Exchange Balances" : "Simulated Paper Wallet"}
            </CardTitle>
            <Badge variant={mode === "live" ? "rose" : "amber"}>
              {mode === "live" ? "Coinbase Live" : "Hypothetical"}
            </Badge>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-bold text-white">
              {mode === "live" ? fmtUsd(liveUsd) : fmtUsd(paperUsd)}
            </div>
            <div className="font-mono text-xs text-slate-400">
              Avail USD: {mode === "live" ? fmtUsd(liveUsdAvail) : fmtUsd(paperUsdAvail)} · BTC:{" "}
              {mode === "live" ? fmtBtc(liveBtc) : fmtBtc(paperBtc)}
            </div>
            {mode === "live" && accounts.length === 0 && (
              <div className="pt-1 text-[11px] text-amber-300">
                Connect a Coinbase key in Settings to read live exchange balances.
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Daily Net P&amp;L (UTC)
            </CardTitle>
            <Badge variant="neutral">After Fees</Badge>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className={`font-mono text-2xl font-bold ${pnlColorClass(perf?.daily_pnl)}`}>
              {fmtSignedUsd(perf?.daily_pnl)}
            </div>
            <div className="text-xs text-slate-400">
              Cumulative Fees:{" "}
              <span className="font-mono text-slate-300">{fmtUsd(perf?.total_fees)}</span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
              <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
              Total Net P&amp;L
            </CardTitle>
            <Badge variant={mode === "live" ? "rose" : "amber"}>{mode}</Badge>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className={`font-mono text-2xl font-bold ${pnlColorClass(perf?.net_pnl)}`}>
              {fmtSignedUsd(perf?.net_pnl)}
            </div>
            <div className="text-xs text-slate-400">
              Gross P&amp;L:{" "}
              <span className={`font-mono ${pnlColorClass(perf?.gross_pnl)}`}>
                {fmtSignedUsd(perf?.gross_pnl)}
              </span>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="py-3">
            <CardTitle className="text-xs uppercase tracking-wider text-slate-400">
              Win Rate &amp; Drawdown
            </CardTitle>
            <Badge variant="neutral">{perf?.trade_count ?? 0} Trades</Badge>
          </CardHeader>
          <CardContent className="space-y-1">
            <div className="font-mono text-2xl font-bold text-white">
              {perf ? fmtPct(perf.win_rate, 1, Number(perf.win_rate) <= 1 && perf.wins > 0) : "—"}
            </div>
            <div className="flex items-center justify-between text-xs text-slate-400">
              <span>
                W/L: <span className="font-mono text-emerald-400">{perf?.wins ?? 0}</span> /{" "}
                <span className="font-mono text-rose-400">{perf?.losses ?? 0}</span>
              </span>
              <span>
                Max DD:{" "}
                <span className="font-mono text-rose-300">
                  {fmtPct(perf?.max_drawdown_pct)}
                </span>
              </span>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Bots status panel */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <BotIcon className="h-4 w-4 text-sky-400" />
            Configured Trading Bots
          </CardTitle>
          <Link href="/dashboard/bots">
            <Button size="sm" variant="secondary">
              Configure / Backtest
              <ArrowUpRight className="h-3.5 w-3.5" />
            </Button>
          </Link>
        </CardHeader>
        <CardContent>
          {bots.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-3 py-8 text-center">
              <p className="text-sm text-slate-300">No bots configured yet.</p>
              <p className="max-w-md text-xs text-slate-400">
                Start with a hypothetical paper-trading bot on BTC/USD to evaluate net-after-fee
                execution before connecting live API credentials.
              </p>
              <Link href="/dashboard/bots">
                <Button size="sm">Create Paper Bot</Button>
              </Link>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-4">Bot Name</th>
                    <th className="pb-2.5 pr-4">Instrument · Venue</th>
                    <th className="pb-2.5 pr-4">Account · Strategy</th>
                    <th className="pb-2.5 pr-4">Mode</th>
                    <th className="pb-2.5 pr-4">Status</th>
                    <th className="pb-2.5 pr-4">Config</th>
                    <th className="pb-2.5 pr-4">Last Started</th>
                    <th className="pb-2.5 text-right">Control</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {bots.map((b) => {
                    const isRunning = b.status === "running" || b.status === "starting";
                    return (
                      <tr key={b.id} className="hover:bg-elevated/40">
                        <td className="py-3 pr-4 font-medium text-slate-100">{b.name}</td>
                        <td className="py-3 pr-4 font-mono text-slate-200">
                          {b.symbol} · <span className="uppercase text-slate-400">{b.exchange}</span>
                        </td>
                        <td className="py-3 pr-4 font-mono text-slate-300">
                          {(b.exchange_account_label ?? (b.hypothetical ? "Paper Wallet" : "Linked Key"))} ·{" "}
                          {b.strategy_code}
                        </td>
                        <td className="py-3 pr-4">
                          <Badge variant={b.hypothetical ? "amber" : "rose"}>
                            {b.mode} {b.hypothetical ? "(Hypothetical)" : "(Live)"}
                          </Badge>
                        </td>
                        <td className="py-3 pr-4">
                          <div className="flex flex-col gap-0.5">
                            <Badge variant={statusVariant(b.status)} className="w-fit">
                              {b.status}
                            </Badge>
                            {b.status_reason && (
                              <span className="text-[11px] text-slate-400">{b.status_reason}</span>
                            )}
                          </div>
                        </td>
                        <td className="py-3 pr-4 font-mono text-slate-400">
                          v{b.active_config_version ?? 1}
                        </td>
                        <td className="py-3 pr-4 font-mono text-slate-400">
                          {fmtDateTime(b.started_at)}
                        </td>
                        <td className="py-3 text-right">
                          <Button
                            size="sm"
                            variant={isRunning ? "danger" : "emerald"}
                            disabled={busyBotId === b.id}
                            onClick={() => void handleToggleBot(b)}
                          >
                            {isRunning ? (
                              <>
                                <Square className="h-3 w-3" />
                                Stop
                              </>
                            ) : (
                              <>
                                <Play className="h-3 w-3" />
                                Start
                              </>
                            )}
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Cross-Instrument Net P&L Comparison */}
      {instrumentPerf.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Performance by Instrument ({mode.toUpperCase()})</CardTitle>
            <Link href="/dashboard/instruments">
              <Button size="sm" variant="secondary">
                Instrument Registry
                <ArrowUpRight className="h-3.5 w-3.5" />
              </Button>
            </Link>
          </CardHeader>
          <CardContent>
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2 pr-3">Instrument</th>
                    <th className="pb-2 pr-3">Venue</th>
                    <th className="pb-2 pr-3 text-right">Open Pos</th>
                    <th className="pb-2 pr-3 text-right">Trades</th>
                    <th className="pb-2 pr-3 text-right">Fees</th>
                    <th className="pb-2 text-right">Net P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {instrumentPerf.map((row) => (
                    <tr key={`${row.exchange}-${row.symbol}`}>
                      <td className="py-2 pr-3 font-semibold text-white">{row.symbol}</td>
                      <td className="py-2 pr-3 uppercase text-slate-400">{row.exchange}</td>
                      <td className="py-2 pr-3 text-right text-slate-200">{row.open_positions}</td>
                      <td className="py-2 pr-3 text-right text-slate-300">{row.trade_count}</td>
                      <td className="py-2 pr-3 text-right text-slate-400">
                        {fmtUsd(row.total_fees)}
                      </td>
                      <td className={`py-2 text-right font-semibold ${pnlColorClass(row.net_pnl)}`}>
                        {fmtSignedUsd(row.net_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Daily Net-After-Cost P&L Series */}
      <Card>
        <CardHeader>
          <CardTitle>Daily Net-After-Cost P&amp;L Ledger ({mode.toUpperCase()})</CardTitle>
          <Badge variant={mode === "live" ? "rose" : "amber"}>
            {mode === "live" ? "Exchange Verified" : "Hypothetical Simulation"}
          </Badge>
        </CardHeader>
        <CardContent className="space-y-4">
          {cumulativeDailyCurve.length > 0 && (
            <EquityCurveChart
              points={cumulativeDailyCurve}
              title={`Cumulative Net-After-Cost P&L (${mode.toUpperCase()})`}
              signedValues
            />
          )}
          {!perf || perf.daily_series.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-400">
              No closed trades recorded yet for {mode} mode.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-4">UTC Date</th>
                    <th className="pb-2.5 pr-4">Mode</th>
                    <th className="pb-2.5 pr-4 text-right">Trades</th>
                    <th className="pb-2.5 pr-4 text-right">Wins / Losses</th>
                    <th className="pb-2.5 pr-4 text-right">Gross P&amp;L</th>
                    <th className="pb-2.5 pr-4 text-right">Fees</th>
                    <th className="pb-2.5 text-right">Net P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60 font-mono">
                  {perf.daily_series.map((row) => (
                    <tr key={`${row.bot_id}-${row.day}-${row.mode}`}>
                      <td className="py-2.5 pr-4 text-slate-200">{row.day}</td>
                      <td className="py-2.5 pr-4">
                        <Badge variant={row.mode === "live" ? "rose" : "amber"}>{row.mode}</Badge>
                      </td>
                      <td className="py-2.5 pr-4 text-right text-slate-300">{row.trades}</td>
                      <td className="py-2.5 pr-4 text-right">
                        <span className="text-emerald-400">{row.wins}</span> /{" "}
                        <span className="text-rose-400">{row.losses}</span>
                      </td>
                      <td className={`py-2.5 pr-4 text-right ${pnlColorClass(row.gross_pnl)}`}>
                        {fmtSignedUsd(row.gross_pnl)}
                      </td>
                      <td className="py-2.5 pr-4 text-right text-slate-400">
                        {fmtUsd(row.fees)}
                      </td>
                      <td
                        className={`py-2.5 text-right font-semibold ${pnlColorClass(row.net_pnl)}`}
                      >
                        {fmtSignedUsd(row.net_pnl)}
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
