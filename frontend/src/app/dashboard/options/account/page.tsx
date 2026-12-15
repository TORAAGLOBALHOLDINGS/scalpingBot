"use client";

import { Plus, Save, ShieldCheck, X } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsAccountType, OptionsRiskProfile } from "@/lib/options-types";

export default function OptionsAccountConfigPage() {
  const [profile, setProfile] = useState<OptionsRiskProfile | null>(null);
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const [newSymbol, setNewSymbol] = useState("");
  const [newAllowedSym, setNewAllowedSym] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  // Editable form state hydrated from backend OptionsRiskProfile
  const [name, setName] = useState("Default options risk profile");
  const [accountType, setAccountType] = useState<OptionsAccountType>("cash");
  const [startingCapital, setStartingCapital] = useState("100");
  const [maxPremium, setMaxPremium] = useState("15");
  const [prefMin, setPrefMin] = useState("5");
  const [prefMax, setPrefMax] = useState("10");
  const [maxContracts, setMaxContracts] = useState("1");
  const [maxLossPerTrade, setMaxLossPerTrade] = useState("5");
  const [maxDailyLoss, setMaxDailyLoss] = useState("7");
  const [maxTradesPerDay, setMaxTradesPerDay] = useState("1");
  const [maxPaperTradesPerDay, setMaxPaperTradesPerDay] = useState("");
  const [maxOpenPositions, setMaxOpenPositions] = useState("1");
  const [maxConsecutiveLosses, setMaxConsecutiveLosses] = useState("2");
  const [allowOvernight, setAllowOvernight] = useState(false);
  const [allow0dte, setAllow0dte] = useState(false);
  const [settledCashOnly, setSettledCashOnly] = useState(true);
  const [allowCalls, setAllowCalls] = useState(true);
  const [allowPuts, setAllowPuts] = useState(true);
  const [minDte, setMinDte] = useState("14");
  const [maxDte, setMaxDte] = useState("30");
  const [allowedUnderlyings, setAllowedUnderlyings] = useState<string[]>([]);
  const [tradingStart, setTradingStart] = useState("09:45");
  const [tradingEnd, setTradingEnd] = useState("15:30");
  const [forceExitTime, setForceExitTime] = useState("15:45");
  const [timezone, setTimezone] = useState("America/New_York");
  const [commOpen, setCommOpen] = useState("1.00");
  const [commClose, setCommClose] = useState("0.00");
  const [feesPerContract, setFeesPerContract] = useState("0.15");
  const [maxSpreadPct, setMaxSpreadPct] = useState("10");
  const [maxQuoteAgeSeconds, setMaxQuoteAgeSeconds] = useState("5");

  const hydrate = useCallback((p: OptionsRiskProfile) => {
    setProfile(p);
    setName(p.name);
    setAccountType(p.account_type);
    setStartingCapital(p.starting_capital);
    setMaxPremium(p.max_premium_per_trade);
    setPrefMin(p.preferred_premium_min);
    setPrefMax(p.preferred_premium_max);
    setMaxContracts(String(p.max_contracts));
    setMaxLossPerTrade(p.max_loss_per_trade);
    setMaxDailyLoss(p.max_daily_loss);
    setMaxTradesPerDay(String(p.max_trades_per_day));
    setMaxPaperTradesPerDay(
      p.max_paper_trades_per_day !== null && p.max_paper_trades_per_day !== undefined
        ? String(p.max_paper_trades_per_day)
        : ""
    );
    setMaxOpenPositions(String(p.max_open_positions));
    setMaxConsecutiveLosses(String(p.max_consecutive_losses));
    setAllowOvernight(p.allow_overnight);
    setAllow0dte(p.allow_0dte);
    setSettledCashOnly(p.settled_cash_only);
    setAllowCalls(p.allowed_rights.includes("call"));
    setAllowPuts(p.allowed_rights.includes("put"));
    setMinDte(String(p.min_dte));
    setMaxDte(String(p.max_dte));
    setAllowedUnderlyings(p.allowed_underlyings);
    setTradingStart(p.trading_start);
    setTradingEnd(p.trading_end);
    setForceExitTime(p.force_exit_time);
    setTimezone(p.timezone);
    setCommOpen(p.commission_per_contract_open);
    setCommClose(p.commission_per_contract_close);
    setFeesPerContract(p.fees_per_contract);
    setMaxSpreadPct(p.max_spread_pct);
    setMaxQuoteAgeSeconds(String(p.max_quote_age_seconds));
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [p, wl] = await Promise.all([
        apiFetch<OptionsRiskProfile>("/api/options/risk-profile"),
        apiFetch<{ symbols: string[] }>("/api/options/watchlist"),
      ]);
      hydrate(p);
      setWatchlist(wl.symbols);
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to load options account configuration."
      );
    }
  }, [hydrate]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setStatus(null);
    const rights: Array<"call" | "put"> = [];
    if (allowCalls) rights.push("call");
    if (allowPuts) rights.push("put");
    if (rights.length === 0) {
      setError("Enable at least one option type (Call or Put).");
      return;
    }
    setBusy(true);
    try {
      const updated = await apiFetch<OptionsRiskProfile>("/api/options/risk-profile", {
        method: "PUT",
        body: JSON.stringify({
          name,
          account_type: accountType,
          starting_capital: startingCapital,
          max_premium_per_trade: maxPremium,
          preferred_premium_min: prefMin,
          preferred_premium_max: prefMax,
          max_contracts: Number(maxContracts),
          max_loss_per_trade: maxLossPerTrade,
          max_daily_loss: maxDailyLoss,
          max_trades_per_day: Number(maxTradesPerDay),
          max_paper_trades_per_day:
            maxPaperTradesPerDay.trim() === "" ? null : Number(maxPaperTradesPerDay),
          max_open_positions: Number(maxOpenPositions),
          max_consecutive_losses: Number(maxConsecutiveLosses),
          allow_overnight: allowOvernight,
          allow_0dte: allow0dte,
          settled_cash_only: settledCashOnly,
          allowed_rights: rights,
          min_dte: Number(minDte),
          max_dte: Number(maxDte),
          allowed_underlyings: allowedUnderlyings,
          trading_start: tradingStart,
          trading_end: tradingEnd,
          force_exit_time: forceExitTime,
          timezone,
          commission_per_contract_open: commOpen,
          commission_per_contract_close: commClose,
          fees_per_contract: feesPerContract,
          max_spread_pct: maxSpreadPct,
          max_quote_age_seconds: Number(maxQuoteAgeSeconds),
        }),
      });
      hydrate(updated);
      setStatus(`Saved Options Risk Profile v${updated.version}.`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save risk profile.");
    } finally {
      setBusy(false);
    }
  };

  const addAllowedSymbol = () => {
    const clean = newAllowedSym.trim().toUpperCase();
    if (!clean) return;
    if (!allowedUnderlyings.includes(clean)) {
      setAllowedUnderlyings((prev) => [...prev, clean]);
    }
    setNewAllowedSym("");
  };

  const removeAllowedSymbol = (sym: string) => {
    if (allowedUnderlyings.length <= 1) return;
    setAllowedUnderlyings((prev) => prev.filter((s) => s !== sym));
  };

  const persistWatchlist = async (next: string[]) => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const saved = await apiFetch<{ symbols: string[] }>("/api/options/watchlist", {
        method: "PUT",
        body: JSON.stringify({ symbols: next }),
      });
      setWatchlist(saved.symbols);
      setStatus(`Updated options scanner watchlist (${saved.symbols.length} underlyings).`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update watchlist.");
    } finally {
      setBusy(false);
    }
  };

  const addWatchlistSymbol = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = newSymbol.trim().toUpperCase();
    if (!clean) return;
    setNewSymbol("");
    if (watchlist.includes(clean)) return;
    await persistWatchlist([...watchlist, clean]);
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Account & Risk Configuration</h1>
          <p className="text-xs text-slate-400">
            Persisted independently from the Scalping environment. Hard code-level invariants: long
            calls & long puts only (no naked shorts, no multi-leg spreads, no margin borrowing).
          </p>
        </div>
        {profile && <Badge variant="sky">Profile v{profile.version}</Badge>}
      </div>

      <ErrorBanner message={error} />
      {status && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-200">
          {status}
        </div>
      )}

      {profile?.max_debit_note && (
        <div
          data-testid="options-debit-note"
          className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200"
        >
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <span>{profile.max_debit_note}</span>
        </div>
      )}

      <form onSubmit={handleSaveProfile} className="space-y-5">
        <Card>
          <CardHeader>
            <CardTitle>Capital, Account Type & Position Allocation</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <label className="text-xs text-slate-400">
              Profile Name
              <Input aria-label="Profile Name" value={name} onChange={(e) => setName(e.target.value)} required />
            </label>
            <label className="text-xs text-slate-400">
              Account Classification
              <Select
                aria-label="Account Classification"
                value={accountType}
                onChange={(e) => setAccountType(e.target.value as OptionsAccountType)}
              >
                <option value="cash">Cash Account (T+1 settled cash)</option>
                <option value="margin">Margin Account (cash-only rules enforced)</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Starting Capital ($)
              <Input
                aria-label="Starting Capital"
                value={startingCapital}
                onChange={(e) => setStartingCapital(e.target.value)}
                required
              />
            </label>
            <label className="text-xs text-slate-400">
              Max Premium Debit / Trade ($)
              <Input
                aria-label="Max Premium Debit"
                value={maxPremium}
                onChange={(e) => setMaxPremium(e.target.value)}
                required
              />
            </label>
            <label className="text-xs text-slate-400">
              Preferred Debit Min ($)
              <Input value={prefMin} onChange={(e) => setPrefMin(e.target.value)} required />
            </label>
            <label className="text-xs text-slate-400">
              Preferred Debit Max ($)
              <Input value={prefMax} onChange={(e) => setPrefMax(e.target.value)} required />
            </label>
            <label className="text-xs text-slate-400">
              Max Contracts / Order
              <Input
                aria-label="Max Contracts"
                type="number"
                min={1}
                max={100}
                value={maxContracts}
                onChange={(e) => setMaxContracts(e.target.value)}
                required
              />
            </label>
            <label className="text-xs text-slate-400">
              Max Open Positions
              <Input
                type="number"
                min={0}
                max={50}
                value={maxOpenPositions}
                onChange={(e) => setMaxOpenPositions(e.target.value)}
                required
              />
            </label>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Loss Limits, Contract Eligibility & Session Window</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <label className="text-xs text-slate-400">
                Max Planned Loss / Trade ($)
                <Input value={maxLossPerTrade} onChange={(e) => setMaxLossPerTrade(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Max Daily Realized Loss ($)
                <Input
                  aria-label="Max Daily Loss"
                  value={maxDailyLoss}
                  onChange={(e) => setMaxDailyLoss(e.target.value)}
                  required
                />
              </label>
              <label className="text-xs text-slate-400">
                Max Trades / Day (Live &amp; Default)
                <Input
                  aria-label="Max Trades"
                  type="number"
                  min={0}
                  max={100}
                  value={maxTradesPerDay}
                  onChange={(e) => setMaxTradesPerDay(e.target.value)}
                  required
                />
              </label>
              <label className="text-xs text-slate-400">
                Max Paper-Soak Trades / Day (Optional)
                <Input
                  aria-label="Max Paper Trades"
                  type="number"
                  min={1}
                  max={50}
                  placeholder="Uses Max Trades / Day (LIVE always enforces Live limit)"
                  value={maxPaperTradesPerDay}
                  onChange={(e) => setMaxPaperTradesPerDay(e.target.value)}
                />
              </label>
              <label className="text-xs text-slate-400">
                Max Consecutive Losses
                <Input
                  type="number"
                  min={1}
                  max={50}
                  value={maxConsecutiveLosses}
                  onChange={(e) => setMaxConsecutiveLosses(e.target.value)}
                  required
                />
              </label>
              <label className="text-xs text-slate-400">
                Min DTE (days)
                <Input
                  aria-label="Min DTE"
                  type="number"
                  min={0}
                  max={730}
                  value={minDte}
                  onChange={(e) => setMinDte(e.target.value)}
                  required
                />
              </label>
              <label className="text-xs text-slate-400">
                Max DTE (days)
                <Input
                  aria-label="Max DTE"
                  type="number"
                  min={0}
                  max={730}
                  value={maxDte}
                  onChange={(e) => setMaxDte(e.target.value)}
                  required
                />
              </label>
              <label className="text-xs text-slate-400">
                Max Bid/Ask Spread (% of mid)
                <Input value={maxSpreadPct} onChange={(e) => setMaxSpreadPct(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Max Quote Age (seconds)
                <Input
                  type="number"
                  min={1}
                  max={300}
                  value={maxQuoteAgeSeconds}
                  onChange={(e) => setMaxQuoteAgeSeconds(e.target.value)}
                  required
                />
              </label>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <label className="text-xs text-slate-400">
                Entry Start (HH:MM)
                <Input value={tradingStart} onChange={(e) => setTradingStart(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Entry Cutoff (HH:MM)
                <Input value={tradingEnd} onChange={(e) => setTradingEnd(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Forced EOD Exit (HH:MM)
                <Input value={forceExitTime} onChange={(e) => setForceExitTime(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Session Timezone
                <Input value={timezone} onChange={(e) => setTimezone(e.target.value)} required />
              </label>
            </div>

            <div className="grid gap-3 sm:grid-cols-3">
              <label className="text-xs text-slate-400">
                Opening Commission / Contract ($)
                <Input value={commOpen} onChange={(e) => setCommOpen(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Closing Commission / Contract ($)
                <Input value={commClose} onChange={(e) => setCommClose(e.target.value)} required />
              </label>
              <label className="text-xs text-slate-400">
                Clearing & Regulatory Fees / Contract ($)
                <Input value={feesPerContract} onChange={(e) => setFeesPerContract(e.target.value)} required />
              </label>
            </div>

            <div className="flex flex-wrap gap-4 pt-1 text-xs text-slate-200">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={settledCashOnly}
                  onChange={(e) => setSettledCashOnly(e.target.checked)}
                />
                Settled cash only (prevent T+1 good-faith violations)
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allowOvernight}
                  onChange={(e) => setAllowOvernight(e.target.checked)}
                />
                Allow overnight positions
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allow0dte}
                  onChange={(e) => setAllow0dte(e.target.checked)}
                />
                Allow 0DTE contracts
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allowCalls}
                  onChange={(e) => setAllowCalls(e.target.checked)}
                />
                Long Calls
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allowPuts}
                  onChange={(e) => setAllowPuts(e.target.checked)}
                />
                Long Puts
              </label>
            </div>

            <div>
              <div className="mb-1.5 text-xs text-slate-400">Allowed Underlying Instruments</div>
              <div className="flex flex-wrap items-center gap-1.5">
                {allowedUnderlyings.map((sym) => (
                  <span
                    key={sym}
                    className="inline-flex items-center gap-1 rounded-md border border-violet-500/35 bg-violet-500/15 px-2 py-0.5 font-mono text-xs text-violet-200"
                  >
                    {sym}
                    {allowedUnderlyings.length > 1 && (
                      <button
                        type="button"
                        aria-label={`Remove allowed ${sym}`}
                        onClick={() => removeAllowedSymbol(sym)}
                        className="text-violet-300 hover:text-white"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </span>
                ))}
                <div className="flex items-center gap-1">
                  <Input
                    aria-label="Add allowed underlying"
                    placeholder="Ticker"
                    className="h-7 w-24 text-xs"
                    value={newAllowedSym}
                    onChange={(e) => setNewAllowedSym(e.target.value.toUpperCase())}
                  />
                  <Button size="sm" variant="secondary" type="button" onClick={addAllowedSymbol}>
                    <Plus className="h-3.5 w-3.5" /> Add
                  </Button>
                </div>
              </div>
            </div>

            <div className="flex justify-end">
              <Button type="submit" disabled={busy}>
                <Save className="h-4 w-4" /> Save Options Risk Configuration
              </Button>
            </div>
          </CardContent>
        </Card>
      </form>

      <Card>
        <CardHeader>
          <CardTitle>Options Scanner Watchlist</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap gap-1.5">
            {watchlist.map((sym) => (
              <span
                key={sym}
                data-testid={`watchlist-chip-${sym}`}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-elevated px-2.5 py-1 font-mono text-xs text-slate-200"
              >
                {sym}
                {watchlist.length > 1 && (
                  <button
                    type="button"
                    aria-label={`Remove watchlist ${sym}`}
                    disabled={busy}
                    onClick={() => void persistWatchlist(watchlist.filter((s) => s !== sym))}
                    className="text-slate-400 hover:text-rose-300"
                  >
                    <X className="h-3 w-3" />
                  </button>
                )}
              </span>
            ))}
          </div>
          <form onSubmit={(e) => void addWatchlistSymbol(e)} className="flex items-center gap-2">
            <Input
              aria-label="New watchlist symbol"
              placeholder="Add symbol (e.g. AAPL, TLT)"
              className="max-w-xs"
              value={newSymbol}
              onChange={(e) => setNewSymbol(e.target.value.toUpperCase())}
            />
            <Button type="submit" size="sm" variant="secondary" disabled={busy}>
              <Plus className="h-3.5 w-3.5" /> Add to Watchlist
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
