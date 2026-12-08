"use client";

import { Database, Download, Eye, ShieldCheck, Sliders } from "lucide-react";
import React, { useState } from "react";
import { CorrelationHeatmap, HistogramChart } from "@/components/studio/studio-charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { apiFetch } from "@/lib/api";
import { inferVenueForSymbol } from "@/lib/instruments-fallback";
import {
  STARTER_CUSTOM_FEATURE,
  type StudioDataset,
  type StudioFeatureCatalogItem,
  type StudioFeatureSet,
} from "@/lib/studio-types";

export function DataFeaturesPanel({
  isLight,
  datasets,
  featureSets,
  featureCatalog,
  instruments,
  selectedProjectId,
  onRefresh,
}: {
  isLight: boolean;
  datasets: StudioDataset[];
  featureSets: StudioFeatureSet[];
  featureCatalog: StudioFeatureCatalogItem[];
  instruments: string[];
  selectedProjectId: string | null;
  onRefresh: () => Promise<void>;
}) {
  const defaultEnd = new Date().toISOString().slice(0, 16);
  const defaultStart = new Date(Date.now() - 24 * 3600 * 1000).toISOString().slice(0, 16);

  const initialSymbol = instruments[0] || "BTC/USD";
  const [dsName, setDsName] = useState("btc_1m_research");
  const [exchange, setExchange] = useState(() => inferVenueForSymbol(initialSymbol));
  const [symbol, setSymbol] = useState(initialSymbol);
  const [interval, setInterval] = useState<"1m" | "5m" | "15m" | "1h">("1m");
  const [dataStart, setDataStart] = useState(defaultStart);
  const [dataEnd, setDataEnd] = useState(defaultEnd);

  const [availability, setAvailability] = useState<{
    total_stored_bars: number;
    range_bars: number;
    missing_bars_count: number;
    completeness_pct: number;
  } | null>(null);

  const [previewRows, setPreviewRows] = useState<
    Array<{ open_time: string; open: string; high: string; low: string; close: string; volume: string }>
  >([]);

  const [fsName, setFsName] = useState("alpha_causal_v1");
  const [selectedBuiltins, setSelectedBuiltins] = useState<string[]>(
    featureCatalog.slice(0, 19).map((f) => f.name)
  );
  const [includeCustomFeature, setIncludeCustomFeature] = useState(false);
  const [customFeatureName, setCustomFeatureName] = useState("close_dev_12_pct");
  const [customFeatureCode, setCustomFeatureCode] = useState(STARTER_CUSTOM_FEATURE);

  const [inspectFsId, setInspectFsId] = useState<string>(featureSets[0]?.id || "");
  const [inspectDsId, setInspectDsId] = useState<string>(datasets[0]?.id || "");
  const [featureAnalysis, setFeatureAnalysis] = useState<{
    row_count: number;
    feature_names: string[];
    distributions: Array<{
      name: string;
      category: string;
      mean: number;
      std: number;
      min: number;
      max: number;
      histogram: Array<{ bin_start: number; bin_end: number; count: number }>;
    }>;
    correlations: number[][];
  } | null>(null);

  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const cardSurface = isLight
    ? "border-slate-300 bg-white text-slate-900"
    : "border-border bg-surface text-slate-100";

  const checkAvailability = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const qs = new URLSearchParams({
        exchange,
        symbol,
        candle_interval: interval,
        data_start: new Date(dataStart).toISOString(),
        data_end: new Date(dataEnd).toISOString(),
      });
      const res = await apiFetch<{
        total_stored_bars: number;
        range_bars: number;
        missing_bars_count: number;
        completeness_pct: number;
      }>(`/api/studio/datasets/availability?${qs.toString()}`);
      setAvailability(res);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Failed to inspect market data.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateDataset = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const created = await apiFetch<StudioDataset>("/api/studio/datasets", {
        method: "POST",
        body: JSON.stringify({
          name: dsName,
          project_id: selectedProjectId,
          exchange,
          symbol,
          candle_interval: interval,
          data_start: new Date(dataStart).toISOString(),
          data_end: new Date(dataEnd).toISOString(),
        }),
      });
      setInspectDsId(created.id);
      await onRefresh();
      setFeedback(
        `Created dataset ${created.name} v${created.version} (${created.row_count} bars, sha256=${created.content_sha256.slice(0, 12)}).`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Dataset creation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handlePreviewDataset = async (id: string) => {
    setBusy(true);
    try {
      const res = await apiFetch<{
        rows: Array<{ open_time: string; open: string; high: string; low: string; close: string; volume: string }>;
      }>(`/api/studio/datasets/${id}/preview?limit=15`);
      setPreviewRows(res.rows);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Preview failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleExportDataset = async (ds: StudioDataset, fmt: "csv" | "jsonl") => {
    try {
      const resp = await fetch(`/api/studio/datasets/${ds.id}/export?format=${fmt}`, {
        credentials: "include",
      });
      if (!resp.ok) throw new Error(`Export failed (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${ds.name}_v${ds.version}.${fmt}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Export failed.");
    }
  };

  const toggleBuiltinFeature = (name: string) => {
    setSelectedBuiltins((prev) =>
      prev.includes(name) ? prev.filter((x) => x !== name) : [...prev, name]
    );
  };

  const handleCreateFeatureSet = async () => {
    setBusy(true);
    setFeedback(null);
    try {
      const created = await apiFetch<StudioFeatureSet>("/api/studio/features", {
        method: "POST",
        body: JSON.stringify({
          name: fsName,
          project_id: selectedProjectId,
          dataset_id: inspectDsId || datasets[0]?.id || null,
          builtin_features: selectedBuiltins,
          custom_transforms: includeCustomFeature
            ? [{ name: customFeatureName, code: customFeatureCode }]
            : [],
        }),
      });
      setInspectFsId(created.id);
      await onRefresh();
      setFeedback(
        `Created feature set ${created.name} v${created.version} (${created.feature_names.length} causal features · Anti-leakage check: ${
          created.leakage_check_passed ? "PASSED" : "FAILED"
        }).`
      );
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Feature set creation failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleInspectFeatures = async () => {
    const fId = inspectFsId || featureSets[0]?.id;
    const dId = inspectDsId || datasets[0]?.id;
    if (!fId || !dId) {
      setFeedback("Create/select both a dataset and a feature set to inspect distributions.");
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const res = await apiFetch<{
        analysis: {
          row_count: number;
          feature_names: string[];
          distributions: Array<{
            name: string;
            category: string;
            mean: number;
            std: number;
            min: number;
            max: number;
            histogram: Array<{ bin_start: number; bin_end: number; count: number }>;
          }>;
          correlations: number[][];
        };
      }>(`/api/studio/features/${fId}/inspect?dataset_id=${dId}`);
      setFeatureAnalysis(res.analysis);
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : "Feature inspection failed.");
    } finally {
      setBusy(false);
    }
  };

  const categories = Array.from(new Set(featureCatalog.map((f) => f.category)));

  return (
    <div className="space-y-5">
      {feedback && (
        <div className="rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-2.5 text-xs text-sky-200">
          {feedback}
        </div>
      )}

      {/* 1. Dataset Management Workspace */}
      <div className={`rounded-xl border p-4 ${cardSurface}`}>
        <div className="mb-3 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 text-sky-400" />
            <span className="text-sm font-semibold">Historical Market Dataset Builder & Gap Inspector</span>
          </div>
          <Badge variant="sky">Immutable SHA-256 Versioning</Badge>
        </div>

        <div className="grid gap-3 sm:grid-cols-6">
          <div>
            <label className="mb-1 block text-xs text-slate-400">Dataset Name</label>
            <Input value={dsName} onChange={(e) => setDsName(e.target.value)} />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Exchange</label>
            <Input value={exchange} onChange={(e) => setExchange(e.target.value)} />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Instrument</label>
            <select
              aria-label="Dataset Instrument"
              value={symbol}
              onChange={(e) => {
                const nextSym = e.target.value;
                setSymbol(nextSym);
                setExchange(inferVenueForSymbol(nextSym));
              }}
              className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
            >
              {instruments.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Interval</label>
            <select
              aria-label="Dataset Interval"
              value={interval}
              onChange={(e) => setInterval(e.target.value as "1m" | "5m" | "15m" | "1h")}
              className="w-full rounded-lg border border-border bg-elevated px-3 py-2 text-sm text-slate-100"
            >
              <option value="1m">1m</option>
              <option value="5m">5m</option>
              <option value="15m">15m</option>
              <option value="1h">1h</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Start (UTC)</label>
            <Input type="datetime-local" value={dataStart} onChange={(e) => setDataStart(e.target.value)} />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">End (UTC)</label>
            <Input type="datetime-local" value={dataEnd} onChange={(e) => setDataEnd(e.target.value)} />
          </div>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" onClick={checkAvailability} disabled={busy}>
            Inspect Available Data & Gaps
          </Button>
          <Button size="sm" onClick={handleCreateDataset} disabled={busy}>
            Create Versioned Dataset
          </Button>
          {availability && (
            <span className="font-mono text-xs text-slate-300">
              Stored: {availability.total_stored_bars} bars · Window: {availability.range_bars} bars · Missing:{" "}
              {availability.missing_bars_count} ({availability.completeness_pct}% complete)
            </span>
          )}
        </div>

        {/* Datasets Table */}
        {datasets.length > 0 && (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 text-slate-400">
                <tr>
                  <th className="py-2 pr-3">Name / Version</th>
                  <th className="py-2 pr-3">Instrument</th>
                  <th className="py-2 pr-3">Rows</th>
                  <th className="py-2 pr-3">Missing Bars</th>
                  <th className="py-2 pr-3">SHA-256</th>
                  <th className="py-2">Actions</th>
                </tr>
              </thead>
              <tbody>
                {datasets.map((d) => (
                  <tr key={d.id} className="border-b border-slate-800/50">
                    <td className="py-2 pr-3 font-semibold">
                      {d.name} <Badge variant="neutral">v{d.version}</Badge>
                    </td>
                    <td className="py-2 pr-3 font-mono">
                      {d.exchange}:{d.symbol} ({d.candle_interval})
                    </td>
                    <td className="py-2 pr-3 font-mono">{d.row_count}</td>
                    <td className="py-2 pr-3 font-mono">{d.missing_bars_count}</td>
                    <td className="py-2 pr-3 font-mono text-slate-400">{d.content_sha256.slice(0, 12)}</td>
                    <td className="flex gap-1.5 py-2">
                      <Button size="sm" variant="secondary" onClick={() => handlePreviewDataset(d.id)}>
                        <Eye className="mr-1 h-3 w-3" />
                        Preview
                      </Button>
                      <Button size="sm" variant="secondary" onClick={() => handleExportDataset(d, "csv")}>
                        <Download className="mr-1 h-3 w-3" />
                        CSV
                      </Button>
                      <Button size="sm" variant="secondary" onClick={() => handleExportDataset(d, "jsonl")}>
                        JSONL
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {previewRows.length > 0 && (
          <div className="mt-3 max-h-48 overflow-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2 font-mono text-[11px]">
            {previewRows.map((r) => (
              <div key={r.open_time} className="flex justify-between border-b border-slate-900 py-1">
                <span>{r.open_time}</span>
                <span>
                  O:{r.open} H:{r.high} L:{r.low} C:{r.close} V:{r.volume}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 2. Feature Engineering Studio */}
      <div className={`rounded-xl border p-4 ${cardSurface}`}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Sliders className="h-4 w-4 text-emerald-400" />
            <span className="text-sm font-semibold">Causal Feature Engineering & Anti-Leakage Studio</span>
          </div>
          <Badge variant="emerald">
            <ShieldCheck className="mr-1 h-3 w-3" />
            Forward-Perturbation Zero-Leakage Verified
          </Badge>
        </div>

        <div className="mb-3 grid gap-3 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs text-slate-400">Feature Set Name</label>
            <Input value={fsName} onChange={(e) => setFsName(e.target.value)} />
          </div>
          <div className="flex items-end gap-2">
            <Button size="sm" onClick={handleCreateFeatureSet} disabled={busy}>
              Save & Verify Feature Set ({selectedBuiltins.length + (includeCustomFeature ? 1 : 0)} features)
            </Button>
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-4">
          {categories.map((cat) => (
            <div key={cat} className="rounded-lg border border-slate-800 bg-slate-900/40 p-2.5">
              <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-sky-300">
                {cat.replace("_", " ")}
              </div>
              <div className="space-y-1">
                {featureCatalog
                  .filter((f) => f.category === cat)
                  .map((f) => (
                    <label
                      key={f.name}
                      className="flex cursor-pointer items-center gap-2 text-xs text-slate-300"
                      title={f.description}
                    >
                      <input
                        type="checkbox"
                        checked={selectedBuiltins.includes(f.name)}
                        onChange={() => toggleBuiltinFeature(f.name)}
                      />
                      <span className="truncate font-mono text-[11px]">{f.name}</span>
                    </label>
                  ))}
              </div>
            </div>
          ))}
        </div>

        {/* Optional Custom Python Feature Transformation */}
        <div className="mt-4 rounded-lg border border-slate-800 bg-slate-900/40 p-3">
          <label className="flex cursor-pointer items-center gap-2 text-xs font-semibold">
            <input
              type="checkbox"
              checked={includeCustomFeature}
              onChange={(e) => setIncludeCustomFeature(e.target.checked)}
            />
            Add Isolated Custom Python Feature Transformation
          </label>
          {includeCustomFeature && (
            <div className="mt-2 space-y-2">
              <Input
                value={customFeatureName}
                onChange={(e) => setCustomFeatureName(e.target.value)}
                placeholder="custom_feature_name"
              />
              <textarea
                value={customFeatureCode}
                onChange={(e) => setCustomFeatureCode(e.target.value)}
                rows={5}
                className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-xs text-emerald-200"
              />
            </div>
          )}
        </div>

        {/* Distribution & Correlation Inspector */}
        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-800 pt-3">
          <select
            value={inspectFsId}
            onChange={(e) => setInspectFsId(e.target.value)}
            className="rounded-lg border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
          >
            <option value="">Latest Feature Set</option>
            {featureSets.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name} v{f.version} ({f.feature_names.length} cols)
              </option>
            ))}
          </select>
          <select
            value={inspectDsId}
            onChange={(e) => setInspectDsId(e.target.value)}
            className="rounded-lg border border-border bg-elevated px-2.5 py-1.5 text-xs text-slate-100"
          >
            <option value="">Latest Dataset</option>
            {datasets.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name} v{d.version} ({d.symbol})
              </option>
            ))}
          </select>
          <Button size="sm" variant="secondary" onClick={handleInspectFeatures} disabled={busy}>
            Compute Distributions & Correlations
          </Button>
        </div>

        {featureAnalysis && (
          <div className="mt-4 grid gap-4 lg:grid-cols-2">
            <div>
              <div className="mb-2 text-xs font-semibold">
                Feature Distribution ({featureAnalysis.distributions[0]?.name} · {featureAnalysis.row_count} rows)
              </div>
              {featureAnalysis.distributions[0] && (
                <HistogramChart
                  bins={featureAnalysis.distributions[0].histogram.map((h) => ({
                    label: h.bin_start.toFixed(2),
                    count: h.count,
                  }))}
                />
              )}
            </div>
            <div>
              <div className="mb-2 text-xs font-semibold">Top Feature Correlation Matrix</div>
              <CorrelationHeatmap
                featureNames={featureAnalysis.feature_names}
                matrix={featureAnalysis.correlations}
              />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
