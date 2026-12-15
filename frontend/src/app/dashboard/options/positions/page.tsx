"use client";

import { OctagonX, RefreshCw } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsOrder, OptionsPosition, OptionsTrade } from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

export default function OptionsPositionsPage() {
  const [positions, setPositions] = useState<OptionsPosition[]>([]);
  const [trades, setTrades] = useState<OptionsTrade[]>([]);
  const [includeClosed, setIncludeClosed] = useState(false);
  const [closePrices, setClosePrices] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [pos, tr] = await Promise.all([
        apiFetch<OptionsPosition[]>(
          `/api/options/positions?include_closed=${includeClosed ? "true" : "false"}`
        ),
        apiFetch<OptionsTrade[]>("/api/options/trades?limit=50"),
      ]);
      setPositions(pos);
      setTrades(tr);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options positions.");
    }
  }, [includeClosed]);

  useEffect(() => {
    void load();
  }, [load]);

  const closeOne = async (pos: OptionsPosition) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const customPx = closePrices[pos.id]?.trim();
      const ord = await apiFetch<OptionsOrder>(`/api/options/positions/${pos.id}/close`, {
        method: "POST",
        body: JSON.stringify({
          limit_price: customPx ? customPx : pos.current_bid || pos.avg_entry_price,
        }),
      });
      setNotice(
        `Submitted Sell-to-Close limit order for ${pos.occ_symbol} (${ord.status.toUpperCase()}).`
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to close options position.");
    } finally {
      setBusy(false);
    }
  };

  const closeAll = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const ords = await apiFetch<OptionsOrder[]>("/api/options/positions/close-all", {
        method: "POST",
      });
      setNotice(`Submitted ${ords.length} Sell-to-Close liquidation order(s).`);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Close-all failed.");
    } finally {
      setBusy(false);
    }
  };

  const openCount = positions.filter((p) => p.status === "open").length;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Positions & Realized Ledger</h1>
          <p className="text-xs text-slate-400">
            Isolated from scalping positions. Sell-to-Close exits remain available even when the
            Options Kill Switch is active.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-slate-300">
            <input
              type="checkbox"
              checked={includeClosed}
              onChange={(e) => setIncludeClosed(e.target.checked)}
            />
            Include closed/expired
          </label>
          <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Button
            size="sm"
            variant="dangerSolid"
            disabled={busy || openCount === 0}
            onClick={() => void closeAll()}
            data-testid="options-close-all-btn"
          >
            <OctagonX className="h-3.5 w-3.5" /> Emergency Close All ({openCount})
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Long Options Positions ({positions.length})</CardTitle>
        </CardHeader>
        <CardContent>
          {positions.length === 0 ? (
            <p className="text-xs text-slate-400">No open options positions.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Contract</th>
                    <th className="py-2 pr-3">Mode</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Qty</th>
                    <th className="py-2 pr-3">Avg Entry</th>
                    <th className="py-2 pr-3">Bid / Ask</th>
                    <th className="py-2 pr-3">Unrealized P&amp;L</th>
                    <th className="py-2 pr-3">Realized P&amp;L</th>
                    <th className="py-2 pr-3">TP / Stop</th>
                    <th className="py-2">Close Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {positions.map((p) => (
                    <tr key={p.id}>
                      <td className="py-2 pr-3">{p.occ_symbol}</td>
                      <td className="py-2 pr-3 uppercase">{p.trading_mode}</td>
                      <td className="py-2 pr-3">
                        <Badge variant={p.status === "open" ? "emerald" : "neutral"}>
                          {p.status}
                        </Badge>
                      </td>
                      <td className="py-2 pr-3">
                        {p.quantity}/{p.initial_quantity}
                      </td>
                      <td className="py-2 pr-3">{money(p.avg_entry_price)}</td>
                      <td className="py-2 pr-3">
                        {money(p.current_bid)} / {money(p.current_ask)}
                      </td>
                      <td
                        className={`py-2 pr-3 ${
                          Number(p.unrealized_pnl) >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {money(p.unrealized_pnl)}
                      </td>
                      <td
                        className={`py-2 pr-3 ${
                          Number(p.realized_pnl) >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {money(p.realized_pnl)}
                      </td>
                      <td className="py-2 pr-3 text-[11px] text-slate-400">
                        {p.profit_target_pct ? `+${Number(p.profit_target_pct).toFixed(0)}%` : "—"}{" "}
                        /{" "}
                        {p.stop_threshold_pct ? `-${Number(p.stop_threshold_pct).toFixed(0)}%` : "—"}
                      </td>
                      <td className="py-2">
                        {p.status === "open" ? (
                          <div className="flex items-center gap-1.5">
                            <input
                              type="number"
                              step="0.01"
                              min="0.01"
                              placeholder={p.current_bid || p.avg_entry_price}
                              value={closePrices[p.id] || ""}
                              onChange={(e) =>
                                setClosePrices((prev) => ({ ...prev, [p.id]: e.target.value }))
                              }
                              className="w-20 rounded border border-border bg-elevated px-1.5 py-1 text-xs"
                            />
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={busy}
                              onClick={() => void closeOne(p)}
                            >
                              Sell to Close
                            </Button>
                          </div>
                        ) : (
                          <span className="text-[11px] text-slate-500">
                            {p.close_reason || "closed"}
                          </span>
                        )}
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
          <CardTitle className="text-sm">Closed Options Trades ({trades.length})</CardTitle>
        </CardHeader>
        <CardContent>
          {trades.length === 0 ? (
            <p className="text-xs text-slate-400">No closed options trades recorded yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Closed At</th>
                    <th className="py-2 pr-3">Contract</th>
                    <th className="py-2 pr-3">Mode</th>
                    <th className="py-2 pr-3">Qty</th>
                    <th className="py-2 pr-3">Entry / Exit</th>
                    <th className="py-2 pr-3">Fees</th>
                    <th className="py-2 pr-3">Net P&amp;L</th>
                    <th className="py-2 pr-3">Return %</th>
                    <th className="py-2">Reason</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {trades.map((t) => (
                    <tr key={t.id}>
                      <td className="py-2 pr-3">{new Date(t.closed_at).toLocaleString()}</td>
                      <td className="py-2 pr-3">{t.occ_symbol}</td>
                      <td className="py-2 pr-3 uppercase">{t.trading_mode}</td>
                      <td className="py-2 pr-3">{t.quantity}</td>
                      <td className="py-2 pr-3">
                        {money(t.entry_price)} → {money(t.exit_price)}
                      </td>
                      <td className="py-2 pr-3">{money(t.total_fees)}</td>
                      <td
                        className={`py-2 pr-3 ${
                          Number(t.net_pnl) >= 0 ? "text-emerald-300" : "text-rose-300"
                        }`}
                      >
                        {money(t.net_pnl)}
                      </td>
                      <td className="py-2 pr-3">{Number(t.return_pct).toFixed(1)}%</td>
                      <td className="py-2 text-slate-400">{t.exit_reason}</td>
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
