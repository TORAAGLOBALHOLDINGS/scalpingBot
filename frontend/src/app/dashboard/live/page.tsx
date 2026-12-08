"use client";

import { Activity, BrainCircuit, Layers, Radio, RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { CandlestickChart } from "@/components/candlestick-chart";
import { ErrorBanner, HypotheticalBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/input";
import { ApiClientError, apiFetch, streamUrl } from "@/lib/api";
import { FALLBACK_PHASE1_INSTRUMENTS } from "@/lib/instruments-fallback";
import type { Candle, InstrumentInfo, LiveStreamSnapshot, SignalRecord } from "@/lib/types";
import {
  fmtBps,
  fmtBtc,
  fmtDateTime,
  fmtPct,
  fmtSignedUsd,
  fmtUsd,
  pnlColorClass,
} from "@/lib/utils";

const INTERVALS = ["1m", "5m", "15m", "1h"] as const;
type Interval = (typeof INTERVALS)[number];

export default function LiveTradingPage() {
  const [symbol, setSymbol] = useState<string>("BTC/USD");
  const [instruments, setInstruments] = useState<InstrumentInfo[]>(FALLBACK_PHASE1_INSTRUMENTS);
  const [interval, setIntervalState] = useState<Interval>("1m");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [signals, setSignals] = useState<SignalRecord[]>([]);
  const [snapshot, setSnapshot] = useState<LiveStreamSnapshot | null>(null);
  const [streamConnected, setStreamConnected] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const qSym = new URLSearchParams(window.location.search).get("symbol");
      if (qSym) setSymbol(qSym.toUpperCase());
    }
    void apiFetch<InstrumentInfo[]>("/api/instruments")
      .then((rows) => {
        if (rows.length > 0) setInstruments(rows);
      })
      .catch(() => {});
  }, []);

  const loadHistorical = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const encSym = encodeURIComponent(symbol);
      const [candleRows, sigRows] = await Promise.all([
        apiFetch<Candle[]>(`/api/market/candles?symbol=${encSym}&interval=${interval}&limit=300`),
        apiFetch<SignalRecord[]>(`/api/signals?symbol=${encSym}&limit=15`),
      ]);
      setCandles(candleRows);
      setSignals(sigRows);
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : `Failed to load ${symbol} market candles.`
      );
    } finally {
      setLoading(false);
    }
  }, [symbol, interval]);

  useEffect(() => {
    void loadHistorical();
  }, [loadHistorical]);

  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    const es = new EventSource(streamUrl({ symbol, interval_ms: "1000" }), {
      withCredentials: true,
    });

    const onSnapshot = (ev: MessageEvent) => {
      try {
        const parsed = JSON.parse(ev.data) as LiveStreamSnapshot;
        setSnapshot(parsed);
        setStreamConnected(true);
      } catch {
        // ignore malformed frame
      }
    };

    es.addEventListener("snapshot", onSnapshot);
    es.onerror = () => {
      setStreamConnected(false);
    };

    return () => {
      es.removeEventListener("snapshot", onSnapshot);
      es.close();
    };
  }, [symbol]);

  const lastPrice =
    snapshot?.ticker?.price ??
    snapshot?.latest_candle?.close ??
    candles[candles.length - 1]?.close ??
    null;
  const bestBid = snapshot?.book?.best_bid ?? snapshot?.ticker?.best_bid ?? null;
  const bestAsk = snapshot?.book?.best_ask ?? snapshot?.ticker?.best_ask ?? null;
  const spreadBps = snapshot?.book?.spread_bps ?? null;
  const imbalance = snapshot?.book?.imbalance ?? null;
  const volume24h = snapshot?.ticker?.volume_24h ?? snapshot?.latest_candle?.volume ?? null;
  const activeSignal = snapshot?.latest_signal ?? signals[0] ?? null;

  const hasLiveBot = snapshot?.bots.some((b) => b.mode === "live" && b.status === "running");
  const primaryPos = snapshot?.positions[0] ?? null;
  const chartOverlay = primaryPos
    ? {
        entry: primaryPos.avg_entry_price ? Number(primaryPos.avg_entry_price) : null,
        stop: primaryPos.stop_price ? Number(primaryPos.stop_price) : null,
        target: primaryPos.take_profit_price ? Number(primaryPos.take_profit_price) : null,
      }
    : null;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-xl font-bold tracking-tight text-white">{symbol} Live Terminal</h1>
              <Badge variant={streamConnected ? "emerald" : "amber"}>
                <Radio className="h-3 w-3" />
                {streamConnected
                  ? snapshot?.engine_running
                    ? "Engine Live"
                    : "DB Snapshot Stream"
                  : "Connecting SSE"}
              </Badge>
            </div>
            <p className="text-xs text-slate-400">
              Real-time Coinbase Advanced Trade market feed, strategy signals, AI probability
              filter, and open execution state.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Select
            aria-label="Select trading instrument"
            data-testid="live-instrument-select"
            value={symbol}
            onChange={(e) => setSymbol(e.target.value)}
            className="h-8 w-40 font-mono text-xs"
          >
            {instruments.map((inst) => (
              <option key={inst.instrument_id} value={inst.symbol}>
                {inst.symbol} ({inst.exchange})
              </option>
            ))}
          </Select>
          <div className="inline-flex rounded-lg border border-border bg-surface p-1">
            {INTERVALS.map((iv) => (
              <button
                key={iv}
                type="button"
                onClick={() => setIntervalState(iv)}
                className={`rounded-md px-2.5 py-1 font-mono text-xs font-medium transition-colors ${
                  interval === iv
                    ? "bg-sky-500/20 text-sky-200 border border-sky-500/30"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {iv}
              </button>
            ))}
          </div>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void loadHistorical()}
            disabled={loading}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Reload Candles
          </Button>
        </div>
      </div>

      <HypotheticalBanner mode={hasLiveBot ? "live" : "paper"} />
      <ErrorBanner message={error} />

      {/* Top Market Microstructure Strip */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">{symbol} Price</div>
          <div className="mt-1 font-mono text-lg font-bold text-white">{fmtUsd(lastPrice)}</div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Best Bid</div>
          <div className="mt-1 font-mono text-lg font-semibold text-emerald-400">
            {fmtUsd(bestBid)}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Best Ask</div>
          <div className="mt-1 font-mono text-lg font-semibold text-rose-400">
            {fmtUsd(bestAsk)}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Spread</div>
          <div className="mt-1 font-mono text-lg font-semibold text-slate-200">
            {fmtBps(spreadBps)}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Volume</div>
          <div className="mt-1 font-mono text-lg font-semibold text-slate-200">
            {fmtBtc(volume24h, 3)}
          </div>
        </Card>
        <Card className="p-3.5">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Book Imbalance</div>
          <div className={`mt-1 font-mono text-lg font-semibold ${pnlColorClass(imbalance)}`}>
            {imbalance !== null ? fmtPct(imbalance, 1, true) : "—"}
          </div>
        </Card>
      </div>

      {/* Main Chart + Signal / AI Sidebar */}
      <div className="grid gap-6 xl:grid-cols-3">
        <Card className="xl:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-sky-400" />
              {symbol} Candlesticks ({interval})
            </CardTitle>
            <span className="font-mono text-xs text-slate-400">
              {candles.length} bars · {snapshot?.ts ? fmtDateTime(snapshot.ts) : "REST snapshot"}
            </span>
          </CardHeader>
          <CardContent>
            <CandlestickChart
              candles={candles}
              latestCandle={interval === "1m" ? snapshot?.latest_candle : null}
              priceOverlay={chartOverlay}
              height={410}
            />
          </CardContent>
        </Card>

        <div className="space-y-4">
          {/* Active Trading Signal + AI Probability */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <BrainCircuit className="h-4 w-4 text-sky-400" />
                Active Signal &amp; AI Filter
              </CardTitle>
              {activeSignal && (
                <Badge variant={activeSignal.hypothetical ? "amber" : "rose"}>
                  {activeSignal.mode}
                </Badge>
              )}
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              {!activeSignal ? (
                <p className="py-4 text-slate-400">
                  No strategy signals emitted yet. Start a paper or sandbox bot to evaluate live
                  candles.
                </p>
              ) : (
                <>
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <Badge
                        variant={
                          activeSignal.signal_type === "entry"
                            ? "emerald"
                            : activeSignal.signal_type === "exit"
                              ? "rose"
                              : "neutral"
                        }
                      >
                        {activeSignal.signal_type}
                        {activeSignal.side ? ` · ${activeSignal.side}` : ""}
                      </Badge>
                      <Badge variant="sky">{activeSignal.outcome}</Badge>
                    </div>
                    <span className="font-mono text-slate-400">{fmtDateTime(activeSignal.ts)}</span>
                  </div>

                  <div className="rounded-lg border border-border bg-elevated/60 p-3">
                    <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
                      <span>Calibrated AI Win Probability</span>
                      {activeSignal.ai_passed !== null && (
                        <Badge variant={activeSignal.ai_passed ? "emerald" : "rose"}>
                          {activeSignal.ai_passed ? "Passed Filter" : "Vetoed"}
                        </Badge>
                      )}
                    </div>
                    <div className="mt-1.5 font-mono text-xl font-bold text-white">
                      {activeSignal.ai_probability !== null
                        ? fmtPct(activeSignal.ai_probability, 1, true)
                        : "AI Filter Inactive"}
                    </div>
                    {activeSignal.ai_probability !== null && (
                      <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-slate-800">
                        <div
                          className="h-full bg-sky-400 transition-all"
                          style={{
                            width: `${Math.min(100, Math.max(0, Number(activeSignal.ai_probability) * 100))}%`,
                          }}
                        />
                      </div>
                    )}
                  </div>

                  {activeSignal.reason_codes.length > 0 && (
                    <div className="space-y-1">
                      <div className="text-[11px] uppercase tracking-wider text-slate-400">
                        Reason Codes
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {activeSignal.reason_codes.map((rc) => (
                          <span
                            key={rc}
                            className="rounded border border-border bg-elevated px-2 py-0.5 font-mono text-[11px] text-slate-300"
                          >
                            {rc}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </CardContent>
          </Card>

          {/* Current Open Position */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Layers className="h-4 w-4 text-emerald-400" />
                Open Positions ({snapshot?.positions.length ?? 0})
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              {!snapshot || snapshot.positions.length === 0 ? (
                <p className="py-4 text-slate-400">Flat — no open BTC spot position.</p>
              ) : (
                snapshot.positions.map((pos) => {
                  const mark = bestBid
                    ? Number(bestBid)
                    : lastPrice
                      ? Number(lastPrice)
                      : null;
                  const entry = pos.avg_entry_price ? Number(pos.avg_entry_price) : null;
                  const qty = Number(pos.quantity);
                  const estTakerExitFeeRate = 0.006;
                  const grossUnrealized =
                    mark !== null && entry !== null && Number.isFinite(qty)
                      ? (mark - entry) * qty
                      : null;
                  const netUnrealized =
                    mark !== null && entry !== null && Number.isFinite(qty)
                      ? (mark * (1 - estTakerExitFeeRate) - entry) * qty
                      : null;
                  return (
                    <div
                      key={pos.id}
                      className="space-y-2 rounded-lg border border-border bg-elevated/60 p-3 font-mono"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-white">{pos.symbol} LONG</span>
                        <Badge variant={pos.hypothetical ? "amber" : "rose"}>
                          {pos.mode} {pos.hypothetical ? "(Hypothetical)" : "(Live)"}
                        </Badge>
                      </div>
                      <div className="grid grid-cols-2 gap-2 text-[11px]">
                        <div>
                          <span className="text-slate-400">Size:</span>{" "}
                          <span className="text-slate-200">{fmtBtc(pos.quantity)}</span>
                        </div>
                        <div>
                          <span className="text-slate-400">Entry:</span>{" "}
                          <span className="text-slate-200">{fmtUsd(pos.avg_entry_price)}</span>
                        </div>
                        <div>
                          <span className="text-slate-400">Stop:</span>{" "}
                          <span className="text-rose-300">{fmtUsd(pos.stop_price)}</span>
                        </div>
                        <div>
                          <span className="text-slate-400">Target:</span>{" "}
                          <span className="text-emerald-300">{fmtUsd(pos.take_profit_price)}</span>
                        </div>
                      </div>
                      <div className="space-y-1 border-t border-border pt-2">
                        <div className="flex items-center justify-between">
                          <span className="text-[11px] text-slate-400">
                            Est. Unrealized (Net of Exit Fee)
                          </span>
                          <span className={`font-semibold ${pnlColorClass(netUnrealized)}`}>
                            {fmtSignedUsd(netUnrealized)}
                          </span>
                        </div>
                        <div className="flex items-center justify-between text-[10px] text-slate-500">
                          <span>Gross Mark-to-Bid</span>
                          <span>{fmtSignedUsd(grossUnrealized)}</span>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>
        </div>
      </div>

      {/* Open Orders + Recent Signal Stream */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>Open &amp; Working Orders ({snapshot?.open_orders.length ?? 0})</CardTitle>
          </CardHeader>
          <CardContent>
            {!snapshot || snapshot.open_orders.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-400">No open orders.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left font-mono text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="pb-2 pr-3">Client ID</th>
                      <th className="pb-2 pr-3">Side</th>
                      <th className="pb-2 pr-3">Type</th>
                      <th className="pb-2 pr-3 text-right">Price</th>
                      <th className="pb-2 pr-3 text-right">Filled / Qty</th>
                      <th className="pb-2">State</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {snapshot.open_orders.map((o) => (
                      <tr key={o.id}>
                        <td className="py-2 pr-3 text-slate-300">
                          {o.client_order_id.slice(0, 12)}…
                        </td>
                        <td className="py-2 pr-3">
                          <Badge variant={o.side === "buy" ? "emerald" : "rose"}>{o.side}</Badge>
                        </td>
                        <td className="py-2 pr-3 text-slate-300">
                          {o.type} ({o.purpose})
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-200">{fmtUsd(o.price)}</td>
                        <td className="py-2 pr-3 text-right text-slate-300">
                          {o.filled_qty} / {o.quantity}
                        </td>
                        <td className="py-2">
                          <Badge variant="sky">{o.state}</Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Recent Strategy Signals</CardTitle>
          </CardHeader>
          <CardContent>
            {signals.length === 0 ? (
              <p className="py-4 text-center text-xs text-slate-400">No signals recorded yet.</p>
            ) : (
              <div className="max-h-60 overflow-y-auto">
                <table className="w-full text-left font-mono text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="pb-2 pr-3">Time</th>
                      <th className="pb-2 pr-3">Mode</th>
                      <th className="pb-2 pr-3">Signal</th>
                      <th className="pb-2 pr-3 text-right">AI Prob</th>
                      <th className="pb-2">Outcome</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {signals.map((s) => (
                      <tr key={s.id}>
                        <td className="py-2 pr-3 text-slate-400">{fmtDateTime(s.ts)}</td>
                        <td className="py-2 pr-3">
                          <Badge variant={s.hypothetical ? "amber" : "rose"}>{s.mode}</Badge>
                        </td>
                        <td className="py-2 pr-3 text-slate-200">
                          {s.signal_type}
                          {s.side ? ` (${s.side})` : ""}
                        </td>
                        <td className="py-2 pr-3 text-right text-slate-300">
                          {s.ai_probability !== null ? fmtPct(s.ai_probability, 1, true) : "—"}
                        </td>
                        <td className="py-2 text-slate-300">{s.outcome}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
