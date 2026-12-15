"use client";

import { Award, FlaskConical, Save, Search } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsCalibrateWeightsResponse,
  OptionsContractRankResponse,
  OptionsScoringWeights,
} from "@/lib/options-types";

export default function OptionsContractAnalysisPage() {
  const [symbol, setSymbol] = useState("F");
  const [right, setRight] = useState<"" | "call" | "put">("");
  const [stopPct, setStopPct] = useState("30");

  const [wLiq, setWLiq] = useState("20");
  const [wSpr, setWSpr] = useState("20");
  const [wAlign, setWAlign] = useState("20");
  const [wDelta, setWDelta] = useState("15");
  const [wAff, setWAff] = useState("15");
  const [wIv, setWIv] = useState("10");
  const [empiricallyValidated, setEmpiricallyValidated] = useState(false);
  const [weightsNote, setWeightsNote] = useState("");

  const [report, setReport] = useState<OptionsContractRankResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);

  useEffect(() => {
    if (typeof window !== "undefined") {
      const urlSym = new URLSearchParams(window.location.search).get("symbol");
      if (urlSym) setSymbol(urlSym.toUpperCase());
    }
  }, []);

  const loadWeights = useCallback(async () => {
    try {
      const w = await apiFetch<OptionsScoringWeights>("/api/options/selection/weights");
      setWLiq(w.liquidity);
      setWSpr(w.spread);
      setWAlign(w.strategy_alignment);
      setWDelta(w.delta_suitability);
      setWAff(w.affordability);
      setWIv(w.iv_suitability);
      setEmpiricallyValidated(Boolean(w.empirically_validated));
      setWeightsNote(w.validation_note);
    } catch {
      // keep defaults on initial mount
    }
  }, []);

  useEffect(() => {
    void loadWeights();
  }, [loadWeights]);

  const currentWeightsPayload = () => ({
    liquidity: wLiq,
    spread: wSpr,
    strategy_alignment: wAlign,
    delta_suitability: wDelta,
    affordability: wAff,
    iv_suitability: wIv,
  });

  const handleSaveWeights = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const saved = await apiFetch<OptionsScoringWeights>("/api/options/selection/weights", {
        method: "PUT",
        body: JSON.stringify(currentWeightsPayload()),
      });
      setEmpiricallyValidated(Boolean(saved.empirically_validated));
      setWeightsNote(saved.validation_note);
      setStatus("Saved contract selection scoring weights (sum = 100%).");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save scoring weights.");
    } finally {
      setBusy(false);
    }
  };

  const handleCalibrateWeights = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const cal = await apiFetch<OptionsCalibrateWeightsResponse>(
        "/api/options/selection/weights/calibrate",
        {
          method: "POST",
          body: JSON.stringify({ lookback_days: 30, apply_if_validated: true }),
        }
      );
      setWLiq(cal.weights.liquidity);
      setWSpr(cal.weights.spread);
      setWAlign(cal.weights.strategy_alignment);
      setWDelta(cal.weights.delta_suitability);
      setWAff(cal.weights.affordability);
      setWIv(cal.weights.iv_suitability);
      setEmpiricallyValidated(cal.empirically_validated);
      setWeightsNote(cal.validation_note);
      setStatus(cal.validation_note);
    } catch (err) {
      setError(
        err instanceof ApiClientError ? err.message : "Empirical weight calibration failed."
      );
    } finally {
      setBusy(false);
    }
  };

  const handleRank = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const res = await apiFetch<OptionsContractRankResponse>("/api/options/contracts/rank", {
        method: "POST",
        body: JSON.stringify({
          underlying: symbol,
          right: right || null,
          planned_stop_loss_pct: stopPct,
          weights: currentWeightsPayload(),
          refresh_live: true,
          top_n: 10,
        }),
      });
      setReport(res);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Contract ranking failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-bold tracking-tight">Options Contract Analysis & Selector</h1>
        <p className="text-xs text-slate-400">
          Hard risk & buying-power filtering followed by configurable 6-factor scoring. Rejects
          illiquid far-OTM lottery tickets rather than choosing contracts solely by low price.
        </p>
      </div>

      <ErrorBanner message={error} />
      {status && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-200">
          {status}
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="flex flex-wrap items-center justify-between gap-2">
            <span>Scoring Model Weights (Must Sum to 100%)</span>
            <Badge
              variant={empiricallyValidated ? "emerald" : "amber"}
              data-testid="options-weights-validation-badge"
            >
              {empiricallyValidated ? "EMPIRICALLY VALIDATED" : "HEURISTIC DEFAULTS"}
            </Badge>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <label className="text-xs text-slate-400">
              Liquidity (%)
              <Input aria-label="Liquidity Weight" value={wLiq} onChange={(e) => setWLiq(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Bid/Ask Spread (%)
              <Input value={wSpr} onChange={(e) => setWSpr(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Strategy Alignment (%)
              <Input value={wAlign} onChange={(e) => setWAlign(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Delta Suitability (%)
              <Input value={wDelta} onChange={(e) => setWDelta(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              Affordability (%)
              <Input value={wAff} onChange={(e) => setWAff(e.target.value)} />
            </label>
            <label className="text-xs text-slate-400">
              IV & Theta (%)
              <Input value={wIv} onChange={(e) => setWIv(e.target.value)} />
            </label>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] text-amber-200/90">
              {weightsNote || "Unvalidated heuristic defaults until calibrated on historical options data."}
            </span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => void handleCalibrateWeights()}
                disabled={busy}
              >
                <FlaskConical className="h-3.5 w-3.5" /> Calibrate on Historical Chains
              </Button>
              <Button size="sm" variant="secondary" onClick={() => void handleSaveWeights()} disabled={busy}>
                <Save className="h-3.5 w-3.5" /> Save Weights
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Evaluate & Rank Contracts</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void handleRank(e)} className="flex flex-wrap items-end gap-3">
            <label className="text-xs text-slate-400">
              Underlying
              <Input
                aria-label="Rank Underlying"
                className="w-28"
                value={symbol}
                onChange={(e) => setSymbol(e.target.value.toUpperCase())}
              />
            </label>
            <label className="text-xs text-slate-400">
              Direction
              <Select
                aria-label="Rank Direction"
                value={right}
                onChange={(e) => setRight(e.target.value as "" | "call" | "put")}
              >
                <option value="">Calls & Puts</option>
                <option value="call">Calls Only</option>
                <option value="put">Puts Only</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Planned Stop Threshold (%)
              <Input className="w-28" value={stopPct} onChange={(e) => setStopPct(e.target.value)} />
            </label>
            <Button type="submit" disabled={busy}>
              <Search className="h-4 w-4" /> Run Contract Selector
            </Button>
          </form>
        </CardContent>
      </Card>

      {report && (
        <Card>
          <CardHeader>
            <CardTitle>
              {report.underlying_symbol} Ranking Results — {report.eligible_count} eligible /{" "}
              {report.evaluated_count} evaluated
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4" data-testid="options-rank-report">
            {Object.keys(report.rejection_counts).length > 0 && (
              <div className="rounded-lg border border-border bg-elevated/60 p-3 text-xs">
                <div className="mb-1.5 font-semibold text-slate-300">
                  Risk & Eligibility Filter Rejections ({report.rejected_count} excluded):
                </div>
                <div className="flex flex-wrap gap-1.5 font-mono">
                  {Object.entries(report.rejection_counts).map(([reason, cnt]) => (
                    <Badge key={reason} variant="neutral">
                      {reason}: {cnt}
                    </Badge>
                  ))}
                </div>
              </div>
            )}

            {report.ranked.length === 0 ? (
              <p className="text-xs text-amber-200">
                Zero contracts passed all 13 pre-trade risk and affordability checks under your
                current risk profile. Adjust capital / premium limits under Account Configuration or
                inspect another underlying.
              </p>
            ) : (
              <div className="space-y-3">
                {report.ranked.map((item, idx) => (
                  <div key={item.contract.occ_symbol} className="rounded-lg border border-border p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 font-mono text-sm">
                        <Badge variant="emerald">
                          <Award className="mr-1 inline h-3 w-3" />#{idx + 1} Score {item.total_score}
                        </Badge>
                        <span className="font-bold text-white">{item.contract.occ_symbol}</span>
                        <Badge variant={item.contract.right === "call" ? "emerald" : "rose"}>
                          {item.contract.right.toUpperCase()}
                        </Badge>
                        <span className="text-xs text-slate-300">
                          Ask ${item.contract.ask} · Debit ${item.contract.total_debit} · Fees $
                          {item.risk_validation.estimated_fees} · Max Loss $
                          {item.risk_validation.max_possible_loss}
                        </span>
                      </div>
                      <Badge variant="emerald">13/13 RISK CHECKS PASSED</Badge>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2 font-mono text-[11px] text-slate-400">
                      {Object.entries(item.component_scores).map(([k, v]) => (
                        <span key={k} className="rounded bg-elevated px-2 py-0.5">
                          {k}: {v}
                        </span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
