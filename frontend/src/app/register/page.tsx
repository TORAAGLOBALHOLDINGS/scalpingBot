"use client";

import { CheckCircle2, ShieldCheck, UserPlus } from "lucide-react";
import Link from "next/link";
import React, { useState } from "react";
import { AuthPlatformShowcase } from "@/components/auth-platform-showcase";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";

export default function RegisterPage() {
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [ackRisk, setAckRisk] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!ackRisk) {
      setError("Please acknowledge the non-custodial trading risk disclosure to continue.");
      return;
    }
    setSubmitting(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({
          email,
          password,
          display_name: displayName.trim() ? displayName.trim() : null,
        }),
      });
      setSuccessMsg(res.message);
      setPassword("");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Registration failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4 py-8 sm:px-6 lg:px-8">
      <div className="mx-auto grid w-full max-w-6xl items-stretch gap-6 lg:grid-cols-12">
        {/* Left on Desktop / Below on Mobile: Interactive Platform Showcase & 4-Step Onboarding */}
        <div className="order-2 flex lg:order-1 lg:col-span-7">
          <AuthPlatformShowcase mode="register" />
        </div>

        {/* Right on Desktop / Top on Mobile: Account Creation & Risk Acknowledgement */}
        <div className="order-1 flex flex-col justify-center space-y-4 lg:order-2 lg:col-span-5">
          <Card className="border-border/90 shadow-xl">
            <CardHeader className="space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2 text-base">
                  <UserPlus className="h-4 w-4 text-sky-400" />
                  Create non-custodial account
                </CardTitle>
                <Badge variant="sky">Paper Trading First</Badge>
              </div>
              <p className="text-xs text-slate-400">
                Provision isolated Crypto/Equities Scalping and single-leg Options paper accounts,
                walk-forward backtesting, and MLOps research labs immediately.
              </p>
            </CardHeader>
            <CardContent>
              {successMsg ? (
                <div className="space-y-4 text-xs text-slate-300">
                  <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-emerald-200">
                    {successMsg}
                  </div>
                  <p className="text-slate-400">
                    After receiving your verification token, confirm your email before connecting an
                    exchange or options brokerage account or creating automated strategies.
                  </p>
                  <div className="flex gap-2">
                    <Link href="/verify-email" className="flex-1">
                      <Button className="w-full" variant="secondary">
                        Verify Email Token
                      </Button>
                    </Link>
                    <Link href="/login" className="flex-1">
                      <Button className="w-full">Go to Sign In</Button>
                    </Link>
                  </div>
                </div>
              ) : (
                <form onSubmit={handleSubmit} className="space-y-4">
                  <ErrorBanner message={error} />

                  <div className="space-y-1.5">
                    <label htmlFor="displayName" className="text-xs font-medium text-slate-300">
                      Display Name (optional)
                    </label>
                    <Input
                      id="displayName"
                      value={displayName}
                      onChange={(e) => setDisplayName(e.target.value)}
                      placeholder="Quant Desk"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="reg-email" className="text-xs font-medium text-slate-300">
                      Email Address
                    </label>
                    <Input
                      id="reg-email"
                      type="email"
                      autoComplete="email"
                      required
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="trader@example.com"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label htmlFor="reg-password" className="text-xs font-medium text-slate-300">
                      Password (minimum 12 characters)
                    </label>
                    <Input
                      id="reg-password"
                      type="password"
                      autoComplete="new-password"
                      minLength={12}
                      required
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="Use a strong unique passphrase"
                    />
                  </div>

                  <label className="flex items-start gap-2.5 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-[11px] leading-relaxed text-amber-100">
                    <input
                      type="checkbox"
                      checked={ackRisk}
                      onChange={(e) => setAckRisk(e.target.checked)}
                      className="mt-0.5 rounded border-slate-600"
                    />
                    <span>
                      I understand Scalper is non-custodial software, paper/sandbox/backtest results
                      are <strong>hypothetical</strong>, live trading is disabled by default across
                      both Scalping and Options domains, and crypto, equity, and options trading can
                      result in substantial financial loss with no guaranteed profits.
                    </span>
                  </label>

                  <Button type="submit" className="w-full" disabled={submitting}>
                    {submitting ? "Creating account…" : "Create Account"}
                  </Button>

                  <div className="border-t border-border pt-3 text-center text-xs text-slate-400">
                    Already have an account?{" "}
                    <Link href="/login" className="font-medium text-sky-400 hover:text-sky-300">
                      Sign in
                    </Link>
                  </div>
                </form>
              )}
            </CardContent>
          </Card>

          <div
            data-testid="register-included-environments"
            className="rounded-xl border border-border bg-surface/70 p-4 text-[11px] text-slate-300 space-y-2"
          >
            <div className="flex items-center gap-1.5 font-semibold text-slate-200">
              <ShieldCheck className="h-3.5 w-3.5 text-sky-400" />
              What Is Provisioned Out-of-the-Box (No Broker Key Required to Start)
            </div>
            <ul className="space-y-1.5 text-slate-400">
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                <span>
                  <strong className="text-slate-300">Isolated Options Paper Ledger:</strong> T+1
                  settled-cash accounting, realistic bid/ask + fee-drag simulation, and 4 built-in
                  intraday strategies.
                </span>
              </li>
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                <span>
                  <strong className="text-slate-300">Crypto &amp; Equities Paper Bots:</strong>{" "}
                  Level-2 order-book depth fills, 18-check synchronous risk engine, and contract
                  spec browser.
                </span>
              </li>
              <li className="flex items-start gap-1.5">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                <span>
                  <strong className="text-slate-300">Walk-Forward Tournaments &amp; MLOps:</strong>{" "}
                  Champion/Challenger RTH ML retrainer, PSI/Brier drift monitor, and AES-256-GCM
                  credential vault when ready to connect tastytrade, Tradier, IBKR, Coinbase, or
                  Alpaca.
                </span>
              </li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  );
}
