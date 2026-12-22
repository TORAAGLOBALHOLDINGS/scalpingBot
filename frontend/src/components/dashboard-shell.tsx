"use client";

import {
  Activity,
  BookOpen,
  Bot as BotIcon,
  BrainCircuit,
  CheckSquare,
  ChevronRight,
  Coins,
  Globe,
  History,
  KeyRound,
  LayoutDashboard,
  LineChart,
  LogOut,
  Menu,
  OctagonAlert,
  Radar,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api";
import type { OptionsKillSwitch } from "@/lib/options-types";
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
      { href: "/dashboard/ai-overview", label: "AI Command Center", icon: Radar },
      { href: "/dashboard/studio", label: "AI Trading Studio", icon: Sparkles },
      { href: "/dashboard/agents", label: "AI Agents & Approvals", icon: CheckSquare },
      { href: "/dashboard/journal", label: "Trade Journal & Reviews", icon: BookOpen },
      { href: "/dashboard/ai-providers", label: "AI Provider Settings", icon: KeyRound },
      { href: "/dashboard/ai", label: "AI Insights", icon: BrainCircuit },
    ],
  },
  {
    id: "intelligence",
    title: "Market Intelligence",
    items: [{ href: "/dashboard/instruments", label: "Instruments & Markets", icon: Globe }],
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
  const [optionsKs, setOptionsKs] = useState<OptionsKillSwitch | null>(null);
  const [togglingKs, setTogglingKs] = useState(false);
  const [togglingOptionsKs, setTogglingOptionsKs] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const isOptionsRoute = Boolean(pathname?.startsWith("/dashboard/options"));

  const activeBreadcrumb = useMemo(() => {
    for (const sec of NAV_SECTIONS) {
      for (const item of sec.items) {
        const match =
          item.href === "/dashboard"
            ? pathname === "/dashboard"
            : pathname === item.href || Boolean(pathname?.startsWith(`${item.href}/`));
        if (match) {
          return { sectionTitle: sec.title, itemLabel: item.label, isOptions: sec.id === "options" };
        }
      }
    }
    return { sectionTitle: "Scalper Workspace", itemLabel: "Dashboard", isOptions: false };
  }, [pathname]);

  useEffect(() => {
    setMobileMenuOpen(false);
  }, [pathname]);

  const loadRisk = useCallback(async () => {
    try {
      const r = await apiFetch<RiskStatus>("/api/risk/status?limit=10");
      setRisk(r);
    } catch {
      // ignore transient error in header poll
    }
    if (isOptionsRoute) {
      try {
        const ok = await apiFetch<OptionsKillSwitch>("/api/options/kill-switch");
        if (ok && typeof ok.active === "boolean") {
          setOptionsKs(ok);
        }
      } catch {
        // ignore transient error in options kill-switch poll
      }
    }
  }, [isOptionsRoute]);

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

  const toggleOptionsKillSwitch = async () => {
    setTogglingOptionsKs(true);
    try {
      const isBlocked = Boolean(optionsKs?.active);
      const updated = isBlocked
        ? await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", {
            method: "DELETE",
          })
        : await apiFetch<OptionsKillSwitch>("/api/options/kill-switch", {
            method: "POST",
            body: JSON.stringify({ reason: "top-bar options emergency kill switch" }),
          });
      setOptionsKs(updated);
    } catch {
      // ignore transient error
    } finally {
      setTogglingOptionsKs(false);
    }
  };

  const optionsBlocked = Boolean(optionsKs?.active);

  return (
    <div className="flex min-h-screen flex-col bg-background text-slate-100 lg:flex-row">
      {/* Sidebar (Sticky full-height on desktop, collapsible drawer on < lg) */}
      <aside className="flex w-full shrink-0 flex-col border-b border-border bg-surface lg:sticky lg:top-0 lg:h-screen lg:w-64 lg:overflow-y-auto lg:border-b-0 lg:border-r">
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-sky-500/30 bg-sky-500/15 font-mono font-bold text-sky-400">
              ₿
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-white">SCALPER</div>
              <div className="text-[10px] font-mono uppercase tracking-wider text-slate-400">
                Multi-Asset Non-Custodial
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant="sky">Multi-Venue</Badge>
            <button
              type="button"
              aria-label="Toggle navigation menu"
              aria-expanded={mobileMenuOpen}
              data-testid="mobile-menu-toggle"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              className="inline-flex items-center justify-center rounded-lg border border-border bg-elevated p-1.5 text-slate-300 hover:text-white lg:hidden"
            >
              {mobileMenuOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </div>

        <nav
          aria-label="Main navigation"
          className={cn(
            "flex-col gap-3.5 p-3 lg:flex lg:flex-1",
            mobileMenuOpen ? "flex" : "hidden lg:flex"
          )}
        >
          {NAV_SECTIONS.map((section) => {
            const items = section.items.filter((i) => !i.adminOnly || user?.role === "admin");
            if (items.length === 0) return null;
            return (
              <div key={section.id} data-testid={`nav-section-${section.id}`} className="min-w-0">
                <div className="mb-1 px-3 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  {section.title}
                </div>
                <div className="flex flex-col gap-0.5">
                  {items.map((item) => {
                    const Icon = item.icon;
                    const active =
                      item.href === "/dashboard"
                        ? pathname === "/dashboard"
                        : pathname === item.href || Boolean(pathname?.startsWith(`${item.href}/`));
                    return (
                      <Link
                        key={item.href}
                        href={item.href}
                        className={cn(
                          "flex items-center gap-2.5 rounded-lg px-3 py-1.5 text-[13px] font-medium transition-colors",
                          active
                            ? section.id === "options"
                              ? "border border-violet-500/30 bg-violet-500/15 text-violet-300"
                              : "border border-sky-500/30 bg-sky-500/15 text-sky-300"
                            : "text-slate-400 hover:bg-elevated hover:text-slate-100"
                        )}
                      >
                        <Icon className="h-4 w-4 shrink-0" />
                        <span className="truncate">{item.label}</span>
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
          profits are promised or guaranteed. Review{" "}
          <code className="font-mono">docs/RISK_DISCLOSURE.md</code> before trading.
        </div>
      </aside>

      {/* Main content */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface/90 px-6 py-3 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2">
            {/* Active Location Breadcrumb */}
            <div
              data-testid="active-breadcrumb"
              className="mr-1 hidden items-center gap-1 rounded-md border border-border bg-elevated/60 px-2.5 py-1 text-[11px] text-slate-300 sm:inline-flex"
            >
              <span className="text-slate-400">{activeBreadcrumb.sectionTitle}</span>
              <ChevronRight className="h-3 w-3 text-slate-500" />
              <span
                className={cn(
                  "font-semibold",
                  activeBreadcrumb.isOptions ? "text-violet-300" : "text-sky-300"
                )}
              >
                {activeBreadcrumb.itemLabel}
              </span>
            </div>

            {risk?.trading_blocked ? (
              <Badge variant="rose">KILL SWITCH ACTIVE — NEW ORDERS BLOCKED</Badge>
            ) : (
              <Badge variant="emerald">SCALPING RISK ENGINE ARMED</Badge>
            )}

            {isOptionsRoute && (
              <Badge variant={optionsBlocked ? "rose" : "sky"}>
                {optionsBlocked ? "OPTIONS KILL SWITCH ACTIVE" : "OPTIONS DESK ARMED"}
              </Badge>
            )}

            <Badge variant="amber">NO PROFIT GUARANTEES</Badge>
            {user && !user.email_verified && <Badge variant="amber">EMAIL UNVERIFIED</Badge>}
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {isOptionsRoute && (
              <Button
                size="sm"
                variant={optionsBlocked ? "secondary" : "danger"}
                onClick={() => void toggleOptionsKillSwitch()}
                disabled={togglingOptionsKs}
                title="Halts new orders in the isolated Options Trading domain only"
                data-testid="options-header-kill-switch-btn"
              >
                <OctagonAlert className="h-3.5 w-3.5" />
                {optionsBlocked ? "Clear Options Halt" : "Options Kill Switch"}
              </Button>
            )}

            <Button
              size="sm"
              variant={risk?.trading_blocked ? "secondary" : "dangerSolid"}
              onClick={toggleKillSwitch}
              disabled={togglingKs || !risk}
              title="Halts all Scalping, Spot, and Gold entry orders"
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
