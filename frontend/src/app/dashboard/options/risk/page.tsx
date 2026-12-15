"use client";

import { CheckCircle2, OctagonAlert, ShieldAlert, XCircle } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsKillSwitch, OptionsRiskProfile, OptionsRiskValidation } from "@/lib/options-types";

export default function OptionsRiskManagementPage() {
  const [ks, setKs] = useState<OptionsKillSwitch | null>(null);
  const [profile, setProfile] = useState<OptionsRiskProfile | null>(null);
  const [validation, setValidation] = useState<OptionsRiskValidation | null>(null);

  const [occSymbol, setOccSymbol] = useState("F     261231C00011000");
  const [action, setAction] = useState("buy_to_open");
  const [orderType, setOrderType] = useState("limit");
  const [quantity, setQuantity] = useState("1");
  const [limitPrice, setLimitPrice] = useState("0.10");
  const [stopPct, setStopPct] = useState("30");
  const [bidPrice, setBidPrice] = useState("0.09");
  const [askPrice, setAskPrice] = useState("0.10");
  const [quoteAge, setQuoteAge] = useState("1.0");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [k, p] = await Promise.all([
        apiFetch<OptionsKillSwitch>("/api/options/kill-switch"),
        apiFetch<OptionsRiskProfile>("/api/options/risk-profile"),
      ]);
      setKs(k);
      setProfile(p);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options risk status.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleKillSwitch = async () => {
    if (!ks) return;
    setBusy(true);
    setError(null);
    try {
      if (ks.active) {
        setKs(await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", { method: "DELETE" }));
      } else {
        setKs(
          await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", {
            method: "POST",
            body: JSON.stringify({ reason: "manual halt from Options Risk Management" }),
          })
        );
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Kill switch operation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleValidate = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<OptionsRiskValidation>("/api/options/risk/validate", {
        method: "POST",
        body: JSON.stringify({
          occ_symbol: occSymbol,
          action,
          order_type: orderType,
          quantity: Number(quantity),
          limit_price: limitPrice,
          planned_stop_loss_pct: stopPct,
          quote_override: {
            bid: bidPrice,
            ask: askPrice,
            age_seconds: Number(quoteAge),
          },
        }),
      });
      setValidation(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Pre-trade validation failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Risk Management & Pre-Trade Gate</h1>
          <p className="text-xs text-slate-400">
            Independent 13-check deterministic risk engine. Always active regardless of AI or
            strategy state; isolated from the Scalping risk engine.
          </p>
        </div>
        <Button
          size="sm"
          variant={ks?.active ? "secondary" : "dangerSolid"}
          disabled={busy || !ks}
          onClick={() => void toggleKillSwitch()}
        >
          <OctagonAlert className="h-3.5 w-3.5" />
          {ks?.active ? "Clear Options Kill Switch" : "Activate Options Kill Switch"}
        </Button>
      </div>

      <ErrorBanner message={error} />

      <div className="rounded-lg border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
        <strong>Non-Guaranteed Stop Threshold Notice:</strong> Options stop-loss percentages act as
        trigger thresholds that submit a limit Sell-to-Close order at the current bid. They are{" "}
        <strong>never guaranteed execution prices</strong>; maximum contractual loss on a long
        option is total premium debit plus commissions and clearing fees.
      </div>

      {profile && (
        <Card>
          <CardHeader>
            <CardTitle>Active Options Guardrails (Profile v{profile.version})</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-2 font-mono text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div>Starting Capital: ${profile.starting_capital}</div>
            <div>Max Debit / Trade: ${profile.max_premium_per_trade}</div>
            <div>Max Planned Loss: ${profile.max_loss_per_trade}</div>
            <div>Max Daily Loss: ${profile.max_daily_loss}</div>
            <div>Max Contracts: {profile.max_contracts}</div>
            <div>Max Trades / Day: {profile.max_trades_per_day}</div>
            <div>
              DTE Window: {profile.min_dte}–{profile.max_dte}d (0DTE:{" "}
              {profile.allow_0dte ? "ON" : "BLOCKED"})
            </div>
            <div>
              Overnight: {profile.allow_overnight ? "ON" : "BLOCKED"} · EOD Exit{" "}
              {profile.force_exit_time}
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Interactive 13-Check Pre-Trade Risk Simulator</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void handleValidate(e)} className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
            <label className="text-xs text-slate-400 lg:col-span-2">
              OCC Option Symbol
              <Input
                aria-label="Validate OCC Symbol"
                value={occSymbol}
                onChange={(e) => setOccSymbol(e.target.value.toUpperCase())}
              />
            </label>
            <label className="text-xs text-slate-400">
              Action
              <Select aria-label="Validate Action" value={action} onChange={(e) => setAction(e.target.value)}>
                <option value="buy_to_open">Buy to Open (Long)</option>
                <option value="sell_to_close">Sell to Close (Exit)</option>
                <option value="sell_to_open">Sell to Open (Prohibited)</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Order Type
              <Select value={orderType} onChange={(e) => setOrderType(e.target.value)}>
                <option value="limit">Limit</option>
                <option value="market">Market (Prohibited)</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Contracts
              <Input type="number" value={quantity} onChange={(e) => setQuantity(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Limit Price ($/sh)
              <Input
                aria-label="Validate Limit Price"
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
              />
            </label>
            <label className="text-xs text-slate-400">
              Current Bid ($/sh)
              <Input value={bidPrice} onChange={(e) => setBidPrice(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Current Ask ($/sh)
              <Input value={askPrice} onChange={(e) => setAskPrice(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Quote Age (sec)
              <Input value={quoteAge} onChange={(e) => setQuoteAge(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Planned Stop (%)
              <Input value={stopPct} onChange={(e) => setStopPct(e.target.value)} />
            </label>
            <div className="flex items-end sm:col-span-3 lg:col-span-5">
              <Button type="submit" disabled={busy}>
                <ShieldAlert className="h-4 w-4" /> Run 13-Check Pre-Trade Validation
              </Button>
            </div>
          </form>

          {validation && (
            <div className="mt-4 space-y-3" data-testid="options-risk-verdict">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-elevated p-3">
                <div className="flex items-center gap-2">
                  <Badge variant={validation.approved ? "emerald" : "rose"}>
                    {validation.approved ? "APPROVED" : validation.halt ? "HALT" : "REJECTED"}
                  </Badge>
                  <span className="font-mono text-xs text-slate-200">
                    Debit ${validation.estimated_debit} · Fees ${validation.estimated_fees} · Total
                    Cost ${validation.total_cost} · Planned Loss ${validation.planned_loss} · Max
                    Loss ${validation.max_possible_loss}
                  </span>
                </div>
              </div>
              <div className="grid gap-2 sm:grid-cols-2">
                {validation.checks.map((c) => (
                  <div
                    key={c.name}
                    className="flex items-start gap-2 rounded-md border border-border/70 px-3 py-2 text-xs"
                  >
                    {c.passed ? (
                      <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                    ) : (
                      <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                    )}
                    <div>
                      <div className="font-mono font-semibold text-slate-200">{c.name}</div>
                      {c.message && <div className="text-slate-400">{c.message}</div>}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
