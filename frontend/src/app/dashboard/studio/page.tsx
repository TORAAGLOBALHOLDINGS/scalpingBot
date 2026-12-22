"use client";

import {
  Activity,
  ArrowUpRight,
  Award,
  BookOpen,
  Bot,
  Coins,
  Cpu,
  Database,
  FlaskConical,
  GitBranch,
  KeyRound,
  LayoutGrid,
  Moon,
  Rocket,
  Scale,
  Settings,
  Sparkles,
  Sun,
} from "lucide-react";
import Link from "next/link";
import React, { useCallback, useEffect, useState } from "react";
import { AICommandOverviewPanel } from "@/components/studio/ai-command-overview-panel";
import { AIProviderSettingsPanel } from "@/components/studio/ai-provider-settings-panel";
import { DataFeaturesPanel } from "@/components/studio/data-features-panel";
import {
  AIAgentsApprovalPanel,
  GoldTradingPanel,
} from "@/components/studio/gold-and-agents-panel";
import {
  AIStrategyComparisonPanel,
  TradeJournalAndReviewPanel,
} from "@/components/studio/journal-and-comparison-panel";
import { MlExperimentsPanel } from "@/components/studio/ml-experiments-panel";
import { RegistryDeployMonitorPanel } from "@/components/studio/registry-deploy-monitor-panel";
import { StrategyLabPanel } from "@/components/studio/strategy-lab-panel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type {
  StudioDataset,
  StudioDeployment,
  StudioExperiment,
  StudioFeatureSet,
  StudioOverviewResponse,
  StudioProject,
  StudioRegisteredModel,
  StudioSectionId,
  StudioStrategy,
  StudioTheme,
  VisualGraphSpec,
} from "@/lib/studio-types";

type StudioNavItem = {
  id: StudioSectionId;
  label: string;
  description: string;
  standaloneHref?: string;
  icon: React.ComponentType<{ className?: string }>;
};

const STUDIO_NAV_GROUPS: Array<{
  id: string;
  title: string;
  items: StudioNavItem[];
}> = [
  {
    id: "ai-desks",
    title: "AI Agents & Trading Desks",
    items: [
      {
        id: "ai-overview",
        label: "AI Command Center",
        description: "Unified active mode, Gold snapshot, Options watchlist, AI spend & candle-close sweep.",
        standaloneHref: "/dashboard/ai-overview",
        icon: Activity,
      },
      {
        id: "gold-trading",
        label: "Gold Trading",
        description: "Multi-timeframe XAU/USD candlesticks, Smart Money Concepts & London/NY session desk.",
        standaloneHref: "/dashboard/gold",
        icon: Coins,
      },
      {
        id: "ai-agents",
        label: "AI Agents",
        description: "Versioned 5-agent orchestrator & 3-mode Trade Approval Gateway.",
        standaloneHref: "/dashboard/agents",
        icon: Bot,
      },
      {
        id: "trade-journal",
        label: "Trade Journal & Reviews",
        description: "Synchronized Spot, Gold & Options MFE/MAE ledger and advisory AI trade reviews.",
        standaloneHref: "/dashboard/journal",
        icon: BookOpen,
      },
      {
        id: "ai-comparison",
        label: "AI Strategy Comparison",
        description: "Causal Without-AI vs. AI-Validated vs. Multi-Provider backtests net of AI API costs.",
        standaloneHref: "/dashboard/journal",
        icon: Scale,
      },
    ],
  },
  {
    id: "mlops-pipeline",
    title: "MLOps & Strategy Pipeline",
    items: [
      {
        id: "overview",
        label: "Overview",
        description: "Chronological ML project, SHA-256 dataset, experiment, registry & deployment summary.",
        icon: LayoutGrid,
      },
      {
        id: "strategy-lab",
        label: "Strategy Lab",
        description: "Visual DAG builder and isolated Python strategy sandbox with automated unit tests.",
        icon: GitBranch,
      },
      {
        id: "data-features",
        label: "Data & Features",
        description: "Versioned OHLCV datasets and 31-feature causal anti-leakage pipelines.",
        icon: Database,
      },
      {
        id: "ml-studio",
        label: "ML Studio",
        description: "Purged walk-forward XGBoost, LightGBM, Random Forest & Logistic model training.",
        icon: Cpu,
      },
      {
        id: "experiments",
        label: "Experiment Tracking",
        description: "Hyperparameter optimization runs, OOS fold metrics & Brier calibration scores.",
        icon: FlaskConical,
      },
      {
        id: "genai",
        label: "GenAI Studio",
        description: "Read-only grounded research assistant over stored Studio experiments & metrics.",
        icon: Sparkles,
      },
      {
        id: "registry",
        label: "Model Registry",
        description: "Immutable pure-JSON model artifacts (SHA-256 verified, zero pickle).",
        icon: Award,
      },
      {
        id: "deployments",
        label: "Deployment Center",
        description: "7-gate paper/live model promotion and 1-click deployment rollback.",
        icon: Rocket,
      },
      {
        id: "monitoring",
        label: "Model Monitoring",
        description: "15-minute diurnal feature/prediction PSI drift & latency telemetry.",
        icon: Activity,
      },
    ],
  },
  {
    id: "governance",
    title: "Vault & Studio Config",
    items: [
      {
        id: "ai-providers",
        label: "AI Provider Settings",
        description: "Encrypted OpenAI & Google Gemini API key vault, model discovery & USD spend caps.",
        standaloneHref: "/dashboard/ai-providers",
        icon: KeyRound,
      },
      {
        id: "settings",
        label: "Settings",
        description: "Studio drift alert thresholds, runtime sandbox flags, and theme configuration.",
        icon: Settings,
      },
    ],
  },
];

const ALL_STUDIO_TABS: StudioNavItem[] = STUDIO_NAV_GROUPS.flatMap((g) => g.items);
const VALID_STUDIO_TAB_IDS = new Set<StudioSectionId>(ALL_STUDIO_TABS.map((t) => t.id));

const FALLBACK_GRAPH: VisualGraphSpec = {
  nodes: [
    {
      id: "md_1",
      type: "market_data",
      label: "BTC/USD Market Stream",
      position: { x: 40, y: 120 },
      params: { symbol: "BTC/USD", interval: "1m" },
    },
    {
      id: "ind_ema_fast",
      type: "indicator",
      label: "EMA Fast (9)",
      position: { x: 240, y: 60 },
      params: { indicator: "ema", period: 9 },
    },
    {
      id: "ind_ema_slow",
      type: "indicator",
      label: "EMA Slow (21)",
      position: { x: 240, y: 160 },
      params: { indicator: "ema", period: 21 },
    },
    {
      id: "entry_1",
      type: "entry_condition",
      label: "Trend Entry",
      position: { x: 460, y: 120 },
      params: { combiner: "all", left_gt_right: true },
    },
    {
      id: "sl_1",
      type: "stop_loss",
      label: "Stop Loss (0.25%)",
      position: { x: 680, y: 80 },
      params: { mode: "fixed_pct", value: 0.25 },
    },
    {
      id: "tp_1",
      type: "take_profit",
      label: "Take Profit (0.45%)",
      position: { x: 680, y: 160 },
      params: { mode: "fixed_pct", value: 0.45 },
    },
  ],
  edges: [
    { source: "md_1", target: "ind_ema_fast" },
    { source: "md_1", target: "ind_ema_slow" },
    { source: "ind_ema_fast", target: "entry_1" },
    { source: "ind_ema_slow", target: "entry_1" },
    { source: "entry_1", target: "sl_1" },
    { source: "entry_1", target: "tp_1" },
  ],
};

export default function AITradingStudioPage() {
  const [activeTab, setActiveTab] = useState<StudioSectionId>("overview");
  const [theme, setTheme] = useState<StudioTheme>("dark");

  const [overview, setOverview] = useState<StudioOverviewResponse | null>(null);
  const [projects, setProjects] = useState<StudioProject[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<StudioDataset[]>([]);
  const [featureSets, setFeatureSets] = useState<StudioFeatureSet[]>([]);
  const [strategies, setStrategies] = useState<StudioStrategy[]>([]);
  const [experiments, setExperiments] = useState<StudioExperiment[]>([]);
  const [models, setModels] = useState<StudioRegisteredModel[]>([]);
  const [deployments, setDeployments] = useState<StudioDeployment[]>([]);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("scalper_studio_theme");
      if (saved === "light" || saved === "dark") {
        setTheme(saved);
      }
    } catch {
      // ignore storage errors
    }
    const syncTabFromUrl = () => {
      if (typeof window === "undefined") return;
      const rawTab = new URLSearchParams(window.location.search).get("tab") as StudioSectionId | null;
      if (rawTab && VALID_STUDIO_TAB_IDS.has(rawTab)) {
        setActiveTab(rawTab);
      }
    };
    syncTabFromUrl();
    window.addEventListener("popstate", syncTabFromUrl);
    return () => window.removeEventListener("popstate", syncTabFromUrl);
  }, []);

  const selectStudioTab = useCallback((nextTab: StudioSectionId) => {
    setActiveTab(nextTab);
    if (typeof window !== "undefined") {
      try {
        const url = new URL(window.location.href);
        if (nextTab === "overview") {
          url.searchParams.delete("tab");
        } else {
          url.searchParams.set("tab", nextTab);
        }
        window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
      } catch {
        // ignore URL update errors in non-browser environments
      }
    }
  }, []);

  const handleThemeChange = (next: StudioTheme) => {
    setTheme(next);
    try {
      window.localStorage.setItem("scalper_studio_theme", next);
    } catch {
      // ignore
    }
  };

  const loadAllStudioState = useCallback(async () => {
    const [ov, prj, ds, fs, st, ex, md, dp] = await Promise.all([
      apiFetch<StudioOverviewResponse>("/api/studio/overview").catch(() => null),
      apiFetch<StudioProject[]>("/api/studio/projects").catch(() => []),
      apiFetch<StudioDataset[]>("/api/studio/datasets").catch(() => []),
      apiFetch<StudioFeatureSet[]>("/api/studio/features").catch(() => []),
      apiFetch<StudioStrategy[]>("/api/studio/strategies").catch(() => []),
      apiFetch<StudioExperiment[]>("/api/studio/experiments").catch(() => []),
      apiFetch<StudioRegisteredModel[]>("/api/studio/models").catch(() => []),
      apiFetch<StudioDeployment[]>("/api/studio/deployments").catch(() => []),
    ]);
    if (ov) setOverview(ov);
    setProjects(prj);
    setDatasets(ds);
    setFeatureSets(fs);
    setStrategies(st);
    setExperiments(ex);
    setModels(md);
    setDeployments(dp);
    setSelectedProjectId((curr) => curr || prj[0]?.id || null);
  }, []);

  useEffect(() => {
    void loadAllStudioState();
  }, [loadAllStudioState]);

  // Poll active jobs when training/HPO runs are pending or running
  useEffect(() => {
    const hasRunning = experiments.some(
      (e) => e.status === "pending" || e.status === "running"
    );
    if (!hasRunning) return;
    const timer = setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      void loadAllStudioState();
    }, 3000);
    return () => clearInterval(timer);
  }, [experiments, loadAllStudioState]);

  const isLight = theme === "light";
  const instruments = overview?.instruments.map((i) => i.symbol) || [
    "BTC/USD",
    "ETH/USD",
    "SOL/USD",
    "BTC/USDT",
  ];

  const shellClass = isLight
    ? "rounded-2xl border border-slate-300 bg-slate-100 p-4 text-slate-900 shadow-sm"
    : "rounded-2xl border border-border bg-background/60 p-4 text-slate-100";

  return (
    <div data-studio-theme={theme} className={shellClass}>
      {/* Studio Header Bar */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-slate-700/40 pb-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-lg font-bold tracking-tight">
              AI Trading Studio — ML, Strategy, GenAI & MLOps Workbench
            </h1>
            <Badge variant="sky">v0.4.0</Badge>
          </div>
          <p className="text-xs text-slate-400">
            End-to-end chronological ML research, isolated Strategy Lab, grounded GenAI assistant, immutable registry, and gated deployment.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={overview?.active_jobs ? "amber" : "emerald"}>
            Active Worker Jobs: {overview?.active_jobs ?? 0}
          </Badge>
          <Button
            size="sm"
            variant="secondary"
            aria-label="Toggle Studio theme"
            onClick={() => handleThemeChange(isLight ? "dark" : "light")}
          >
            {isLight ? (
              <>
                <Moon className="mr-1.5 h-3.5 w-3.5" />
                Dark Theme
              </>
            ) : (
              <>
                <Sun className="mr-1.5 h-3.5 w-3.5" />
                Light Theme
              </>
            )}
          </Button>
        </div>
      </div>

      {/* Grouped 3-Track Studio Sub-Navigation (URL-synced via ?tab=) */}
      <nav
        aria-label="AI Trading Studio sections"
        className="mb-4 space-y-2.5 border-b border-slate-700/40 pb-3.5"
      >
        <div className="grid grid-cols-1 gap-2.5 xl:grid-cols-12">
          {STUDIO_NAV_GROUPS.map((group) => {
            const colSpan =
              group.id === "mlops-pipeline"
                ? "xl:col-span-6"
                : group.id === "ai-desks"
                  ? "xl:col-span-4"
                  : "xl:col-span-2";
            return (
              <div
                key={group.id}
                data-testid={`studio-nav-group-${group.id}`}
                className={`rounded-xl border p-2.5 ${colSpan} ${
                  isLight
                    ? "border-slate-300 bg-white/80"
                    : "border-slate-800 bg-slate-950/40"
                }`}
              >
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                  {group.title}
                </div>
                <div className="flex flex-wrap gap-1">
                  {group.items.map((tab) => {
                    const Icon = tab.icon;
                    const active = activeTab === tab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        onClick={() => selectStudioTab(tab.id)}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition ${
                          active
                            ? "border border-sky-500/40 bg-sky-500/20 text-sky-300"
                            : isLight
                              ? "bg-slate-100 text-slate-700 hover:bg-slate-200"
                              : "bg-surface text-slate-400 hover:bg-elevated hover:text-slate-100"
                        }`}
                      >
                        <Icon className="h-3.5 w-3.5" />
                        <span>{tab.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>

        {(() => {
          const currentMeta = ALL_STUDIO_TABS.find((t) => t.id === activeTab);
          if (!currentMeta) return null;
          return (
            <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-400">
              <span>{currentMeta.description}</span>
              {currentMeta.standaloneHref && (
                <Link
                  href={currentMeta.standaloneHref}
                  className="inline-flex items-center gap-1 font-medium text-sky-400 hover:underline"
                >
                  <span>Open Dedicated Full-Screen Desk</span>
                  <ArrowUpRight className="h-3.5 w-3.5" />
                </Link>
              )}
            </div>
          );
        })()}
      </nav>

      {/* 1. OVERVIEW */}
      {activeTab === "overview" && (
        <div className="space-y-5">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
            {[
              ["ML Projects", projects.length, "ml-studio"],
              ["Datasets", datasets.length, "data-features"],
              ["Feature Sets", featureSets.length, "data-features"],
              ["Strategies", strategies.length, "strategy-lab"],
              ["Experiments", experiments.length, "experiments"],
              ["Registry Models", models.length, "registry"],
              ["Deployments", deployments.length, "deployments"],
            ].map(([lbl, cnt, navTarget]) => (
              <button
                key={String(lbl)}
                type="button"
                onClick={() => selectStudioTab(navTarget as StudioSectionId)}
                className={`rounded-xl border p-3.5 text-left transition hover:border-sky-500/50 ${
                  isLight ? "border-slate-300 bg-white" : "border-border bg-surface"
                }`}
              >
                <div className="text-[11px] text-slate-400">{lbl}</div>
                <div className="mt-1 font-mono text-2xl font-bold">{cnt}</div>
              </button>
            ))}
          </div>

          <div
            className={`rounded-xl border p-4 ${
              isLight ? "border-slate-300 bg-white" : "border-border bg-surface"
            }`}
          >
            <div className="mb-3 text-sm font-semibold">
              End-to-End Quantitative Research & MLOps Workflow
            </div>
            <div className="grid gap-3 md:grid-cols-3 lg:grid-cols-6">
              {[
                ["1. Data & Features", "Create SHA-256 versioned datasets & zero-leakage causal features", "data-features"],
                ["2. Strategy Lab", "Design visual DAG, Python, or GenAI-assisted strategies", "strategy-lab"],
                ["3. ML & HPO", "Train Logistic, RF, XGBoost, LightGBM & Neural models asynchronously", "ml-studio"],
                ["4. Evaluation", "Compare purged validation, walk-forward & OOS net-of-cost P&L", "experiments"],
                ["5. Model Registry", "Register immutable versions & approve deployment readiness", "registry"],
                ["6. Deploy & Monitor", "Roll out to Paper/Sandbox/Gated Live with PSI drift alerts", "deployments"],
              ].map(([title, desc, target]) => (
                <div
                  key={title}
                  className="flex flex-col justify-between rounded-lg border border-slate-800/70 bg-slate-900/40 p-3 text-xs"
                >
                  <div>
                    <div className="font-semibold text-sky-300">{title}</div>
                    <p className="mt-1 text-[11px] text-slate-400">{desc}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    className="mt-3 w-full"
                    onClick={() => setActiveTab(target as StudioSectionId)}
                  >
                    Open
                  </Button>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* 2. STRATEGY LAB */}
      {activeTab === "strategy-lab" && (
        <StrategyLabPanel
          isLight={isLight}
          defaultGraph={overview?.capabilities.default_visual_graph || FALLBACK_GRAPH}
          strategies={strategies}
          datasets={datasets}
          instruments={instruments}
          selectedProjectId={selectedProjectId}
          onRefresh={loadAllStudioState}
        />
      )}

      {/* 3. DATA & FEATURES */}
      {activeTab === "data-features" && (
        <DataFeaturesPanel
          isLight={isLight}
          datasets={datasets}
          featureSets={featureSets}
          featureCatalog={overview?.capabilities.feature_catalog || []}
          instruments={instruments}
          selectedProjectId={selectedProjectId}
          onRefresh={loadAllStudioState}
        />
      )}

      {/* 4 & 5. ML STUDIO & EXPERIMENT TRACKING */}
      {(activeTab === "ml-studio" || activeTab === "experiments") && (
        <MlExperimentsPanel
          mode={activeTab}
          isLight={isLight}
          projects={projects}
          datasets={datasets}
          featureSets={featureSets}
          experiments={experiments}
          algorithms={
            overview?.capabilities.algorithms || [
              {
                model_type: "xgboost",
                display_name: "XGBoost",
                tasks: ["classification", "regression"],
                native_installed: true,
                engine: "xgboost",
                default_hyperparams: {},
              },
              {
                model_type: "logreg",
                display_name: "Logistic / Ridge Linear",
                tasks: ["classification", "regression"],
                native_installed: true,
                engine: "scikit-learn",
                default_hyperparams: {},
              },
              {
                model_type: "random_forest",
                display_name: "Random Forest",
                tasks: ["classification", "regression"],
                native_installed: true,
                engine: "scikit-learn",
                default_hyperparams: {},
              },
              {
                model_type: "lightgbm",
                display_name: "LightGBM (Leaf-Wise GBDT)",
                tasks: ["classification", "regression"],
                native_installed: false,
                engine: "xgboost-hist-lossguide-compat",
                default_hyperparams: {},
              },
              {
                model_type: "pytorch_mlp",
                display_name: "PyTorch / Deep MLP Neural Interface",
                tasks: ["classification", "regression"],
                native_installed: true,
                engine: "numpy-mlp-neural-adapter",
                default_hyperparams: {},
              },
            ]
          }
          instruments={instruments}
          selectedProjectId={selectedProjectId}
          onSelectProject={(id) => setSelectedProjectId(id)}
          onRefresh={loadAllStudioState}
        />
      )}

      {/* GOLD TRADING & AI AGENTS / APPROVAL GATEWAY */}
      {activeTab === "ai-overview" && <AICommandOverviewPanel isLight={isLight} />}
      {activeTab === "gold-trading" && <GoldTradingPanel isLight={isLight} />}
      {activeTab === "ai-agents" && <AIAgentsApprovalPanel isLight={isLight} />}
      {activeTab === "trade-journal" && <TradeJournalAndReviewPanel isLight={isLight} />}
      {activeTab === "ai-comparison" && <AIStrategyComparisonPanel isLight={isLight} />}

      {/* AI PROVIDER SETTINGS */}
      {activeTab === "ai-providers" && <AIProviderSettingsPanel isLight={isLight} />}

      {/* 6 - 10. GENAI, REGISTRY, DEPLOYMENTS, MONITORING, SETTINGS */}
      {(activeTab === "genai" ||
        activeTab === "registry" ||
        activeTab === "deployments" ||
        activeTab === "monitoring" ||
        activeTab === "settings") && (
        <RegistryDeployMonitorPanel
          mode={activeTab}
          isLight={isLight}
          theme={theme}
          onToggleTheme={handleThemeChange}
          overview={overview}
          models={models}
          strategies={strategies}
          deployments={deployments}
          instruments={instruments}
          selectedProjectId={selectedProjectId}
          onRefresh={loadAllStudioState}
          onNavigateTab={(t) => selectStudioTab(t)}
        />
      )}
    </div>
  );
}
