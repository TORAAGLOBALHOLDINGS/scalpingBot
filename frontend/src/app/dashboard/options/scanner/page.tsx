"use client";

import { Plus, RefreshCw, X } from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsScannerResponse } from "@/lib/options-types";

function fmtNum(v: string | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : v;
}

export default function OptionsScannerPage() {
  const [scan, setScan] = useState<OptionsScannerResponse | null>(null);
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const [newSym, setNewSym] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (refreshLive = true) => {
    setBusy(true);
    setError(null);
    try {
      const [wl, sc] = await Promise.all([
        apiFetch<{ symbols: string[] }>("/api/options/watchlist"),
        apiFetch<OptionsScannerResponse>(`/api/options/scanner?refresh_live=${refreshLive}`),
      ]);
      setWatchlist(wl.symbols);
      setScan(sc);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load market scanner.");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load(true);
  }, [load]);

  const updateWatchlist = async (next: string[]) => {
    setBusy(true);
    setError(null);
    try {
      const saved = await apiFetch<{ symbols: string[] }>("/api/options/watchlist", {
        method: "PUT",
        body: JSON.stringify({ symbols: next }),
      });
      setWatchlist(saved.symbols);
      const sc = await apiFetch<OptionsScannerResponse>("/api/options/scanner?refresh_live=true");
      setScan(sc);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Watchlist update failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    const sym = newSym.trim().toUpperCase();
    if (!sym) return;
    setNewSym("");
    if (watchlist.includes(sym)) return;
    await updateWatchlist([...watchlist, sym]);
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Market Scanner</h1>
          <p className="text-xs text-slate-400">
            Intraday VWAP, 9/20 EMA alignment, Relative Volume, ATR-14, support/resistance, breakout
            detection, and market regime across your optionable watchlist.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {scan && <Badge variant="sky">{scan.data_status}</Badge>}
          <Button size="sm" variant="secondary" onClick={() => void load(true)} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" /> Scan Live Quotes
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />

      <Card>
        <CardHeader>
          <CardTitle>Watchlist Instruments</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            {watchlist.map((sym) => (
              <span
                key={sym}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-elevated px-2.5 py-1 font-mono text-xs text-slate-200"
              >
                {sym}
                {watchlist.length > 1 && (
                  <button
                    type="button"
                    aria-label={`Remove ${sym}`}
                    disabled={busy}
                    onClick={() => void updateWatchlist(watchlist.filter((s) => s !== sym))}
                    className="text-slate-400 hover:text-rose-300"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </span>
            ))}
          </div>
          <form onSubmit={(e) => void handleAdd(e)} className="flex items-center gap-2">
            <Input
              aria-label="Add scanner symbol"
              placeholder="Add symbol (e.g. AAPL)"
              className="w-44"
              value={newSym}
              onChange={(e) => setNewSym(e.target.value.toUpperCase())}
            />
            <Button size="sm" variant="secondary" type="submit" disabled={busy}>
              <Plus className="h-3.5 w-3.5" /> Add
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Scanner Matrix ({scan?.items.length ?? 0} underlyings)</CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-left text-xs" data-testid="options-scanner-table">
            <thead className="border-b border-border text-slate-400">
              <tr>
                <th className="py-2 pr-3">Symbol</th>
                <th className="pr-3">Price</th>
                <th className="pr-3">Day %</th>
                <th className="pr-3">VWAP</th>
                <th className="pr-3">9 EMA</th>
                <th className="pr-3">20 EMA</th>
                <th className="pr-3">RVOL</th>
                <th className="pr-3">ATR-14</th>
                <th className="pr-3">Support / Res</th>
                <th className="pr-3">Direction</th>
                <th className="pr-3">Strength</th>
                <th className="pr-3">Breakout</th>
                <th className="pr-3">Regime</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {(scan?.items ?? []).map((row) => {
                const chg = row.daily_change_pct !== null ? Number(row.daily_change_pct) : null;
                const dirVariant =
                  row.market_direction === "bullish"
                    ? "emerald"
                    : row.market_direction === "bearish"
                      ? "rose"
                      : "neutral";
                return (
                  <tr key={row.symbol} className="border-b border-border/60">
                    <td className="py-2.5 pr-3 font-bold text-slate-100">{row.symbol}</td>
                    <td className="pr-3">${fmtNum(row.underlying_price)}</td>
                    <td
                      className={`pr-3 ${
                        chg === null ? "text-slate-400" : chg >= 0 ? "text-emerald-300" : "text-rose-300"
                      }`}
                    >
                      {chg === null ? "—" : `${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%`}
                    </td>
                    <td className="pr-3">{fmtNum(row.vwap)}</td>
                    <td className="pr-3">{fmtNum(row.ema_9)}</td>
                    <td className="pr-3">{fmtNum(row.ema_20)}</td>
                    <td className="pr-3">{row.relative_volume ? `${fmtNum(row.relative_volume)}x` : "—"}</td>
                    <td className="pr-3">{fmtNum(row.atr_14)}</td>
                    <td className="pr-3">
                      {fmtNum(row.support_level)} / {fmtNum(row.resistance_level)}
                    </td>
                    <td className="pr-3">
                      <Badge variant={dirVariant}>{row.market_direction}</Badge>
                    </td>
                    <td className="pr-3">{row.trend_strength}/100</td>
                    <td className="pr-3">
                      {row.breakout_signal !== "none" ? (
                        <Badge variant="amber">{row.breakout_signal}</Badge>
                      ) : (
                        <span className="text-slate-500">none</span>
                      )}
                    </td>
                    <td className="pr-3">
                      <Badge variant="sky">{row.market_regime}</Badge>
                    </td>
                    <td className="space-x-1.5 whitespace-nowrap font-sans">
                      <Link
                        href={`/dashboard/options/chain?symbol=${encodeURIComponent(row.symbol)}`}
                        className="text-violet-300 underline hover:text-violet-200"
                      >
                        Chain
                      </Link>
                      <Link
                        href={`/dashboard/options/analysis?symbol=${encodeURIComponent(row.symbol)}`}
                        className="text-sky-300 underline hover:text-sky-200"
                      >
                        Rank
                      </Link>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
