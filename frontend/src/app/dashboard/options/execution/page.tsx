"use client";

import { CheckCircle2, ShieldAlert, Send, Sparkles } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import React, { Suspense, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsOrder,
  OptionsOrderAction,
  OptionsOrderPreview,
} from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

function ExecutionForm() {
  const search = useSearchParams();
  const [occSymbol, setOccSymbol] = useState(search.get("occ") || "F     261231C00011000");
  const [action, setAction] = useState<OptionsOrderAction>(
    (search.get("action") as OptionsOrderAction) || "buy_to_open"
  );
  const [tif, setTif] = useState<"day" | "ioc" | "gtc">("day");
  const [quantity, setQuantity] = useState(Number(search.get("qty") || "1"));
  const [limitPrice, setLimitPrice] = useState(search.get("price") || "0.10");
  const [profitTargetPct, setProfitTargetPct] = useState("25");
  const [stopThresholdPct, setStopThresholdPct] = useState("30");
  const [invalidationPrice, setInvalidationPrice] = useState("");
  const [maxHoldMinutes, setMaxHoldMinutes] = useState("120");

  const [preview, setPreview] = useState<OptionsOrderPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [submittedOrder, setSubmittedOrder] = useState<OptionsOrder | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const invalidatePreview = () => {
    setPreview(null);
    setConfirmed(false);
  };

  const runPreview = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSubmittedOrder(null);
    setConfirmed(false);
    try {
      const res = await apiFetch<OptionsOrderPreview>("/api/options/orders/preview", {
        method: "POST",
        body: JSON.stringify({
          occ_symbol: occSymbol,
          action,
          order_type: "limit",
          time_in_force: tif,
          quantity,
          limit_price: limitPrice,
          planned_stop_loss_pct: stopThresholdPct ? Number(stopThresholdPct) : null,
        }),
      });
      setPreview(res);
    } catch (err) {
      setPreview(null);
      setError(err instanceof ApiClientError ? err.message : "Failed to preview options order.");
    } finally {
      setBusy(false);
    }
  };

  const submitConfirmedOrder = async () => {
    if (!preview || !preview.preview_token || !confirmed) return;
    setBusy(true);
    setError(null);
    try {
      const idem = `ui-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
      const ord = await apiFetch<OptionsOrder>("/api/options/orders", {
        method: "POST",
        body: JSON.stringify({
          occ_symbol: preview.occ_symbol,
          action: preview.action,
          order_type: "limit",
          time_in_force: tif,
          quantity: preview.quantity,
          limit_price: preview.limit_price,
          idempotency_key: idem,
          preview_token: preview.preview_token,
          confirmed: true,
          profit_target_pct: profitTargetPct ? Number(profitTargetPct) : null,
          stop_threshold_pct: stopThresholdPct ? Number(stopThresholdPct) : null,
          underlying_invalidation_price: invalidationPrice ? Number(invalidationPrice) : null,
          max_hold_minutes: maxHoldMinutes ? Number(maxHoldMinutes) : null,
        }),
      });
      setSubmittedOrder(ord);
      setPreview(null);
      setConfirmed(false);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Order submission failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Trade Execution</h1>
          <p className="text-xs text-slate-400">
            Single-leg long Call/Put Limit orders only (Buy to Open / Sell to Close). Naked shorts,
            multi-leg spreads, market orders, and margin borrowing are blocked in code.
          </p>
        </div>
        <div className="flex gap-2 text-xs">
          <Link
            href="/dashboard/options/chain"
            className="rounded-md border border-border bg-elevated px-2.5 py-1.5 text-slate-200 hover:border-violet-500/40"
          >
            Browse Chain →
          </Link>
          <Link
            href="/dashboard/options/orders"
            className="rounded-md border border-border bg-elevated px-2.5 py-1.5 text-slate-200 hover:border-violet-500/40"
          >
            Order Blotter →
          </Link>
        </div>
      </div>

      <ErrorBanner message={error} />

      {submittedOrder && (
        <div
          data-testid="options-order-submitted-banner"
          className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200"
        >
          <div className="font-semibold">
            Order Recorded ({submittedOrder.trading_mode.toUpperCase()}):{" "}
            <span className="font-mono">{submittedOrder.occ_symbol}</span> —{" "}
            {submittedOrder.action.toUpperCase()} {submittedOrder.quantity} @ $
            {submittedOrder.limit_price} → Status:{" "}
            <span className="uppercase">{submittedOrder.status}</span>
          </div>
          <div className="mt-1 text-emerald-300/80">
            Client Order ID: <span className="font-mono">{submittedOrder.client_order_id}</span> |
            Filled: {submittedOrder.filled_quantity}/{submittedOrder.quantity}
          </div>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">Quick-Trade Ticket (Single-Leg Limit)</CardTitle>
          </CardHeader>
          <CardContent>
            <form onSubmit={runPreview} className="space-y-3 text-xs">
              <div>
                <label className="block text-slate-400" htmlFor="exec-occ">
                  OCC Contract Symbol
                </label>
                <input
                  id="exec-occ"
                  value={occSymbol}
                  onChange={(e) => {
                    setOccSymbol(e.target.value);
                    invalidatePreview();
                  }}
                  className="mt-1 w-full rounded-md border border-border bg-elevated px-2.5 py-1.5 font-mono text-slate-100"
                  required
                />
              </div>

              <div className="grid grid-cols-3 gap-2">
                <div>
                  <label className="block text-slate-400" htmlFor="exec-action">
                    Action
                  </label>
                  <select
                    id="exec-action"
                    value={action}
                    onChange={(e) => {
                      setAction(e.target.value as OptionsOrderAction);
                      invalidatePreview();
                    }}
                    className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-slate-100"
                  >
                    <option value="buy_to_open">Buy to Open</option>
                    <option value="sell_to_close">Sell to Close</option>
                  </select>
                </div>
                <div>
                  <label className="block text-slate-400" htmlFor="exec-qty">
                    Quantity
                  </label>
                  <input
                    id="exec-qty"
                    type="number"
                    min={1}
                    max={100}
                    value={quantity}
                    onChange={(e) => {
                      setQuantity(Number(e.target.value));
                      invalidatePreview();
                    }}
                    className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1.5 font-mono text-slate-100"
                  />
                </div>
                <div>
                  <label className="block text-slate-400" htmlFor="exec-tif">
                    Time in Force
                  </label>
                  <select
                    id="exec-tif"
                    value={tif}
                    onChange={(e) => {
                      setTif(e.target.value as "day" | "ioc" | "gtc");
                      invalidatePreview();
                    }}
                    className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1.5 text-slate-100"
                  >
                    <option value="day">DAY</option>
                    <option value="ioc">IOC</option>
                    <option value="gtc">GTC</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-slate-400" htmlFor="exec-limit">
                  Limit Premium ($ per share; ×100 multiplier)
                </label>
                <input
                  id="exec-limit"
                  type="number"
                  step="0.01"
                  min="0.01"
                  value={limitPrice}
                  onChange={(e) => {
                    setLimitPrice(e.target.value);
                    invalidatePreview();
                  }}
                  className="mt-1 w-full rounded-md border border-border bg-elevated px-2.5 py-1.5 font-mono text-slate-100"
                  required
                />
              </div>

              <div className="rounded-lg border border-border bg-elevated/40 p-3 space-y-2">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Exit Management Rules (Non-Guaranteed Thresholds)
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="block text-slate-400" htmlFor="exec-tp">
                      Profit Target (%)
                    </label>
                    <input
                      id="exec-tp"
                      type="number"
                      step="1"
                      value={profitTargetPct}
                      onChange={(e) => setProfitTargetPct(e.target.value)}
                      className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1 font-mono text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="block text-slate-400" htmlFor="exec-sl">
                      Stop Threshold (%)
                    </label>
                    <input
                      id="exec-sl"
                      type="number"
                      step="1"
                      value={stopThresholdPct}
                      onChange={(e) => {
                        setStopThresholdPct(e.target.value);
                        invalidatePreview();
                      }}
                      className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1 font-mono text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="block text-slate-400" htmlFor="exec-inv">
                      Underlying Invalidation ($)
                    </label>
                    <input
                      id="exec-inv"
                      type="number"
                      step="0.01"
                      placeholder="Optional"
                      value={invalidationPrice}
                      onChange={(e) => setInvalidationPrice(e.target.value)}
                      className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1 font-mono text-slate-100"
                    />
                  </div>
                  <div>
                    <label className="block text-slate-400" htmlFor="exec-hold">
                      Max Hold (minutes)
                    </label>
                    <input
                      id="exec-hold"
                      type="number"
                      step="5"
                      value={maxHoldMinutes}
                      onChange={(e) => setMaxHoldMinutes(e.target.value)}
                      className="mt-1 w-full rounded-md border border-border bg-elevated px-2 py-1 font-mono text-slate-100"
                    />
                  </div>
                </div>
              </div>

              <Button
                type="submit"
                size="sm"
                disabled={busy}
                data-testid="options-preview-order-btn"
              >
                <Sparkles className="h-3.5 w-3.5" /> 1. Preview & Validate Pre-Trade Risk
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-sm">Pre-Trade Risk Verdict & Confirmation</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            {!preview ? (
              <p className="text-slate-400">
                Run Step 1 Preview to evaluate all 13 deterministic risk checks, verify quote
                freshness, and generate a signed confirmation token.
              </p>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-elevated/60 px-3 py-2">
                  <div>
                    <div className="font-mono font-semibold text-slate-100">
                      {preview.underlying_symbol} {preview.expiration_date} $
                      {Number(preview.strike).toFixed(2)} {preview.option_right.toUpperCase()} (
                      {preview.days_to_expiration} DTE)
                    </div>
                    <div className="text-[11px] text-slate-400">
                      Mode: {preview.trading_mode.toUpperCase()} | Bid: {money(preview.bid)} / Ask:{" "}
                      {money(preview.ask)}
                    </div>
                  </div>
                  <Badge variant={preview.risk_validation.approved ? "emerald" : "rose"}>
                    {preview.risk_validation.approved ? "APPROVED" : "REJECTED"}
                  </Badge>
                </div>

                <div className="grid grid-cols-3 gap-2">
                  <div className="rounded border border-border bg-elevated/40 p-2">
                    <div className="text-[10px] uppercase text-slate-500">Est. Debit</div>
                    <div className="font-mono text-sm">
                      {money(preview.risk_validation.estimated_debit)}
                    </div>
                  </div>
                  <div className="rounded border border-border bg-elevated/40 p-2">
                    <div className="text-[10px] uppercase text-slate-500">Est. Fees</div>
                    <div className="font-mono text-sm">
                      {money(preview.risk_validation.estimated_fees)}
                    </div>
                  </div>
                  <div className="rounded border border-border bg-elevated/40 p-2">
                    <div className="text-[10px] uppercase text-slate-500">Max Possible Loss</div>
                    <div className="font-mono text-sm text-amber-300">
                      {money(preview.risk_validation.max_possible_loss)}
                    </div>
                  </div>
                </div>

                <div className="max-h-56 overflow-y-auto rounded border border-border divide-y divide-border">
                  {preview.risk_validation.checks.map((c) => (
                    <div
                      key={c.name}
                      className="flex items-start justify-between gap-2 px-2.5 py-1.5"
                    >
                      <div className="flex items-center gap-1.5">
                        {c.passed ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                        ) : (
                          <ShieldAlert className="h-3.5 w-3.5 text-rose-400 shrink-0" />
                        )}
                        <div>
                          <div className="font-mono text-[11px] text-slate-200">{c.name}</div>
                          <div className="text-[11px] text-slate-400">{c.message}</div>
                        </div>
                      </div>
                      <span
                        className={
                          c.passed
                            ? "text-[10px] font-semibold uppercase text-emerald-300"
                            : "text-[10px] font-semibold uppercase text-rose-300"
                        }
                      >
                        {c.verdict}
                      </span>
                    </div>
                  ))}
                </div>

                <p className="text-[11px] text-amber-200/90">
                  {preview.risk_validation.stop_disclaimer}
                </p>

                {preview.risk_validation.approved && preview.preview_token && (
                  <div className="rounded-lg border border-violet-500/40 bg-violet-500/10 p-3 space-y-2.5">
                    <label className="flex items-start gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={confirmed}
                        onChange={(e) => setConfirmed(e.target.checked)}
                        data-testid="options-confirm-order-checkbox"
                        className="mt-0.5"
                      />
                      <span className="text-[11px] text-slate-200">
                        I explicitly confirm this{" "}
                        <strong>{preview.trading_mode.toUpperCase()}</strong>{" "}
                        {preview.action.replaceAll("_", " ")} limit order for {preview.quantity}{" "}
                        contract(s) of <span className="font-mono">{preview.occ_symbol}</span> at $
                        {preview.limit_price}/sh and understand stop thresholds do not guarantee
                        execution prices.
                      </span>
                    </label>
                    <Button
                      size="sm"
                      disabled={busy || !confirmed}
                      onClick={() => void submitConfirmedOrder()}
                      data-testid="options-submit-order-btn"
                    >
                      <Send className="h-3.5 w-3.5" /> 2. Confirm & Submit{" "}
                      {preview.trading_mode.toUpperCase()} Limit Order
                    </Button>
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}

export default function OptionsExecutionPage() {
  return (
    <Suspense fallback={<div className="text-xs text-slate-400">Loading execution ticket…</div>}>
      <ExecutionForm />
    </Suspense>
  );
}
