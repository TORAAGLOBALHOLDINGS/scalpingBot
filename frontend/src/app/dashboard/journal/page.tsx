"use client";

import { BookOpen, Columns2, Scale } from "lucide-react";
import React, { useState } from "react";
import {
  AIStrategyComparisonPanel,
  TradeJournalAndReviewPanel,
} from "@/components/studio/journal-and-comparison-panel";

type JournalWorkspaceTab = "journal" | "comparison" | "split";

export default function TradeJournalAndReviewsPage() {
  const [activeView, setActiveView] = useState<JournalWorkspaceTab>("journal");

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3">
        <div>
          <h1 className="text-base font-bold text-white">
            Trade Journal, Advisory AI Coaching &amp; Strategy Benchmarking
          </h1>
          <p className="text-xs text-slate-400">
            Switch between post-trade MFE/MAE journaling &amp; AI reviews and causal Without-AI vs.
            AI-Validated strategy backtest comparisons.
          </p>
        </div>

        <div
          role="tablist"
          aria-label="Journal workspace views"
          className="inline-flex flex-wrap gap-1 rounded-lg border border-slate-800 bg-slate-950/70 p-1"
        >
          {[
            { id: "journal" as const, label: "Trade Journal & AI Reviews", icon: BookOpen },
            { id: "comparison" as const, label: "AI Strategy Comparison", icon: Scale },
            { id: "split" as const, label: "Split View (Both)", icon: Columns2 },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = activeView === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setActiveView(tab.id)}
                className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition ${
                  active
                    ? "border border-sky-500/40 bg-sky-500/20 text-sky-300"
                    : "text-slate-400 hover:bg-elevated hover:text-slate-100"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {(activeView === "journal" || activeView === "split") && <TradeJournalAndReviewPanel />}
      {(activeView === "comparison" || activeView === "split") && <AIStrategyComparisonPanel />}
    </div>
  );
}
