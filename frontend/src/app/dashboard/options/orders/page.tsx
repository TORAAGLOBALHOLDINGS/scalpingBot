"use client";

import { RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsOrder,
  OptionsOrderDetail,
  OptionsReconciliationReport,
  OptionsSubsystemHealth,
} from "@/lib/options-types";

function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `$${n.toFixed(2)}` : v;
}

export default function OptionsOrdersPage() {
  const [orders, setOrders] = useState<OptionsOrder[]>([]);
  const [statusFilter, setStatusFilter] = useState("");
  const [selected, setSelected] = useState<OptionsOrderDetail | null>(null);
  const [editPrice, setEditPrice] = useState<Record<string, string>>({});
  const [recon, setRecon] = useState<OptionsReconciliationReport | null>(null);
  const [health, setHealth] = useState<OptionsSubsystemHealth | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const qs = statusFilter ? `?status_filter=${encodeURIComponent(statusFilter)}` : "";
      const [ordRes, hlthRes] = await Promise.all([
        apiFetch<OptionsOrder[]>(`/api/options/orders${qs}`),
        apiFetch<OptionsSubsystemHealth>("/api/options/health").catch(() => null),
      ]);
      setOrders(ordRes);
      if (hlthRes) setHealth(hlthRes);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options orders.");
    }
  }, [statusFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  const inspectOrder = async (orderId: string) => {
    setError(null);
    try {
      setSelected(await apiFetch<OptionsOrderDetail>(`/api/options/orders/${orderId}/events`));
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load order audit events.");
    }
  };

  const modifyOrder = async (order: OptionsOrder) => {
    const px = editPrice[order.id]?.trim();
    if (!px) return;
    setBusy(true);
    setError(null);
    try {
      await apiFetch<OptionsOrder>(`/api/options/orders/${order.id}`, {
        method: "PUT",
        body: JSON.stringify({ limit_price: px }),
      });
      await load();
      if (selected?.order.id === order.id) await inspectOrder(order.id);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Order modification failed.");
    } finally {
      setBusy(false);
    }
  };

  const cancelOrder = async (orderId: string) => {
    setBusy(true);
    setError(null);
    try {
      await apiFetch<OptionsOrder>(`/api/options/orders/${orderId}`, { method: "DELETE" });
      await load();
      if (selected?.order.id === orderId) await inspectOrder(orderId);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Order cancel failed.");
    } finally {
      setBusy(false);
    }
  };

  const runReconcile = async () => {
    setBusy(true);
    setError(null);
    try {
      const rep = await apiFetch<OptionsReconciliationReport>("/api/options/orders/reconcile", {
        method: "POST",
      });
      setRecon(rep);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Broker reconciliation failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-bold tracking-tight">Options Order Management</h1>
          <p className="text-xs text-slate-400">
            Idempotent lifecycle tracking, partial fills, limit modifications, and broker
            reconciliation. Timed-out orders enter UNKNOWN and are never blindly re-submitted.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="Filter order status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-md border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">All statuses</option>
            <option value="accepted">accepted</option>
            <option value="partially_filled">partially_filled</option>
            <option value="filled">filled</option>
            <option value="canceled">canceled</option>
            <option value="rejected">rejected</option>
            <option value="expired">expired</option>
            <option value="unknown">unknown</option>
          </select>
          <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void runReconcile()}
            disabled={busy}
            data-testid="options-reconcile-btn"
          >
            <ShieldCheck className="h-3.5 w-3.5" /> Reconcile Broker
          </Button>
        </div>
      </div>

      <ErrorBanner message={error} />

      {health && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-elevated/50 px-4 py-2 text-xs text-slate-300"
          data-testid="options-account-streamer-bar"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={health.account_streamer_up ? "emerald" : "amber"}>
              {health.account_streamer_up
                ? "ACCOUNT STREAMER LIVE"
                : "REST RECONCILER STANDBY"}
            </Badge>
            {health.subscribed_accounts.length > 0 && (
              <span className="font-mono text-[11px] text-slate-400">
                Accounts: {health.subscribed_accounts.join(", ")}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
            <span>
              Last auto-reconcile:{" "}
              <strong className="text-slate-200">
                {health.last_reconciled_at
                  ? new Date(health.last_reconciled_at).toLocaleTimeString()
                  : "pending"}
              </strong>
            </span>
            <Badge
              variant={health.position_discrepancies_count > 0 ? "rose" : "emerald"}
            >
              Discrepancies: {health.position_discrepancies_count}
            </Badge>
          </div>
        </div>
      )}

      {recon && (
        <div className="rounded-lg border border-violet-500/40 bg-violet-500/10 px-4 py-2.5 text-xs text-violet-100">
          Reconciled at {new Date(recon.checked_at).toLocaleTimeString()} — Orders checked:{" "}
          <strong>{recon.orders_checked}</strong> | UNKNOWN resolved:{" "}
          <strong>{recon.unknown_orders_resolved}</strong> | Positions matched:{" "}
          <strong>{recon.positions_matched}</strong> | Discrepancies:{" "}
          <strong>{recon.position_discrepancies.length}</strong>
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Options Orders ({orders.length})</CardTitle>
        </CardHeader>
        <CardContent>
          {orders.length === 0 ? (
            <p className="text-xs text-slate-400">No options orders recorded yet.</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Created</th>
                    <th className="py-2 pr-3">Contract</th>
                    <th className="py-2 pr-3">Mode</th>
                    <th className="py-2 pr-3">Action</th>
                    <th className="py-2 pr-3">Filled / Qty</th>
                    <th className="py-2 pr-3">Limit / Avg Fill</th>
                    <th className="py-2 pr-3">Fees</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2">Controls</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border font-mono">
                  {orders.map((o) => {
                    const modifiable =
                      o.status === "accepted" || o.status === "partially_filled";
                    return (
                      <tr key={o.id}>
                        <td className="py-2 pr-3">{new Date(o.created_at).toLocaleTimeString()}</td>
                        <td className="py-2 pr-3">{o.occ_symbol}</td>
                        <td className="py-2 pr-3 uppercase">{o.trading_mode}</td>
                        <td className="py-2 pr-3">{o.action}</td>
                        <td className="py-2 pr-3">
                          {o.filled_quantity}/{o.quantity} ({o.time_in_force.toUpperCase()})
                        </td>
                        <td className="py-2 pr-3">
                          {money(o.limit_price)} / {money(o.avg_fill_price)}
                        </td>
                        <td className="py-2 pr-3">
                          {money(
                            Number(o.realized_fees) > 0 ? o.realized_fees : o.estimated_fees
                          )}
                        </td>
                        <td className="py-2 pr-3">
                          <Badge
                            variant={
                              o.status === "filled"
                                ? "emerald"
                                : o.status === "rejected" || o.status === "unknown"
                                  ? "rose"
                                  : "neutral"
                            }
                          >
                            {o.status}
                          </Badge>
                        </td>
                        <td className="py-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => void inspectOrder(o.id)}
                            >
                              Audit Trail
                            </Button>
                            {modifiable && (
                              <>
                                <input
                                  type="number"
                                  step="0.01"
                                  min="0.01"
                                  placeholder={o.limit_price}
                                  value={editPrice[o.id] || ""}
                                  onChange={(e) =>
                                    setEditPrice((p) => ({ ...p, [o.id]: e.target.value }))
                                  }
                                  className="w-20 rounded border border-border bg-elevated px-1.5 py-1 text-xs"
                                />
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  disabled={busy}
                                  onClick={() => void modifyOrder(o)}
                                >
                                  Modify
                                </Button>
                                <Button
                                  size="sm"
                                  variant="dangerSolid"
                                  disabled={busy}
                                  onClick={() => void cancelOrder(o.id)}
                                >
                                  <XCircle className="h-3 w-3" /> Cancel
                                </Button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>

      {selected && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">
              Order Audit Trail &amp; Fills —{" "}
              <span className="font-mono">{selected.order.client_order_id}</span>
            </CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4 md:grid-cols-2 text-xs">
            <div>
              <div className="mb-1.5 font-semibold text-slate-300">
                Lifecycle Events ({selected.events.length})
              </div>
              <div className="space-y-1.5">
                {selected.events.map((ev) => (
                  <div
                    key={ev.id}
                    className="rounded border border-border bg-elevated/40 px-2.5 py-1.5"
                  >
                    <div className="font-mono text-[11px] text-violet-200">
                      {ev.event_type}: {ev.from_status || "init"} → {ev.to_status}
                    </div>
                    {ev.message && <div className="text-slate-400">{ev.message}</div>}
                  </div>
                ))}
              </div>
            </div>
            <div>
              <div className="mb-1.5 font-semibold text-slate-300">
                Execution Fills ({selected.fills.length})
              </div>
              {selected.fills.length === 0 ? (
                <p className="text-slate-500">No fills recorded on this order.</p>
              ) : (
                <div className="space-y-1.5 font-mono">
                  {selected.fills.map((f) => (
                    <div
                      key={f.id}
                      className="rounded border border-border bg-elevated/40 px-2.5 py-1.5"
                    >
                      <div>
                        {f.action.toUpperCase()} {f.quantity} @ {money(f.fill_price)}
                      </div>
                      <div className="text-[11px] text-slate-400">
                        Comm: {money(f.commission)} | Reg Fee: {money(f.regulatory_fees)} |
                        Slippage: {money(f.slippage)}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
