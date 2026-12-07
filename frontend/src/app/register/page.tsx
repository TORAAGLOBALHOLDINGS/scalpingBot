"use client";

import { UserPlus } from "lucide-react";
import Link from "next/link";
import React, { useState } from "react";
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
    <div className="flex min-h-screen items-center justify-center bg-background p-6">
      <div className="w-full max-w-md space-y-4">
        <div className="flex items-center justify-between">
          <div className="text-base font-bold tracking-tight text-white">SCALPER</div>
          <Badge variant="sky">Paper Trading First</Badge>
        </div>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <UserPlus className="h-4 w-4 text-sky-400" />
              Create non-custodial account
            </CardTitle>
          </CardHeader>
          <CardContent>
            {successMsg ? (
              <div className="space-y-4 text-xs text-slate-300">
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-emerald-200">
                  {successMsg}
                </div>
                <p className="text-slate-400">
                  After receiving your verification token, confirm your email before connecting an
                  exchange API key or creating bots.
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
                    placeholder="Satoshi"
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
                    I understand Scalper is non-custodial software, paper/backtest results are{" "}
                    <strong>hypothetical</strong>, live trading is disabled by default, and
                    cryptocurrency trading can result in financial loss with no guaranteed profits.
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
      </div>
    </div>
  );
}
