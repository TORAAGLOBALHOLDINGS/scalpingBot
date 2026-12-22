"use client";

import { Bot, CheckCircle2, Play, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import type {
  AgentsCatalogResponse,
  AIAgent,
  AITradeDecision,
  AnalyzeAgentResponse,
  DecisionApprovalResponse,
} from "@/lib/ai-agent-types";
import { ApiClientError, apiFetch } from "@/lib/api";
import { fmtDateTime } from "@/lib/utils";

interface SelectionSummary {
  evaluated?: number;
  eligible?: number;
  rejected?: number;
  rejection_counts?: Record<string, number>;
  trading_mode?: string;
  buying_power_usd?: string;
  candidates_sent_to_llm?: number;
}

function selectionOf(dec: AITradeDecision): SelectionSummary {
  const raw = (dec.risk_assessment as Record<string, unknown>)?.selection;
  return (raw && typeof raw === "object" ? raw : {}) as SelectionSummary;
}

export function OptionsAIAgentPanel() {
  const [agents, setAgents] = useState<AIAgent[]>([]);
  const [agentId, setAgentId] = useState("");
  const [underlying, setUnderlying] = useState("SPY");
  const [right, setRight] = useState<"" | "call" | "put">("");
  const [decisions, setDecisions] = useState<AITradeDecision[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmDec, setConfirmDec] = useState<AITradeDecision | null>(null);

  const load = useCallback(async () => {
    try {
      const [cat, decs] = await Promise.all([
        apiFetch<AgentsCatalogResponse>("/api/ai/agents?agent_type=options_trading"),
        apiFetch<AITradeDecision[]>("/api/trading/decisions?domain=options&limit=20"),
      ]);
      setAgents(cat.agents);
      setAgentId((prev) => prev || cat.agents[0]?.id || "");
      setDecisions(decs);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load Options AI agent.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const runAnalysis = async () => {
    if (!agentId) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiFetch<AnalyzeAgentResponse>("/api/options/analyze", {
        method: "POST",
        body: JSON.stringify({
          agent_id: agentId,
          underlying: underlying.trim().toUpperCase(),
          desired_right: right || null,
        }),
      });
      const d = res.decision;
      setNotice(
        d
          ? `${d.symbol}: ${d.decision}${d.contract_identifier ? ` ${d.contract_identifier}` : ""} (${d.approval_status})`
          : "Analysis complete."
      );
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Options AI analysis failed.");
    } finally {
      setBusy(false);
    }
  };

  const approve = async (dec: AITradeDecision) => {
    setConfirmDec(null);
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<DecisionApprovalResponse>(
        `/api/trading/decisions/${dec.id}/approve`,
        { method: "POST" }
      );
      setNotice(`Submitted via Options OMS — order ${res.order_id} (${res.order_state}).`);
      await load();
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Options OMS pre-submit risk check failed."
      );
      await load();
    } finally {
      setBusy(false);
    }
  };

  const reject = async (dec: AITradeDecision) => {
    setBusy(true);
    try {
      await apiFetch(`/api/trading/decisions/${dec.id}/reject`, {
        method: "POST",
        body: JSON.stringify({ reason: "rejected from Options AI Agent page" }),
      });
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to reject decision.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5" data-testid="options-ai-agent-panel">
      <div className="rounded-xl border border-violet-500/30 bg-surface p-5">
        <div className="flex flex-wrap items-center gap-2">
          <Bot className="h-5 w-5 text-violet-300" />
          <h2 className="text-base font-bold text-slate-100">Options AI Trading Agent</h2>
          <Badge variant="emerald">CONTRACT SELECTOR WHITELIST ENFORCED</Badge>
        </div>
        <p className="mt-1 text-xs text-slate-400">
          The AI only evaluates contracts that already passed the deterministic 6-factor
          ContractSelector and 13-check Options risk engine. If none qualify it returns NO_TRADE
          without calling the AI provider. Approvals re-run the Options OMS risk checks against the
          current quote before submitting. Long calls and puts only.
        </p>

        {error && (
          <div className="mt-3">
            <ErrorBanner message={error} />
          </div>
        )}
        {notice && (
          <div className="mt-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-300">
            {notice}
          </div>
        )}

        <div className="mt-4 flex flex-wrap items-end gap-2">
          {agents.length > 0 ? (
            <Select
              aria-label="Options AI Agent"
              value={agentId}
              onChange={(e) => setAgentId(e.target.value)}
            >
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} ({a.operating_mode})
                </option>
              ))}
            </Select>
          ) : (
            <span className="text-xs text-slate-400">
              Create an Options Trading Agent under AI Agents &amp; Approvals first.
            </span>
          )}
          <Input
            aria-label="Underlying symbol"
            className="w-28"
            value={underlying}
            onChange={(e) => setUnderlying(e.target.value)}
          />
          <Select
            aria-label="Direction filter"
            value={right}
            onChange={(e) => setRight(e.target.value as "" | "call" | "put")}
          >
            <option value="">Calls &amp; Puts</option>
            <option value="call">Calls only</option>
            <option value="put">Puts only</option>
          </Select>
          <Button
            size="sm"
            onClick={() => void runAnalysis()}
            disabled={busy || !agentId || !underlying.trim()}
          >
            <Play className="h-3.5 w-3.5" />
            {busy ? "Analyzing..." : "Run Options AI Analysis"}
          </Button>
          <Button size="sm" variant="secondary" onClick={() => void load()} disabled={busy}>
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        </div>
      </div>

      <div className="space-y-3">
        {decisions.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-700 p-5 text-center text-xs text-slate-400">
            No Options AI recommendations yet.
          </div>
        ) : (
          decisions.map((dec) => {
            const sel = selectionOf(dec);
            const canAct = dec.approval_status === "pending" && !dec.is_expired;
            const ra = dec.risk_assessment as Record<string, unknown>;
            return (
              <div
                key={dec.id}
                data-testid={`options-decision-${dec.id}`}
                className="rounded-lg border border-border bg-surface p-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-bold text-slate-100">{dec.symbol}</span>
                    <Badge
                      variant={
                        dec.decision === "BUY_CALL"
                          ? "emerald"
                          : dec.decision === "BUY_PUT"
                            ? "rose"
                            : "neutral"
                      }
                    >
                      {dec.decision}
                    </Badge>
                    {dec.contract_identifier && (
                      <code className="font-mono text-xs text-slate-300">
                        {dec.contract_identifier}
                      </code>
                    )}
                    <Badge variant={dec.operating_mode === "live" ? "rose" : "amber"}>
                      {dec.operating_mode.toUpperCase()}
                    </Badge>
                    <Badge variant={dec.risk_approved ? "emerald" : "neutral"}>
                      {dec.approval_status.toUpperCase()}
                    </Badge>
                  </div>
                  <span className="text-[11px] text-slate-400">
                    Expires {fmtDateTime(dec.expires_at)} {dec.is_expired ? "(EXPIRED)" : ""}
                  </span>
                </div>

                <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-slate-300 sm:grid-cols-5">
                  <div>Limit: <span className="font-mono">{dec.entry_price ?? "—"}</span></div>
                  <div>Qty: <span className="font-mono">{dec.quantity ?? "—"}</span></div>
                  <div>
                    Total cost:{" "}
                    <span className="font-mono">
                      {typeof ra?.estimated_total_cost_usd === "string"
                        ? `$${ra.estimated_total_cost_usd}`
                        : "—"}
                    </span>
                  </div>
                  <div>
                    Eligible / evaluated:{" "}
                    <span className="font-mono">
                      {sel.eligible ?? "—"} / {sel.evaluated ?? "—"}
                    </span>
                  </div>
                  <div>
                    Mode: <span className="font-mono">{sel.trading_mode ?? "—"}</span>
                  </div>
                </div>

                {dec.reasoning.length > 0 && (
                  <ul className="mt-2 list-disc pl-5 text-xs text-slate-300">
                    {dec.reasoning.map((r, i) => (
                      <li key={i}>{r}</li>
                    ))}
                  </ul>
                )}
                {dec.rejection_reason && (
                  <div className="mt-2 text-xs text-rose-400">{dec.rejection_reason}</div>
                )}

                {canAct && (
                  <div className="mt-3 flex gap-2 border-t border-border/50 pt-3">
                    <Button size="sm" onClick={() => setConfirmDec(dec)} disabled={busy}>
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      Approve via Options OMS
                    </Button>
                    <Button
                      size="sm"
                      variant="dangerSolid"
                      onClick={() => void reject(dec)}
                      disabled={busy}
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      Reject
                    </Button>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      <div className="flex items-center gap-2 text-[11px] text-slate-500">
        <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
        AI confidence is not a probability of profit. Stops are thresholds, not guaranteed fills.
      </div>

      <ConfirmDialog
        open={confirmDec !== null}
        title="Confirm Options Order via OMS"
        description={
          confirmDec
            ? `Buy ${confirmDec.quantity ?? "1"}x ${confirmDec.contract_identifier ?? ""} at limit ${confirmDec.entry_price ?? "—"} (${confirmDec.operating_mode.toUpperCase()})? The Options OMS will re-check quote freshness and all 13 risk rules before submitting.`
            : ""
        }
        confirmLabel="Re-check & Submit"
        onCancel={() => setConfirmDec(null)}
        onConfirm={() => {
          if (confirmDec) void approve(confirmDec);
        }}
      />
    </div>
  );
}
