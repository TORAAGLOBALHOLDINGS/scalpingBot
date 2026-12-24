"use client";

import {
  Activity,
  Bot,
  CheckCircle2,
  Coins,
  Copy,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  Square,
  Trash2,
  XCircle,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import type {
  AIAgent,
  AIAgentRun,
  AIAgentType,
  AgentOperatingMode,
  AgentsCatalogResponse,
  AITradeDecision,
  AnalyzeAgentResponse,
  DecisionApprovalResponse,
  GlobalAgentRiskProfile,
  GoldCandlePoint,
  GoldOverviewResponse,
} from "@/lib/ai-agent-types";
import type { AIProvidersOverview } from "@/lib/ai-provider-types";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { BotDetail, BotSummary, ExchangeAccount } from "@/lib/types";
import { fmtDateTime } from "@/lib/utils";

const AGENT_TYPE_LABELS: Record<AIAgentType, string> = {
  gold_day_trading: "Gold Day Trading Agent (XAU/USD)",
  options_trading: "Options Trading Agent",
  market_intelligence: "Market Intelligence Agent",
  strategy_evaluation: "Strategy Evaluation Agent",
  trade_review: "Post-Trade Review Agent",
};

const MODE_BADGE_VARIANT: Record<AgentOperatingMode, "sky" | "amber" | "rose"> = {
  analysis_only: "sky",
  paper: "amber",
  live: "rose",
};

function GoldCandlestickSvg({
  candles,
  support,
  resistance,
}: {
  candles: GoldCandlePoint[];
  support?: number | null;
  resistance?: number | null;
}) {
  if (candles.length === 0) return null;
  const width = 720;
  const height = 220;
  const padY = 18;
  const highs = candles.map((c) => c.h);
  const lows = candles.map((c) => c.l);
  if (typeof resistance === "number") highs.push(resistance);
  if (typeof support === "number") lows.push(support);
  const maxP = Math.max(...highs);
  const minP = Math.min(...lows);
  const span = Math.max(0.01, maxP - minP);
  const yOf = (p: number) => padY + ((maxP - p) / span) * (height - padY * 2);
  const stepX = width / Math.max(1, candles.length);

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="h-56 w-full rounded-lg border border-slate-800 bg-slate-950/70"
      aria-label="XAU/USD candlestick chart"
    >
      {typeof resistance === "number" && (
        <line
          x1={0}
          x2={width}
          y1={yOf(resistance)}
          y2={yOf(resistance)}
          stroke="#f43f5e"
          strokeDasharray="4 4"
          strokeWidth={1}
        />
      )}
      {typeof support === "number" && (
        <line
          x1={0}
          x2={width}
          y1={yOf(support)}
          y2={yOf(support)}
          stroke="#10b981"
          strokeDasharray="4 4"
          strokeWidth={1}
        />
      )}
      {candles.map((bar, idx) => {
        const cx = idx * stepX + stepX / 2;
        const bull = bar.c >= bar.o;
        const color = bull ? "#10b981" : "#f43f5e";
        const top = yOf(Math.max(bar.o, bar.c));
        const bot = yOf(Math.min(bar.o, bar.c));
        const bodyH = Math.max(2, bot - top);
        const bodyW = Math.max(3, stepX * 0.58);
        return (
          <g key={bar.t}>
            <line
              x1={cx}
              x2={cx}
              y1={yOf(bar.h)}
              y2={yOf(bar.l)}
              stroke={color}
              strokeWidth={1.2}
            />
            <rect
              x={cx - bodyW / 2}
              y={top}
              width={bodyW}
              height={bodyH}
              fill={color}
              rx={1}
            />
          </g>
        );
      })}
    </svg>
  );
}

export function GoldTradingPanel({ isLight = false }: { isLight?: boolean }) {
  const [timeframe, setTimeframe] = useState("5m");
  const [htf, setHtf] = useState("1h");
  const [data, setData] = useState<GoldOverviewResponse | null>(null);
  const [goldAgents, setGoldAgents] = useState<AIAgent[]>([]);
  const [selectedAgentId, setSelectedAgentId] = useState("");
  const [mt5Accounts, setMt5Accounts] = useState<ExchangeAccount[]>([]);
  const [goldBots, setGoldBots] = useState<BotSummary[]>([]);
  const [deployStrategy, setDeployStrategy] = useState<
    "smc_pro_v3" | "gold_velocity_scalper" | "gold_intraday"
  >("smc_pro_v3");
  const [deployBotName, setDeployBotName] = useState("Gold SMC Pro v3.3 MT5");
  const [deployMode, setDeployMode] = useState<"sandbox" | "paper">("paper");
  const [deployAccountId, setDeployAccountId] = useState("");
  const [deployInterval, setDeployInterval] = useState<"5m" | "1m">("5m");
  const [smcMinConf, setSmcMinConf] = useState("65");
  const [smcMinGrade, setSmcMinGrade] = useState<"A+" | "A" | "B" | "C">("B");
  const [smcSlAtrMult, setSmcSlAtrMult] = useState("1.5");
  const [smcTp1Rr, setSmcTp1Rr] = useState("2.0");
  const [smcSessionOnly, setSmcSessionOnly] = useState(true);
  const [smcSilverBullet, setSmcSilverBullet] = useState(true);
  const [smcWalls, setSmcWalls] = useState(true);
  const [velMode, setVelMode] = useState<
    "hybrid" | "squeeze_breakout" | "vwap_pullback" | "range_box_breakout"
  >("hybrid");
  const [velSessionFilter, setVelSessionFilter] = useState<
    "london_ny" | "killzones_only" | "any_open"
  >("london_ny");
  const [velSlAtrMult, setVelSlAtrMult] = useState("1.1");
  const [velRrRatio, setVelRrRatio] = useState("2.15");
  const [velUseBe, setVelUseBe] = useState(true);
  const [velUseTrail, setVelUseTrail] = useState(true);
  const [deployDailyLossUsd, setDeployDailyLossUsd] = useState("50");
  const [botBusy, setBotBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [analyzing, setAnalyzing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadGold = useCallback(async () => {
    setLoading(true);
    try {
      const [ov, cat, exchList, botList] = await Promise.all([
        apiFetch<GoldOverviewResponse>(
          `/api/gold/overview?timeframe=${encodeURIComponent(timeframe)}&htf=${encodeURIComponent(htf)}`
        ),
        apiFetch<AgentsCatalogResponse>("/api/ai/agents?agent_type=gold_day_trading").catch(
          () => null
        ),
        apiFetch<ExchangeAccount[]>("/api/exchanges").catch(() => null),
        apiFetch<BotSummary[]>("/api/bots").catch(() => null),
      ]);
      setData(ov);
      if (cat) {
        setGoldAgents(cat.agents);
        setSelectedAgentId((prev) => prev || cat.agents[0]?.id || "");
      }
      if (exchList) {
        const activeMt5 = exchList.filter((a) => a.exchange === "mt5" && a.status === "active");
        setMt5Accounts(activeMt5);
        if (activeMt5.length > 0) {
          setDeployAccountId((prev) => {
            if (!prev) {
              setDeployMode("sandbox");
              return activeMt5[0].id;
            }
            return prev;
          });
        }
      }
      if (botList) {
        setGoldBots(botList.filter((b) => b.symbol === "XAU/USD" || b.exchange === "mt5"));
      }
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load Gold Trading view.");
    } finally {
      setLoading(false);
    }
  }, [timeframe, htf]);

  useEffect(() => {
    void loadGold();
  }, [loadGold]);

  const handleRunGoldAgent = async () => {
    if (!selectedAgentId) return;
    setAnalyzing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiFetch<AnalyzeAgentResponse>(
        `/api/ai/agents/${selectedAgentId}/analyze`,
        {
          method: "POST",
          body: JSON.stringify({
            symbol: "XAU/USD",
            timeframe,
            trigger_type: "manual",
          }),
        }
      );
      setNotice(
        res.decision
          ? `Gold AI analysis complete: ${res.decision.decision} (${res.decision.approval_status})`
          : `Gold AI run completed (${res.run.status}).`
      );
      await loadGold();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Gold AI analysis failed.");
    } finally {
      setAnalyzing(false);
    }
  };

  const handleDeployGoldBot = async (e: React.FormEvent) => {
    e.preventDefault();
    setBotBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (deployMode === "sandbox" && !deployAccountId) {
        throw new Error(
          "Connect and link your MT5 account in Settings first, or select Paper mode."
        );
      }
      const stratParams =
        deployStrategy === "smc_pro_v3"
          ? {
              min_conf: Number(smcMinConf) || 65,
              min_grade: smcMinGrade,
              atr_mult_sl: Number(smcSlAtrMult) || 1.5,
              rr_ratio: Number(smcTp1Rr) || 2.0,
              tp2_mult: Math.max(3.0, (Number(smcTp1Rr) || 2.0) * 1.5),
              tp3_mult: Math.max(5.0, (Number(smcTp1Rr) || 2.0) * 2.5),
              use_sess_flt: smcSessionOnly,
              use_sb_boost: smcSilverBullet,
              use_walls: smcWalls,
              use_be: true,
              use_trail: true,
              entry_liquidity: "taker",
            }
          : deployStrategy === "gold_velocity_scalper"
            ? {
                scalp_mode: velMode,
                session_filter: velSessionFilter,
                sl_atr_mult: Number(velSlAtrMult) || 1.1,
                tp_atr_mult: Math.max(
                  (Number(velSlAtrMult) || 1.1) + 0.5,
                  (Number(velSlAtrMult) || 1.1) * (Number(velRrRatio) || 2.15)
                ),
                rr_ratio: Number(velRrRatio) || 2.15,
                use_breakeven: velUseBe,
                use_velocity_trail: velUseTrail,
                entry_liquidity: "taker",
              }
            : {
                setup_style: "london_session_breakout",
                entry_liquidity: "taker",
              };

      const isVelocity = deployStrategy === "gold_velocity_scalper";
      const created = await apiFetch<BotDetail>("/api/bots", {
        method: "POST",
        body: JSON.stringify({
          name:
            deployBotName.trim() ||
            (isVelocity ? "Gold Velocity Scalper MT5" : "Gold SMC Pro v3.3 MT5"),
          exchange: "mt5",
          symbol: "XAU/USD",
          strategy_code: deployStrategy,
          mode: deployMode,
          exchange_account_id: deployMode === "sandbox" ? deployAccountId : null,
          candle_interval: deployInterval,
          strategy_params: stratParams,
          capital_per_trade_pct: "45",
          max_position_quote: "10000",
          max_open_positions: 1,
          take_profit_pct: isVelocity ? "0.35" : "0.65",
          stop_loss_pct: isVelocity ? "0.15" : "0.30",
          max_daily_loss_quote: deployDailyLossUsd || "50",
          max_drawdown_pct: "15",
          max_spread_bps: "25",
          max_slippage_bps: "15",
          use_ai_filter: false,
          min_ai_confidence: "0.60",
          max_trades_per_day: isVelocity ? 20 : 12,
          max_hold_minutes: isVelocity ? 90 : 240,
        }),
      });

      const started = await apiFetch<BotDetail>(`/api/bots/${created.id}/start`, {
        method: "POST",
        body: JSON.stringify({ initial_quote_balance: "10000" }),
      });
      setNotice(
        deployMode === "sandbox"
          ? `Deployed & started "${started.name}" (${started.strategy_code}) on connected MT5 account!`
          : `Deployed & started "${started.name}" (${started.strategy_code}) in Paper Simulation!`
      );
      await loadGold();
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Failed to deploy Gold bot."
      );
    } finally {
      setBotBusy(false);
    }
  };

  const handleToggleGoldBot = async (bot: BotSummary) => {
    setBotBusy(true);
    setError(null);
    setNotice(null);
    const isActive = bot.status === "running" || bot.status === "starting";
    const action = isActive ? "stop" : "start";
    try {
      const updated = await apiFetch<BotDetail>(`/api/bots/${bot.id}/${action}`, {
        method: "POST",
        body: JSON.stringify(
          isActive ? { end_paper_session: false } : { initial_quote_balance: "10000" }
        ),
      });
      setNotice(`Gold bot "${updated.name}" is now ${updated.status}.`);
      await loadGold();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : `Failed to ${action} Gold bot.`);
    } finally {
      setBotBusy(false);
    }
  };

  const cardBg = isLight
    ? "border-slate-200 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  return (
    <div className="space-y-6" data-testid="gold-trading-panel">
      <div className={`rounded-xl border p-5 ${cardBg}`}>
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2.5">
              <Coins className="h-5 w-5 text-amber-400" />
              <h2 className="text-lg font-bold">Spot Gold (XAU/USD) Day Trading & Scalping</h2>
              <Badge variant={data?.mt5_connected ? "emerald" : "neutral"}>
                {data?.mt5_connected
                  ? `MT5 CONNECTED (${(data.mt5_environment || "sandbox").toUpperCase()})`
                  : "MT5 BRIDGE DISCONNECTED (PAPER READY)"}
              </Badge>
              {data?.session && <Badge variant="amber">SESSION: {data.session.toUpperCase()}</Badge>}
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Programmatic multi-timeframe SMC market structure, 10-state regime classification,
              and independent deterministic risk validation.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Select
              aria-label="Gold entry timeframe"
              value={timeframe}
              onChange={(e) => setTimeframe(e.target.value)}
            >
              {["1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"].map((tf) => (
                <option key={tf} value={tf}>
                  Entry TF: {tf}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Gold higher timeframe"
              value={htf}
              onChange={(e) => setHtf(e.target.value)}
            >
              {["15m", "30m", "1h", "4h", "1d"].map((tf) => (
                <option key={tf} value={tf}>
                  HTF Confirm: {tf}
                </option>
              ))}
            </Select>
            <Button size="sm" variant="secondary" onClick={() => void loadGold()} disabled={loading}>
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </Button>
          </div>
        </div>

        {error && (
          <div className="mt-4">
            <ErrorBanner message={error} />
          </div>
        )}
        {notice && (
          <div className="mt-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
            {notice}
          </div>
        )}

        {/* Top KPI Bar */}
        <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-5">
          <div className="rounded-lg border border-border/60 bg-elevated/40 p-3">
            <div className="text-[11px] uppercase text-slate-400">Spot XAU/USD</div>
            <div className="mt-1 font-mono text-lg font-bold">
              {data?.spot_price ? `$${Number(data.spot_price).toFixed(2)}` : "No Feed"}
            </div>
          </div>
          <div className="rounded-lg border border-border/60 bg-elevated/40 p-3">
            <div className="text-[11px] uppercase text-slate-400">Bid / Ask</div>
            <div className="mt-1 font-mono text-sm">
              {data?.bid && data?.ask
                ? `${Number(data.bid).toFixed(2)} / ${Number(data.ask).toFixed(2)}`
                : "—"}
            </div>
          </div>
          <div className="rounded-lg border border-border/60 bg-elevated/40 p-3">
            <div className="text-[11px] uppercase text-slate-400">Spread</div>
            <div className="mt-1 font-mono text-sm">
              {data?.spread_bps ? `${Number(data.spread_bps).toFixed(2)} bps` : "—"}
            </div>
          </div>
          <div className="rounded-lg border border-border/60 bg-elevated/40 p-3">
            <div className="text-[11px] uppercase text-slate-400">Market Regime</div>
            <div className="mt-1 text-sm font-semibold text-sky-400">
              {data?.market_structure?.market_regime || "awaiting_data"}
            </div>
          </div>
          <div className="rounded-lg border border-border/60 bg-elevated/40 p-3">
            <div className="text-[11px] uppercase text-slate-400">Support / Resistance</div>
            <div className="mt-1 font-mono text-xs">
              S: {data?.market_structure?.nearest_support?.toFixed(2) ?? "—"} · R:{" "}
              {data?.market_structure?.nearest_resistance?.toFixed(2) ?? "—"}
            </div>
          </div>
        </div>

        {/* Chart & Manual AI Analysis Trigger */}
        <div className="mt-5">
          {data?.data_available && data.candles.length > 0 ? (
            <GoldCandlestickSvg
              candles={data.candles}
              support={data.market_structure.nearest_support}
              resistance={data.market_structure.nearest_resistance}
            />
          ) : (
            <div className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-xs text-slate-400">
              No closed XAU/USD candles are stored yet. Connect your MT5 Bridge or backfill
              historical XAU/USD candles — Scalper never fabricates market quotes.
            </div>
          )}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-border/60 pt-4">
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <span>Macro Calendar:</span>
            <Badge variant="neutral">
              {data?.economic_context?.calendar_feed_status || "unconfigured"}
            </Badge>
            {data?.market_structure?.break_of_structure && (
              <Badge variant="emerald">{data.market_structure.break_of_structure}</Badge>
            )}
            {data?.market_structure?.liquidity_sweep && (
              <Badge variant="amber">{data.market_structure.liquidity_sweep}</Badge>
            )}
          </div>

          <div className="flex items-center gap-2">
            {goldAgents.length > 0 ? (
              <>
                <Select
                  aria-label="Select Gold AI Agent"
                  value={selectedAgentId}
                  onChange={(e) => setSelectedAgentId(e.target.value)}
                >
                  {goldAgents.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name} ({a.operating_mode})
                    </option>
                  ))}
                </Select>
                <Button
                  size="sm"
                  onClick={() => void handleRunGoldAgent()}
                  disabled={analyzing || !data?.data_available}
                >
                  <Play className="h-3.5 w-3.5" />
                  {analyzing ? "Analyzing XAU/USD..." : "Run Gold AI Analysis"}
                </Button>
              </>
            ) : (
              <span className="text-xs text-slate-400">
                Create a Gold Day Trading Agent in the AI Agents tab to run LLM recommendations.
              </span>
            )}
          </div>
        </div>
      </div>

      {/* Deploy SMC Pro v3.3 & Gold Bots on Connected MT5 Account */}
      <div
        className={`rounded-xl border p-5 ${cardBg}`}
        data-testid="gold-mt5-bot-deploy-card"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Bot className="h-4 w-4 text-amber-400" />
              <h3 className="text-sm font-bold">
                Deploy Gold Automated Strategy (SMC Pro v3.3 · Connected MT5 Account)
              </h3>
              <Badge variant="amber">SMC PRO v3.3</Badge>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Deploy the institutional SMC Pro v3.3 framework (5-TF MTF Matrix, BOS/CHoCH, Order
              Blocks &amp; Breakers, FVGs, Liquidity Sweeps, ICT Silver Bullet, Liquidity Walls, TP1
              Breakeven &amp; ATR Trail) directly onto your linked MT5 account or Paper wallet.
            </p>
          </div>
          {mt5Accounts.length > 0 ? (
            <Badge variant="emerald">
              MT5 Account Ready: {mt5Accounts[0].label} ({mt5Accounts[0].environment})
            </Badge>
          ) : (
            <Badge variant="neutral">No Linked MT5 Account (Paper Available)</Badge>
          )}
        </div>

        {goldBots.length > 0 && (
          <div className="mt-4 space-y-2">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Deployed Gold (XAU/USD) Bots
            </div>
            {goldBots.map((b) => {
              const active = b.status === "running" || b.status === "starting";
              return (
                <div
                  key={b.id}
                  data-testid={`gold-bot-row-${b.id}`}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border/60 bg-elevated/40 px-3.5 py-2.5 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{b.name}</span>
                    <Badge variant="sky">{b.strategy_code}</Badge>
                    <Badge variant={b.mode === "sandbox" ? "emerald" : "amber"}>
                      {b.mode === "sandbox"
                        ? `MT5 ACCOUNT (${b.exchange_account_label || "Sandbox/Demo"})`
                        : b.mode.toUpperCase()}
                    </Badge>
                    <Badge variant={active ? "emerald" : "neutral"}>
                      {b.status.toUpperCase()}
                    </Badge>
                  </div>
                  <Button
                    size="sm"
                    variant={active ? "danger" : "emerald"}
                    disabled={botBusy}
                    onClick={() => void handleToggleGoldBot(b)}
                  >
                    {active ? (
                      <>
                        <Square className="h-3.5 w-3.5" />
                        Stop
                      </>
                    ) : (
                      <>
                        <Play className="h-3.5 w-3.5" />
                        Start
                      </>
                    )}
                  </Button>
                </div>
              );
            })}
          </div>
        )}

        <form onSubmit={handleDeployGoldBot} className="mt-4 space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="space-y-1">
              <label htmlFor="gold-bot-strategy" className="text-[11px] font-medium text-slate-300">
                Gold Trading Strategy
              </label>
              <Select
                id="gold-bot-strategy"
                value={deployStrategy}
                onChange={(e) => {
                  const next = e.target.value as
                    | "smc_pro_v3"
                    | "gold_velocity_scalper"
                    | "gold_intraday";
                  setDeployStrategy(next);
                  if (next === "gold_velocity_scalper") {
                    setDeployInterval("1m");
                    if (
                      deployBotName === "Gold SMC Pro v3.3 MT5" ||
                      deployBotName === "Gold Intraday MT5"
                    ) {
                      setDeployBotName("Gold Velocity Scalper MT5");
                    }
                  } else if (next === "smc_pro_v3") {
                    setDeployInterval("5m");
                    if (
                      deployBotName === "Gold Velocity Scalper MT5" ||
                      deployBotName === "Gold Intraday MT5"
                    ) {
                      setDeployBotName("Gold SMC Pro v3.3 MT5");
                    }
                  } else if (
                    deployBotName === "Gold SMC Pro v3.3 MT5" ||
                    deployBotName === "Gold Velocity Scalper MT5"
                  ) {
                    setDeployInterval("5m");
                    setDeployBotName("Gold Intraday MT5");
                  }
                }}
              >
                <option value="smc_pro_v3">SMC Pro v3.3 Institutional Confluence</option>
                <option value="gold_velocity_scalper">
                  Gold Velocity &amp; Squeeze Impulse Scalper (1m / 5m)
                </option>
                <option value="gold_intraday">Gold Intraday Multi-Session Scalper</option>
              </Select>
            </div>

            <div className="space-y-1">
              <label htmlFor="gold-bot-target" className="text-[11px] font-medium text-slate-300">
                Execution Target
              </label>
              <Select
                id="gold-bot-target"
                value={deployMode}
                onChange={(e) => setDeployMode(e.target.value as "sandbox" | "paper")}
              >
                <option value="sandbox" disabled={mt5Accounts.length === 0}>
                  Connected MT5 Account (Demo / Sandbox Orders)
                </option>
                <option value="paper">Internal Paper Wallet Simulation</option>
              </Select>
            </div>

            <div className="space-y-1">
              <label htmlFor="gold-bot-acct" className="text-[11px] font-medium text-slate-300">
                Connected MT5 Account
              </label>
              <Select
                id="gold-bot-acct"
                value={deployAccountId}
                disabled={deployMode === "paper" || mt5Accounts.length === 0}
                onChange={(e) => setDeployAccountId(e.target.value)}
              >
                {mt5Accounts.length === 0 ? (
                  <option value="">Link MT5 in Settings → Exchanges</option>
                ) : (
                  mt5Accounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label} ({a.environment} · #{a.key_hint ?? "mt5"})
                    </option>
                  ))
                )}
              </Select>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <div className="space-y-1">
                <label htmlFor="gold-bot-name" className="text-[11px] font-medium text-slate-300">
                  Bot Name
                </label>
                <Input
                  id="gold-bot-name"
                  value={deployBotName}
                  onChange={(e) => setDeployBotName(e.target.value)}
                  required
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="gold-bot-tf" className="text-[11px] font-medium text-slate-300">
                  Candle TF
                </label>
                <Select
                  id="gold-bot-tf"
                  value={deployInterval}
                  onChange={(e) => setDeployInterval(e.target.value as "5m" | "1m")}
                >
                  <option value="5m">5m</option>
                  <option value="1m">1m</option>
                </Select>
              </div>
            </div>
          </div>

          {deployStrategy === "smc_pro_v3" && (
            <div className="grid gap-3 rounded-lg border border-border/60 bg-elevated/30 p-3.5 sm:grid-cols-2 lg:grid-cols-5">
              <div className="space-y-1">
                <label htmlFor="smc-min-conf" className="text-[11px] text-slate-400">
                  Min Confidence (0–100)
                </label>
                <Input
                  id="smc-min-conf"
                  type="number"
                  min="40"
                  max="98"
                  value={smcMinConf}
                  onChange={(e) => setSmcMinConf(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="smc-min-grade" className="text-[11px] text-slate-400">
                  Min Signal Grade
                </label>
                <Select
                  id="smc-min-grade"
                  value={smcMinGrade}
                  onChange={(e) => setSmcMinGrade(e.target.value as "A+" | "A" | "B" | "C")}
                >
                  <option value="A+">A+ (&ge; 90)</option>
                  <option value="A">A (&ge; 80)</option>
                  <option value="B">B (&ge; 65)</option>
                  <option value="C">C (&ge; 50)</option>
                </Select>
              </div>
              <div className="space-y-1">
                <label htmlFor="smc-sl-atr" className="text-[11px] text-slate-400">
                  SL ATR Multiplier
                </label>
                <Input
                  id="smc-sl-atr"
                  type="number"
                  step="0.1"
                  min="0.5"
                  max="5.0"
                  value={smcSlAtrMult}
                  onChange={(e) => setSmcSlAtrMult(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="smc-tp1-rr" className="text-[11px] text-slate-400">
                  TP1 Risk:Reward (R)
                </label>
                <Input
                  id="smc-tp1-rr"
                  type="number"
                  step="0.25"
                  min="1.0"
                  max="10.0"
                  value={smcTp1Rr}
                  onChange={(e) => setSmcTp1Rr(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="gold-daily-loss" className="text-[11px] text-slate-400">
                  Daily Loss Cap (USD)
                </label>
                <Input
                  id="gold-daily-loss"
                  type="number"
                  min="10"
                  step="5"
                  value={deployDailyLossUsd}
                  onChange={(e) => setDeployDailyLossUsd(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="flex flex-wrap items-center gap-4 text-xs text-slate-300 sm:col-span-2 lg:col-span-5">
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={smcSessionOnly}
                    onChange={(e) => setSmcSessionOnly(e.target.checked)}
                  />
                  <span>London / NY Sessions Only</span>
                </label>
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={smcSilverBullet}
                    onChange={(e) => setSmcSilverBullet(e.target.checked)}
                  />
                  <span>ICT Silver Bullet Boost (03–04 / 10–11 / 14–15 ET)</span>
                </label>
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={smcWalls}
                    onChange={(e) => setSmcWalls(e.target.checked)}
                  />
                  <span>Liquidity Wall Resistance Filter</span>
                </label>
              </div>
            </div>
          )}

          {deployStrategy === "gold_velocity_scalper" && (
            <div
              data-testid="gold-velocity-params"
              className="grid gap-3 rounded-lg border border-border/60 bg-elevated/30 p-3.5 sm:grid-cols-2 lg:grid-cols-5"
            >
              <div className="space-y-1">
                <label htmlFor="vel-scalp-mode" className="text-[11px] text-slate-400">
                  Scalp Trigger Mode
                </label>
                <Select
                  id="vel-scalp-mode"
                  value={velMode}
                  onChange={(e) =>
                    setVelMode(
                      e.target.value as
                        | "hybrid"
                        | "squeeze_breakout"
                        | "vwap_pullback"
                        | "range_box_breakout"
                    )
                  }
                >
                  <option value="hybrid">Hybrid (Squeeze + Pullback + Box)</option>
                  <option value="squeeze_breakout">BB-Keltner Squeeze Ignition</option>
                  <option value="vwap_pullback">Fast-EMA / VWAP Micro-Pullback</option>
                  <option value="range_box_breakout">Micro-Box Range Breakout</option>
                </Select>
              </div>
              <div className="space-y-1">
                <label htmlFor="vel-session-filter" className="text-[11px] text-slate-400">
                  Session / Killzone Filter
                </label>
                <Select
                  id="vel-session-filter"
                  value={velSessionFilter}
                  onChange={(e) =>
                    setVelSessionFilter(
                      e.target.value as "london_ny" | "killzones_only" | "any_open"
                    )
                  }
                >
                  <option value="london_ny">London + NY Core (02:00–16:00 ET)</option>
                  <option value="killzones_only">Peak Killzones Only (LDN / COMEX / PM)</option>
                  <option value="any_open">All 24/5 Open Metals Hours</option>
                </Select>
              </div>
              <div className="space-y-1">
                <label htmlFor="vel-sl-atr" className="text-[11px] text-slate-400">
                  SL ATR Multiplier
                </label>
                <Input
                  id="vel-sl-atr"
                  type="number"
                  step="0.05"
                  min="0.40"
                  max="4.0"
                  value={velSlAtrMult}
                  onChange={(e) => setVelSlAtrMult(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="vel-rr-ratio" className="text-[11px] text-slate-400">
                  Target Risk:Reward (R)
                </label>
                <Input
                  id="vel-rr-ratio"
                  type="number"
                  step="0.05"
                  min="1.10"
                  max="8.0"
                  value={velRrRatio}
                  onChange={(e) => setVelRrRatio(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="space-y-1">
                <label htmlFor="vel-daily-loss" className="text-[11px] text-slate-400">
                  Daily Loss Cap (USD)
                </label>
                <Input
                  id="vel-daily-loss"
                  type="number"
                  min="10"
                  step="5"
                  value={deployDailyLossUsd}
                  onChange={(e) => setDeployDailyLossUsd(e.target.value)}
                  className="font-mono"
                />
              </div>

              <div className="flex flex-wrap items-center gap-4 text-xs text-slate-300 sm:col-span-2 lg:col-span-5">
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={velUseBe}
                    onChange={(e) => setVelUseBe(e.target.checked)}
                  />
                  <span>Fast +0.85R Breakeven + Fee Shield</span>
                </label>
                <label className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={velUseTrail}
                    onChange={(e) => setVelUseTrail(e.target.checked)}
                  />
                  <span>+1.35R Velocity Chandelier ATR Trail</span>
                </label>
              </div>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="text-[11px] text-slate-400">
              {deployMode === "sandbox"
                ? "Orders execute directly on your connected MT5 Demo/Sandbox terminal via SAN-TLS Bridge (0.01 lot = 1 oz Gold)."
                : "Orders simulate locally against live XAU/USD L1 quotes without sending MT5 broker tickets."}
            </span>
            <Button
              type="submit"
              size="sm"
              data-testid="deploy-gold-bot-btn"
              disabled={botBusy || (deployMode === "sandbox" && !deployAccountId)}
            >
              <Play className="h-3.5 w-3.5" />
              {botBusy
                ? "Deploying Gold Bot..."
                : deployMode === "sandbox"
                  ? "Deploy & Start on Connected MT5"
                  : "Deploy & Start Paper Gold Bot"}
            </Button>
          </div>
        </form>
      </div>

      {/* Programmatic Indicators & Multi-Timeframe Grid */}
      <div className="grid gap-4 lg:grid-cols-2">
        <div className={`rounded-xl border p-5 ${cardBg}`}>
          <h3 className="text-sm font-semibold">Programmatic Indicators ({timeframe})</h3>
          <div className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
            {[
              ["EMA 9", data?.indicators?.ema_9],
              ["EMA 21", data?.indicators?.ema_21],
              ["EMA 50", data?.indicators?.ema_50],
              ["VWAP", data?.indicators?.vwap],
              ["RSI (14)", data?.indicators?.rsi_14],
              ["ATR (14)", data?.indicators?.atr_14],
              ["ADX (14)", data?.indicators?.adx_14],
              ["MACD Hist", data?.indicators?.macd_histogram],
              ["Stoch %K", data?.indicators?.stoch_k_14],
            ].map(([label, val]) => (
              <div key={String(label)} className="rounded border border-border/50 p-2">
                <div className="text-[10px] uppercase text-slate-400">{label}</div>
                <div className="mt-0.5 font-mono font-medium">
                  {typeof val === "number" ? val.toFixed(2) : "—"}
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className={`rounded-xl border p-5 ${cardBg}`}>
          <h3 className="text-sm font-semibold">Deterministic Gold Strategy Setups</h3>
          <div className="mt-3 space-y-2 text-xs">
            {(data?.strategy_signals || []).length === 0 ? (
              <div className="text-slate-400">Awaiting closed candle history for setup scan.</div>
            ) : (
              data?.strategy_signals.map((sig) => (
                <div
                  key={sig.strategy}
                  className="flex items-center justify-between rounded border border-border/50 px-3 py-2"
                >
                  <span className="font-mono">{sig.strategy}</span>
                  {sig.triggered ? (
                    <Badge variant="emerald">SIGNAL ACTIVE ({sig.side})</Badge>
                  ) : (
                    <span className="text-slate-400">
                      {(sig.blocked_reasons || []).join(", ") || "standby"}
                    </span>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function AIAgentsApprovalPanel({ isLight = false }: { isLight?: boolean }) {
  const [catalog, setCatalog] = useState<AgentsCatalogResponse | null>(null);
  const [providersOverview, setProvidersOverview] = useState<AIProvidersOverview | null>(null);
  const [decisions, setDecisions] = useState<AITradeDecision[]>([]);
  const [riskProfile, setRiskProfile] = useState<GlobalAgentRiskProfile | null>(null);
  const [selectedRunsAgentId, setSelectedRunsAgentId] = useState<string | null>(null);
  const [agentRuns, setAgentRuns] = useState<AIAgentRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create Agent Form
  const [name, setName] = useState("");
  const [agentType, setAgentType] = useState<AIAgentType>("gold_day_trading");
  const [provider, setProvider] = useState<"openai" | "gemini">("openai");
  const [model, setModel] = useState("gpt-4o-mini");
  const [operatingMode, setOperatingMode] = useState<AgentOperatingMode>("paper");
  const [instrumentsCsv, setInstrumentsCsv] = useState("XAU/USD");
  const [timeframesCsv, setTimeframesCsv] = useState("5m,15m,1h");
  const [freqSec, setFreqSec] = useState("300");
  const [dailyBudget, setDailyBudget] = useState("2.00");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmApproveDecision, setConfirmApproveDecision] = useState<AITradeDecision | null>(
    null
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [cat, decs, provs, rp] = await Promise.all([
        apiFetch<AgentsCatalogResponse>("/api/ai/agents"),
        apiFetch<AITradeDecision[]>("/api/trading/decisions?limit=30"),
        apiFetch<AIProvidersOverview>("/api/ai/providers").catch(() => null),
        apiFetch<GlobalAgentRiskProfile>("/api/ai/risk-profile").catch(() => null),
      ]);
      setCatalog(cat);
      setDecisions(decs);
      if (provs) {
        setProvidersOverview(provs);
        const defProv = provs.settings.default_provider;
        setProvider(defProv);
        const card = provs.providers.find((p) => p.provider === defProv);
        if (provs.settings.default_model) {
          setModel(provs.settings.default_model);
        } else if (card?.selected_model) {
          setModel(card.selected_model);
        }
      }
      if (rp) setRiskProfile(rp);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load AI Agents & Decisions.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleAgentTypeChange = (nextType: AIAgentType) => {
    setAgentType(nextType);
    if (nextType === "options_trading") {
      setInstrumentsCsv("SPY,QQQ,IWM,GLD,SLV");
    } else {
      setInstrumentsCsv("XAU/USD");
    }
  };

  const handleCreateAgent = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await apiFetch<AIAgent>("/api/ai/agents", {
        method: "POST",
        body: JSON.stringify({
          name: name.trim(),
          agent_type: agentType,
          provider,
          model: model.trim(),
          operating_mode: operatingMode,
          supported_instruments: instrumentsCsv
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
          supported_timeframes: timeframesCsv
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
          analysis_frequency_seconds: Number(freqSec) || 300,
          max_daily_budget_usd: dailyBudget,
          system_prompt: systemPrompt.trim() || null,
          enabled: true,
        }),
      });
      setName("");
      setSystemPrompt("");
      setNotice(`Created AI Agent "${created.name}" (v${created.active_version}).`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to create AI Agent.");
    }
  };

  const handleToggleAgent = async (agent: AIAgent) => {
    setBusyId(agent.id);
    setError(null);
    try {
      const action = agent.enabled ? "disable" : "enable";
      await apiFetch<AIAgent>(`/api/ai/agents/${agent.id}/${action}`, {
        method: "POST",
      });
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to toggle agent.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDuplicateAgent = async (agent: AIAgent) => {
    setBusyId(agent.id);
    setError(null);
    try {
      const copy = await apiFetch<AIAgent>(`/api/ai/agents/${agent.id}/duplicate`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNotice(`Duplicated "${agent.name}" as "${copy.name}".`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to duplicate agent.");
    } finally {
      setBusyId(null);
    }
  };

  const handleDeleteAgent = async (agent: AIAgent) => {
    setBusyId(agent.id);
    setError(null);
    try {
      await apiFetch(`/api/ai/agents/${agent.id}`, { method: "DELETE" });
      setNotice(`Deleted agent "${agent.name}".`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to delete agent.");
    } finally {
      setBusyId(null);
    }
  };

  const handleRunAgent = async (agent: AIAgent) => {
    setBusyId(agent.id);
    setError(null);
    setNotice(null);
    try {
      const res = await apiFetch<AnalyzeAgentResponse>(`/api/ai/agents/${agent.id}/analyze`, {
        method: "POST",
        body: JSON.stringify({
          symbol: agent.supported_instruments[0] || "XAU/USD",
          timeframe: agent.supported_timeframes[0] || "5m",
          trigger_type: "manual",
        }),
      });
      setNotice(
        res.decision
          ? `Agent "${agent.name}" proposed ${res.decision.decision} on ${res.decision.symbol} (${res.decision.approval_status}).`
          : `Agent "${agent.name}" completed analysis (${res.run.latency_ms} ms).`
      );
      await loadAll();
      if (selectedRunsAgentId === agent.id) {
        const runs = await apiFetch<AIAgentRun[]>(`/api/ai/agents/${agent.id}/runs`);
        setAgentRuns(runs);
      }
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Agent analysis failed.");
    } finally {
      setBusyId(null);
    }
  };

  const handleLoadRuns = async (agentId: string) => {
    setSelectedRunsAgentId(agentId);
    try {
      const runs = await apiFetch<AIAgentRun[]>(`/api/ai/agents/${agentId}/runs`);
      setAgentRuns(runs);
    } catch {
      setAgentRuns([]);
    }
  };

  const handleApproveDecision = async (dec: AITradeDecision) => {
    setBusyId(dec.id);
    setConfirmApproveDecision(null);
    setError(null);
    setNotice(null);
    try {
      const res = await apiFetch<DecisionApprovalResponse>(
        `/api/trading/decisions/${dec.id}/approve`,
        { method: "POST" }
      );
      setNotice(
        `Approved ${res.decision.symbol} ${res.decision.decision} — Order ${res.order_id} (${res.order_state}).`
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Approval failed pre-submit risk check.");
      await loadAll();
    } finally {
      setBusyId(null);
    }
  };

  const handleRejectOrCancelDecision = async (
    dec: AITradeDecision,
    action: "reject" | "cancel"
  ) => {
    setBusyId(dec.id);
    setError(null);
    try {
      await apiFetch<AITradeDecision>(`/api/trading/decisions/${dec.id}/${action}`, {
        method: "POST",
        body: JSON.stringify({ reason: `${action}ed from Approval Gateway UI` }),
      });
      setNotice(`Decision ${dec.id.slice(0, 8)} ${action}ed.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : `Failed to ${action} decision.`);
    } finally {
      setBusyId(null);
    }
  };

  const handleSaveGlobalRisk = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!riskProfile) return;
    setError(null);
    try {
      const saved = await apiFetch<GlobalAgentRiskProfile>("/api/ai/risk-profile", {
        method: "PUT",
        body: JSON.stringify(riskProfile),
      });
      setRiskProfile(saved);
      setNotice("Saved global deterministic AI Agent risk limits.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save risk profile.");
    }
  };

  const cardBg = isLight
    ? "border-slate-200 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  const activeProviderCard = providersOverview?.providers.find((p) => p.provider === provider);

  return (
    <div className="space-y-6" data-testid="ai-agents-approval-panel">
      {error && <ErrorBanner message={error} />}
      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      {/* 1. TRADE APPROVAL GATEWAY */}
      <div className={`rounded-xl border p-5 ${cardBg}`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-5 w-5 text-emerald-400" />
              <h2 className="text-base font-bold">Deterministic Trade Approval Gateway</h2>
              <Badge variant="emerald">PRE-SUBMIT REVALIDATION ARMED</Badge>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              AI confidence is uncalibrated and never bypasses risk limits. Approving a proposal
              re-fetches live quotes, checks price drift, and re-runs deterministic risk sizing.
            </p>
          </div>
          <Button size="sm" variant="secondary" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh Queue
          </Button>
        </div>

        <div className="mt-4 space-y-3">
          {decisions.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-700 p-5 text-center text-xs text-slate-400">
              No AI trade proposals recorded yet. Run an AI Agent below to generate validated
              recommendations.
            </div>
          ) : (
            decisions.map((dec) => {
              const canAct = dec.approval_status === "pending" && !dec.is_expired;
              return (
                <div
                  key={dec.id}
                  data-testid={`decision-card-${dec.id}`}
                  className="rounded-lg border border-border/70 bg-elevated/30 p-4"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-bold">{dec.symbol}</span>
                      <Badge
                        variant={
                          dec.decision.startsWith("BUY")
                            ? "emerald"
                            : dec.decision === "SELL"
                              ? "rose"
                              : "neutral"
                        }
                      >
                        {dec.decision}
                      </Badge>
                      <Badge variant={MODE_BADGE_VARIANT[dec.operating_mode]}>
                        MODE: {dec.operating_mode.toUpperCase()}
                      </Badge>
                      <Badge variant={dec.risk_approved ? "emerald" : "rose"}>
                        {dec.approval_status.toUpperCase()}
                      </Badge>
                      <span className="text-xs text-slate-400">
                        Strategy: <code className="font-mono">{dec.strategy_name}</code> · Regime:{" "}
                        <code className="font-mono">{dec.market_regime}</code>
                      </span>
                    </div>
                    <span className="text-[11px] text-slate-400">
                      Expires: {fmtDateTime(dec.expires_at)} {dec.is_expired ? "(EXPIRED)" : ""}
                    </span>
                  </div>

                  <div className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-6">
                    <div>
                      <span className="text-slate-400">Entry:</span>{" "}
                      <span className="font-mono">{dec.entry_price ?? "—"}</span>
                    </div>
                    <div>
                      <span className="text-slate-400">Stop:</span>{" "}
                      <span className="font-mono text-rose-400">{dec.stop_loss ?? "—"}</span>
                    </div>
                    <div>
                      <span className="text-slate-400">Target:</span>{" "}
                      <span className="font-mono text-emerald-400">{dec.take_profit ?? "—"}</span>
                    </div>
                    <div>
                      <span className="text-slate-400">Sized Qty:</span>{" "}
                      <span className="font-mono">{dec.quantity ?? "—"}</span>
                    </div>
                    <div>
                      <span className="text-slate-400">R:R Ratio:</span>{" "}
                      <span className="font-mono">{dec.risk_reward_ratio ?? "—"}</span>
                    </div>
                    <div>
                      <span className="text-slate-400">Est. Risk:</span>{" "}
                      <span className="font-mono">
                        {dec.risk_assessment?.calculated_risk_usd !== undefined
                          ? `$${Number(dec.risk_assessment.calculated_risk_usd).toFixed(2)}`
                          : "—"}
                      </span>
                    </div>
                  </div>

                  {dec.reasoning.length > 0 && (
                    <ul className="mt-2 list-disc pl-5 text-xs text-slate-300">
                      {dec.reasoning.map((r, idx) => (
                        <li key={idx}>{r}</li>
                      ))}
                    </ul>
                  )}

                  {dec.rejection_reason && (
                    <div className="mt-2 text-xs text-rose-400">
                      Risk / Gateway Note: {dec.rejection_reason}
                    </div>
                  )}

                  {canAct && (
                    <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border/50 pt-3">
                      <Button
                        size="sm"
                        onClick={() => setConfirmApproveDecision(dec)}
                        disabled={busyId === dec.id}
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        Approve ({dec.operating_mode.toUpperCase()})
                      </Button>
                      <Button
                        size="sm"
                        variant="dangerSolid"
                        onClick={() => void handleRejectOrCancelDecision(dec, "reject")}
                        disabled={busyId === dec.id}
                      >
                        <XCircle className="h-3.5 w-3.5" />
                        Reject
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => void handleRejectOrCancelDecision(dec, "cancel")}
                        disabled={busyId === dec.id}
                      >
                        Cancel
                      </Button>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* 2. CREATE SPECIALIZED AI AGENT & ACTIVE AGENTS LIST */}
      <div className="grid gap-6 lg:grid-cols-12">
        <form
          onSubmit={(e) => void handleCreateAgent(e)}
          className={`space-y-3 rounded-xl border p-5 lg:col-span-5 ${cardBg}`}
        >
          <div className="flex items-center gap-2">
            <Plus className="h-4 w-4 text-sky-400" />
            <h3 className="text-sm font-bold">Create Specialized AI Agent</h3>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">Agent Name</label>
            <Input
              required
              placeholder="e.g. London Session Gold Scalper"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Agent Type</label>
              <Select
                aria-label="Agent Type"
                value={agentType}
                onChange={(e) => handleAgentTypeChange(e.target.value as AIAgentType)}
              >
                {(Object.keys(AGENT_TYPE_LABELS) as AIAgentType[]).map((t) => (
                  <option key={t} value={t}>
                    {AGENT_TYPE_LABELS[t]}
                  </option>
                ))}
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Operating Mode</label>
              <Select
                aria-label="Operating Mode"
                value={operatingMode}
                onChange={(e) => setOperatingMode(e.target.value as AgentOperatingMode)}
              >
                <option value="analysis_only">Mode A: Analysis Only</option>
                <option value="paper">Mode B: Paper Trading</option>
                {catalog?.live_trading_enabled && (
                  <option value="live">Mode C: Controlled Live</option>
                )}
              </Select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">AI Provider</label>
              <Select
                aria-label="Agent AI Provider"
                value={provider}
                onChange={(e) => setProvider(e.target.value as "openai" | "gemini")}
              >
                <option value="openai">OpenAI</option>
                <option value="gemini">Google Gemini</option>
              </Select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Model</label>
              {activeProviderCard && activeProviderCard.available_models.length > 0 ? (
                <Select
                  aria-label="Agent Model"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                >
                  {activeProviderCard.available_models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.display_name}
                    </option>
                  ))}
                </Select>
              ) : (
                <Input
                  required
                  aria-label="Agent Model"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="gpt-4o-mini or gemini-2.5-flash"
                />
              )}
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Instruments (CSV)</label>
              <Input
                value={instrumentsCsv}
                onChange={(e) => setInstrumentsCsv(e.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Timeframes (CSV)</label>
              <Input
                value={timeframesCsv}
                onChange={(e) => setTimeframesCsv(e.target.value)}
              />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Frequency (sec)</label>
              <Input
                type="number"
                min={15}
                value={freqSec}
                onChange={(e) => setFreqSec(e.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Daily Budget (USD)</label>
              <Input
                value={dailyBudget}
                onChange={(e) => setDailyBudget(e.target.value)}
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-xs text-slate-400">
              Custom Instructions (Optional — safety preamble always enforced)
            </label>
            <textarea
              rows={2}
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
              className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-xs text-slate-100"
              placeholder="Leave blank to use institutional default prompt for this agent type..."
            />
          </div>

          <Button type="submit" className="w-full">
            <Bot className="h-4 w-4" />
            Create Versioned AI Agent
          </Button>
        </form>

        <div className={`space-y-4 rounded-xl border p-5 lg:col-span-7 ${cardBg}`}>
          <h3 className="text-sm font-bold">
            Configured AI Trading Agents ({catalog?.agents.length ?? 0})
          </h3>

          {(catalog?.agents || []).length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-700 p-6 text-center text-xs text-slate-400">
              No AI agents created yet. Create a Gold, Options, Market Intelligence, Strategy, or
              Trade Review agent on the left.
            </div>
          ) : (
            <div className="space-y-3">
              {catalog?.agents.map((ag) => (
                <div
                  key={ag.id}
                  className="rounded-lg border border-border/70 bg-elevated/30 p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold">{ag.name}</span>
                      <Badge variant="neutral">v{ag.active_version}</Badge>
                      <Badge variant={MODE_BADGE_VARIANT[ag.operating_mode]}>
                        {ag.operating_mode.toUpperCase()}
                      </Badge>
                      <Badge variant={ag.enabled ? "emerald" : "neutral"}>
                        {ag.enabled ? "ENABLED" : "DISABLED"}
                      </Badge>
                    </div>
                    <span className="font-mono text-xs text-slate-400">
                      {ag.provider}/{ag.model} · cap ${ag.max_daily_budget_usd}/d
                    </span>
                  </div>

                  <div className="mt-1.5 text-xs text-slate-400">
                    Type: <code>{ag.agent_type}</code> · Instruments:{" "}
                    <code>{ag.supported_instruments.join(", ")}</code> · TFs:{" "}
                    <code>{ag.supported_timeframes.join(", ")}</code> · Runs:{" "}
                    {ag.performance_summary?.runs ?? 0}
                  </div>

                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      onClick={() => void handleRunAgent(ag)}
                      disabled={busyId === ag.id}
                    >
                      <Play className="h-3.5 w-3.5" />
                      Run Analysis
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => void handleToggleAgent(ag)}
                      disabled={busyId === ag.id}
                    >
                      {ag.enabled ? "Disable" : "Enable"}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => void handleDuplicateAgent(ag)}
                      disabled={busyId === ag.id}
                    >
                      <Copy className="h-3.5 w-3.5" />
                      Duplicate
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => void handleLoadRuns(ag.id)}
                    >
                      <Activity className="h-3.5 w-3.5" />
                      Activity Logs
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => void handleDeleteAgent(ag)}
                      disabled={busyId === ag.id}
                      aria-label={`Delete ${ag.name}`}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-rose-400" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {selectedRunsAgentId && (
            <div className="mt-4 border-t border-border/60 pt-4">
              <h4 className="text-xs font-semibold uppercase text-slate-400">
                Recent Agent Activity Logs
              </h4>
              <div className="mt-2 space-y-2 text-xs">
                {agentRuns.length === 0 ? (
                  <div className="text-slate-400">No runs recorded for this agent yet.</div>
                ) : (
                  agentRuns.map((r) => (
                    <div
                      key={r.id}
                      className="flex flex-wrap items-center justify-between rounded border border-border/50 px-3 py-2"
                    >
                      <span>
                        <Badge variant={r.status === "succeeded" ? "emerald" : "rose"}>
                          {r.status}
                        </Badge>{" "}
                        <span className="ml-1 font-mono">
                          {r.symbol} ({r.timeframe}) · {r.provider}/{r.model}
                        </span>
                      </span>
                      <span className="font-mono text-slate-400">
                        {r.prompt_tokens + r.completion_tokens} tok · $
                        {Number(r.estimated_cost_usd).toFixed(5)} · {r.latency_ms} ms
                      </span>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* 3. GLOBAL DETERMINISTIC RISK PROFILE */}
      {riskProfile && (
        <form
          onSubmit={(e) => void handleSaveGlobalRisk(e)}
          className={`rounded-xl border p-5 ${cardBg}`}
        >
          <h3 className="text-sm font-bold">
            Global Deterministic Risk Limits (Overrides Strategy & Agent Limits)
          </h3>
          <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div>
              <label className="mb-1 block text-xs text-slate-400">Max Risk / Trade (%)</label>
              <Input
                value={riskProfile.max_risk_per_trade_pct}
                onChange={(e) =>
                  setRiskProfile({ ...riskProfile, max_risk_per_trade_pct: e.target.value })
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Max Daily Loss (USD)</label>
              <Input
                value={riskProfile.max_daily_loss_usd}
                onChange={(e) =>
                  setRiskProfile({ ...riskProfile, max_daily_loss_usd: e.target.value })
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Min R:R Ratio</label>
              <Input
                value={riskProfile.min_risk_reward_ratio}
                onChange={(e) =>
                  setRiskProfile({ ...riskProfile, min_risk_reward_ratio: e.target.value })
                }
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">Max Spread (bps)</label>
              <Input
                value={riskProfile.max_spread_bps}
                onChange={(e) =>
                  setRiskProfile({ ...riskProfile, max_spread_bps: e.target.value })
                }
              />
            </div>
          </div>
          <div className="mt-3 flex justify-end">
            <Button type="submit" size="sm" variant="secondary">
              Save Global Risk Limits
            </Button>
          </div>
        </form>
      )}

      <ConfirmDialog
        open={confirmApproveDecision !== null}
        title="Confirm Pre-Submit Revalidation & Order Execution"
        description={
          confirmApproveDecision
            ? `Approve ${confirmApproveDecision.decision} on ${confirmApproveDecision.symbol} in ${confirmApproveDecision.operating_mode.toUpperCase()} mode? Scalper will re-verify quote freshness, price drift, and deterministic risk limits immediately before submitting.`
            : ""
        }
        confirmLabel="Revalidate & Submit Order"
        onCancel={() => setConfirmApproveDecision(null)}
        onConfirm={() => {
          if (confirmApproveDecision) {
            void handleApproveDecision(confirmApproveDecision);
          }
        }}
      />
    </div>
  );
}
