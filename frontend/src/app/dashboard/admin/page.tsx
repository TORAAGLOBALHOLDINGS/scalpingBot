"use client";

import {
  Activity,
  Bot as BotIcon,
  OctagonAlert,
  RefreshCw,
  Server,
  ShieldAlert,
  Users,
} from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { AdminAuditLog, AdminOverview, RiskStatus, User } from "@/lib/types";
import { fmtDateTime } from "@/lib/utils";

export default function AdminOperationsPage() {
  const { user } = useAuth();
  const [overview, setOverview] = useState<AdminOverview | null>(null);
  const [users, setUsers] = useState<User[]>([]);
  const [audits, setAudits] = useState<AdminAuditLog[]>([]);
  const [actionFilter, setActionFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [showGlobalKsModal, setShowGlobalKsModal] = useState(false);
  const [globalKsReason, setGlobalKsReason] = useState("admin global emergency halt");
  const [error, setError] = useState<string | null>(null);

  const loadAdminData = useCallback(async () => {
    setError(null);
    setLoading(true);
    try {
      const auditQs = actionFilter.trim()
        ? `?limit=50&action=${encodeURIComponent(actionFilter.trim())}`
        : "?limit=50";
      const [ov, usr, logs] = await Promise.all([
        apiFetch<AdminOverview>("/api/admin/overview"),
        apiFetch<User[]>("/api/admin/users?limit=50"),
        apiFetch<AdminAuditLog[]>(`/api/admin/audit-logs${auditQs}`),
      ]);
      setOverview(ov);
      setUsers(usr);
      setAudits(logs);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.message
          : "Failed to load admin operations telemetry."
      );
    } finally {
      setLoading(false);
    }
  }, [actionFilter]);

  useEffect(() => {
    if (user?.role === "admin") {
      void loadAdminData();
    } else {
      setLoading(false);
    }
  }, [user?.role, loadAdminData]);

  const handleToggleGlobalKillSwitch = async () => {
    if (!overview) return;
    setError(null);
    setBusy(true);
    try {
      const action = overview.global_kill_switch_active ? "clear" : "activate";
      await apiFetch<RiskStatus>("/api/risk/kill-switch", {
        method: "POST",
        body: JSON.stringify({
          action,
          scope: "global",
          reason:
            action === "activate"
              ? globalKsReason.trim() || "admin global emergency halt"
              : "cleared by admin",
        }),
      });
      setShowGlobalKsModal(false);
      await loadAdminData();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Failed to toggle global kill switch."
      );
    } finally {
      setBusy(false);
    }
  };

  if (user && user.role !== "admin") {
    return (
      <Card>
        <CardContent className="py-10 text-center text-xs text-rose-300">
          Administrator role required (`403 Forbidden`).
        </CardContent>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-white">
            Platform Admin &amp; Operations Console
          </h1>
          <p className="text-xs text-slate-400">
            Engine/worker liveness, Redis HA symbol leases, global emergency kill switch, tenant
            directory, and immutable security audit trail.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {overview && (
            <Button
              size="sm"
              variant={overview.global_kill_switch_active ? "secondary" : "dangerSolid"}
              data-testid="admin-global-ks-btn"
              onClick={() => setShowGlobalKsModal(true)}
              disabled={busy}
            >
              <OctagonAlert className="h-3.5 w-3.5" />
              {overview.global_kill_switch_active
                ? "Clear Global Kill Switch"
                : "Activate Global Kill Switch"}
            </Button>
          )}
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void loadAdminData()}
            disabled={loading}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />

      {overview && (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <Card>
              <CardHeader className="py-3">
                <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
                  <Server className="h-3.5 w-3.5 text-sky-400" />
                  Runtime Services
                </CardTitle>
                <Badge variant="sky">{overview.app_env}</Badge>
              </CardHeader>
              <CardContent className="space-y-1.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-slate-300">Market/Bot Engine</span>
                  <Badge variant={overview.engine_alive ? "emerald" : "rose"}>
                    {overview.engine_alive ? "ONLINE" : "OFFLINE"}
                  </Badge>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-300">Background Worker</span>
                  <Badge variant={overview.worker_alive ? "emerald" : "rose"}>
                    {overview.worker_alive ? "ONLINE" : "OFFLINE"}
                  </Badge>
                </div>
                <div className="pt-1 font-mono text-[11px] text-slate-400">
                  Live Flag: {overview.live_trading_enabled ? "ENABLED" : "DISABLED"}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="py-3">
                <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
                  <Users className="h-3.5 w-3.5 text-emerald-400" />
                  Tenant Accounts
                </CardTitle>
                <Badge variant="neutral">{overview.users_total} Total</Badge>
              </CardHeader>
              <CardContent className="space-y-1 font-mono text-xs text-slate-300">
                <div>Verified Email: {overview.users_verified}</div>
                <div>TOTP 2FA Enabled: {overview.users_mfa_enabled}</div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="py-3">
                <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
                  <BotIcon className="h-3.5 w-3.5 text-amber-400" />
                  Supervised Bots ({overview.bots_total})
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-1 font-mono text-xs text-slate-300">
                <div>
                  Running: {overview.bots_by_status.running ?? 0} · Halted:{" "}
                  {overview.bots_by_status.halted ?? 0}
                </div>
                <div>
                  Paper: {overview.bots_by_mode.paper ?? 0} · Sandbox:{" "}
                  {overview.bots_by_mode.sandbox ?? 0} · Live: {overview.bots_by_mode.live ?? 0}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="py-3">
                <CardTitle className="flex items-center gap-2 text-xs uppercase tracking-wider text-slate-400">
                  <Activity className="h-3.5 w-3.5 text-sky-400" />
                  HA Leases &amp; Jobs
                </CardTitle>
                <Badge variant={overview.global_kill_switch_active ? "rose" : "emerald"}>
                  {overview.global_kill_switch_active ? "GLOBAL HALT" : "ARMED"}
                </Badge>
              </CardHeader>
              <CardContent className="space-y-1 font-mono text-[11px] text-slate-300">
                {Object.entries(overview.engine_leases).map(([sym, holder]) => (
                  <div key={sym} className="truncate">
                    {sym}: {holder ?? "unheld"}
                  </div>
                ))}
                <div className="text-slate-400">
                  Jobs Pending: {overview.jobs_by_status.pending ?? 0} · Running:{" "}
                  {overview.jobs_by_status.running ?? 0}
                </div>
                <div className="truncate text-sky-300">
                  ML: {overview.active_model_version ?? "none active"}
                </div>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <CardTitle>Registered Users ({users.length})</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-left font-mono text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="pb-2 pr-3">Email</th>
                      <th className="pb-2 pr-3">Role</th>
                      <th className="pb-2 pr-3">Verified</th>
                      <th className="pb-2 pr-3">2FA</th>
                      <th className="pb-2">Created</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {users.map((u) => (
                      <tr key={u.id}>
                        <td className="py-2 pr-3 text-slate-200">{u.email}</td>
                        <td className="py-2 pr-3">
                          <Badge variant={u.role === "admin" ? "rose" : "neutral"}>{u.role}</Badge>
                        </td>
                        <td className="py-2 pr-3 text-slate-300">
                          {u.email_verified ? "YES" : "NO"}
                        </td>
                        <td className="py-2 pr-3 text-slate-300">
                          {u.mfa_enabled ? "ENABLED" : "OFF"}
                        </td>
                        <td className="py-2 text-slate-400">{fmtDateTime(u.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <ShieldAlert className="h-4 w-4 text-sky-400" />
                Security &amp; Trading Audit Logs ({audits.length})
              </CardTitle>
              <div className="flex items-center gap-2">
                <Input
                  placeholder="Filter by action (e.g. login)"
                  value={actionFilter}
                  onChange={(e) => setActionFilter(e.target.value)}
                  className="h-8 w-52 font-mono text-xs"
                />
              </div>
            </CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full text-left font-mono text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wider text-slate-400">
                      <th className="pb-2 pr-3">UTC Time</th>
                      <th className="pb-2 pr-3">Action</th>
                      <th className="pb-2 pr-3">Entity</th>
                      <th className="pb-2 pr-3">IP</th>
                      <th className="pb-2">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {audits.map((al) => (
                      <tr key={al.id}>
                        <td className="py-2 pr-3 text-slate-400">{fmtDateTime(al.created_at)}</td>
                        <td className="py-2 pr-3 text-sky-300">{al.action}</td>
                        <td className="py-2 pr-3 text-slate-300">{al.entity_type ?? "—"}</td>
                        <td className="py-2 pr-3 text-slate-400">{al.ip_address ?? "—"}</td>
                        <td className="max-w-md truncate py-2 text-slate-400">
                          {JSON.stringify(al.details)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        </>
      )}

      <ConfirmDialog
        open={showGlobalKsModal}
        title={
          overview?.global_kill_switch_active
            ? "Clear Global Platform Kill Switch?"
            : "Activate Global Platform Kill Switch?"
        }
        description={
          overview?.global_kill_switch_active
            ? "Clearing the global kill switch allows running bots to evaluate new entries again (subject to user and bot risk limits)."
            : "Activating the global kill switch immediately blocks all new entry orders across every user and bot on the platform."
        }
        confirmLabel={
          overview?.global_kill_switch_active
            ? "Confirm Clear Global Halt"
            : "Confirm Global Halt"
        }
        busy={busy}
        onConfirm={() => void handleToggleGlobalKillSwitch()}
        onCancel={() => setShowGlobalKsModal(false)}
      >
        {!overview?.global_kill_switch_active && (
          <Input
            value={globalKsReason}
            onChange={(e) => setGlobalKsReason(e.target.value)}
            placeholder="Reason for global halt"
          />
        )}
      </ConfirmDialog>
    </div>
  );
}
