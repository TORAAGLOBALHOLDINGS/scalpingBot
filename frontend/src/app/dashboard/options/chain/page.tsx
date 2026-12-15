"use client";

import { Filter, RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsEnrichedChain, OptionsEnrichedLeg } from "@/lib/options-types";

function fmt(v: string | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? n.toFixed(digits) : v;
}

function LegCells({ leg }: { leg: OptionsEnrichedLeg | null }) {
  if (!leg) {
    return (
      <td colSpan={8} className="px-2 py-2 text-center text-slate-600">
        —
      </td>
    );
  }
  return (
    <>
      <td className="px-1.5 py-2 text-emerald-300">{fmt(leg.bid)}</td>
      <td className="px-1.5 py-2 font-semibold text-sky-300">{fmt(leg.ask)}</td>
      <td className="px-1.5 py-2 text-slate-400" title="Informational last trade — never executable">
        {fmt(leg.last)}
      </td>
      <td className="px-1.5 py-2">{leg.spread_pct ? `${fmt(leg.spread_pct, 1)}%` : "—"}</td>
      <td className="px-1.5 py-2">
        {fmt(leg.volume, 0)} / {fmt(leg.open_interest, 0)}
      </td>
      <td className="px-1.5 py-2">
        {leg.implied_volatility ? `${(Number(leg.implied_volatility) * 100).toFixed(1)}%` : "—"}
      </td>
      <td className="px-1.5 py-2" title={`Γ=${fmt(leg.gamma, 4)} Θ=${fmt(leg.theta, 3)} V=${fmt(leg.vega, 3)}`}>
        Δ {fmt(leg.delta, 2)} · Θ {fmt(leg.theta, 2)}
      </td>
      <td className="px-1.5 py-2" title={`Intr=${fmt(leg.intrinsic_value)} Extr=${fmt(leg.extrinsic_value)} BE=${fmt(leg.breakeven_price)}`}>
        <div className="flex flex-wrap items-center gap-1">
          <span>${fmt(leg.total_debit)}</span>
          {leg.profile_eligible ? (
            <Badge variant="emerald">eligible</Badge>
          ) : leg.affordable ? (
            <Badge variant="amber">afford</Badge>
          ) : (
            <Badge variant="neutral">filtered</Badge>
          )}
        </div>
      </td>
    </>
  );
}

export default function OptionsChainExplorerPage() {
  const [symbol, setSymbol] = useState("SPY");
  const [expiration, setExpiration] = useState("");
  const [rightFilter, setRightFilter] = useState<"all" | "call" | "put">("all");
  const [maxDistPct, setMaxDistPct] = useState("10");
  const [maxDebit, setMaxDebit] = useState("");
  const [minDelta, setMinDelta] = useState("");
  const [maxDelta, setMaxDelta] = useState("");
  const [maxSpreadPct, setMaxSpreadPct] = useState("");
  const [affordableOnly, setAffordableOnly] = useState(false);
  const [eligibleOnly, setEligibleOnly] = useState(false);

  const [chain, setChain] = useState<OptionsEnrichedChain | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const urlSym = new URLSearchParams(window.location.search).get("symbol");
      if (urlSym) setSymbol(urlSym.toUpperCase());
    }
  }, []);

  const loadChain = useCallback(
    async (targetSym?: string, targetExp?: string) => {
      const sym = (targetSym ?? symbol).trim().toUpperCase();
      if (!sym) return;
      setBusy(true);
      setError(null);
      try {
        const qs = new URLSearchParams({
          right: rightFilter,
          max_strike_distance_pct: maxDistPct || "12",
          affordable_only: String(affordableOnly),
          profile_eligible_only: String(eligibleOnly),
          refresh_live: "true",
        });
        const expVal = targetExp !== undefined ? targetExp : expiration;
        if (expVal) qs.set("expiration", expVal);
        if (maxDebit) qs.set("max_debit", maxDebit);
        if (minDelta) qs.set("min_delta", minDelta);
        if (maxDelta) qs.set("max_delta", maxDelta);
        if (maxSpreadPct) qs.set("max_spread_pct", maxSpreadPct);

        const data = await apiFetch<OptionsEnrichedChain>(
          `/api/options/chains/${encodeURIComponent(sym)}?${qs.toString()}`
        );
        setChain(data);
        if (!expVal && data.selected_expiration) {
          setExpiration(data.selected_expiration);
        }
      } catch (err) {
        setError(err instanceof ApiClientError ? err.message : "Failed to load options chain.");
      } finally {
        setBusy(false);
      }
    },
    [
      symbol,
      expiration,
      rightFilter,
      maxDistPct,
      maxDebit,
      minDelta,
      maxDelta,
      maxSpreadPct,
      affordableOnly,
      eligibleOnly,
    ]
  );

  useEffect(() => {
    void loadChain();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Chain Explorer</h1>
          <p className="text-xs text-slate-400">
            Live bid/ask quotes, Greeks, intrinsic/extrinsic breakdown, break-even price, quote
            freshness, and automatic account affordability checks.
          </p>
        </div>
        {chain && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="sky">{chain.data_status}</Badge>
            <Badge variant="neutral">
              Underlying: {chain.underlying_price ? `$${fmt(chain.underlying_price)}` : "—"}
            </Badge>
            <Badge variant="neutral">Max Debit Rule: ${fmt(chain.max_debit_limit)}</Badge>
          </div>
        )}
      </div>

      <ErrorBanner message={error} />

      <Card>
        <CardHeader>
          <CardTitle>Contract & Risk Filters</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <label className="text-xs text-slate-400">
              Underlying
              <Input
                aria-label="Chain Symbol"
                value={symbol}
                onChange={(e) => {
                  setSymbol(e.target.value.toUpperCase());
                  setExpiration("");
                }}
              />
            </label>
            <label className="text-xs text-slate-400">
              Expiration
              <Select
                aria-label="Chain Expiration"
                value={expiration}
                onChange={(e) => {
                  setExpiration(e.target.value);
                  void loadChain(symbol, e.target.value);
                }}
              >
                <option value="">Auto (profile DTE window)</option>
                {(chain?.available_expirations ?? []).map((e) => (
                  <option key={e.expiration} value={e.expiration}>
                    {e.expiration} ({e.days_to_expiration} DTE){e.within_profile_dte ? " ★" : ""}
                  </option>
                ))}
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Option Type
              <Select
                aria-label="Option Type"
                value={rightFilter}
                onChange={(e) => setRightFilter(e.target.value as "all" | "call" | "put")}
              >
                <option value="all">Calls & Puts</option>
                <option value="call">Calls Only</option>
                <option value="put">Puts Only</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Strike Dist (% ±)
              <Input value={maxDistPct} onChange={(e) => setMaxDistPct(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Max Total Debit ($)
              <Input placeholder="e.g. 15" value={maxDebit} onChange={(e) => setMaxDebit(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Max Spread (% mid)
              <Input placeholder="e.g. 10" value={maxSpreadPct} onChange={(e) => setMaxSpreadPct(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Min |Delta|
              <Input placeholder="0.30" value={minDelta} onChange={(e) => setMinDelta(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Max |Delta|
              <Input placeholder="0.70" value={maxDelta} onChange={(e) => setMaxDelta(e.target.value)} />
            </label>
            <div className="flex items-end gap-3 sm:col-span-2 lg:col-span-4">
              <label className="flex items-center gap-1.5 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={affordableOnly}
                  onChange={(e) => setAffordableOnly(e.target.checked)}
                />
                Affordable only
              </label>
              <label className="flex items-center gap-1.5 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={eligibleOnly}
                  onChange={(e) => setEligibleOnly(e.target.checked)}
                />
                Profile-eligible only
              </label>
              <Button size="sm" onClick={() => void loadChain()} disabled={busy}>
                <Filter className="h-3.5 w-3.5" /> Apply & Refresh
              </Button>
              <Button size="sm" variant="secondary" onClick={() => void loadChain()} disabled={busy}>
                <RefreshCw className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>
          {chain && <p className="text-[11px] text-amber-200/90">{chain.pricing_notice}</p>}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>
            {chain
              ? `${chain.underlying_symbol} — ${chain.selected_expiration ?? "no expiration"} (${
                  chain.days_to_expiration ?? "—"
                } DTE, ${chain.rows.length} strikes)`
              : "Options Chain"}
          </CardTitle>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-left text-[11px]" data-testid="options-chain-table">
            <thead className="border-b border-border text-slate-400">
              <tr>
                <th colSpan={8} className="pb-1 text-center text-emerald-300">
                  CALLS
                </th>
                <th className="bg-elevated px-3 pb-1 text-center text-slate-200">STRIKE</th>
                <th colSpan={8} className="pb-1 text-center text-rose-300">
                  PUTS
                </th>
              </tr>
              <tr className="border-t border-border/50 text-[10px]">
                <th className="px-1.5 py-1">Bid</th>
                <th className="px-1.5 py-1">Ask</th>
                <th className="px-1.5 py-1">Last*</th>
                <th className="px-1.5 py-1">Spr%</th>
                <th className="px-1.5 py-1">Vol/OI</th>
                <th className="px-1.5 py-1">IV</th>
                <th className="px-1.5 py-1">Greeks</th>
                <th className="px-1.5 py-1">Debit</th>
                <th className="bg-elevated px-3 py-1 text-center">Price</th>
                <th className="px-1.5 py-1">Bid</th>
                <th className="px-1.5 py-1">Ask</th>
                <th className="px-1.5 py-1">Last*</th>
                <th className="px-1.5 py-1">Spr%</th>
                <th className="px-1.5 py-1">Vol/OI</th>
                <th className="px-1.5 py-1">IV</th>
                <th className="px-1.5 py-1">Greeks</th>
                <th className="px-1.5 py-1">Debit</th>
              </tr>
            </thead>
            <tbody className="font-mono">
              {(chain?.rows ?? []).map((r) => (
                <tr key={r.strike} className="border-b border-border/50">
                  <LegCells leg={r.call} />
                  <td className="bg-elevated/80 px-3 py-2 text-center font-bold text-white">
                    {fmt(r.strike)}
                  </td>
                  <LegCells leg={r.put} />
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>
    </div>
  );
}
