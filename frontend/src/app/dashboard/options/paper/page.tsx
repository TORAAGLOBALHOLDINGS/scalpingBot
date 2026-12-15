"use client";

import { RefreshCw, RotateCcw } from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsPaperAccount } from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

export default function OptionsPaperPage() {
  const [paper, setPaper] = useState<OptionsPaperAccount | null>(null);
  const [capitalInput, setCapitalInput] = useState("");
  const [slippageInput, setSlippageInput] = useState("25");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const p = await apiFetch<OptionsPaperAccount>("/api/options/paper/account");
      setPaper(p);
      setCapitalInput(Number(p.starting_capital).toFixed(2));
      setSlippageInput(Number(p.slippage_bps).toFixed(0));
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options paper state.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const resetPaper = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const p = await apiFetch<OptionsPaperAccount>("/api/options/paper/reset", {
        method: "POST",
        body: JSON.stringify({
          starting_capital: capitalInput ? capitalInput : null,
          slippage_bps: slippageInput ? slippageInput : null,
        }),
      });
      setPaper(p);
      setNotice("Options Paper Account reset and re-initialized cleanly.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Paper account reset failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Paper Trading Environment</h1>
          <p className="text-xs text-slate-400">
            Simulates two-sided bid/ask fills, spread, commissions, clearing fees, slippage, partial
            fills, T+1 cash settlement, ×100 contract multiplier, and contract expiration.
          </p>
        </div>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Link
            href="/dashboard/options/execution"
            className="rounded-md bg-violet-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-violet-500"
          >
            Open Paper Ticket →
          </Link>
        </div>
      </div>

      <ErrorBanner message={error} />
      {notice && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      {paper && (
        <>
          <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2 text-xs text-emerald-200">
            {paper.isolation_note}
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Total Paper Equity</div>
              <div className="mt-0.5 font-mono text-base font-semibold text-slate-100">
                {money(paper.total_equity)}
              </div>
              <div className="text-[10px] text-slate-500">
                Starting: {money(paper.starting_capital)}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Available Settled Cash</div>
              <div className="mt-0.5 font-mono text-base font-semibold text-emerald-300">
                {money(paper.available_settled_cash)}
              </div>
              <div className="text-[10px] text-slate-500">
                Reserved: {money(paper.reserved_cash)} | Unsettled T+1:{" "}
                {money(paper.unsettled_proceeds)}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Realized P&amp;L (Today / All)</div>
              <div className="mt-0.5 font-mono text-base font-semibold text-slate-100">
                {money(paper.realized_pnl_today)} / {money(paper.realized_pnl_total)}
              </div>
              <div className="text-[10px] text-slate-500">
                Unrealized: {money(paper.unrealized_pnl)}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-elevated/50 p-3">
              <div className="text-[10px] uppercase text-slate-500">Fees &amp; Activity</div>
              <div className="mt-0.5 font-mono text-base font-semibold text-slate-100">
                {money(paper.total_fees_paid)}
              </div>
              <div className="text-[10px] text-slate-500">
                Open Pos: {paper.open_positions_count} | Working Orders:{" "}
                {paper.working_orders_count}
              </div>
            </div>
          </div>

          <Card>
            <CardHeader>
              <CardTitle className="text-sm">Simulation Parameters &amp; Paper Reset</CardTitle>
            </CardHeader>
            <CardContent>
              <form onSubmit={resetPaper} className="grid gap-3 sm:grid-cols-3 items-end text-xs">
                <div>
                  <label className="block text-slate-400" htmlFor="paper-cap">
                    Paper Starting Capital ($)
                  </label>
                  <input
                    id="paper-cap"
                    type="number"
                    step="1"
                    min="10"
                    value={capitalInput}
                    onChange={(e) => setCapitalInput(e.target.value)}
                    className="mt-1 w-full rounded-md border border-border bg-elevated px-2.5 py-1.5 font-mono text-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-slate-400" htmlFor="paper-slip">
                    Simulated Slippage (bps; 25 = 0.25%)
                  </label>
                  <input
                    id="paper-slip"
                    type="number"
                    step="1"
                    min="0"
                    max="1000"
                    value={slippageInput}
                    onChange={(e) => setSlippageInput(e.target.value)}
                    className="mt-1 w-full rounded-md border border-border bg-elevated px-2.5 py-1.5 font-mono text-slate-100"
                  />
                </div>
                <div>
                  <Button
                    type="submit"
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    data-testid="options-paper-reset-btn"
                  >
                    <RotateCcw className="h-3.5 w-3.5" /> Reset Options Paper Account (Resets:{" "}
                    {paper.reset_count})
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
