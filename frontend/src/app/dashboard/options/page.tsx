"use client";

import { OctagonAlert, RefreshCw } from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { OptionsReadinessCard } from "@/components/options-readiness-card";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsDailyDigest,
  OptionsKillSwitch,
  OptionsLiveReadiness,
  OptionsOverview,
} from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

function Stat({ label, value, hint }: { label: string; value: React.ReactNode; hint?: string }) {
  return (
    <div className="rounded-lg border border-border bg-elevated/50 px-3 py-2.5">
      <div className="text-[10px] uppercase tracking-wider text-slate-500">{label}</div>
      <div className="mt-0.5 font-mono text-sm text-slate-100">{value}</div>
      {hint && <div className="mt-0.5 text-[10px] text-slate-500">{hint}</div>}
    </div>
  );
}

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

const MARKET_LABEL: Record<string, string> = {
  open: "Regular session open",
  pre_market: "Pre-market (closed)",
  after_hours: "After hours (closed)",
  closed_holiday: "Closed (exchange holiday)",
  closed_weekend: "Closed (weekend)",
};

export default function OptionsOverviewPage() {
  const [ov, setOv] = useState<OptionsOverview | null>(null);
  const [readiness, setReadiness] = useState<OptionsLiveReadiness | null>(null);
  const [latestDigest, setLatestDigest] = useState<OptionsDailyDigest | null>(null);
  const [digestBusy, setDigestBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [streamConnected, setStreamConnected] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [ovRes, rdyRes, digRes] = await Promise.all([
        apiFetch<OptionsOverview>("/api/options/overview"),
        apiFetch<OptionsLiveReadiness>("/api/options/readiness").catch(() => null),
        apiFetch<OptionsDailyDigest[]>("/api/options/readiness/digests?limit=1").catch(
          () => null
        ),
      ]);
      setOv(ovRes);
      if (rdyRes && Array.isArray(rdyRes.gates)) setReadiness(rdyRes);
      if (Array.isArray(digRes) && digRes.length > 0) setLatestDigest(digRes[0]);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options overview.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    let es: EventSource | null = null;
    try {
      es = new EventSource(`${API_BASE}/api/options/stream`, { withCredentials: true });
      es.onopen = () => setStreamConnected(true);
      es.addEventListener("options_snapshot", (ev: MessageEvent) => {
        try {
          const parsed = JSON.parse(String(ev.data)) as { overview?: OptionsOverview };
          if (parsed?.overview) {
            setOv(parsed.overview);
            setStreamConnected(true);
          }
        } catch {
          // Ignore malformed SSE payload frames.
        }
      });
      es.addEventListener("auth_expired", () => {
        setStreamConnected(false);
        es?.close();
      });
      es.onerror = () => {
        setStreamConnected(false);
      };
    } catch {
      setStreamConnected(false);
    }
    return () => {
      es?.close();
    };
  }, []);

  const toggleKill = async () => {
    if (!ov) return;
    setBusy(true);
    setError(null);
    try {
      if (ov.kill_switch_active) {
        await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", { method: "DELETE" });
      } else {
        await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", {
          method: "POST",
          body: JSON.stringify({ reason: "options dashboard emergency halt" }),
        });
      }
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Kill switch update failed.");
    } finally {
      setBusy(false);
    }
  };

  const generateDigest = async () => {
    setDigestBusy(true);
    setError(null);
    try {
      const dig = await apiFetch<OptionsDailyDigest>("/api/options/readiness/digest", {
        method: "POST",
        body: JSON.stringify({ send_email: true, force: true }),
      });
      if (dig && typeof dig.session_date === "string") {
        setLatestDigest(dig);
      }
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to generate RTH digest.");
    } finally {
      setDigestBusy(false);
    }
  };

  const isLive = ov?.trading_mode === "live";

  return (
    <div className="space-y-5">
      <ErrorBanner message={error} />

      {ov && (
        <div
          data-testid="options-mode-banner"
          className={
            isLive
              ? "rounded-lg border border-rose-500/50 bg-rose-500/15 px-4 py-2.5 text-sm font-semibold text-rose-200"
              : "rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2.5 text-sm font-semibold text-emerald-200"
          }
        >
          {isLive
            ? "LIVE OPTIONS TRADING — real orders, real money at risk"
            : "PAPER MODE — no live options orders can be submitted"}
          <span className="ml-2 text-xs font-normal opacity-80">
            Server options live flag: {ov.server_live_trading_enabled ? "ENABLED" : "disabled"}
          </span>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <h1 className="text-lg font-bold tracking-tight">Options Overview</h1>
          <Badge variant={streamConnected ? "emerald" : "neutral"}>
            {streamConnected ? "LIVE SSE" : "REST"}
          </Badge>
        </div>
        <div className="flex gap-2">
          <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Button
            size="sm"
            variant={ov?.kill_switch_active ? "secondary" : "dangerSolid"}
            onClick={() => void toggleKill()}
            disabled={busy || !ov}
            data-testid="options-kill-switch-btn"
          >
            <OctagonAlert className="h-3.5 w-3.5" />
            {ov?.kill_switch_active ? "Clear Options Kill Switch" : "Options Kill Switch"}
          </Button>
        </div>
      </div>

      {ov?.kill_switch_active && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-200">
          Options kill switch active — new options entries are blocked ({ov.kill_switch_reason}).
          Scalping is not affected.
        </div>
      )}

      {ov && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Brokerage & Connectivity</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Stat
                  label="Brokerage"
                  value={
                    ov.connected ? (
                      <span>
                        {ov.broker} <Badge variant="sky">{ov.environment}</Badge>
                      </span>
                    ) : (
                      <Link href="/dashboard/options/brokerage" className="text-violet-300 underline">
                        Not connected — connect
                      </Link>
                    )
                  }
                />
                <Stat label="Account" value={ov.broker_account_number ?? "—"} hint={ov.account_type ?? undefined} />
                <Stat label="Brokerage status" value={ov.brokerage_status} />
                <Stat label="Market status" value={MARKET_LABEL[ov.market_status] ?? ov.market_status} />
                <Stat label="Data connection" value={ov.data_connection_status} />
                <Stat label="Active trading mode" value={ov.trading_mode.toUpperCase()} />
                <Stat
                  label="Balances as of"
                  value={ov.balances_as_of ? new Date(ov.balances_as_of).toLocaleString() : "—"}
                />
                <Stat label="Starting capital (config)" value={money(ov.starting_capital)} />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Account & Risk</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Stat label="Account equity" value={money(ov.account_equity)} />
                <Stat label="Cash balance" value={money(ov.cash_balance)} />
                <Stat label="Settled cash (est.)" value={money(ov.settled_cash_estimate)} />
                <Stat label="Options buying power" value={money(ov.derivative_buying_power)} />
                <Stat
                  label="Daily risk utilization"
                  value={`${money(ov.daily_risk_used)} / ${money(ov.daily_loss_limit)}`}
                />
                <Stat label="Max trades / day" value={ov.max_trades_per_day} />
                <Stat label="Open options positions" value={ov.open_positions ?? "—"} />
                <Stat label="Trades today" value={ov.trades_today ?? "—"} />
                <Stat label="Realized P&L today" value={money(ov.realized_pnl_today)} />
                <Stat label="Unrealized P&L" value={money(ov.unrealized_pnl)} />
                <Stat label="Commissions & fees" value={money(ov.fees_today)} />
                <Stat label="Win rate" value={ov.win_rate ?? "—"} />
                <Stat label="Profit factor" value={ov.profit_factor ?? "—"} />
                <Stat label="Max drawdown" value={ov.max_drawdown_pct ? `${ov.max_drawdown_pct}%` : "—"} />
              </div>
            </CardContent>
          </Card>

          <OptionsReadinessCard
            readiness={readiness}
            latestDigest={latestDigest}
            onGenerateDigest={() => void generateDigest()}
            digestBusy={digestBusy}
          />

          <ul className="list-disc space-y-1 pl-5 text-[11px] text-slate-400">
            {ov.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
