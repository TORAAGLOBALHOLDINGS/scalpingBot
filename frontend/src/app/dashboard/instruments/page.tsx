"use client";

import { ArrowUpRight, BarChart3, Clock, Coins, Layers, RefreshCw } from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner, HypotheticalBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import { FALLBACK_PHASE1_INSTRUMENTS } from "@/lib/instruments-fallback";
import type { OptionsScannerResponse } from "@/lib/options-types";
import type { InstrumentInfo, InstrumentPerformanceRow, TradingMode } from "@/lib/types";
import { fmtBps, fmtPct, fmtSignedUsd, fmtUsd, pnlColorClass } from "@/lib/utils";

const ASSET_CLASSES = [
  { id: "", label: "All Asset Classes" },
  { id: "crypto", label: "Crypto" },
  { id: "equity", label: "Equities" },
  { id: "forex", label: "Forex" },
  { id: "commodity", label: "Commodities" },
] as const;

const MODES: TradingMode[] = ["paper", "sandbox", "live"];

export default function InstrumentsPage() {
  const [assetFilter, setAssetFilter] = useState<string>("");
  const [perfMode, setPerfMode] = useState<TradingMode>("paper");
  const [instruments, setInstruments] = useState<InstrumentInfo[]>(FALLBACK_PHASE1_INSTRUMENTS);
  const [selectedId, setSelectedId] = useState<string>("coinbase:BTC/USD");
  const [comparison, setComparison] = useState<InstrumentPerformanceRow[]>([]);
  const [optionsScan, setOptionsScan] = useState<OptionsScannerResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadInstruments = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const qs = assetFilter ? `?asset_class=${encodeURIComponent(assetFilter)}` : "";
      const [instRows, perfRows, optScan] = await Promise.all([
        apiFetch<InstrumentInfo[]>(`/api/instruments${qs}`),
        apiFetch<InstrumentPerformanceRow[]>(
          `/api/performance/by-instrument?mode=${perfMode}`
        ).catch(() => []),
        apiFetch<OptionsScannerResponse>("/api/options/scanner?refresh_live=false").catch(
          () => null
        ),
      ]);
      setInstruments(instRows);
      setComparison(perfRows);
      if (optScan && Array.isArray(optScan.items)) {
        setOptionsScan(optScan);
      }
      if (instRows.length > 0 && !instRows.some((i) => i.instrument_id === selectedId)) {
        setSelectedId(instRows[0].instrument_id);
      }
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to load instrument registry."
      );
    } finally {
      setLoading(false);
    }
  }, [assetFilter, perfMode, selectedId]);

  useEffect(() => {
    void loadInstruments();
  }, [loadInstruments]);

  const selected =
    instruments.find((i) => i.instrument_id === selectedId) ?? instruments[0] ?? null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">
            Multi-Instrument Registry &amp; Cross-Asset Performance
          </h1>
          <p className="text-xs text-slate-400">
            Exchange-sourced contract specifications, precision/lot rules, trading schedules,
            compatible strategies, and per-instrument net-after-cost performance.
          </p>
        </div>

        <Button
          size="sm"
          variant="secondary"
          onClick={() => void loadInstruments()}
          disabled={loading}
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh Registry
        </Button>
      </div>

      <ErrorBanner message={error} />

      {/* Asset Class Filter Strip */}
      <div
        role="tablist"
        aria-label="Asset class filter"
        className="inline-flex flex-wrap gap-1 rounded-lg border border-border bg-surface p-1"
      >
        {ASSET_CLASSES.map((ac) => (
          <button
            key={ac.id || "all"}
            type="button"
            role="tab"
            aria-selected={assetFilter === ac.id}
            onClick={() => setAssetFilter(ac.id)}
            className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
              assetFilter === ac.id
                ? "bg-sky-500/20 text-sky-200 border border-sky-500/30"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {ac.label}
          </button>
        ))}
      </div>

      {/* Instrument Browser + Detail Inspector */}
      <div className="grid gap-6 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Coins className="h-4 w-4 text-sky-400" />
              Supported Instruments ({instruments.length})
            </CardTitle>
          </CardHeader>
          <CardContent>
            {instruments.length === 0 ? (
              <p className="py-8 text-center text-xs text-slate-400">
                No instruments registered for this asset-class filter yet (see expansion roadmap
                Phases 3–5).
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table
                  data-testid="instruments-table"
                  className="w-full text-left font-mono text-xs"
                >
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="pb-2.5 pr-3">Instrument</th>
                      <th className="pb-2.5 pr-3">Class / Type</th>
                      <th className="pb-2.5 pr-3">Venue</th>
                      <th className="pb-2.5 pr-3 text-right">Last / Spread</th>
                      <th className="pb-2.5 pr-3 text-right">Min Lot / Tick</th>
                      <th className="pb-2.5">Rollout Gate</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {instruments.map((inst) => {
                      const active = inst.instrument_id === selected?.instrument_id;
                      return (
                        <tr
                          key={inst.instrument_id}
                          onClick={() => setSelectedId(inst.instrument_id)}
                          className={`cursor-pointer transition-colors ${
                            active ? "bg-sky-500/10" : "hover:bg-elevated/50"
                          }`}
                        >
                          <td className="py-3 pr-3">
                            <div className="font-semibold text-white">{inst.symbol}</div>
                            <div className="font-sans text-[11px] text-slate-400">
                              {inst.display_name}
                            </div>
                          </td>
                          <td className="py-3 pr-3">
                            <div className="flex flex-wrap gap-1">
                              <Badge variant="sky">{inst.asset_class}</Badge>
                              <Badge variant="neutral">{inst.instrument_type}</Badge>
                            </div>
                          </td>
                          <td className="py-3 pr-3 uppercase text-slate-300">{inst.exchange}</td>
                          <td className="py-3 pr-3 text-right">
                            <div className="text-slate-200">{fmtUsd(inst.last_price)}</div>
                            <div className="text-[11px] text-slate-400">
                              {fmtBps(inst.spread_bps)}
                            </div>
                          </td>
                          <td className="py-3 pr-3 text-right text-slate-300">
                            <div>
                              {inst.lot_size} {inst.base_currency}
                            </div>
                            <div className="text-[11px] text-slate-400">
                              tick {inst.tick_size} {inst.quote_currency}
                            </div>
                          </td>
                          <td className="py-3">
                            <Badge variant={inst.live_trading_approved ? "emerald" : "amber"}>
                              {inst.live_trading_approved
                                ? "Live Validated"
                                : "Paper / Sandbox Only"}
                            </Badge>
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

        {/* Detailed Contract & Schedule Inspector */}
        <Card data-testid="instrument-detail-card">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Layers className="h-4 w-4 text-emerald-400" />
              {selected ? `${selected.symbol} Contract Spec` : "Instrument Details"}
            </CardTitle>
            {selected && <Badge variant="sky">Phase {selected.rollout_phase}</Badge>}
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            {!selected ? (
              <p className="text-slate-400">Select an instrument row to inspect specifications.</p>
            ) : (
              <>
                <div className="grid grid-cols-2 gap-2.5 rounded-lg border border-border bg-elevated/50 p-3 font-mono text-[11px]">
                  <div>
                    <div className="text-slate-400">Instrument ID</div>
                    <div className="text-slate-100">{selected.instrument_id}</div>
                  </div>
                  <div>
                    <div className="text-slate-400">Venue Ticker</div>
                    <div className="text-slate-100">{selected.exchange_symbol}</div>
                  </div>
                  <div>
                    <div className="text-slate-400">Base / Quote</div>
                    <div className="text-slate-100">
                      {selected.base_currency} / {selected.quote_currency}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-400">Contract Multiplier</div>
                    <div className="text-slate-100">{selected.contract_multiplier}x</div>
                  </div>
                  <div>
                    <div className="text-slate-400">Min Order / Notional</div>
                    <div className="text-slate-100">
                      {selected.min_order_size} {selected.base_currency} / ${selected.min_notional}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-400">Precision (Qty / Px)</div>
                    <div className="text-slate-100">
                      {selected.quantity_precision} dp / {selected.price_precision} dp
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-400">Tick / Lot Step</div>
                    <div className="text-slate-100">
                      {selected.tick_size} / {selected.lot_size}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-400">Margin Policy</div>
                    <div className="text-slate-100">
                      {selected.margin_requirement
                        ? `${selected.margin_requirement.max_leverage}x Max`
                        : "Cash Spot (1x)"}
                    </div>
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    <Clock className="h-3.5 w-3.5 text-sky-400" />
                    Trading Schedule &amp; Order Types
                  </div>
                  <div className="font-mono text-slate-200">{selected.trading_hours.summary}</div>
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {selected.supported_order_types.map((ot) => (
                      <Badge key={ot} variant="neutral">
                        {ot.toUpperCase()}
                      </Badge>
                    ))}
                    <Badge variant={selected.engine_tracked ? "emerald" : "neutral"}>
                      {selected.engine_tracked ? "Stream Active" : "On-Demand / REST"}
                    </Badge>
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    Compatible Built-In Strategies
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {selected.compatible_strategies.map((sc) => (
                      <Badge key={sc} variant="sky">
                        {sc}
                      </Badge>
                    ))}
                  </div>
                </div>

                <div className="flex flex-wrap gap-2 border-t border-border pt-3">
                  <Link href={`/dashboard/bots?symbol=${encodeURIComponent(selected.symbol)}`}>
                    <Button size="sm">
                      Configure {selected.symbol} Bot
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </Button>
                  </Link>
                  <Link href={`/dashboard/live?symbol=${encodeURIComponent(selected.symbol)}`}>
                    <Button size="sm" variant="secondary">
                      Live Terminal
                    </Button>
                  </Link>
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Cross-Instrument Net-After-Cost Performance Comparison */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <BarChart3 className="h-4 w-4 text-emerald-400" />
            Cross-Instrument Performance Comparison ({perfMode.toUpperCase()})
          </CardTitle>
          <div className="inline-flex rounded-lg border border-border bg-surface p-1">
            {MODES.map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setPerfMode(m)}
                className={`rounded-md px-2.5 py-1 text-xs font-semibold uppercase transition-colors ${
                  perfMode === m
                    ? "bg-sky-500/20 text-sky-200 border border-sky-500/30"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {m}
              </button>
            ))}
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <HypotheticalBanner mode={perfMode} />
          {comparison.length === 0 ? (
            <p className="py-6 text-center text-xs text-slate-400">
              No bots or closed trades recorded across instruments for {perfMode} mode yet.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2.5 pr-3">Instrument</th>
                    <th className="pb-2.5 pr-3">Venue / Type</th>
                    <th className="pb-2.5 pr-3 text-right">Open Pos</th>
                    <th className="pb-2.5 pr-3 text-right">Trades (W/L)</th>
                    <th className="pb-2.5 pr-3 text-right">Win Rate</th>
                    <th className="pb-2.5 pr-3 text-right">Gross P&amp;L</th>
                    <th className="pb-2.5 pr-3 text-right">Fees</th>
                    <th className="pb-2.5 text-right">Net P&amp;L</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {comparison.map((row) => (
                    <tr key={`${row.exchange}-${row.symbol}-${row.mode}`}>
                      <td className="py-2.5 pr-3 font-semibold text-white">{row.symbol}</td>
                      <td className="py-2.5 pr-3 text-slate-300">
                        {row.exchange} · {row.instrument_type}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-200">
                        {row.open_positions}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-300">
                        {row.trade_count} (<span className="text-emerald-400">{row.wins}</span>/
                        <span className="text-rose-400">{row.losses}</span>)
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-200">
                        {fmtPct(row.win_rate, 1, Number(row.win_rate) <= 1 && row.wins > 0)}
                      </td>
                      <td className={`py-2.5 pr-3 text-right ${pnlColorClass(row.gross_pnl)}`}>
                        {fmtSignedUsd(row.gross_pnl)}
                      </td>
                      <td className="py-2.5 pr-3 text-right text-slate-400">
                        {fmtUsd(row.total_fees)}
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

      {optionsScan && optionsScan.items.length > 0 && (
        <Card data-testid="market-intel-options-scanner-card">
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="text-sm">
                Options Underlying Regime &amp; Intraday Breakout Intelligence
              </CardTitle>
              <p className="text-[11px] text-slate-400">
                Read-only market regime summary from the isolated Options Scanner (
                {optionsScan.data_status}).
              </p>
            </div>
            <Link
              href="/dashboard/options/scanner"
              className="inline-flex items-center gap-1 text-xs text-sky-300 hover:underline"
            >
              Open Options Scanner <ArrowUpRight className="h-3.5 w-3.5" />
            </Link>
          </CardHeader>
          <CardContent>
            <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4 font-mono text-xs">
              {optionsScan.items.map((it) => (
                <div
                  key={it.symbol}
                  className="rounded-lg border border-border bg-elevated/40 p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-bold text-white">{it.symbol}</span>
                    <Badge
                      variant={
                        it.market_direction === "bullish"
                          ? "emerald"
                          : it.market_direction === "bearish"
                            ? "rose"
                            : "neutral"
                      }
                    >
                      {it.market_direction}
                    </Badge>
                  </div>
                  <div className="text-slate-200">
                    Spot: {it.underlying_price ? `$${Number(it.underlying_price).toFixed(2)}` : "—"}{" "}
                    ({it.daily_change_pct ? `${Number(it.daily_change_pct).toFixed(2)}%` : "—"})
                  </div>
                  <div className="text-[11px] text-slate-400">
                    Regime: {it.market_regime} · RVOL:{" "}
                    {it.relative_volume ? Number(it.relative_volume).toFixed(2) : "—"}
                  </div>
                  <div className="text-[11px] text-sky-200/90">Signal: {it.breakout_signal}</div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
