import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * Format a fixed-point decimal string from the backend as USD without mutating
 * accounting values. Display-only formatting.
 */
export function fmtUsd(value: string | number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return String(value);
  const sign = num < 0 ? "-" : "";
  const abs = Math.abs(num);
  return `${sign}$${abs.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

export function fmtSignedUsd(value: string | number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return String(value);
  const prefix = num > 0 ? "+" : "";
  return `${prefix}${fmtUsd(num, decimals)}`;
}

export function fmtBtc(value: string | number | null | undefined, maxDecimals = 6): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return String(value);
  return `${num.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: maxDecimals,
  })} BTC`;
}

export function fmtPct(
  value: string | number | null | undefined,
  decimals = 2,
  isRatio = false
): string {
  if (value === null || value === undefined || value === "") return "—";
  const raw = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(raw)) return String(value);
  const pct = isRatio ? raw * 100 : raw;
  return `${pct.toFixed(decimals)}%`;
}

export function fmtBps(value: string | number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return String(value);
  return `${num.toFixed(decimals)} bps`;
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-US", {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function pnlColorClass(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "text-slate-300";
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num) || num === 0) return "text-slate-300";
  return num > 0 ? "text-emerald-400" : "text-rose-400";
}
