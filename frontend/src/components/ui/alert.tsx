import { AlertTriangle, Info, ShieldAlert } from "lucide-react";
import * as React from "react";
import { cn } from "@/lib/utils";

export function HypotheticalBanner({
  mode = "paper",
  className,
}: {
  mode?: "paper" | "sandbox" | "backtest" | "live";
  className?: string;
}) {
  if (mode === "live") {
    return (
      <div
        role="status"
        className={cn(
          "flex items-center gap-2.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200",
          className
        )}
      >
        <ShieldAlert className="h-4 w-4 shrink-0 text-rose-400" />
        <span>
          <strong>LIVE EXCHANGE EXECUTION:</strong> Real orders are placed on your connected
          Coinbase account. Cryptocurrency trading carries substantial risk of loss; profits are
          never guaranteed.
        </span>
      </div>
    );
  }

  const label =
    mode === "backtest"
      ? "HYPOTHETICAL BACKTEST PERFORMANCE"
      : mode === "sandbox"
        ? "HYPOTHETICAL SANDBOX (COINBASE ORDER PREVIEW)"
        : "HYPOTHETICAL PAPER TRADING";

  return (
    <div
      role="note"
      className={cn(
        "flex items-center gap-2.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200",
        className
      )}
    >
      <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
      <span>
        <strong>{label}:</strong> Simulated fills, balances, and metrics have inherent limitations,
        do not reflect real exchange execution, and do not imply or guarantee future profits.
      </span>
    </div>
  );
}

export function ErrorBanner({
  message,
  className,
}: {
  message: string | null;
  className?: string;
}) {
  if (!message) return null;
  return (
    <div
      role="alert"
      className={cn(
        "flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200",
        className
      )}
    >
      <Info className="h-4 w-4 shrink-0 text-rose-400" />
      <span>{message}</span>
    </div>
  );
}
