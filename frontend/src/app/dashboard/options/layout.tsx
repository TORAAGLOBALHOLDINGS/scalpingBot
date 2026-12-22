"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import React from "react";
import { cn } from "@/lib/utils";

const OPTIONS_PAGES = [
  { href: "/dashboard/options", label: "Overview" },
  { href: "/dashboard/options/scanner", label: "Market Scanner" },
  { href: "/dashboard/options/chain", label: "Options Chain" },
  { href: "/dashboard/options/analysis", label: "Contract Analysis" },
  { href: "/dashboard/options/ai-agent", label: "AI Agent" },
  { href: "/dashboard/options/strategies", label: "Strategies" },
  { href: "/dashboard/options/execution", label: "Trade Execution" },
  { href: "/dashboard/options/positions", label: "Positions" },
  { href: "/dashboard/options/orders", label: "Orders" },
  { href: "/dashboard/options/paper", label: "Paper Trading" },
  { href: "/dashboard/options/backtesting", label: "Backtesting" },
  { href: "/dashboard/options/research", label: "AI/ML Research" },
  { href: "/dashboard/options/journal", label: "Trade Journal" },
  { href: "/dashboard/options/performance", label: "Performance" },
  { href: "/dashboard/options/risk", label: "Risk Management" },
  { href: "/dashboard/options/account", label: "Account Configuration" },
  { href: "/dashboard/options/brokerage", label: "Brokerage Settings" },
];

const PLANNED_PAGES: string[] = [];

export default function OptionsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-violet-500/30 bg-violet-500/5 px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-xs font-semibold uppercase tracking-wider text-violet-300">
              Options Trading Environment
            </div>
            <p className="text-[11px] text-slate-400">
              Fully separate from Scalping: own brokerage, balances, risk limits, kill switch and
              orders. Long calls/puts only.
            </p>
          </div>
        </div>
        <nav aria-label="Options navigation" className="mt-3 flex flex-wrap gap-1.5">
          {OPTIONS_PAGES.map((p) => {
            const active = pathname === p.href;
            return (
              <Link
                key={p.href}
                href={p.href}
                className={cn(
                  "rounded-md px-2.5 py-1 text-xs font-medium transition-colors",
                  active
                    ? "bg-violet-500/20 text-violet-200 border border-violet-500/40"
                    : "text-slate-300 hover:bg-elevated border border-transparent"
                )}
              >
                {p.label}
              </Link>
            );
          })}
          {PLANNED_PAGES.map((label) => (
            <span
              key={label}
              title="Planned in an upcoming Options milestone"
              aria-disabled="true"
              className="cursor-not-allowed rounded-md border border-dashed border-slate-700 px-2.5 py-1 text-xs text-slate-500"
            >
              {label}
            </span>
          ))}
        </nav>
      </div>
      {children}
    </div>
  );
}
