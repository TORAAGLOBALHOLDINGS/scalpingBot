"use client";

import {
  Activity,
  Bot,
  Coins,
  KeyRound,
  OctagonAlert,
  Play,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import type {
  AICommandOverviewResponse,
  ScheduledSweepSummary,
} from "@/lib/ai-agent-types";
import { ApiClientError, apiFetch } from "@/lib/api";
import { fmtDateTime } from "@/lib/utils";

export function AICommandOverviewPanel({ isLight = false }: { isLight?: boolean }) {
  const [data, setData] = useState<AICommandOverviewResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [sweeping, setSweeping] = useState<boolean>(false);
  const [togglingKs, setTogglingKs] = useState<boolean>(false);
  const [sweepNotice, setSweepNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<AICommandOverviewResponse>("/api/ai/overview");
      setData(res);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to load AI Trading Command Overview.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  const handleRunSweep = async () => {
    setSweeping(true);
    setError(null);
    setSweepNotice(null);
    try {
      const res = await apiFetch<ScheduledSweepSummary>("/api/ai/agents/sweep", {
        method: "POST",
      });
      setSweepNotice(
        `Candle-deduplicated sweep complete: ${res.evaluated_agents} evaluated, ` +
          `${res.decisions_created} proposals, ${res.reviews_created} reviews, ` +
          `${res.skipped_deduplicated_or_cooldown} deduplicated/cooldown.`,
      );
      await loadOverview();
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to run scheduled AI agent sweep.",
      );
    } finally {
      setSweeping(false);
    }
  };

  const handleToggleScalpingKillSwitch = async () => {
    if (!data) return;
    setTogglingKs(true);
    setError(null);
    const action = data.kill_switches.scalping_trading_blocked ? "clear" : "activate";
    try {
      await apiFetch("/api/risk/kill-switch", {
        method: "POST",
        body: JSON.stringify({
          action,
          scope: "user",
          reason:
            action === "activate"
              ? "AI Command Overview emergency stop"
              : "Manual clear from AI Command Overview",
        }),
      });
      await loadOverview();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to toggle emergency stop.",
      );
    } finally {
      setTogglingKs(false);
    }
  };

  const cardBg = isLight
    ? "border-slate-200 bg-white text-slate-900"
    : "border-slate-800 bg-slate-900/70 text-slate-100";

  return (
    <div className="space-y-5">
      <div className={`rounded-xl border p-5 ${cardBg}`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Activity className="h-5 w-5 text-sky-400" />
              <h2 className="text-lg font-bold">
                AI Trading Command Center — Gold, Options &amp; Multi-Agent Overview
              </h2>
              {data && (
                <Badge
                  variant={
                    data.active_operating_mode === "live"
                      ? "rose"
                      : data.active_operating_mode === "paper"
                        ? "amber"
                        : "sky"
                  }
                >
                  Mode: {data.active_operating_mode.toUpperCase()}
                </Badge>
              )}
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Unified health, active agents, encrypted OpenAI/Gemini spend governance, Spot Gold
              (XAU/USD) regime, isolated Options watchlist, risk utilization, and emergency stop.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void loadOverview()}
              disabled={loading}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Refresh
            </Button>
            <Button
              size="sm"
              onClick={() => void handleRunSweep()}
              disabled={sweeping}
            >
              <Play className="mr-1.5 h-3.5 w-3.5" />
              {sweeping ? "Sweeping Agents..." : "Run Candle-Close Sweep"}
            </Button>
            {data && (
              <Button
                size="sm"
                variant={
                  data.kill_switches.scalping_trading_blocked ? "secondary" : "danger"
                }
                onClick={() => void handleToggleScalpingKillSwitch()}
                disabled={togglingKs}
              >
                <OctagonAlert className="mr-1.5 h-3.5 w-3.5" />
                {data.kill_switches.scalping_trading_blocked
                  ? "Clear Emergency Stop"
                  : "Emergency Stop"}
              </Button>
            )}
          </div>
        </div>

        {error && (
          <div className="mt-3">
            <ErrorBanner message={error} />
          </div>
        )}
        {sweepNotice && (
          <div className="mt-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2 text-xs text-emerald-300">
            {sweepNotice}
          </div>
        )}

        {loading && !data ? (
          <div className="py-8 text-center text-xs text-slate-400">
            Loading AI Trading Command Center...
          </div>
        ) : (
          data && (
            <div className="mt-4 space-y-5">
              {/* Top KPI Grid */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-6">
                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">Active AI Agents</div>
                  <div className="mt-1 font-mono text-lg font-bold">
                    {data.agents_summary.enabled} / {data.agents_summary.total}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {data.agents_summary.by_mode.paper} Paper ·{" "}
                    {data.agents_summary.by_mode.analysis_only} Analysis
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">
                    Spot Gold (XAU/USD)
                  </div>
                  <div className="mt-1 font-mono text-lg font-bold text-amber-300">
                    {data.gold_snapshot.spot_price
                      ? `$${Number(data.gold_snapshot.spot_price).toFixed(2)}`
                      : "Awaiting Feed"}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {data.gold_snapshot.market_regime} · {data.gold_snapshot.session}
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">Daily P&amp;L</div>
                  <div
                    className={`mt-1 font-mono text-lg font-bold ${
                      Number(data.portfolio_and_activity.daily_realized_pnl_usd) >= 0
                        ? "text-emerald-400"
                        : "text-rose-400"
                    }`}
                  >
                    ${Number(data.portfolio_and_activity.daily_realized_pnl_usd).toFixed(2)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    Risk Used: {data.portfolio_and_activity.daily_risk_utilization_pct}%
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">Open Positions</div>
                  <div className="mt-1 font-mono text-lg font-bold">
                    {data.portfolio_and_activity.open_spot_positions +
                      data.portfolio_and_activity.open_options_positions}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    {data.portfolio_and_activity.open_spot_positions} Spot/Gold ·{" "}
                    {data.portfolio_and_activity.open_options_positions} Options
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">
                    Trades &amp; Win Rate
                  </div>
                  <div className="mt-1 font-mono text-lg font-bold">
                    {data.portfolio_and_activity.total_journaled_trades} (
                    {(Number(data.portfolio_and_activity.win_rate) * 100).toFixed(1)}%)
                  </div>
                  <div className="text-[10px] text-slate-400">
                    Pending Approvals: {data.portfolio_and_activity.pending_approvals}
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
                  <div className="text-[10px] uppercase text-slate-400">
                    AI API Spend (Today)
                  </div>
                  <div className="mt-1 font-mono text-lg font-bold text-sky-400">
                    ${Number(data.ai_providers.spend_today_usd).toFixed(4)}
                  </div>
                  <div className="text-[10px] text-slate-400">
                    Cap ${data.ai_providers.daily_budget_usd} (
                    {data.ai_providers.daily_budget_utilization_pct}%)
                  </div>
                </div>
              </div>

              {/* Providers, Brokers, Options Watchlist & System Health */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3.5">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-1.5 text-xs font-semibold">
                      <KeyRound className="h-3.5 w-3.5 text-sky-400" />
                      <span>Connected AI Providers</span>
                    </div>
                    <Link
                      href="/dashboard/ai-providers"
                      className="text-[11px] text-sky-400 hover:underline"
                    >
                      Manage Vault
                    </Link>
                  </div>
                  {data.ai_providers.configured.length === 0 ? (
                    <p className="mt-2 text-xs text-slate-400">
                      No AI provider keys configured yet.
                    </p>
                  ) : (
                    <div className="mt-2 space-y-1.5">
                      {data.ai_providers.configured.map((p) => (
                        <div
                          key={p.provider}
                          className="flex items-center justify-between text-xs"
                        >
                          <span className="font-mono font-semibold uppercase">
                            {p.provider} (•••{p.key_hint})
                          </span>
                          <Badge variant="emerald">
                            {p.selected_model ?? p.status}
                          </Badge>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3.5">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-1.5 text-xs font-semibold">
                      <Coins className="h-3.5 w-3.5 text-amber-400" />
                      <span>Connected Brokers &amp; Options Watchlist</span>
                    </div>
                    <Link
                      href="/dashboard/options"
                      className="text-[11px] text-sky-400 hover:underline"
                    >
                      Options Desk
                    </Link>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {data.connected_brokers.length === 0 ? (
                      <span className="text-xs text-slate-400">
                        Paper Engines Active (No external broker linked)
                      </span>
                    ) : (
                      data.connected_brokers.map((b, idx) => (
                        <Badge key={idx} variant="sky">
                          {b.venue} ({b.environment})
                        </Badge>
                      ))
                    )}
                  </div>
                  <div className="mt-2.5 flex flex-wrap items-center gap-1 text-[11px] text-slate-400">
                    <span>Options Watchlist:</span>
                    {data.options_watchlist.map((sym) => (
                      <Badge key={sym} variant="neutral">
                        {sym}
                      </Badge>
                    ))}
                  </div>
                </div>

                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-semibold">
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                    <span>Safety Gates &amp; Scheduler Health</span>
                  </div>
                  <div className="mt-2 space-y-1 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="text-slate-400">Scalping Kill Switch</span>
                      <Badge
                        variant={
                          data.kill_switches.scalping_trading_blocked
                            ? "rose"
                            : "emerald"
                        }
                      >
                        {data.kill_switches.scalping_trading_blocked
                          ? "BLOCKED"
                          : "CLEAR"}
                      </Badge>
                    </div>
                    <div className="flex items-center justify-between">
                      <span className="text-slate-400">Options Kill Switch</span>
                      <Badge
                        variant={
                          data.kill_switches.options_trading_blocked
                            ? "rose"
                            : "emerald"
                        }
                      >
                        {data.kill_switches.options_trading_blocked
                          ? "BLOCKED"
                          : "CLEAR"}
                      </Badge>
                    </div>
                    <div className="flex items-center justify-between">
                      <span className="text-slate-400">Live Order Server Gates</span>
                      <Badge
                        variant={
                          data.server_gates.scalping_live_enabled ||
                          data.server_gates.options_live_enabled
                            ? "amber"
                            : "neutral"
                        }
                      >
                        Scalp: {String(data.server_gates.scalping_live_enabled)} · Opt:{" "}
                        {String(data.server_gates.options_live_enabled)}
                      </Badge>
                    </div>
                  </div>
                </div>
              </div>

              {/* Latest Structured AI Recommendations */}
              <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3.5">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-1.5 text-xs font-semibold">
                    <Bot className="h-3.5 w-3.5 text-sky-400" />
                    <span>Latest Structured AI Recommendations</span>
                  </div>
                  <Link
                    href="/dashboard/agents"
                    className="text-[11px] text-sky-400 hover:underline"
                  >
                    Open Approval Gateway →
                  </Link>
                </div>
                {data.latest_decisions.length === 0 ? (
                  <p className="mt-2 text-xs text-slate-400">
                    No AI recommendations generated yet. Configure an agent or run a
                    candle-close sweep.
                  </p>
                ) : (
                  <div className="mt-2 overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                        <tr>
                          <th className="py-1.5 pr-3">Domain</th>
                          <th className="py-1.5 pr-3">Instrument</th>
                          <th className="py-1.5 pr-3">Decision</th>
                          <th className="py-1.5 pr-3">Regime</th>
                          <th className="py-1.5 pr-3">Status</th>
                          <th className="py-1.5">Created</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/60">
                        {data.latest_decisions.map((d) => (
                          <tr key={d.id}>
                            <td className="py-1.5 pr-3 uppercase">{d.domain}</td>
                            <td className="py-1.5 pr-3 font-mono font-semibold">
                              {d.contract_identifier ?? d.symbol}
                            </td>
                            <td className="py-1.5 pr-3 font-mono">{d.decision}</td>
                            <td className="py-1.5 pr-3 text-slate-400">
                              {d.market_regime}
                            </td>
                            <td className="py-1.5 pr-3">
                              <Badge
                                variant={
                                  d.approval_status === "executed"
                                    ? "emerald"
                                    : d.approval_status === "pending"
                                      ? "amber"
                                      : d.approval_status === "risk_rejected"
                                        ? "rose"
                                        : "neutral"
                                }
                              >
                                {d.approval_status}
                              </Badge>
                            </td>
                            <td className="py-1.5 text-slate-400">
                              {fmtDateTime(d.created_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )
        )}
      </div>
    </div>
  );
}
