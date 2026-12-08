"use client";

import React from "react";

export function MiniEquitySvgChart({
  points,
  height = 140,
}: {
  points: Array<{ ts: string; equity: string }>;
  height?: number;
}) {
  if (!points || points.length < 2) {
    return (
      <div className="flex h-32 items-center justify-center rounded-lg border border-dashed border-slate-700/60 text-xs text-slate-400">
        Run a backtest to plot equity curve
      </div>
    );
  }
  const vals = points.map((p) => Number(p.equity));
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(1e-6, maxV - minV);
  const width = 560;
  const pad = 12;

  const coords = vals.map((v, idx) => {
    const x = pad + (idx / Math.max(1, vals.length - 1)) * (width - pad * 2);
    const y = height - pad - ((v - minV) / span) * (height - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const rising = vals[vals.length - 1] >= vals[0];
  const stroke = rising ? "#10b981" : "#f43f5e";

  return (
    <div className="w-full overflow-hidden rounded-lg border border-slate-700/50 bg-slate-950/30 p-2">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full"
        style={{ height }}
        role="img"
        aria-label="Backtest equity curve"
      >
        <polyline
          fill="none"
          stroke={stroke}
          strokeWidth="2.2"
          strokeLinejoin="round"
          points={coords.join(" ")}
        />
      </svg>
      <div className="mt-1 flex justify-between font-mono text-[10px] text-slate-400">
        <span>Start: ${vals[0].toFixed(2)}</span>
        <span>
          Min: ${minV.toFixed(2)} · Max: ${maxV.toFixed(2)}
        </span>
        <span>End: ${vals[vals.length - 1].toFixed(2)}</span>
      </div>
    </div>
  );
}

export function HorizontalBarChart({
  items,
  maxValue,
}: {
  items: Array<{ label: string; value: number; badge?: string; tone?: "sky" | "amber" | "rose" | "emerald" }>;
  maxValue?: number;
}) {
  if (!items.length) {
    return <div className="text-xs text-slate-400">No metrics available yet.</div>;
  }
  const topMax = maxValue ?? Math.max(0.0001, ...items.map((i) => Math.abs(i.value)));

  const toneClass = (tone?: string) => {
    if (tone === "rose") return "bg-rose-500";
    if (tone === "amber") return "bg-amber-500";
    if (tone === "emerald") return "bg-emerald-500";
    return "bg-sky-500";
  };

  return (
    <div className="space-y-2">
      {items.map((item) => {
        const pct = Math.min(100, Math.max(2, (Math.abs(item.value) / topMax) * 100));
        return (
          <div key={item.label} className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <span className="truncate font-mono text-slate-300">{item.label}</span>
              <span className="font-mono text-slate-400">
                {item.value.toFixed(4)}
                {item.badge ? ` (${item.badge})` : ""}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800/70">
              <div
                className={`h-full rounded-full ${toneClass(item.tone)}`}
                style={{ width: `${pct}%` }}
              />
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function HistogramChart({
  bins,
}: {
  bins: Array<{ label: string; count: number }>;
}) {
  if (!bins.length) {
    return <div className="text-xs text-slate-400">No distribution data.</div>;
  }
  const maxC = Math.max(1, ...bins.map((b) => b.count));
  return (
    <div className="flex h-28 items-end gap-1.5 rounded-lg border border-slate-700/50 bg-slate-950/30 p-2.5">
      {bins.map((b, idx) => {
        const hPct = Math.max(4, Math.round((b.count / maxC) * 100));
        return (
          <div key={`${b.label}-${idx}`} className="flex flex-1 flex-col items-center gap-1">
            <div className="flex h-20 w-full items-end">
              <div
                className="w-full rounded-t bg-sky-500/80 transition-all hover:bg-sky-400"
                style={{ height: `${hPct}%` }}
                title={`${b.label}: ${b.count}`}
              />
            </div>
            <span className="w-full truncate text-center font-mono text-[9px] text-slate-400">
              {b.label}
            </span>
          </div>
        );
      })}
    </div>
  );
}

export function ReliabilityCurveChart({
  bins,
}: {
  bins: Array<{
    bin_low: number;
    bin_high: number;
    count: number;
    mean_predicted: number;
    empirical_rate: number;
  }>;
}) {
  if (!bins || bins.length === 0) {
    return <div className="text-xs text-slate-400">No calibration curve available.</div>;
  }
  const size = 180;
  const pad = 18;
  const span = size - pad * 2;
  const pts = bins
    .map((b) => {
      const x = pad + b.mean_predicted * span;
      const y = size - pad - b.empirical_rate * span;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  return (
    <div className="flex items-center gap-3 rounded-lg border border-slate-700/50 bg-slate-950/30 p-2.5">
      <svg
        viewBox={`0 0 ${size} ${size}`}
        className="h-36 w-36 shrink-0"
        role="img"
        aria-label="Probability calibration reliability curve"
      >
        <line
          x1={pad}
          y1={size - pad}
          x2={size - pad}
          y2={pad}
          stroke="#475569"
          strokeDasharray="4 3"
          strokeWidth="1.2"
        />
        <polyline fill="none" stroke="#38bdf8" strokeWidth="2.2" points={pts} />
        {bins.map((b, idx) => (
          <circle
            key={idx}
            cx={pad + b.mean_predicted * span}
            cy={size - pad - b.empirical_rate * span}
            r="3"
            fill="#10b981"
          />
        ))}
      </svg>
      <div className="space-y-1 text-[11px] text-slate-400">
        <div className="font-semibold text-slate-200">Probability Calibration</div>
        <div>Dashed diagonal = ideal 1:1 calibration.</div>
        <div>Blue/green points = empirical win rate per predicted probability decile.</div>
      </div>
    </div>
  );
}

export function CorrelationHeatmap({
  featureNames,
  matrix,
}: {
  featureNames: string[];
  matrix: number[][];
}) {
  const cap = Math.min(8, featureNames.length, matrix.length);
  if (cap === 0) {
    return <div className="text-xs text-slate-400">Inspect a dataset to compute correlations.</div>;
  }
  const names = featureNames.slice(0, cap);

  const cellBg = (v: number) => {
    if (v >= 0.7) return "bg-emerald-500/50 text-emerald-100";
    if (v >= 0.3) return "bg-emerald-500/25 text-emerald-200";
    if (v <= -0.7) return "bg-rose-500/50 text-rose-100";
    if (v <= -0.3) return "bg-rose-500/25 text-rose-200";
    return "bg-slate-800/60 text-slate-300";
  };

  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse font-mono text-[10px]">
        <thead>
          <tr>
            <th className="p-1 text-left text-slate-400">Feature</th>
            {names.map((n) => (
              <th key={n} className="p-1 text-center text-slate-400" title={n}>
                {n.slice(0, 8)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {names.map((rowName, i) => (
            <tr key={rowName}>
              <td className="p-1 pr-2 text-slate-300" title={rowName}>
                {rowName.slice(0, 16)}
              </td>
              {names.map((colName, j) => {
                const val = matrix[i]?.[j] ?? 0;
                return (
                  <td
                    key={`${rowName}-${colName}`}
                    className={`border border-slate-900/60 p-1 text-center ${cellBg(val)}`}
                  >
                    {val.toFixed(2)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
