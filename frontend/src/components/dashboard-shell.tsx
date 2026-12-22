"use client";

import {
  Activity,
  Bot as BotIcon,
  BrainCircuit,
  Coins,
  History,
  KeyRound,
  LayoutDashboard,
  LineChart,
  LogOut,
  OctagonAlert,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import React, { useCallback, useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type { RiskStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

type NavItem = { href: string; label: string; icon: typeof LayoutDashboard; adminOnly?: boolean };
type NavSection = { id: string; title: string; items: NavItem[] };

// Five top-level environments. Every pre-existing route URL is unchanged; Options Trading is a
// strictly separated environment with its own pages under /dashboard/options.
export const NAV_SECTIONS: NavSection[] = [
  {
    id: "scalping",
    title: "Scalping Trading",
    items: [
      { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
      { href: "/dashboard/gold", label: "Gold Trading", icon: Coins },
      { href: "/dashboard/live", label: "Live Trading", icon: Activity },
      { href: "/dashboard/bots", label: "Bots & Backtest", icon: BotIcon },
      { href: "/dashboard/trades", label: "Trade History", icon: History },
    ],
  },
  {
    id: "options",
    title: "Options Trading",
    items: [{ href: "/dashboard/options", label: "OPTIONS TRADING", icon: LineChart }],
  },
  {
    id: "research",
    title: "AI/ML Research Lab",
    items: [
      { href: "/dashboard/ai-overview", label: "AI Command Center", icon: Activity },
      { href: "/dashboard/studio", label: "AI Trading Studio", icon: Sparkles },
      { href: "/dashboard/agents", label: "AI Agents & Approvals", icon: BotIcon },
      { href: "/dashboard/journal", label: "Trade Journal & Reviews", icon: History },
      { href: "/dashboard/ai-providers", label: "AI Provider Settings", icon: KeyRound },
      { href: "/dashboard/ai", label: "AI Insights", icon: BrainCircuit },
    ],
  },
  {
    id: "intelligence",
    title: "Market Intelligence",
    items: [{ href: "/dashboard/instruments", label: "Instruments & Markets", icon: Coins }],
  },
  {
    id: "admin",
    title: "System Administration",
    items: [
      { href: "/dashboard/settings", label: "Settings", icon: Settings },
      { href: "/dashboard/admin", label: "Admin Ops", icon: ShieldAlert, adminOnly: true },
    ],
  },
];

export function DashboardShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { user, logout } = useAuth();
  const [risk, setRisk] = useState<RiskStatus | null>(null);
  const [togglingKs, setTogglingKs] = useState(false);

  const loadRisk = useCallback(async () => {
    try {
      const r = await apiFetch<RiskStatus>("/api/risk/status?limit=10");
      setRisk(r);
    } catch {
      // ignore transient error in header poll
    }
  }, []);

  useEffect(() => {
    void loadRisk();
    const id = setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") {
        return;
      }
      void loadRisk();
    }, 10_000);
    const onVisibility = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        void loadRisk();
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    return () => {
      clearInterval(id);
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
    };
  }, [loadRisk]);

  const toggleKillSwitch = async () => {
    if (!risk) return;
    const action = risk.trading_blocked ? "clear" : "activate";
    setTogglingKs(true);
    try {
      const updated = await apiFetch<RiskStatus>("/api/risk/kill-switch", {
        method: "POST",
        body: JSON.stringify({
          action,
          scope: "user",
          reason:
            action === "activate"
              ? "dashboard emergency kill switch"
              : "manual clear from dashboard",
        }),
      });
      setRisk(updated);
    } finally {
      setTogglingKs(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col bg-background text-slate-100 lg:flex-row">
      {/* Sidebar */}
      <aside className="flex w-full shrink-0 flex-col border-b border-border bg-surface lg:w-64 lg:border-b-0 lg:border-r">
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400 border border-sky-500/30 font-mono font-bold">
              ₿
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-white">SCALPER</div>
              <div className="text-[10px] font-mono uppercase tracking-wider text-slate-400">
                Multi-Asset Non-Custodial
              </div>
            </div>
          </div>
          <Badge variant="sky">Multi-Venue</Badge>
        </div>

        <nav aria-label="Main navigation" className="flex flex-wrap gap-3 p-3 lg:flex-1 lg:flex-col lg:gap-4">
          {NAV_SECTIONS.map((section) => {
            const items = section.items.filter((i) => !i.adminOnly || user?.role === "admin");
            if (items.length === 0) return null;
            return (
              <div key={section.id} data-testid={`nav-section-${section.id}`} className="min-w-0">
                <div className="mb-1 px-3 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  {section.title}
                </div>
                <div className="flex flex-wrap gap-1 lg:flex-col">
                  {items.map((item) => {
                    const Icon = item.icon;
                    const active =
                      item.href === "/dashboard"
                        ? pathname === "/dashboard"
                        : pathname === item.href || pathname.startsWith(`${item.href}/`);
                    return (
                      <Link
                        key={item.href}
                        href={item.href}
                        className={cn(
                          "flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                          active
                            ? section.id === "options"
                              ? "bg-violet-500/15 text-violet-300 border border-violet-500/30"
                              : "bg-sky-500/15 text-sky-300 border border-sky-500/30"
                            : "text-slate-400 hover:bg-elevated hover:text-slate-100"
                        )}
                      >
                        <Icon className="h-4 w-4 shrink-0" />
                        <span>{item.label}</span>
                      </Link>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </nav>

        <div className="hidden border-t border-border p-4 text-[11px] leading-relaxed text-slate-400 lg:block">
          <div className="mb-1.5 flex items-center gap-1.5 font-semibold text-slate-300">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
            Non-Custodial Risk Notice
          </div>
          Funds remain in your exchange account (View + Trade keys only; withdrawals disabled). No
          profits are promised or guaranteed. Review <code className="font-mono">docs/RISK_DISCLOSURE.md</code>{" "}
          before trading.
        </div>
      </aside>

      {/* Main content */}
      <div className="flex flex-1 flex-col min-w-0">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface/80 px-6 py-3 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2.5">
            {risk?.trading_blocked ? (
              <Badge variant="rose">KILL SWITCH ACTIVE — NEW ORDERS BLOCKED</Badge>
            ) : (
              <Badge variant="emerald">RISK ENGINE ARMED</Badge>
            )}
            <Badge variant="amber">NO PROFIT GUARANTEES</Badge>
            {user && !user.email_verified && (
              <Badge variant="amber">EMAIL UNVERIFIED</Badge>
            )}
          </div>

          <div className="flex items-center gap-3">
            <Button
              size="sm"
              variant={risk?.trading_blocked ? "secondary" : "dangerSolid"}
              onClick={toggleKillSwitch}
              disabled={togglingKs || !risk}
              data-testid="kill-switch-btn"
            >
              <OctagonAlert className="h-3.5 w-3.5" />
              {risk?.trading_blocked ? "Clear Kill Switch" : "Emergency Kill Switch"}
            </Button>

            {user && (
              <div className="flex items-center gap-2 border-l border-border pl-3">
                <div className="hidden text-right sm:block">
                  <div className="text-xs font-medium text-slate-200">
                    {user.display_name || user.email}
                  </div>
                  <div className="text-[10px] uppercase tracking-wider text-slate-400">
                    {user.role} {user.mfa_enabled ? "· MFA" : ""}
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => void logout()}
                  aria-label="Sign out"
                >
                  <LogOut className="h-4 w-4" />
                </Button>
              </div>
            )}
          </div>
        </header>

        <main className="flex-1 p-6">{children}</main>
      </div>
    </div>
  );
}
