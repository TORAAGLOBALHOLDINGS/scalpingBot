"use client";

import {
  Activity,
  BrainCircuit,
  CheckCircle2,
  Coins,
  Layers,
  LineChart,
  Lock,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import React, { useState } from "react";
import { Badge } from "@/components/ui/badge";

type PillarId = "options" | "scalping" | "mlops" | "security";

interface PillarSpec {
  id: PillarId;
  label: string;
  badge: string;
  headline: string;
  summary: string;
  venues: string[];
  highlights: string[];
}

const PILLARS: PillarSpec[] = [
  {
    id: "options",
    label: "Options Day Trading",
    badge: "15 Dedicated Pages",
    headline: "Isolated Single-Leg Long Call/Put Environment & Multi-Broker OMS",
    summary:
      "Logically, database-, and process-isolated options domain (scalper-options-engine) with real-time OPRA/DXLink chains, Greeks, and T+1 cash-account discipline.",
    venues: ["tastytrade (OAuth2 + DXLink + Account Streamer)", "Tradier (ORATS Greeks)", "Interactive Brokers (Web API / Gateway)"],
    highlights: [
      "Intraday Market Scanner (VWAP, 9/20 EMA, ATR-14, RVOL, breakout/retest regimes) & two-sided Chain Explorer (never treats last price as executable).",
      "6-Factor anti-lottery Contract Selector with >8% round-trip fee-drag protection and 70/30 walk-forward empirical weight calibration.",
      "4 versioned strategies (VWAP Breakout & Retest, Opening Range Breakout, Momentum Pullback, Trend Continuation) + 5m bar signal deduplication.",
      "13-check synchronous OptionsRiskEngine, 6 automated exit triggers (15:45 ET / 12:45 ET early-close EOD flatten), 8-Gate Readiness Scorecard & 16:05 ET RTH Digest.",
    ],
  },
  {
    id: "scalping",
    label: "Crypto & Equities",
    badge: "Multi-Instrument",
    headline: "Cost-Aware Spot Scalping & Intraday Session Momentum",
    summary:
      "Dedicated low-latency market-data and execution runtime (scalper-engine) across 24/7 crypto spot pairs and U.S. regular-session equities.",
    venues: ["Coinbase Advanced Trade (CDP ES256 + Public/User WS)", "Alpaca Markets (U.S. Equities Paper & Live)"],
    highlights: [
      "Built-in ema_scalper (L2 order-book imbalance + net fee/spread/slippage edge gate), crypto_momentum, and equity_session_momentum strategies.",
      "Synchronous 18-check RiskEngine enforcing feed freshness (<=15s), spread/slippage caps, daily loss limits, and high-water-mark drawdown halts.",
      "3-Stage Rollout: Paper L2 book-walking simulation -> Coinbase Sandbox real POST /orders/preview fee-tier validation -> Triple-Gated Live execution.",
      "Continuous ExchangeReconciler comparing exchange balances against local fills and halting immediately on base-balance drift.",
    ],
  },
  {
    id: "mlops",
    label: "AI Studio & MLOps",
    badge: "Zero-Pickle JSON",
    headline: "Purged Walk-Forward ML, Champion/Challenger & Drift Auto-Fallback",
    summary:
      "10-section AI Trading Studio plus an isolated Options AI/ML Research Lab — strictly advisory with zero direct order-execution authority.",
    venues: ["LightGBM / HistGBDT", "XGBoost", "Random Forest", "Calibrated Logistic Regression", "Read-Only Grounded GenAI"],
    highlights: [
      "Purged & embargoed walk-forward cross-validation over pure Regular Trading Hours (09:30–16:00 ET) and 24/7 crypto datasets.",
      "Champion vs. Challenger multi-algorithm retrainer promoting validated out-of-sample Brier improvements strictly to PAPER mode.",
      "Continuous 5-bin Feature & Prediction PSI + Realized Brier Monitor that automatically falls back to deterministic rule-only scoring on regime drift.",
      "SHA-256-verified pure UTF-8 JSON model artifacts (zero pickle/joblib) and database-grounded GenAI market, fee-drag, and risk summaries.",
    ],
  },
  {
    id: "security",
    label: "Security & Ledger",
    badge: "Non-Custodial",
    headline: "Defense-in-Depth Custody Isolation, Cryptography & Exact Accounting",
    summary:
      "Funds remain 100% in your own brokerage or exchange accounts. Both live execution switches ship disabled by default across code and templates.",
    venues: ["AES-256-GCM KeyRing", "HttpOnly + Double-Submit CSRF", "RFC 6238 TOTP 2FA", "NUMERIC(38,18) Ledger"],
    highlights: [
      "Automatic withdrawal-key rejection: any exchange API key with transfer/withdrawal permission (can_transfer == true) is refused at connection.",
      "Zero tokens or secrets in localStorage/sessionStorage; Argon2id password hashing, rotating refresh sessions, and 8 single-use 2FA recovery codes.",
      "Exact Python Decimal & PostgreSQL NUMERIC(38,18) accounting mutated strictly from confirmed fills; timed-out live orders quarantine in UNKNOWN (never blindly retried).",
      "AST-enforced domain firewall and independent Scalping vs. Options Emergency Kill Switches (preserving reduce-only sell_to_close exits).",
    ],
  },
];

const ONBOARDING_STEPS = [
  {
    step: "01",
    title: "Verify Email & Enable TOTP 2FA",
    detail: "Confirm your email token and enroll an authenticator app (with 8 single-use recovery codes) in Settings.",
  },
  {
    step: "02",
    title: "Simulate in Isolated Paper & Walk-Forward Labs",
    detail: "Run T+1 settled-cash Options paper trades, L2 Crypto paper bots, and purged walk-forward tournaments (hypothetical, zero capital at risk).",
  },
  {
    step: "03",
    title: "Connect Trade-Only Non-Custodial Venues",
    detail: "Seal Coinbase, Alpaca, tastytrade, Tradier, or IBKR credentials in the AES-256-GCM KeyRing vault (withdrawal permissions blocked).",
  },
  {
    step: "04",
    title: "Pass 8-Gate Readiness Before Any Live Order",
    detail: "Complete the 20-trade RTH Paper Soak, positive net-after-fee expectancy, dry-run fee check, and typed risk authorization.",
  },
];

const WORKSPACES = [
  { icon: Activity, name: "Scalping Trading", desc: "Crypto & U.S. Equities bots, L2 charts & tape" },
  { icon: LineChart, name: "Options Trading", desc: "15-page scanner, chain, OMS, tournament & RTH digest" },
  { icon: Sparkles, name: "AI/ML Research Lab", desc: "10-tab Studio, Champion/Challenger & PSI drift" },
  { icon: Coins, name: "Market Intelligence", desc: "Contract specs, fee tiers & options regime flow" },
  { icon: Lock, name: "System Administration", desc: "KeyRing vault, TOTP 2FA, kill switches & audit" },
];

export function AuthPlatformShowcase({ mode }: { mode: "login" | "register" }) {
  const [activeTab, setActiveTab] = useState<PillarId>("options");
  const current = PILLARS.find((p) => p.id === activeTab) ?? PILLARS[0];

  return (
    <div
      data-testid="auth-platform-showcase"
      className="flex flex-col justify-between space-y-6 rounded-2xl border border-border bg-surface/60 p-6 lg:p-8"
    >
      <div className="space-y-5">
        {/* Brand & Safety Posture Header */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-sky-500/35 bg-sky-500/15 text-sky-300">
              <Layers className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="text-base font-bold tracking-tight text-white">SCALPER</span>
                <span className="rounded border border-violet-500/35 bg-violet-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-violet-200">
                  MULTI-DOMAIN QUANT SUITE
                </span>
              </div>
              <div className="font-mono text-[11px] uppercase tracking-wider text-slate-400">
                Crypto Spot · U.S. Equities · Options Day Trading · MLOps
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="emerald">Non-Custodial</Badge>
            <Badge variant="sky">Paper-First Default</Badge>
            <Badge variant="amber">No Profit Guarantees</Badge>
          </div>
        </div>

        {/* Hero Headline */}
        <div className="space-y-2">
          <h1 className="text-xl font-bold tracking-tight text-white sm:text-2xl">
            {mode === "login"
              ? "Two Strictly Isolated Execution Engines. Five Quantitative Workspaces."
              : "Institutional-Grade Paper Simulation, Risk Governance & Multi-Broker Execution."}
          </h1>
          <p className="text-xs leading-relaxed text-slate-300 sm:text-sm">
            {mode === "login"
              ? "Operate algorithmic Crypto & U.S. Equities scalping alongside a completely separated single-leg Options Day-Trading environment—backed by synchronous deterministic risk engines, purged walk-forward ML, and exact Decimal accounting."
              : "Every account starts in 100% isolated paper simulation with real-time market feeds, T+1 settled-cash accounting, and purged walk-forward backtesting. Live order execution is disabled by default across both trading domains."}
          </p>
        </div>

        {/* 4 Compact Architecture Metric Tiles */}
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <div className="rounded-xl border border-border bg-elevated/50 p-3">
            <div className="font-mono text-sm font-bold text-sky-300">5 Venues</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              Coinbase, Alpaca, tastytrade, Tradier &amp; IBKR
            </div>
          </div>
          <div className="rounded-xl border border-border bg-elevated/50 p-3">
            <div className="font-mono text-sm font-bold text-emerald-300">18 + 13 Checks</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              Independent Scalping &amp; Options pre-trade gates
            </div>
          </div>
          <div className="rounded-xl border border-border bg-elevated/50 p-3">
            <div className="font-mono text-sm font-bold text-violet-300">PSI + Brier</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              Live ML drift monitor &amp; rule-only auto-fallback
            </div>
          </div>
          <div className="rounded-xl border border-border bg-elevated/50 p-3">
            <div className="font-mono text-sm font-bold text-amber-300">8 Live Gates</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              20-trade RTH soak, MFA &amp; dry-run fee check
            </div>
          </div>
        </div>

        {/* Interactive 4-Pillar Capability Tabs */}
        <div className="space-y-3">
          <div
            role="tablist"
            aria-label="Platform capability pillars"
            data-testid="auth-showcase-tabs"
            className="grid grid-cols-2 gap-1.5 rounded-xl border border-border bg-background/70 p-1.5 sm:grid-cols-4"
          >
            {PILLARS.map((p) => {
              const selected = p.id === current.id;
              return (
                <button
                  key={p.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-testid={`auth-pillar-tab-${p.id}`}
                  onClick={() => setActiveTab(p.id)}
                  className={`rounded-lg px-2.5 py-2 text-left text-xs font-semibold transition-colors ${
                    selected
                      ? "border border-sky-500/40 bg-sky-500/15 text-sky-100"
                      : "text-slate-400 hover:bg-elevated/50 hover:text-slate-200"
                  }`}
                >
                  <div className="truncate">{p.label}</div>
                  <div className="font-mono text-[10px] font-normal opacity-75">{p.badge}</div>
                </button>
              );
            })}
          </div>

          <div
            data-testid={`auth-pillar-panel-${current.id}`}
            className="rounded-xl border border-border bg-elevated/35 p-4 space-y-3"
          >
            <div className="space-y-1">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-bold text-white">{current.headline}</h2>
                <Badge variant="neutral">{current.badge}</Badge>
              </div>
              <p className="text-xs text-slate-300">{current.summary}</p>
            </div>

            <div className="flex flex-wrap gap-1.5">
              {current.venues.map((v) => (
                <span
                  key={v}
                  className="rounded-md border border-sky-500/25 bg-sky-500/10 px-2 py-0.5 font-mono text-[11px] text-sky-200"
                >
                  {v}
                </span>
              ))}
            </div>

            <ul className="space-y-2 text-xs leading-relaxed text-slate-300">
              {current.highlights.map((item) => (
                <li key={item} className="flex items-start gap-2">
                  <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>

      {/* Mode-specific Footer Section */}
      {mode === "register" ? (
        <div
          data-testid="auth-onboarding-roadmap"
          className="rounded-xl border border-border bg-background/60 p-4 space-y-2.5"
        >
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            4-Stage Safe Onboarding &amp; Paper-to-Live Progression
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2">
            {ONBOARDING_STEPS.map((s) => (
              <div
                key={s.step}
                className="rounded-lg border border-border/80 bg-surface/70 p-2.5 text-xs"
              >
                <div className="font-mono text-[11px] font-bold text-sky-300">
                  STEP {s.step} — {s.title}
                </div>
                <div className="mt-0.5 text-[11px] leading-relaxed text-slate-400">{s.detail}</div>
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div
          data-testid="auth-workspaces-strip"
          className="rounded-xl border border-border bg-background/60 p-4 space-y-2.5"
        >
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
            <BrainCircuit className="h-4 w-4 text-violet-300" />
            5 Unified Dashboard Environments
          </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {WORKSPACES.map((w) => {
              const Icon = w.icon;
              return (
                <div
                  key={w.name}
                  className="flex items-start gap-2 rounded-lg border border-border/80 bg-surface/70 p-2 text-xs"
                >
                  <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-400" />
                  <div>
                    <div className="font-semibold text-slate-200">{w.name}</div>
                    <div className="text-[11px] text-slate-400">{w.desc}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
