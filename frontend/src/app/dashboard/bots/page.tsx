"use client";

import {
  Bot as BotIcon,
  CheckCircle2,
  FlaskConical,
  Play,
  ShieldAlert,
  Square,
  XCircle,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { EquityCurveChart } from "@/components/equity-curve-chart";
import { ErrorBanner, HypotheticalBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import {
  FALLBACK_PHASE1_INSTRUMENTS,
  FALLBACK_STRATEGIES,
} from "@/lib/instruments-fallback";
import {
  LIVE_CONFIRMATION_PHRASE,
  type BacktestDetail,
  type BotDetail,
  type BotSummary,
  type CompatibleStrategyInfo,
  type ExchangeAccount,
  type InstrumentInfo,
  type PreflightReport,
} from "@/lib/types";
import { fmtDateTime, fmtPct, fmtSignedUsd, fmtUsd, pnlColorClass } from "@/lib/utils";

function backtestRangeForDays(days: number): { start: string; end: string } {
  const end = new Date();
  const start = new Date(end.getTime() - days * 24 * 60 * 60 * 1000);
  const toLocalInput = (d: Date) => d.toISOString().slice(0, 16);
  return { start: toLocalInput(start), end: toLocalInput(end) };
}

function defaultBacktestRange(): { start: string; end: string } {
  return backtestRangeForDays(7);
}

export default function BotsAndBacktestPage() {
  const [bots, setBots] = useState<BotSummary[]>([]);
  const [selectedBotId, setSelectedBotId] = useState<string>("");
  const [botDetail, setBotDetail] = useState<BotDetail | null>(null);
  const [accounts, setAccounts] = useState<ExchangeAccount[]>([]);
  const [instruments, setInstruments] = useState<InstrumentInfo[]>(FALLBACK_PHASE1_INSTRUMENTS);
  const [strategies, setStrategies] = useState<CompatibleStrategyInfo[]>(FALLBACK_STRATEGIES);
  const [preflight, setPreflight] = useState<PreflightReport | null>(null);
  const [backtests, setBacktests] = useState<BacktestDetail[]>([]);
  const [activeBacktest, setActiveBacktest] = useState<BacktestDetail | null>(null);

  // Bot form state
  const [name, setName] = useState("BTC Paper Scalper");
  const [symbol, setSymbol] = useState("BTC/USD");
  const [strategyCode, setStrategyCode] = useState("ema_scalper");
  const [mode, setMode] = useState<"paper" | "sandbox">("paper");
  const [exchangeAccountId, setExchangeAccountId] = useState("");
  const [candleInterval, setCandleInterval] = useState<"1m" | "5m">("1m");
  const [entryLiquidity, setEntryLiquidity] = useState<"maker" | "taker">("maker");
  const [capitalPct, setCapitalPct] = useState("5");
  const [maxPosQuote, setMaxPosQuote] = useState("1000");
  const [tpPct, setTpPct] = useState("0.60");
  const [slPct, setSlPct] = useState("0.35");
  const [dailyLossLimit, setDailyLossLimit] = useState("100");
  const [maxDrawdownPct, setMaxDrawdownPct] = useState("5");
  const [maxSpreadBps, setMaxSpreadBps] = useState("10");
  const [maxSlippageBps, setMaxSlippageBps] = useState("10");
  const [useAiFilter, setUseAiFilter] = useState(false);
  const [minAiConfidence, setMinAiConfidence] = useState("0.60");
  const [maxTradesPerDay, setMaxTradesPerDay] = useState("20");
  const [initialPaperUsd, setInitialPaperUsd] = useState("10000");

  // Live confirmation gate state
  const [confirmPhrase, setConfirmPhrase] = useState("");
  const [ackLossRisk, setAckLossRisk] = useState(false);

  // Backtest form state
  const initRange = defaultBacktestRange();
  const [btStart, setBtStart] = useState(initRange.start);
  const [btEnd, setBtEnd] = useState(initRange.end);
  const [btInitialEquity, setBtInitialEquity] = useState("10000");
  const [btMakerFee, setBtMakerFee] = useState("0.004");
  const [btTakerFee, setBtTakerFee] = useState("0.006");
  const [btSpreadBps, setBtSpreadBps] = useState("1");
  const [btSlippageBps, setBtSlippageBps] = useState("2");
  const [btUseAi, setBtUseAi] = useState(false);
  const [botsWorkspaceView, setBotsWorkspaceView] = useState<"all" | "bots" | "backtest">("all");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const hydrateFormFromBot = useCallback((detail: BotDetail) => {
    setName(detail.name);
    setSymbol(detail.symbol || "BTC/USD");
    setStrategyCode(detail.strategy_code || "ema_scalper");
    if (detail.mode === "paper" || detail.mode === "sandbox") {
      setMode(detail.mode);
    }
    setExchangeAccountId(detail.exchange_account_id ?? "");
    const cfg = detail.active_config;
    if (cfg) {
      setCandleInterval((cfg.candle_interval as "1m" | "5m") || "1m");
      const liq = cfg.strategy_params?.entry_liquidity;
      setEntryLiquidity(liq === "taker" ? "taker" : "maker");
      setCapitalPct(cfg.capital_per_trade_pct);
      setMaxPosQuote(cfg.max_position_quote);
      setTpPct(cfg.take_profit_pct);
      setSlPct(cfg.stop_loss_pct);
      setDailyLossLimit(cfg.max_daily_loss_quote);
      setMaxDrawdownPct(cfg.max_drawdown_pct);
      setMaxSpreadBps(cfg.max_spread_bps);
      setMaxSlippageBps(cfg.max_slippage_bps);
      setUseAiFilter(cfg.use_ai_filter);
      setMinAiConfidence(cfg.min_ai_confidence);
      setMaxTradesPerDay(String(cfg.max_trades_per_day));
    }
  }, []);

  const loadAll = useCallback(
    async (targetId?: string) => {
      setError(null);
      try {
        const [botList, btList] = await Promise.all([
          apiFetch<BotSummary[]>("/api/bots"),
          apiFetch<BacktestDetail[]>("/api/backtests?limit=10").catch(() => []),
        ]);
        setBots(botList);
        setBacktests(btList);
        if (btList.length > 0 && !activeBacktest) {
          setActiveBacktest(btList[0]);
        }

        const [accts, instRows, stratRows] = await Promise.all([
          apiFetch<ExchangeAccount[]>("/api/exchanges").catch(() => []),
          apiFetch<InstrumentInfo[]>("/api/instruments").catch(() => FALLBACK_PHASE1_INSTRUMENTS),
          apiFetch<CompatibleStrategyInfo[]>("/api/instruments/strategies").catch(
            () => FALLBACK_STRATEGIES
          ),
        ]);
        setAccounts(accts);
        if (instRows.length > 0) setInstruments(instRows);
        if (stratRows.length > 0) setStrategies(stratRows);

        const urlSym =
          typeof window !== "undefined"
            ? new URLSearchParams(window.location.search).get("symbol")
            : null;
        if (urlSym && !targetId && !selectedBotId) {
          setSymbol(urlSym.toUpperCase());
          setName(`${urlSym.toUpperCase()} Paper Scalper`);
        }

        const idToLoad = urlSym && !targetId ? "" : targetId || selectedBotId || botList[0]?.id || "";
        if (idToLoad) {
          setSelectedBotId(idToLoad);
          const detail = await apiFetch<BotDetail>(`/api/bots/${idToLoad}`);
          setBotDetail(detail);
          hydrateFormFromBot(detail);
        }
      } catch (err) {
        setError(err instanceof ApiClientError ? err.message : "Failed to load bot configuration.");
      }
    },
    [selectedBotId, activeBacktest, hydrateFormFromBot]
  );

  useEffect(() => {
    void loadAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSelectBot = async (id: string) => {
    setSelectedBotId(id);
    setPreflight(null);
    setStatusMsg(null);
    if (!id) {
      setBotDetail(null);
      return;
    }
    try {
      const detail = await apiFetch<BotDetail>(`/api/bots/${id}`);
      setBotDetail(detail);
      hydrateFormFromBot(detail);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load bot detail.");
    }
  };

  const buildConfigPayload = () => ({
    name,
    mode,
    exchange_account_id: exchangeAccountId || null,
    candle_interval: candleInterval,
    strategy_params: { entry_liquidity: entryLiquidity },
    capital_per_trade_pct: capitalPct,
    max_position_quote: maxPosQuote,
    take_profit_pct: tpPct,
    stop_loss_pct: slPct,
    max_daily_loss_quote: dailyLossLimit,
    max_drawdown_pct: maxDrawdownPct,
    max_spread_bps: maxSpreadBps,
    max_slippage_bps: maxSlippageBps,
    use_ai_filter: useAiFilter,
    min_ai_confidence: minAiConfidence,
    max_trades_per_day: Number(maxTradesPerDay),
  });

  const handleCreateBot = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const activeInst =
        instruments.find((i) => i.symbol === symbol) ?? FALLBACK_PHASE1_INSTRUMENTS[0];
      const created = await apiFetch<BotDetail>("/api/bots", {
        method: "POST",
        body: JSON.stringify({
          exchange: activeInst.exchange,
          symbol: activeInst.symbol,
          strategy_code: strategyCode,
          ...buildConfigPayload(),
        }),
      });
      setStatusMsg(`Created bot "${created.name}" (config v${created.active_config_version ?? 1}).`);
      await loadAll(created.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to create bot.");
    } finally {
      setBusy(false);
    }
  };

  const handleUpdateBot = async () => {
    if (!botDetail) return;
    setError(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const payload = buildConfigPayload();
      const patchBody =
        botDetail.mode === "live"
          ? { ...payload, mode: undefined }
          : payload;
      const updated = await apiFetch<BotDetail>(`/api/bots/${botDetail.id}`, {
        method: "PATCH",
        body: JSON.stringify(patchBody),
      });
      setBotDetail(updated);
      setStatusMsg(
        `Saved immutable BotConfig v${updated.active_config_version ?? 1} for "${updated.name}".`
      );
      await loadAll(updated.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to update bot config.");
    } finally {
      setBusy(false);
    }
  };

  const handleStartStop = async (action: "start" | "stop") => {
    if (!botDetail) return;
    setError(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const body =
        action === "start"
          ? { initial_quote_balance: initialPaperUsd }
          : { end_paper_session: false };
      const updated = await apiFetch<BotDetail>(`/api/bots/${botDetail.id}/${action}`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      setBotDetail(updated);
      setStatusMsg(`Bot "${updated.name}" is now ${updated.status}.`);
      await loadAll(updated.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : `Failed to ${action} bot.`);
    } finally {
      setBusy(false);
    }
  };

  const handleRunPreflight = async (targetMode: "sandbox" | "live") => {
    if (!botDetail) return;
    setError(null);
    setBusy(true);
    try {
      const report = await apiFetch<PreflightReport>(`/api/bots/${botDetail.id}/preflight`, {
        method: "POST",
        body: JSON.stringify({ target_mode: targetMode }),
      });
      setPreflight(report);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Preflight check failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleConfirmLive = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!botDetail) return;
    setError(null);
    if (confirmPhrase.trim() !== LIVE_CONFIRMATION_PHRASE || !ackLossRisk) {
      setError(
        `Type the exact phrase "${LIVE_CONFIRMATION_PHRASE}" and acknowledge loss risk before confirming live execution.`
      );
      return;
    }
    setBusy(true);
    try {
      const updated = await apiFetch<BotDetail>(`/api/bots/${botDetail.id}/confirm-live`, {
        method: "POST",
        body: JSON.stringify({
          confirmation_phrase: confirmPhrase.trim(),
          acknowledge_loss_risk: ackLossRisk,
          promote_to_live: true,
        }),
      });
      setBotDetail(updated);
      setConfirmPhrase("");
      setAckLossRisk(false);
      setStatusMsg(`Live trading confirmed for "${updated.name}". Start the bot when ready.`);
      await loadAll(updated.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Live confirmation rejected.");
    } finally {
      setBusy(false);
    }
  };

  const handleRunBacktest = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const activeInst =
        instruments.find((i) => i.symbol === symbol) ?? FALLBACK_PHASE1_INSTRUMENTS[0];
      let run = await apiFetch<BacktestDetail>("/api/backtests", {
        method: "POST",
        body: JSON.stringify({
          exchange: activeInst.exchange,
          symbol: activeInst.symbol,
          candle_interval: candleInterval,
          strategy_code: strategyCode,
          strategy_params: { entry_liquidity: entryLiquidity },
          data_start: new Date(btStart).toISOString(),
          data_end: new Date(btEnd).toISOString(),
          initial_equity: btInitialEquity,
          maker_fee_rate: btMakerFee,
          taker_fee_rate: btTakerFee,
          assumed_spread_bps: btSpreadBps,
          slippage_bps: btSlippageBps,
          capital_per_trade_pct: capitalPct,
          max_position_quote: maxPosQuote,
          take_profit_pct: tpPct,
          stop_loss_pct: slPct,
          max_daily_loss_quote: dailyLossLimit,
          max_drawdown_pct: maxDrawdownPct,
          max_spread_bps: maxSpreadBps,
          max_slippage_bps: maxSlippageBps,
          min_ai_confidence: minAiConfidence,
          use_ai_filter: btUseAi,
          max_trades_per_day: Number(maxTradesPerDay),
        }),
      });
      for (
        let poll = 0;
        (run.status === "pending" || run.status === "running") && poll < 360;
        poll += 1
      ) {
        await new Promise((resolve) => setTimeout(resolve, 1000));
        run = await apiFetch<BacktestDetail>(`/api/backtests/${run.id}`);
      }
      if (run.status === "failed") {
        throw new Error(run.error || "Backtest worker job failed.");
      }
      setActiveBacktest(run);
      setBacktests((prev) => [run, ...prev.filter((item) => item.id !== run.id)]);
      setStatusMsg("Completed chronological net-after-cost backtest (HYPOTHETICAL).");
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Backtest execution failed."
      );
    } finally {
      setBusy(false);
    }
  };

  const isRunning = botDetail?.status === "running" || botDetail?.status === "starting";
  const phraseMatches = confirmPhrase.trim() === LIVE_CONFIRMATION_PHRASE && ackLossRisk;
  const activeInstrument =
    instruments.find((i) => i.symbol === (botDetail?.symbol ?? symbol)) ??
    FALLBACK_PHASE1_INSTRUMENTS[0];
  const compatibleStrategies = strategies.filter((s) =>
    s.supported_instrument_types.includes(activeInstrument.instrument_type)
  );

  const activeVenue = activeInstrument.exchange;
  const venueDisplay =
    activeVenue === "mt5" ? "MT5" : activeVenue === "alpaca" ? "Alpaca" : "Coinbase";
  const venueAccounts = accounts.filter(
    (a) => a.status === "active" && (!a.exchange || a.exchange === activeVenue)
  );

  // Live round-trip cost & minimum viable TP% calculator (min_edge_multiple = 1.5x)
  const selectedAccount = accounts.find((a) => a.id === exchangeAccountId) ?? null;
  const activeFeeTier = selectedAccount?.fee_tier ?? preflight?.fee_tier ?? null;
  const estMakerRate = activeFeeTier
    ? Number(activeFeeTier.maker_rate)
    : activeVenue === "mt5"
      ? 0.00005
      : mode === "paper"
        ? Number(btMakerFee || 0.004)
        : 0.006;
  const estTakerRate = activeFeeTier
    ? Number(activeFeeTier.taker_rate)
    : activeVenue === "mt5"
      ? 0.00005
      : mode === "paper"
        ? Number(btTakerFee || 0.006)
        : 0.012;
  const estTierLabel = activeFeeTier?.tier_name
    ? `${activeFeeTier.tier_name} (${(estMakerRate * 100).toFixed(2)}% / ${(estTakerRate * 100).toFixed(2)}%)`
    : mode === "paper"
      ? `Paper / Backtest Assumption (${(estMakerRate * 100).toFixed(2)}% / ${(estTakerRate * 100).toFixed(2)}%)`
      : "Coinbase Retail Entry Tier (0.60% / 1.20%)";
  const entryRatePct = (entryLiquidity === "maker" ? estMakerRate : estTakerRate) * 100;
  const exitRatePct = estTakerRate * 100;
  const frictionPct = 0.03; // 1 bps spread + 2 bps exit slippage
  const roundTripCostPct = entryRatePct + exitRatePct + frictionPct;
  const minViableTpPct = roundTripCostPct * 1.5;
  const currentTpNum = Number(tpPct) || 0;
  const isTpViable = currentTpNum >= minViableTpPct - 1e-6;

  const applyViableTargetPreset = () => {
    const recommendedTp = Math.max(0.3, Math.ceil((minViableTpPct + 0.05) * 20) / 20);
    const recommendedSl = Math.max(0.2, Math.round(recommendedTp * 0.58 * 20) / 20);
    if (recommendedTp >= 1.0) {
      setCandleInterval("5m");
    }
    setTpPct(recommendedTp.toFixed(2));
    setSlPct(recommendedSl.toFixed(2));
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">
            Bot Configuration, Live Preflight &amp; Backtest Lab
          </h1>
          <p className="text-xs text-slate-400">
            Configure immutable risk-bounded multi-instrument scalping bots, run 8-check live
            preflights, and evaluate chronological net-after-cost historical backtests.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Bots and Backtest views"
          className="inline-flex flex-wrap gap-1 rounded-lg border border-border bg-surface p-1"
        >
          {[
            { id: "all" as const, label: "All Views" },
            { id: "bots" as const, label: "Bot Desk & Live Gate" },
            { id: "backtest" as const, label: "Historical Backtest Lab" },
          ].map((tab) => {
            const active = botsWorkspaceView === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setBotsWorkspaceView(tab.id)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                  active
                    ? "border border-sky-500/40 bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:bg-elevated hover:text-slate-100"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </div>
      </div>

      <HypotheticalBanner mode={botDetail?.mode ?? mode} />
      <ErrorBanner message={error} />
      {statusMsg && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-200">
          {statusMsg}
        </div>
      )}

      {(botsWorkspaceView === "all" || botsWorkspaceView === "bots") && (
      <>
      {/* Bot Selector & Lifecycle Bar */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <BotIcon className="h-4 w-4 text-sky-400" />
            Active Bot Selector &amp; Execution Lifecycle
          </CardTitle>
          {botDetail && (
            <div className="flex items-center gap-2">
              <Badge variant={botDetail.hypothetical ? "amber" : "rose"}>
                {botDetail.mode} {botDetail.hypothetical ? "(Hypothetical)" : "(Live)"}
              </Badge>
              <Badge variant={isRunning ? "emerald" : "neutral"}>{botDetail.status}</Badge>
            </div>
          )}
        </CardHeader>
        <CardContent className="flex flex-wrap items-end gap-4">
          <div className="min-w-[240px] flex-1 space-y-1.5">
            <label htmlFor="bot-select" className="text-xs font-medium text-slate-300">
              Select Existing Bot (or create new below)
            </label>
            <Select
              id="bot-select"
              value={selectedBotId}
              onChange={(e) => void handleSelectBot(e.target.value)}
            >
              <option value="">— Create New Bot —</option>
              {bots.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.symbol} · {b.exchange} · {b.mode.toUpperCase()} · {b.status})
                </option>
              ))}
            </Select>
            {botDetail && (
              <div
                data-testid="bot-identity-strip"
                className="flex flex-wrap items-center gap-2 pt-1 font-mono text-[11px] text-slate-400"
              >
                <Badge variant="sky">{botDetail.symbol}</Badge>
                <span>Venue: {botDetail.exchange.toUpperCase()}</span>
                <span>·</span>
                <span>
                  Account:{" "}
                  {botDetail.exchange_account_label ??
                    (botDetail.exchange_account_id ? "Linked Key" : "Simulated Paper Wallet")}
                </span>
                <span>·</span>
                <span>Strategy: {botDetail.strategy_code}</span>
              </div>
            )}
          </div>

          {botDetail && botDetail.mode !== "live" && (
            <div className="w-44 space-y-1.5">
              <label htmlFor="paper-usd" className="text-xs font-medium text-slate-300">
                Paper Starting USD
              </label>
              <Input
                id="paper-usd"
                type="number"
                min="100"
                step="100"
                value={initialPaperUsd}
                onChange={(e) => setInitialPaperUsd(e.target.value)}
                className="font-mono"
              />
            </div>
          )}

          {botDetail && (
            <div className="flex items-center gap-2">
              {isRunning ? (
                <Button
                  variant="dangerSolid"
                  disabled={busy}
                  onClick={() => void handleStartStop("stop")}
                >
                  <Square className="h-3.5 w-3.5" />
                  Stop Bot
                </Button>
              ) : (
                <Button
                  variant="emerald"
                  disabled={busy}
                  onClick={() => void handleStartStop("start")}
                >
                  <Play className="h-3.5 w-3.5" />
                  Start Bot ({botDetail.mode})
                </Button>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Strategy, Risk & AI Parameters Form */}
      <Card>
        <CardHeader>
          <CardTitle>
            Strategy, Cost &amp; Risk Engine Parameters ({botDetail?.symbol ?? symbol} ·{" "}
            {botDetail?.strategy_code ?? strategyCode})
          </CardTitle>
          {botDetail && (
            <span className="font-mono text-xs text-slate-400">
              Config v{botDetail.active_config_version ?? 1}
            </span>
          )}
        </CardHeader>
        <CardContent>
          <form onSubmit={handleCreateBot} className="space-y-5">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1.5">
                <label htmlFor="bot-instrument" className="text-xs font-medium text-slate-300">
                  Instrument
                </label>
                <Select
                  id="bot-instrument"
                  data-testid="bot-instrument-select"
                  value={symbol}
                  disabled={Boolean(botDetail)}
                  onChange={(e) => {
                    const nextSym = e.target.value;
                    setSymbol(nextSym);
                    const nextInst = instruments.find((i) => i.symbol === nextSym);
                    if (
                      nextInst &&
                      !nextInst.compatible_strategies.includes(strategyCode) &&
                      nextInst.compatible_strategies[0]
                    ) {
                      setStrategyCode(
                        nextInst.compatible_strategies.includes("smc_pro_v3")
                          ? "smc_pro_v3"
                          : nextInst.compatible_strategies[0]
                      );
                    }
                    if (nextInst?.exchange === "mt5") {
                      setName("Gold SMC Pro v3.3 MT5 Bot");
                      setCandleInterval("5m");
                      setEntryLiquidity("taker");
                      setCapitalPct("45");
                      setMaxPosQuote("10000");
                      setMaxSpreadBps("25");
                      setBtInitialEquity("500");
                      setBtMakerFee("0.00005");
                      setBtTakerFee("0.00005");
                      setBtSpreadBps("0.5");
                      setBtSlippageBps("0.8");
                      const mt5Acct = accounts.find(
                        (a) => a.status === "active" && a.exchange === "mt5"
                      );
                      if (mt5Acct) {
                        setExchangeAccountId(mt5Acct.id);
                        setMode("sandbox");
                      }
                    }
                  }}
                >
                  {instruments.map((inst) => (
                    <option key={inst.instrument_id} value={inst.symbol}>
                      {inst.symbol} ({inst.exchange} · {inst.instrument_type}
                      {inst.live_trading_approved ? " · Live Ready" : " · Paper/Sandbox"})
                    </option>
                  ))}
                </Select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="bot-strategy" className="text-xs font-medium text-slate-300">
                  Compatible Strategy
                </label>
                <Select
                  id="bot-strategy"
                  data-testid="bot-strategy-select"
                  value={strategyCode}
                  disabled={Boolean(botDetail)}
                  onChange={(e) => {
                    const nextCode = e.target.value;
                    setStrategyCode(nextCode);
                    if (!botDetail && nextCode === "gold_velocity_scalper") {
                      setName("Gold Velocity Scalper MT5");
                      setCandleInterval("1m");
                      setEntryLiquidity("taker");
                      setTpPct("0.35");
                      setSlPct("0.15");
                    } else if (!botDetail && nextCode === "smc_pro_v3") {
                      setName("Gold SMC Pro v3.3 MT5 Bot");
                      setCandleInterval("5m");
                      setEntryLiquidity("taker");
                    }
                  }}
                >
                  {(compatibleStrategies.length > 0 ? compatibleStrategies : strategies).map(
                    (st) => (
                      <option key={st.code} value={st.code}>
                        {st.name} ({st.code})
                      </option>
                    )
                  )}
                </Select>
              </div>
              <div className="space-y-1.5">
                <label htmlFor="bot-name" className="text-xs font-medium text-slate-300">
                  Bot Name
                </label>
                <Input
                  id="bot-name"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="bot-mode" className="text-xs font-medium text-slate-300">
                  Initial Rollout Stage
                </label>
                <Select
                  id="bot-mode"
                  value={mode}
                  onChange={(e) => setMode(e.target.value as "paper" | "sandbox")}
                  disabled={botDetail?.mode === "live"}
                >
                  <option value="paper">Paper Simulation (L2 Book Walk)</option>
                  <option value="sandbox">
                    {activeVenue === "mt5"
                      ? "Connected MT5 Account (Demo / Sandbox Execution)"
                      : `${venueDisplay} Sandbox (Order Preview)`}
                  </option>
                </Select>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="bot-account" className="text-xs font-medium text-slate-300">
                  Connected {venueDisplay} Account
                </label>
                <Select
                  id="bot-account"
                  value={exchangeAccountId}
                  onChange={(e) => setExchangeAccountId(e.target.value)}
                >
                  <option value="">None (Paper Only)</option>
                  {venueAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label} ({a.environment} · {a.key_hint ?? "key"})
                    </option>
                  ))}
                </Select>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1.5">
                  <label htmlFor="bot-interval" className="text-xs font-medium text-slate-300">
                    Candle
                  </label>
                  <Select
                    id="bot-interval"
                    value={candleInterval}
                    onChange={(e) => setCandleInterval(e.target.value as "1m" | "5m")}
                  >
                    <option value="1m">1m</option>
                    <option value="5m">5m</option>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <label htmlFor="bot-liquidity" className="text-xs font-medium text-slate-300">
                    Entry Order
                  </label>
                  <Select
                    id="bot-liquidity"
                    value={entryLiquidity}
                    onChange={(e) => setEntryLiquidity(e.target.value as "maker" | "taker")}
                  >
                    <option value="maker">Post-Only Maker</option>
                    <option value="taker">Market Taker</option>
                  </Select>
                </div>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="cap-pct" className="text-xs font-medium text-slate-300">
                  Capital Allocation / Trade (%)
                </label>
                <Input
                  id="cap-pct"
                  type="number"
                  step="0.5"
                  min="0.5"
                  max="100"
                  value={capitalPct}
                  onChange={(e) => setCapitalPct(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="max-pos" className="text-xs font-medium text-slate-300">
                  Max Position Size (USD)
                </label>
                <Input
                  id="max-pos"
                  type="number"
                  step="10"
                  min="10"
                  value={maxPosQuote}
                  onChange={(e) => setMaxPosQuote(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="tp-pct" className="text-xs font-medium text-slate-300">
                  Take Profit (%)
                </label>
                <Input
                  id="tp-pct"
                  type="number"
                  step="0.05"
                  min="0.05"
                  value={tpPct}
                  onChange={(e) => setTpPct(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="sl-pct" className="text-xs font-medium text-slate-300">
                  Stop Loss (%)
                </label>
                <Input
                  id="sl-pct"
                  type="number"
                  step="0.05"
                  min="0.05"
                  value={slPct}
                  onChange={(e) => setSlPct(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="daily-loss" className="text-xs font-medium text-slate-300">
                  Daily Loss Limit (USD)
                </label>
                <Input
                  id="daily-loss"
                  type="number"
                  step="5"
                  min="5"
                  value={dailyLossLimit}
                  onChange={(e) => setDailyLossLimit(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="max-dd" className="text-xs font-medium text-slate-300">
                  Max Drawdown (%)
                </label>
                <Input
                  id="max-dd"
                  type="number"
                  step="0.5"
                  min="0.5"
                  max="100"
                  value={maxDrawdownPct}
                  onChange={(e) => setMaxDrawdownPct(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="space-y-1.5">
                <label htmlFor="max-spread" className="text-xs font-medium text-slate-300">
                  Max Spread / Slippage (bps)
                </label>
                <div className="grid grid-cols-2 gap-2">
                  <Input
                    id="max-spread"
                    type="number"
                    step="0.5"
                    min="0"
                    value={maxSpreadBps}
                    onChange={(e) => setMaxSpreadBps(e.target.value)}
                    className="font-mono"
                    aria-label="Max spread bps"
                  />
                  <Input
                    type="number"
                    step="0.5"
                    min="0"
                    value={maxSlippageBps}
                    onChange={(e) => setMaxSlippageBps(e.target.value)}
                    className="font-mono"
                    aria-label="Max slippage bps"
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="max-trades" className="text-xs font-medium text-slate-300">
                  Max Trades / Day
                </label>
                <Input
                  id="max-trades"
                  type="number"
                  min="1"
                  max="1000"
                  value={maxTradesPerDay}
                  onChange={(e) => setMaxTradesPerDay(e.target.value)}
                  className="font-mono"
                />
              </div>
            </div>

            <div
              data-testid="fee-viability-banner"
              className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3.5 text-xs ${
                isTpViable
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-200"
              }`}
            >
              <div className="space-y-1">
                <div className="font-semibold">
                  Fee-Tier Cost Viability ({estTierLabel})
                </div>
                <div className="font-mono text-[11px] opacity-90">
                  Est. Round-Trip Cost: <strong>{roundTripCostPct.toFixed(2)}%</strong> · Min Viable
                  TP (1.5x): <strong>{minViableTpPct.toFixed(2)}%</strong> · Configured TP:{" "}
                  <strong>{currentTpNum.toFixed(2)}%</strong>{" "}
                  {isTpViable
                    ? "— Viable net-positive edge target."
                    : "— Below 1.5x round-trip cost; strategy cost gate & preflight will block entries."}
                </div>
              </div>
              {!isTpViable && (
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid="apply-viable-tp-btn"
                  onClick={applyViableTargetPreset}
                >
                  Apply Viable Target ({Math.max(0.3, Math.ceil((minViableTpPct + 0.05) * 20) / 20).toFixed(2)}% TP)
                </Button>
              )}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border bg-elevated/50 p-3.5">
              <label className="flex items-center gap-2.5 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={useAiFilter}
                  onChange={(e) => setUseAiFilter(e.target.checked)}
                  className="rounded border-slate-600"
                />
                <span>
                  Enable Calibrated AI Probability Filter (decision-support veto below threshold)
                </span>
              </label>

              <div className="flex items-center gap-2">
                <label htmlFor="ai-thresh" className="text-xs text-slate-400">
                  Min AI Confidence (0–1):
                </label>
                <Input
                  id="ai-thresh"
                  type="number"
                  step="0.01"
                  min="0"
                  max="1"
                  value={minAiConfidence}
                  onChange={(e) => setMinAiConfidence(e.target.value)}
                  className="w-24 font-mono"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              {botDetail ? (
                <>
                  <Button
                    type="button"
                    disabled={busy || isRunning}
                    onClick={() => void handleUpdateBot()}
                  >
                    Save New Config Version
                  </Button>
                  <Button type="submit" variant="secondary" disabled={busy}>
                    Save as New Bot
                  </Button>
                  {isRunning && (
                    <span className="text-xs text-amber-300">
                      Stop the running bot before modifying its configuration.
                    </span>
                  )}
                </>
              ) : (
                <Button type="submit" disabled={busy}>
                  Create Paper / Sandbox Bot
                </Button>
              )}
            </div>
          </form>
        </CardContent>
      </Card>

      {/* Triple-Gated Live Trading Preflight & Explicit Confirmation */}
      {botDetail && (
        <Card className="border-rose-500/30">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 text-rose-400" />
              Exchange Sandbox &amp; Triple-Gated Live Trading Readiness
            </CardTitle>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={busy}
                onClick={() => void handleRunPreflight("sandbox")}
              >
                Run Sandbox Preflight
              </Button>
              <Button
                size="sm"
                variant="danger"
                disabled={busy}
                onClick={() => void handleRunPreflight("live")}
              >
                Run 8-Check Live Preflight
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            <p className="text-slate-400">
              Live trading is <strong>disabled by default</strong> (`SCALPER_LIVE_TRADING_ENABLED=false`)
              and requires: (1) operator environment flag enabled, (2) all 8 automated exchange,
              permission (`can_transfer == false`), fee-tier, and risk preflight checks passing, and
              (3) explicit risk confirmation below.
            </p>

            {preflight && (
              <div className="space-y-3 rounded-lg border border-border bg-elevated/60 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold text-slate-200">
                    Preflight Target: {preflight.target_mode.toUpperCase()}
                  </div>
                  <Badge variant={preflight.ready ? "emerald" : "rose"}>
                    {preflight.ready ? "ALL CHECKS PASSED" : "PREFLIGHT BLOCKED"}
                  </Badge>
                </div>

                <div className="grid gap-2 sm:grid-cols-2">
                  {preflight.checks.map((c) => (
                    <div
                      key={c.name}
                      className="flex items-start gap-2 rounded border border-border bg-surface p-2.5"
                    >
                      {c.passed ? (
                        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                      ) : (
                        <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                      )}
                      <div>
                        <div className="font-mono text-[11px] font-semibold text-slate-200">
                          {c.name}
                        </div>
                        <div className="text-[11px] text-slate-400">{c.message}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <form
              onSubmit={handleConfirmLive}
              className="space-y-3 rounded-lg border border-rose-500/30 bg-rose-500/5 p-4"
            >
              <div className="font-semibold text-rose-200">
                Promote Bot to Live {venueDisplay} Execution
              </div>
              <div className="space-y-1.5">
                <label htmlFor="live-phrase" className="text-xs text-slate-300">
                  Type <code className="font-mono text-rose-300">{LIVE_CONFIRMATION_PHRASE}</code>{" "}
                  to unlock live order placement:
                </label>
                <Input
                  id="live-phrase"
                  value={confirmPhrase}
                  onChange={(e) => setConfirmPhrase(e.target.value)}
                  placeholder={LIVE_CONFIRMATION_PHRASE}
                  className="font-mono"
                />
              </div>

              <label className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  checked={ackLossRisk}
                  onChange={(e) => setAckLossRisk(e.target.checked)}
                  className="rounded border-slate-600"
                />
                <span>
                  I understand real funds on my {venueDisplay} account are at risk of loss and no
                  profits are guaranteed.
                </span>
              </label>

              <Button
                type="submit"
                variant="dangerSolid"
                disabled={busy || !phraseMatches}
                data-testid="confirm-live-btn"
              >
                Confirm &amp; Promote to Live Mode
              </Button>
            </form>
          </CardContent>
        </Card>
      )}
      </>
      )}

      {/* Historical Backtest Lab */}
      {(botsWorkspaceView === "all" || botsWorkspaceView === "backtest") && (
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <FlaskConical className="h-4 w-4 text-amber-400" />
            Chronological Net-After-Cost Backtest Lab
          </CardTitle>
          <Badge variant="amber">Hypothetical Backtest</Badge>
        </CardHeader>
        <CardContent className="space-y-5">
          <HypotheticalBanner mode="backtest" />

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
            <span>
              Quick Window Presets (up to 1 Year · MT5 Gold auto-backfills historical bars from
              Bridge):
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              {[
                { label: "7D", days: 7 },
                { label: "30D", days: 30 },
                { label: "90D", days: 90 },
                { label: "1Y (365D)", days: 365 },
              ].map((p) => (
                <Button
                  key={p.days}
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid={`bt-preset-${p.days}d`}
                  onClick={() => {
                    const rng = backtestRangeForDays(p.days);
                    setBtStart(rng.start);
                    setBtEnd(rng.end);
                  }}
                >
                  {p.label}
                </Button>
              ))}
            </div>
          </div>

          <form onSubmit={handleRunBacktest} className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1.5">
              <label htmlFor="bt-start" className="text-xs font-medium text-slate-300">
                Start UTC
              </label>
              <Input
                id="bt-start"
                type="datetime-local"
                required
                value={btStart}
                onChange={(e) => setBtStart(e.target.value)}
                className="font-mono text-xs"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="bt-end" className="text-xs font-medium text-slate-300">
                End UTC
              </label>
              <Input
                id="bt-end"
                type="datetime-local"
                required
                value={btEnd}
                onChange={(e) => setBtEnd(e.target.value)}
                className="font-mono text-xs"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="bt-eq" className="text-xs font-medium text-slate-300">
                Initial Equity (USD)
              </label>
              <Input
                id="bt-eq"
                type="number"
                min="100"
                value={btInitialEquity}
                onChange={(e) => setBtInitialEquity(e.target.value)}
                className="font-mono"
              />
            </div>

            <div className="grid grid-cols-2 gap-2">
              <div className="space-y-1.5">
                <label htmlFor="bt-maker" className="text-xs font-medium text-slate-300">
                  Maker Fee
                </label>
                <Input
                  id="bt-maker"
                  type="number"
                  step="0.00001"
                  min="0"
                  value={btMakerFee}
                  onChange={(e) => setBtMakerFee(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1.5">
                <label htmlFor="bt-taker" className="text-xs font-medium text-slate-300">
                  Taker Fee
                </label>
                <Input
                  id="bt-taker"
                  type="number"
                  step="0.00001"
                  min="0"
                  value={btTakerFee}
                  onChange={(e) => setBtTakerFee(e.target.value)}
                  className="font-mono"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <label htmlFor="bt-spread" className="text-xs font-medium text-slate-300">
                Assumed Spread (bps)
              </label>
              <Input
                id="bt-spread"
                type="number"
                step="0.1"
                min="0"
                value={btSpreadBps}
                onChange={(e) => setBtSpreadBps(e.target.value)}
                className="font-mono"
              />
            </div>

            <div className="space-y-1.5">
              <label htmlFor="bt-slip" className="text-xs font-medium text-slate-300">
                Slippage (bps)
              </label>
              <Input
                id="bt-slip"
                type="number"
                step="0.1"
                min="0"
                value={btSlippageBps}
                onChange={(e) => setBtSlippageBps(e.target.value)}
                className="font-mono"
              />
            </div>

            <label className="flex items-center gap-2 pt-6 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={btUseAi}
                onChange={(e) => setBtUseAi(e.target.checked)}
                className="rounded border-slate-600"
              />
              <span>Apply Active AI Model Filter</span>
            </label>

            <div className="flex items-end">
              <Button type="submit" className="w-full" disabled={busy}>
                {busy ? "Simulating…" : "Run Historical Backtest"}
              </Button>
            </div>
          </form>

          {activeBacktest && (
            <div className="space-y-3 rounded-lg border border-border bg-elevated/60 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs font-semibold text-white">
                  Result: {activeBacktest.symbol} · {activeBacktest.candle_interval} (
                  {fmtDateTime(activeBacktest.data_start)} → {fmtDateTime(activeBacktest.data_end)})
                </div>
                <Badge variant="amber">HYPOTHETICAL</Badge>
              </div>

              <div className="grid grid-cols-2 gap-3 font-mono text-xs sm:grid-cols-4 lg:grid-cols-8">
                <div>
                  <div className="text-[11px] text-slate-400">Trades</div>
                  <div className="text-sm font-bold text-white">
                    {String(
                      activeBacktest.metrics.trade_count ??
                        activeBacktest.metrics.total_trades ??
                        0
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Net P&amp;L</div>
                  <div
                    className={`text-sm font-bold ${pnlColorClass(
                      (activeBacktest.metrics.net_pnl ??
                        activeBacktest.metrics.net_profit) as string | undefined
                    )}`}
                  >
                    {fmtSignedUsd(
                      (activeBacktest.metrics.net_pnl ??
                        activeBacktest.metrics.net_profit) as string | undefined
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Gross P&amp;L</div>
                  <div className="text-sm text-slate-200">
                    {fmtSignedUsd(
                      (activeBacktest.metrics.gross_pnl ??
                        activeBacktest.metrics.gross_profit) as string | undefined
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Total Fees</div>
                  <div className="text-sm text-rose-300">
                    {fmtUsd(activeBacktest.metrics.total_fees as string | undefined)}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Win Rate</div>
                  <div className="text-sm text-slate-200">
                    {fmtPct(
                      activeBacktest.metrics.win_rate as string | undefined,
                      1,
                      Number(activeBacktest.metrics.win_rate ?? 0) <= 1
                    )}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Profit Factor</div>
                  <div className="text-sm text-slate-200">
                    {String(activeBacktest.metrics.profit_factor ?? "—")}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Daily Sharpe</div>
                  <div className="text-sm text-slate-200">
                    {activeBacktest.metrics.sharpe_ratio != null
                      ? Number(activeBacktest.metrics.sharpe_ratio).toFixed(2)
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="text-[11px] text-slate-400">Max Drawdown</div>
                  <div className="text-sm text-rose-300">
                    {fmtPct(activeBacktest.metrics.max_drawdown_pct as string | undefined)}
                  </div>
                </div>
              </div>

              {activeBacktest.equity_curve && activeBacktest.equity_curve.length > 0 && (
                <EquityCurveChart
                  title="Hypothetical Backtest Equity Curve (Net of Fees & Slippage)"
                  points={activeBacktest.equity_curve.map((pt) => ({
                    label: pt.ts ? pt.ts.slice(0, 16).replace("T", " ") : "",
                    value: Number(pt.equity || 0),
                    drawdownPct: Number(pt.drawdown_pct || 0),
                  }))}
                />
              )}
            </div>
          )}

          {backtests.length > 1 && (
            <div className="overflow-x-auto">
              <table className="w-full text-left font-mono text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                    <th className="pb-2 pr-3">Created</th>
                    <th className="pb-2 pr-3">Window</th>
                    <th className="pb-2 pr-3 text-right">Trades</th>
                    <th className="pb-2 pr-3 text-right">Fees</th>
                    <th className="pb-2 text-right">Net P&amp;L (Hypothetical)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/60">
                  {backtests.map((bt) => (
                    <tr
                      key={bt.id}
                      onClick={() => setActiveBacktest(bt)}
                      className="cursor-pointer hover:bg-elevated/50"
                    >
                      <td className="py-2 pr-3 text-slate-400">{fmtDateTime(bt.created_at)}</td>
                      <td className="py-2 pr-3 text-slate-300">
                        {bt.candle_interval} · {bt.data_start.slice(0, 10)} →{" "}
                        {bt.data_end.slice(0, 10)}
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-200">
                        {String(bt.metrics.trade_count ?? bt.metrics.total_trades ?? 0)}
                      </td>
                      <td className="py-2 pr-3 text-right text-slate-400">
                        {fmtUsd(bt.metrics.total_fees as string | undefined)}
                      </td>
                      <td
                        className={`py-2 text-right font-semibold ${pnlColorClass(
                          (bt.metrics.net_pnl ?? bt.metrics.net_profit) as string | undefined
                        )}`}
                      >
                        {fmtSignedUsd(
                          (bt.metrics.net_pnl ?? bt.metrics.net_profit) as string | undefined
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
      )}
    </div>
  );
}
