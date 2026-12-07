"use client";

import {
  ColorType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import React, { useEffect, useRef } from "react";
import type { Candle } from "@/lib/types";

interface CandlestickChartProps {
  candles: Candle[];
  latestCandle?: Candle | null;
  height?: number;
}

function toChartBar(c: Candle) {
  const sec = Math.floor(new Date(c.open_time).getTime() / 1000) as UTCTimestamp;
  const open = Number(c.open);
  const high = Number(c.high);
  const low = Number(c.low);
  const close = Number(c.close);
  const volume = Number(c.volume);
  return {
    candle: { time: sec, open, high, low, close },
    vol: {
      time: sec,
      value: Number.isFinite(volume) ? volume : 0,
      color: close >= open ? "rgba(16, 185, 129, 0.28)" : "rgba(244, 63, 94, 0.28)",
    },
  };
}

export function CandlestickChart({
  candles,
  latestCandle,
  height = 400,
}: CandlestickChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      width: el.clientWidth || 720,
      height,
      layout: {
        background: { type: ColorType.Solid, color: "#0f1623" },
        textColor: "#94a3b8",
      },
      grid: {
        vertLines: { color: "rgba(30, 41, 59, 0.65)" },
        horzLines: { color: "rgba(30, 41, 59, 0.65)" },
      },
      rightPriceScale: {
        borderColor: "#1e293b",
      },
      timeScale: {
        borderColor: "#1e293b",
        timeVisible: true,
        secondsVisible: false,
      },
      crosshair: {
        vertLine: { color: "#38bdf8", width: 1 },
        horzLine: { color: "#38bdf8", width: 1 },
      },
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#f43f5e",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
    });

    const volSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volSeriesRef.current = volSeries;

    const ro = new ResizeObserver(() => {
      if (containerRef.current && chartRef.current) {
        chartRef.current.applyOptions({ width: containerRef.current.clientWidth });
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volSeriesRef.current = null;
    };
  }, [height]);

  useEffect(() => {
    if (!candleSeriesRef.current || !volSeriesRef.current) return;
    const sorted = [...candles]
      .map(toChartBar)
      .filter((b) => Number.isFinite(b.candle.time) && Number.isFinite(b.candle.close))
      .sort((a, b) => Number(a.candle.time) - Number(b.candle.time));

    // Deduplicate identical open_time buckets
    const dedupCandles: Array<(typeof sorted)[number]["candle"]> = [];
    const dedupVols: Array<(typeof sorted)[number]["vol"]> = [];
    let prevTime: number | null = null;
    for (const item of sorted) {
      const t = Number(item.candle.time);
      if (t === prevTime) {
        dedupCandles[dedupCandles.length - 1] = item.candle;
        dedupVols[dedupVols.length - 1] = item.vol;
      } else {
        dedupCandles.push(item.candle);
        dedupVols.push(item.vol);
        prevTime = t;
      }
    }

    candleSeriesRef.current.setData(dedupCandles);
    volSeriesRef.current.setData(dedupVols);
  }, [candles]);

  useEffect(() => {
    if (!latestCandle || !candleSeriesRef.current || !volSeriesRef.current) return;
    const bar = toChartBar(latestCandle);
    if (!Number.isFinite(bar.candle.time) || !Number.isFinite(bar.candle.close)) return;
    try {
      candleSeriesRef.current.update(bar.candle);
      volSeriesRef.current.update(bar.vol);
    } catch {
      // Ignore out-of-order historical update vs loaded series tail
    }
  }, [latestCandle]);

  return (
    <div className="relative w-full overflow-hidden rounded-lg border border-border bg-surface">
      {candles.length === 0 && (
        <div className="absolute inset-0 z-10 flex items-center justify-center bg-surface/80 text-xs text-slate-400">
          No historical BTC/USD candles loaded yet — run backfill or start the market-data engine.
        </div>
      )}
      <div ref={containerRef} data-testid="candlestick-chart" style={{ height }} />
    </div>
  );
}
