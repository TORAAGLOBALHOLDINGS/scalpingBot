"use client";

import {
  AlertTriangle,
  Award,
  BookOpen,
  CheckCircle2,
  Play,
  RefreshCw,
  Save,
  Scale,
  Sparkles,
  XCircle,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import type {
  AgentPerformanceReport,
  AgentPerformanceRow,
  AgentsCatalogResponse,
  AIAgent,
  JournalReviewResponse,
  StrategyComparisonReport,
  TradeJournalEntry,
  TradeJournalListResponse,
} from "@/lib/ai-agent-types";
import { ApiClientError, apiFetch } from "@/lib/api";
import { fmtDateTime } from "@/lib/utils";

function fmtMoney(val: string | number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || val === "") return "—";
  const num = Number(val);
  if (Number.isNaN(num)) return String(val);
  const sign = num < 0 ? "-" : "";
  return `${sign}$${Math.abs(num).toFixed(digits)}`;
}

function fmtPct(val: string | number | null | undefined, isRatio = false): string {
  if (val === null || val === undefined || val === "") return "—";
  const num = Number(val);
  if (Number.isNaN(num)) return String(val);
  return `${(isRatio ? num * 100 : num).toFixed(2)}%`;
}

export function TradeJournalAndReviewPanel({ isLight = false }: { isLight?: boolean }) {
  const [journal, setJournal] = useState<TradeJournalListResponse | null>(null);
  const [reviewAgents, setReviewAgents] = useState<AIAgent[]>([]);
  const [selectedReviewAgentId, setSelectedReviewAgentId] = useState<string>("");
  const [domainFilter, setDomainFilter] = useState<string>("");
  const [outcomeFilter, setOutcomeFilter] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [notesDraft, setNotesDraft] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [savingNotes, setSavingNotes] = useState<boolean>(false);
  const [reviewing, setReviewing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);

  const loadJournal = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      if (domainFilter) qs.set("domain", domainFilter);
      if (outcomeFilter) qs.set("outcome", outcomeFilter);
      qs.set("limit", "100");
      const [jRes, agRes] = await Promise.all([
        apiFetch<TradeJournalListResponse>(`/api/journal?${qs.toString()}`),
        apiFetch<AgentsCatalogResponse>("/api/ai/agents?agent_type=trade_review"),
      ]);
      setJournal(jRes);
      setReviewAgents(agRes.agents);
      if (agRes.agents.length > 0 && !selectedReviewAgentId) {
        setSelectedReviewAgentId(agRes.agents[0].id);
      }
      if (jRes.entries.length > 0) {
        const current =
          jRes.entries.find((e) => e.id === selectedId) ?? jRes.entries[0];
        setSelectedId(current.id);
        setNotesDraft(current.notes ?? "");
      } else {
        setSelectedId(null);
        setNotesDraft("");
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load trade journal.");
    } finally {
      setLoading(false);
    }
  }, [domainFilter, outcomeFilter, selectedId, selectedReviewAgentId]);

  useEffect(() => {
    void loadJournal();
  }, [loadJournal]);

  const selectedEntry: TradeJournalEntry | null =
    journal?.entries.find((e) => e.id === selectedId) ?? null;

  const handleSelectEntry = (entry: TradeJournalEntry) => {
    setSelectedId(entry.id);
    setNotesDraft(entry.notes ?? "");
    setStatusNotice(null);
  };

  const handleSaveNotes = async () => {
    if (!selectedEntry) return;
    setSavingNotes(true);
    setError(null);
    setStatusNotice(null);
    try {
      const updated = await apiFetch<TradeJournalEntry>(
        `/api/journal/${selectedEntry.id}`,
        {
          method: "PATCH",
          body: JSON.stringify({ notes: notesDraft }),
        },
      );
      setJournal((prev) =>
        prev
          ? {
              ...prev,
              entries: prev.entries.map((e) => (e.id === updated.id ? updated : e)),
            }
          : prev,
      );
      setStatusNotice("Journal notes saved.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save journal notes.");
    } finally {
      setSavingNotes(false);
    }
  };

  const handleGenerateReview = async () => {
    if (!selectedEntry) return;
    setReviewing(true);
    setError(null);
    setStatusNotice(null);
    try {
      const payload = selectedReviewAgentId ? { agent_id: selectedReviewAgentId } : {};
      const res = await apiFetch<JournalReviewResponse>(
        `/api/journal/${selectedEntry.id}/review`,
        {
          method: "POST",
          body: JSON.stringify(payload),
        },
      );
      setJournal((prev) =>
        prev
          ? {
              ...prev,
              reviewed_count: prev.entries.some(
                (e) => e.id === res.entry.id && e.review !== null,
              )
                ? prev.reviewed_count
                : prev.reviewed_count + 1,
              entries: prev.entries.map((e) => (e.id === res.entry.id ? res.entry : e)),
            }
          : prev,
      );
      setStatusNotice(
        `Advisory AI Trade Review completed via ${res.review.provider} (${res.review.model}).`,
      );
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to run post-trade AI review.",
      );
    } finally {
      setReviewing(false);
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
              <BookOpen className="h-5 w-5 text-sky-400" />
              <h2 className="text-lg font-bold">
                Automatic Trade Journal &amp; Advisory AI Coaching
              </h2>
              <Badge variant="sky">Advisory Read-Only</Badge>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Synchronizes completed Spot, Gold (XAU/USD), and Options trades with stored-data
              MFE/MAE, entry slippage (bps), linked AI proposals, and structured post-trade
              evaluations. AI reflections never modify live strategy parameters automatically.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              aria-label="Filter journal by domain"
              value={domainFilter}
              onChange={(e) => setDomainFilter(e.target.value)}
            >
              <option value="">All Domains</option>
              <option value="gold">Gold (XAU/USD)</option>
              <option value="spot">Spot / Equities</option>
              <option value="options">Options</option>
            </Select>
            <Select
              aria-label="Filter journal by outcome"
              value={outcomeFilter}
              onChange={(e) => setOutcomeFilter(e.target.value)}
            >
              <option value="">All Outcomes</option>
              <option value="win">Wins</option>
              <option value="loss">Losses</option>
              <option value="breakeven">Breakeven</option>
            </Select>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void loadJournal()}
              disabled={loading}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
              Sync Ledger
            </Button>
          </div>
        </div>

        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
            <div className="text-[11px] uppercase text-slate-400">Journaled Trades</div>
            <div className="mt-1 font-mono text-xl font-bold">
              {journal?.total_entries ?? 0}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
            <div className="text-[11px] uppercase text-slate-400">AI-Reviewed Trades</div>
            <div className="mt-1 font-mono text-xl font-bold text-sky-400">
              {journal?.reviewed_count ?? 0}
            </div>
          </div>
          <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
            <div className="text-[11px] uppercase text-slate-400">Realized Net P&amp;L</div>
            <div
              className={`mt-1 font-mono text-xl font-bold ${
                Number(journal?.net_pnl_quote ?? 0) >= 0
                  ? "text-emerald-400"
                  : "text-rose-400"
              }`}
            >
              {fmtMoney(journal?.net_pnl_quote ?? "0")}
            </div>
          </div>
        </div>
      </div>

      {error && <ErrorBanner message={error} />}
      {statusNotice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
          {statusNotice}
        </div>
      )}

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <div className={`rounded-xl border p-4 lg:col-span-5 ${cardBg}`}>
          <h3 className="mb-3 text-sm font-semibold">Synchronized Closed Trades</h3>
          {loading ? (
            <div className="py-8 text-center text-xs text-slate-400">
              Synchronizing trade ledgers...
            </div>
          ) : !journal || journal.entries.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-400">
              No completed trades recorded yet across Spot, Gold, or Options ledgers.
            </div>
          ) : (
            <div className="max-h-[540px] space-y-2 overflow-y-auto pr-1">
              {journal.entries.map((entry) => {
                const isSelected = entry.id === selectedId;
                const netNum = Number(entry.net_pnl);
                return (
                  <button
                    key={entry.id}
                    type="button"
                    onClick={() => handleSelectEntry(entry)}
                    className={`w-full rounded-lg border p-3 text-left transition ${
                      isSelected
                        ? "border-sky-500 bg-sky-500/10"
                        : "border-slate-800 bg-slate-950/40 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <Badge
                          variant={
                            entry.domain === "gold"
                              ? "amber"
                              : entry.domain === "options"
                                ? "sky"
                                : "neutral"
                          }
                        >
                          {entry.domain.toUpperCase()}
                        </Badge>
                        <span className="font-mono text-xs font-bold">{entry.symbol}</span>
                      </div>
                      <span
                        className={`font-mono text-xs font-bold ${
                          netNum >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtMoney(entry.net_pnl)} ({fmtPct(entry.return_pct)})
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                      <span>
                        {entry.strategy_code} · {entry.trading_mode.toUpperCase()}
                      </span>
                      <span>{fmtDateTime(entry.exit_time)}</span>
                    </div>
                    <div className="mt-1.5 flex items-center gap-1.5">
                      {entry.review ? (
                        <Badge variant="emerald">AI Reviewed</Badge>
                      ) : (
                        <Badge variant="neutral">Unreviewed</Badge>
                      )}
                      {entry.provider && (
                        <Badge variant="sky">
                          AI Entry: {entry.provider}
                        </Badge>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div className={`rounded-xl border p-5 lg:col-span-7 ${cardBg}`}>
          {!selectedEntry ? (
            <div className="py-12 text-center text-xs text-slate-400">
              Select a journal entry to inspect execution excursions, notes, and AI review.
            </div>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3">
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-base font-bold">
                      {selectedEntry.symbol}
                    </span>
                    <Badge
                      variant={
                        selectedEntry.outcome === "win"
                          ? "emerald"
                          : selectedEntry.outcome === "loss"
                            ? "rose"
                            : "neutral"
                      }
                    >
                      {selectedEntry.outcome.toUpperCase()}
                    </Badge>
                    <Badge variant="neutral">{selectedEntry.exit_reason}</Badge>
                  </div>
                  <div className="mt-1 text-xs text-slate-400">
                    Strategy: <span className="font-mono">{selectedEntry.strategy_code}</span> ·
                    Entry {fmtDateTime(selectedEntry.entry_time)} → Exit{" "}
                    {fmtDateTime(selectedEntry.exit_time)}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {reviewAgents.length > 0 && (
                    <Select
                      aria-label="Select review agent"
                      value={selectedReviewAgentId}
                      onChange={(e) => setSelectedReviewAgentId(e.target.value)}
                    >
                      {reviewAgents.map((ag) => (
                        <option key={ag.id} value={ag.id}>
                          {ag.name} ({ag.provider})
                        </option>
                      ))}
                    </Select>
                  )}
                  <Button
                    size="sm"
                    onClick={() => void handleGenerateReview()}
                    disabled={reviewing}
                  >
                    <Sparkles className="mr-1.5 h-3.5 w-3.5" />
                    {reviewing
                      ? "Evaluating Trade..."
                      : selectedEntry.review
                        ? "Re-Run AI Trade Review"
                        : "Generate AI Trade Review"}
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">Entry / Exit</div>
                  <div className="mt-0.5 font-mono text-xs">
                    {Number(selectedEntry.entry_price).toFixed(2)} →{" "}
                    {Number(selectedEntry.exit_price).toFixed(2)}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">
                    MFE (Max Favorable)
                  </div>
                  <div className="mt-0.5 font-mono text-xs text-emerald-400">
                    {selectedEntry.mfe_quote !== null
                      ? fmtMoney(selectedEntry.mfe_quote)
                      : "Unavailable"}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">
                    MAE (Max Adverse)
                  </div>
                  <div className="mt-0.5 font-mono text-xs text-rose-400">
                    {selectedEntry.mae_quote !== null
                      ? fmtMoney(selectedEntry.mae_quote)
                      : "Unavailable"}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-2.5">
                  <div className="text-[10px] uppercase text-slate-400">Entry Slippage</div>
                  <div className="mt-0.5 font-mono text-xs">
                    {selectedEntry.slippage_bps !== null
                      ? `${Number(selectedEntry.slippage_bps).toFixed(2)} bps`
                      : "N/A"}
                  </div>
                </div>
              </div>

              <div className="text-[11px] text-slate-400">
                Excursion Data Source:{" "}
                <span className="font-mono text-slate-300">
                  {selectedEntry.data_quality.excursion_source ?? "unknown"}
                </span>
                {selectedEntry.market_regime && (
                  <>
                    {" "}
                    · Entry Regime:{" "}
                    <span className="font-mono text-sky-400">
                      {selectedEntry.market_regime}
                    </span>
                  </>
                )}
              </div>

              {selectedEntry.entry_reasoning.length > 0 && (
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-3">
                  <div className="text-xs font-semibold text-slate-300">
                    Recorded Entry Reasoning
                  </div>
                  <ul className="mt-1.5 list-disc space-y-1 pl-4 text-xs text-slate-400">
                    {selectedEntry.entry_reasoning.map((r, idx) => (
                      <li key={idx}>{r}</li>
                    ))}
                  </ul>
                </div>
              )}

              {selectedEntry.review && (
                <div className="rounded-lg border border-sky-500/30 bg-sky-500/5 p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Sparkles className="h-4 w-4 text-sky-400" />
                      <span className="text-xs font-bold text-sky-300">
                        Post-Trade AI Review ({selectedEntry.review.provider} ·{" "}
                        {selectedEntry.review.model})
                      </span>
                    </div>
                    <Badge variant="amber">Advisory Only — No Auto-Mutation</Badge>
                  </div>

                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                    {[
                      ["Entry Valid", selectedEntry.review.entry_valid],
                      ["Strategy Followed", selectedEntry.review.strategy_followed],
                      ["Regime Accurate", selectedEntry.review.regime_accurate],
                      ["Stop Appropriate", selectedEntry.review.stop_appropriate],
                      ["Exit Appropriate", selectedEntry.review.exit_appropriate],
                      ["AI Added Value", selectedEntry.review.ai_value_added],
                    ].map(([label, ok]) => (
                      <div
                        key={String(label)}
                        className="flex items-center gap-1.5 rounded border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 text-xs"
                      >
                        {ok ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                        ) : (
                          <XCircle className="h-3.5 w-3.5 text-rose-400" />
                        )}
                        <span>{String(label)}</span>
                      </div>
                    ))}
                  </div>

                  <p className="text-xs leading-relaxed text-slate-200">
                    {selectedEntry.review.summary}
                  </p>

                  {selectedEntry.review.contributing_factors.length > 0 && (
                    <div>
                      <div className="text-[11px] font-semibold uppercase text-slate-400">
                        Contributing Factors
                      </div>
                      <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-300">
                        {selectedEntry.review.contributing_factors.map((f, i) => (
                          <li key={i}>{f}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {selectedEntry.review.observations.length > 0 && (
                    <div>
                      <div className="text-[11px] font-semibold uppercase text-sky-400">
                        Actionable Observations for Future Strategy Experiments
                      </div>
                      <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-slate-200">
                        {selectedEntry.review.observations.map((obs, i) => (
                          <li key={i}>{obs}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              <div className="space-y-2 pt-1">
                <label
                  htmlFor="journal-notes-textarea"
                  className="block text-xs font-semibold text-slate-300"
                >
                  Trader Notes &amp; Execution Reflections
                </label>
                <textarea
                  id="journal-notes-textarea"
                  rows={3}
                  value={notesDraft}
                  onChange={(e) => setNotesDraft(e.target.value)}
                  placeholder="Record session observations, psychological notes, or hypothesis ideas..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                />
                <div className="flex justify-end">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => void handleSaveNotes()}
                    disabled={savingNotes}
                  >
                    <Save className="mr-1.5 h-3.5 w-3.5" />
                    {savingNotes ? "Saving..." : "Save Notes"}
                  </Button>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function AIStrategyComparisonPanel({ isLight = false }: { isLight?: boolean }) {
  const [perf, setPerf] = useState<AgentPerformanceReport | null>(null);
  const [agents, setAgents] = useState<AIAgent[]>([]);
  const [selectedAgentIds, setSelectedAgentIds] = useState<string[]>([]);
  const [symbol, setSymbol] = useState<string>("XAU/USD");
  const [timeframe, setTimeframe] = useState<string>("5m");
  const [strategyCode, setStrategyCode] = useState<string>("gold_intraday");
  const [startingCapital, setStartingCapital] = useState<string>("10000");
  const [spreadBps, setSpreadBps] = useState<string>("2");
  const [slippageBps, setSlippageBps] = useState<string>("2");
  const [takeProfitPct, setTakeProfitPct] = useState<string>("0.60");
  const [stopLossPct, setStopLossPct] = useState<string>("0.35");
  const [maxBars, setMaxBars] = useState<string>("400");
  const [maxAiEvals, setMaxAiEvals] = useState<string>("8");
  const [comparison, setComparison] = useState<StrategyComparisonReport | null>(null);
  const [loadingPerf, setLoadingPerf] = useState<boolean>(true);
  const [runningCompare, setRunningCompare] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const loadPerformanceAndAgents = useCallback(async () => {
    setLoadingPerf(true);
    setError(null);
    try {
      const [pRes, agRes] = await Promise.all([
        apiFetch<AgentPerformanceReport>("/api/ai/performance"),
        apiFetch<AgentsCatalogResponse>("/api/ai/agents"),
      ]);
      setPerf(pRes);
      setAgents(
        agRes.agents.filter((a) => a.agent_type !== "options_trading" && a.agent_type !== "trade_review"),
      );
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to load AI performance analytics.",
      );
    } finally {
      setLoadingPerf(false);
    }
  }, []);

  useEffect(() => {
    void loadPerformanceAndAgents();
  }, [loadPerformanceAndAgents]);

  const toggleAgentSelection = (id: string) => {
    setSelectedAgentIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id].slice(0, 4),
    );
  };

  const handleRunComparison = async (e: React.FormEvent) => {
    e.preventDefault();
    setRunningCompare(true);
    setError(null);
    try {
      const res = await apiFetch<StrategyComparisonReport>("/api/ai/compare-strategies", {
        method: "POST",
        body: JSON.stringify({
          symbol,
          timeframe,
          strategy_code: strategyCode,
          starting_capital: startingCapital,
          assumed_spread_bps: spreadBps,
          slippage_bps: slippageBps,
          take_profit_pct: takeProfitPct,
          stop_loss_pct: stopLossPct,
          max_bars: Number(maxBars) || 400,
          agent_ids: selectedAgentIds,
          max_ai_evaluations: Number(maxAiEvals) || 8,
        }),
      });
      setComparison(res);
      void loadPerformanceAndAgents();
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to run AI vs. non-AI strategy comparison.",
      );
    } finally {
      setRunningCompare(false);
    }
  };

  const cardBg = isLight
    ? "border-slate-200 bg-white text-slate-900"
    : "border-slate-800 bg-slate-900/70 text-slate-100";

  const leaderboardRows: AgentPerformanceRow[] = perf
    ? [perf.non_ai_baseline, ...perf.agents]
    : [];

  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 p-4 text-xs text-amber-200">
        <div className="flex items-start gap-2.5">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <div>
            <div className="font-bold text-amber-300">
              Historical LLM Look-Ahead &amp; Net-of-AI-Cost Evaluation Policy
            </div>
            <p className="mt-1 leading-relaxed">
              All indicator vectors and market structure contexts are sliced strictly causally at
              each simulated bar close (bars &le; t, filled at bar t+1 open). However, pretrained
              foundation LLMs may retain implicit knowledge of historical dates prior to their
              training cutoff. Prioritize forward Paper Trading results and always evaluate{" "}
              <strong>Net P&amp;L After Both Trading Fees and AI API Spend</strong>.
            </p>
          </div>
        </div>
      </div>

      {error && <ErrorBanner message={error} />}

      {/* Live / Paper Agent vs Non-AI Performance Leaderboard */}
      <div className={`rounded-xl border p-5 ${cardBg}`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Award className="h-5 w-5 text-emerald-400" />
              <h2 className="text-base font-bold">
                Agent vs. Non-AI Performance &amp; API Cost Efficiency
              </h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              Realized Paper/Live attribution across all configured AI Agents and deterministic
              non-AI strategies, net of exchange fees and metered LLM API costs.
            </p>
          </div>
          {perf && (
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <Badge variant="neutral">
                Total AI Spend: {fmtMoney(perf.total_ai_spend_usd, 4)}
              </Badge>
              <Badge
                variant={
                  Number(perf.net_platform_pnl_after_ai_usd) >= 0 ? "emerald" : "rose"
                }
              >
                Net After AI Costs: {fmtMoney(perf.net_platform_pnl_after_ai_usd, 2)}
              </Badge>
            </div>
          )}
        </div>

        {loadingPerf ? (
          <div className="py-6 text-center text-xs text-slate-400">
            Loading agent performance attribution...
          </div>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Agent / Baseline</th>
                  <th className="py-2 pr-3">Provider · Model</th>
                  <th className="py-2 pr-3">Runs</th>
                  <th className="py-2 pr-3">Risk Appr.</th>
                  <th className="py-2 pr-3">Closed Trades</th>
                  <th className="py-2 pr-3">Win Rate</th>
                  <th className="py-2 pr-3">Trading Net P&amp;L</th>
                  <th className="py-2 pr-3">AI API Cost</th>
                  <th className="py-2">Net After AI Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {leaderboardRows.map((row) => {
                  const netAfter = Number(row.net_pnl_after_ai_costs_usd);
                  return (
                    <tr key={row.agent_id ?? "non_ai_baseline"}>
                      <td className="py-2.5 pr-3 font-semibold">{row.agent_name}</td>
                      <td className="py-2.5 pr-3 font-mono text-slate-400">
                        {row.provider}:{row.model}
                      </td>
                      <td className="py-2.5 pr-3 font-mono">{row.runs_count}</td>
                      <td className="py-2.5 pr-3 font-mono">
                        {fmtPct(row.risk_approval_rate, true)}
                      </td>
                      <td className="py-2.5 pr-3 font-mono">{row.closed_trades}</td>
                      <td className="py-2.5 pr-3 font-mono">
                        {fmtPct(row.win_rate, true)}
                      </td>
                      <td className="py-2.5 pr-3 font-mono">
                        {fmtMoney(row.net_trading_pnl_usd)}
                      </td>
                      <td className="py-2.5 pr-3 font-mono text-amber-300">
                        {fmtMoney(row.ai_api_cost_usd, 4)}
                      </td>
                      <td
                        className={`py-2.5 font-mono font-bold ${
                          netAfter >= 0 ? "text-emerald-400" : "text-rose-400"
                        }`}
                      >
                        {fmtMoney(row.net_pnl_after_ai_costs_usd)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Historical Multi-Variant AI vs Non-AI Backtest Comparator */}
      <div className={`rounded-xl border p-5 ${cardBg}`}>
        <div className="flex items-center gap-2">
          <Scale className="h-5 w-5 text-sky-400" />
          <h2 className="text-base font-bold">
            Historical Strategy Comparison: Without AI vs. AI Validation vs. Alternative Providers
          </h2>
        </div>

        <form onSubmit={(e) => void handleRunComparison(e)} className="mt-4 space-y-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-5">
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Instrument</label>
              <Select
                aria-label="Comparison symbol"
                value={symbol}
                onChange={(e) => {
                  const s = e.target.value;
                  setSymbol(s);
                  if (s === "XAU/USD") setStrategyCode("gold_intraday");
                  else if (s === "SPY") setStrategyCode("equity_session_momentum");
                  else setStrategyCode("ema_scalper");
                }}
              >
                <option value="XAU/USD">XAU/USD (Gold)</option>
                <option value="BTC/USD">BTC/USD</option>
                <option value="ETH/USD">ETH/USD</option>
                <option value="SPY">SPY</option>
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Timeframe</label>
              <Select
                aria-label="Comparison timeframe"
                value={timeframe}
                onChange={(e) => setTimeframe(e.target.value)}
              >
                <option value="1m">1m</option>
                <option value="5m">5m</option>
                <option value="15m">15m</option>
                <option value="1h">1h</option>
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Strategy</label>
              <Select
                aria-label="Comparison strategy"
                value={strategyCode}
                onChange={(e) => setStrategyCode(e.target.value)}
              >
                <option value="gold_intraday">gold_intraday</option>
                <option value="ema_scalper">ema_scalper</option>
                <option value="vwap_reversion">vwap_reversion</option>
                <option value="breakout_vol">breakout_vol</option>
                <option value="equity_session_momentum">equity_session_momentum</option>
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">
                Starting Capital ($)
              </label>
              <Input
                value={startingCapital}
                onChange={(e) => setStartingCapital(e.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Max Stored Bars</label>
              <Input value={maxBars} onChange={(e) => setMaxBars(e.target.value)} />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Spread (bps)</label>
              <Input value={spreadBps} onChange={(e) => setSpreadBps(e.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Slippage (bps)</label>
              <Input value={slippageBps} onChange={(e) => setSlippageBps(e.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Take Profit (%)</label>
              <Input
                value={takeProfitPct}
                onChange={(e) => setTakeProfitPct(e.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">Stop Loss (%)</label>
              <Input value={stopLossPct} onChange={(e) => setStopLossPct(e.target.value)} />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-slate-400">
                Max LLM Signal Evals
              </label>
              <Input value={maxAiEvals} onChange={(e) => setMaxAiEvals(e.target.value)} />
            </div>
          </div>

          {agents.length > 0 && (
            <div>
              <div className="mb-1.5 text-[11px] font-semibold text-slate-300">
                Optional: Include Configured LLM Agents (OpenAI vs. Gemini Model Variants)
              </div>
              <div className="flex flex-wrap gap-2">
                {agents.map((ag) => {
                  const checked = selectedAgentIds.includes(ag.id);
                  return (
                    <label
                      key={ag.id}
                      className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-xs ${
                        checked
                          ? "border-sky-500 bg-sky-500/15 text-sky-200"
                          : "border-slate-800 bg-slate-950/40 text-slate-400"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleAgentSelection(ag.id)}
                      />
                      <span>
                        {ag.name} ({ag.provider}:{ag.model})
                      </span>
                    </label>
                  );
                })}
              </div>
            </div>
          )}

          <div className="flex justify-end">
            <Button type="submit" disabled={runningCompare}>
              <Play className="mr-1.5 h-3.5 w-3.5" />
              {runningCompare
                ? "Running Multi-Variant Backtest..."
                : "Compare Without AI vs. AI Variants"}
            </Button>
          </div>
        </form>

        {comparison && (
          <div className="mt-5 space-y-4 border-t border-slate-800 pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div>
                Evaluated{" "}
                <span className="font-mono font-bold">
                  {comparison.candles_evaluated}
                </span>{" "}
                stored bars on <span className="font-mono">{comparison.symbol}</span> (
                {comparison.timeframe})
              </div>
              <Badge variant="emerald">
                Best Net After All Costs: {comparison.best_variant_by_net_after_costs}
              </Badge>
            </div>

            <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-[11px] text-amber-200">
              {comparison.historical_llm_lookahead_disclosure}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Variant</th>
                    <th className="py-2 pr-3">Trades</th>
                    <th className="py-2 pr-3">Win Rate</th>
                    <th className="py-2 pr-3">Profit Factor</th>
                    <th className="py-2 pr-3">Max DD</th>
                    <th className="py-2 pr-3">Sharpe / Sortino</th>
                    <th className="py-2 pr-3">Streaks (W/L)</th>
                    <th className="py-2 pr-3">Recovery</th>
                    <th className="py-2 pr-3">AI Cost</th>
                    <th className="py-2">Net After Trading + AI</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {comparison.variants.map((v) => {
                    const isBest =
                      v.variant_id === comparison.best_variant_by_net_after_costs;
                    const netAfter = Number(v.net_profit_after_trading_and_ai_costs_quote);
                    return (
                      <tr
                        key={v.variant_id}
                        className={isBest ? "bg-emerald-500/5" : undefined}
                      >
                        <td className="py-2.5 pr-3">
                          <div className="flex items-center gap-1.5 font-semibold">
                            <span>{v.label}</span>
                            {isBest && <Badge variant="emerald">Best</Badge>}
                          </div>
                          <div className="font-mono text-[10px] text-slate-400">
                            Gross +{fmtMoney(v.gross_profit_quote)} / -
                            {fmtMoney(v.gross_loss_quote)} · Fees{" "}
                            {fmtMoney(v.total_fees_quote)}
                          </div>
                        </td>
                        <td className="py-2.5 pr-3 font-mono">{v.trade_count}</td>
                        <td className="py-2.5 pr-3 font-mono">
                          {fmtPct(v.win_rate, true)}
                        </td>
                        <td className="py-2.5 pr-3 font-mono">
                          {v.profit_factor
                            ? Number(v.profit_factor).toFixed(2)
                            : "—"}
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-rose-300">
                          {fmtPct(v.max_drawdown_pct)}
                        </td>
                        <td className="py-2.5 pr-3 font-mono">
                          {v.sharpe_ratio !== null ? v.sharpe_ratio.toFixed(2) : "—"} /{" "}
                          {v.sortino_ratio !== null ? v.sortino_ratio.toFixed(2) : "—"}
                        </td>
                        <td className="py-2.5 pr-3 font-mono">
                          {v.max_consecutive_wins}W / {v.max_consecutive_losses}L
                        </td>
                        <td className="py-2.5 pr-3 font-mono">
                          {v.recovery_factor
                            ? Number(v.recovery_factor).toFixed(2)
                            : "—"}
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-amber-300">
                          {fmtMoney(v.ai_api_cost_usd, 4)}
                        </td>
                        <td
                          className={`py-2.5 font-mono font-bold ${
                            netAfter >= 0 ? "text-emerald-400" : "text-rose-400"
                          }`}
                        >
                          {fmtMoney(v.net_profit_after_trading_and_ai_costs_quote)} (
                          {fmtPct(v.net_return_after_ai_costs_pct)})
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
