"use client";

import { CheckCircle2, Clock, ShieldCheck } from "lucide-react";
import React from "react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { OptionsLiveReadiness } from "@/lib/options-types";

export function OptionsReadinessCard({
  readiness,
}: {
  readiness: OptionsLiveReadiness | null;
}) {
  if (!readiness || !Array.isArray(readiness.gates)) return null;

  const pct = Math.min(
    100,
    Math.round(
      (readiness.completed_paper_trades /
        Math.max(1, readiness.min_required_paper_trades)) *
        100
    )
  );

  return (
    <Card data-testid="options-readiness-scorecard">
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-sm">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            Micro-Live Readiness Scorecard &amp; RTH Paper Soak Gate
          </CardTitle>
          <div className="flex items-center gap-2">
            <Badge variant={readiness.soak_ready ? "emerald" : "amber"}>
              {readiness.soak_ready ? "PAPER SOAK PASSED" : "PAPER SOAK IN PROGRESS"}
            </Badge>
            <Badge variant={readiness.ready_for_live ? "emerald" : "neutral"}>
              {readiness.passed_count}/{readiness.total_count} GATES PASSED
            </Badge>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 text-slate-300">
          <span>{readiness.summary_note}</span>
          <span className="font-mono text-[11px] text-slate-400">
            Paper Soak: {readiness.completed_paper_trades}/{readiness.min_required_paper_trades}{" "}
            trades ({pct}%)
          </span>
        </div>

        <div className="h-1.5 w-full overflow-hidden rounded-full bg-elevated">
          <div
            className="h-full bg-emerald-500 transition-all"
            style={{ width: `${pct}%` }}
          />
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          {readiness.gates.map((gate) => (
            <div
              key={gate.name}
              data-testid={`readiness-gate-${gate.name}`}
              className="rounded-lg border border-border bg-elevated/40 p-2.5"
            >
              <div className="flex items-center justify-between gap-1.5">
                <span className="font-semibold text-slate-200">{gate.label}</span>
                {gate.passed ? (
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                ) : (
                  <Clock className="h-3.5 w-3.5 shrink-0 text-amber-300" />
                )}
              </div>
              <div className="mt-1 font-mono text-[11px] text-slate-300">
                {gate.current_value}
              </div>
              <div className="mt-0.5 text-[10px] text-slate-500">
                Target: {gate.required_value}
              </div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}
