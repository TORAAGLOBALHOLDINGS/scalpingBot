"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import React from "react";
import { cn } from "@/lib/utils";

type OptionsNavItem = { href: string; label: string };
type OptionsNavGroup = { id: string; title: string; items: OptionsNavItem[] };

const OPTIONS_NAV_GROUPS: OptionsNavGroup[] = [
  {
    id: "market",
    title: "1. Market & Chains",
    items: [
      { href: "/dashboard/options", label: "Overview" },
      { href: "/dashboard/options/scanner", label: "Market Scanner" },
      { href: "/dashboard/options/chain", label: "Options Chain" },
      { href: "/dashboard/options/analysis", label: "Contract Analysis" },
    ],
  },
  {
    id: "execution",
    title: "2. Trade & Manage",
    items: [
      { href: "/dashboard/options/ai-agent", label: "AI Agent" },
      { href: "/dashboard/options/strategies", label: "Strategies" },
      { href: "/dashboard/options/execution", label: "Trade Execution" },
      { href: "/dashboard/options/positions", label: "Positions" },
      { href: "/dashboard/options/orders", label: "Orders" },
    ],
  },
  {
    id: "research",
    title: "3. Simulate & Research",
    items: [
      { href: "/dashboard/options/paper", label: "Paper Trading" },
      { href: "/dashboard/options/backtesting", label: "Backtesting" },
      { href: "/dashboard/options/research", label: "AI/ML Research" },
      { href: "/dashboard/options/journal", label: "Trade Journal" },
      { href: "/dashboard/options/performance", label: "Performance" },
    ],
  },
  {
    id: "setup",
    title: "4. Risk & Setup",
    items: [
      { href: "/dashboard/options/risk", label: "Risk Management" },
      { href: "/dashboard/options/account", label: "Account Configuration" },
      { href: "/dashboard/options/brokerage", label: "Brokerage Settings" },
    ],
  },
];

export default function OptionsLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const activeGroup = OPTIONS_NAV_GROUPS.find((g) => g.items.some((p) => p.href === pathname));
  const activePage = activeGroup?.items.find((p) => p.href === pathname);

  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-violet-500/30 bg-violet-500/5 px-4 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-semibold uppercase tracking-wider text-violet-300">
                Options Trading Environment
              </span>
              {activeGroup && activePage && (
                <span className="rounded border border-violet-500/30 bg-violet-500/15 px-2 py-0.5 font-mono text-[11px] text-violet-200">
                  {activeGroup.title.replace(/^\d+\.\s*/, "")} → {activePage.label}
                </span>
              )}
            </div>
            <p className="mt-0.5 text-[11px] text-slate-400">
              Fully isolated from Scalping: independent brokerage, balances, 13-check risk engine,
              kill switch, and OMS. Single-leg long Calls/Puts only.
            </p>
          </div>
        </div>

        <nav
          aria-label="Options navigation"
          className="mt-3 grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4"
        >
          {OPTIONS_NAV_GROUPS.map((group) => {
            const groupHasActive = group.items.some((p) => p.href === pathname);
            return (
              <div
                key={group.id}
                data-testid={`options-nav-group-${group.id}`}
                className={cn(
                  "rounded-lg border p-2.5 transition-colors",
                  groupHasActive
                    ? "border-violet-500/35 bg-violet-500/10"
                    : "border-slate-800/80 bg-slate-950/40"
                )}
              >
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-violet-300/80">
                  {group.title}
                </div>
                <div className="flex flex-wrap gap-1">
                  {group.items.map((p) => {
                    const active = pathname === p.href;
                    return (
                      <Link
                        key={p.href}
                        href={p.href}
                        className={cn(
                          "rounded-md px-2 py-1 text-xs font-medium transition-colors",
                          active
                            ? "border border-violet-400/50 bg-violet-500/25 text-violet-100"
                            : "border border-transparent text-slate-300 hover:bg-elevated hover:text-white"
                        )}
                      >
                        {p.label}
                      </Link>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </nav>
      </div>
      {children}
    </div>
  );
}
