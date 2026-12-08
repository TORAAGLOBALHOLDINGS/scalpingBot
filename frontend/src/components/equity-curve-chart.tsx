"use client";

import React, { useId } from "react";
import { fmtSignedUsd, fmtUsd } from "@/lib/utils";

export interface EquityPoint {
  label: string;
  value: number;
  drawdownPct?: number;
}

interface EquityCurveChartProps {
  points: EquityPoint[];
  title?: string;
  signedValues?: boolean;
  height?: number;
}

export function EquityCurveChart({
  points,
  title = "Cumulative Equity Curve",
  signedValues = false,
  height = 170,
}: EquityCurveChartProps) {
  const gradId = useId();
  if (points.length === 0) {
    return null;
  }

  const width = 720;
  const padX = 16;
  const padY = 18;
  const innerW = width - padX * 2;
  const innerH = height - padY * 2;

  const vals = points.map((p) => p.value);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || 1;
  const firstVal = vals[0] ?? 0;
  const lastVal = vals[vals.length - 1] ?? 0;
  const isPositive = signedValues ? lastVal >= 0 : lastVal >= firstVal;

  const toX = (i: number) =>
    points.length === 1 ? width / 2 : padX + (i / (points.length - 1)) * innerW;
  const toY = (v: number) => padY + innerH - ((v - minV) / span) * innerH;

  const linePts = points.map((p, i) => `${toX(i).toFixed(1)},${toY(p.value).toFixed(1)}`).join(" ");
  const areaPts = `${toX(0).toFixed(1)},${(padY + innerH).toFixed(1)} ${linePts} ${toX(
    points.length - 1
  ).toFixed(1)},${(padY + innerH).toFixed(1)}`;

  const maxDd = Math.max(0, ...points.map((p) => p.drawdownPct ?? 0));
  const strokeColor = isPositive ? "#10b981" : "#f43f5e";
  const fmtVal = (n: number) => (signedValues ? fmtSignedUsd(n) : fmtUsd(n));

  return (
    <div
      data-testid="equity-curve-chart"
      className="space-y-2 rounded-lg border border-border bg-surface/80 p-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-semibold text-slate-200">{title}</span>
        <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] text-slate-400">
          <span>
            Start: <strong className="text-slate-200">{fmtVal(firstVal)}</strong>
          </span>
          <span>
            End:{" "}
            <strong className={isPositive ? "text-emerald-400" : "text-rose-400"}>
              {fmtVal(lastVal)}
            </strong>
          </span>
          {maxDd > 0 && (
            <span>
              Peak DD: <strong className="text-rose-300">{maxDd.toFixed(2)}%</strong>
            </span>
          )}
        </div>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-40 w-full overflow-visible"
        role="img"
        aria-label={title}
      >
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={strokeColor} stopOpacity="0.28" />
            <stop offset="100%" stopColor={strokeColor} stopOpacity="0.02" />
          </linearGradient>
        </defs>
        <line
          x1={padX}
          y1={padY + innerH / 2}
          x2={width - padX}
          y2={padY + innerH / 2}
          stroke="#1e293b"
          strokeDasharray="4 4"
        />
        <polygon points={areaPts} fill={`url(#${gradId})`} />
        <polyline
          fill="none"
          stroke={strokeColor}
          strokeWidth="2.25"
          strokeLinejoin="round"
          strokeLinecap="round"
          points={linePts}
        />
      </svg>

      <div className="flex items-center justify-between font-mono text-[10px] text-slate-500">
        <span>{points[0]?.label}</span>
        <span>{points[points.length - 1]?.label}</span>
      </div>
    </div>
  );
}
