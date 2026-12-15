import type { Metadata } from "next";
import React from "react";
import { AuthProvider } from "@/components/auth-provider";
import "./globals.css";

export const metadata: Metadata = {
  title: "Scalper — Non-Custodial Multi-Asset Quant & Options Trading Suite",
  description:
    "Non-custodial quantitative research, paper simulation, and automated execution suite across Crypto Spot (Coinbase), U.S. Equities (Alpaca), and U.S. Options (tastytrade, Tradier, Interactive Brokers). Paper, sandbox, and backtest performance are hypothetical; no profits are promised or guaranteed.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen bg-background font-sans text-slate-100 antialiased">
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
