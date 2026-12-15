"use client";

import { KeyRound, Lock, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import React, { useState } from "react";
import { AuthPlatformShowcase } from "@/components/auth-platform-showcase";
import { useAuth } from "@/components/auth-provider";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const { refreshUser } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [showMfa, setShowMfa] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await apiFetch("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email,
          password,
          totp_code: totpCode.trim() ? totpCode.trim() : null,
        }),
      });
      await refreshUser();
      router.replace("/dashboard");
    } catch (err) {
      if (err instanceof ApiClientError) {
        if (err.code === "mfa_required" || err.message.toLowerCase().includes("mfa")) {
          setShowMfa(true);
        }
        setError(err.message);
      } else {
        setError("Unable to sign in. Please verify the API server is running.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4 py-8 sm:px-6 lg:px-8">
      <div className="mx-auto grid w-full max-w-6xl items-stretch gap-6 lg:grid-cols-12">
        {/* Left on Desktop / Below on Mobile: Interactive Platform & Domain Architecture Showcase */}
        <div className="order-2 flex lg:order-1 lg:col-span-7">
          <AuthPlatformShowcase mode="login" />
        </div>

        {/* Right on Desktop / Top on Mobile: Focused Sign-In & Session Security Panel */}
        <div className="order-1 flex flex-col justify-center space-y-4 lg:order-2 lg:col-span-5">
          <Card className="border-border/90 shadow-xl">
            <CardHeader className="space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2 text-base">
                  <KeyRound className="h-4 w-4 text-sky-400" />
                  Sign in to your workspace
                </CardTitle>
                <Badge variant="emerald">HttpOnly + CSRF</Badge>
              </div>
              <p className="text-xs text-slate-400">
                Access Scalping Trading, the isolated 15-page Options Day-Trading suite, AI Trading
                Studio, and Market Intelligence.
              </p>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleSubmit} className="space-y-4">
                <ErrorBanner message={error} />

                <div className="space-y-1.5">
                  <label htmlFor="email" className="text-xs font-medium text-slate-300">
                    Email Address
                  </label>
                  <Input
                    id="email"
                    type="email"
                    autoComplete="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="trader@example.com"
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <label htmlFor="password" className="text-xs font-medium text-slate-300">
                      Password
                    </label>
                    <Link
                      href="/forgot-password"
                      className="text-xs text-sky-400 hover:text-sky-300"
                    >
                      Forgot password?
                    </Link>
                  </div>
                  <Input
                    id="password"
                    type="password"
                    autoComplete="current-password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••••••"
                  />
                </div>

                {showMfa ? (
                  <div className="space-y-1.5">
                    <label htmlFor="totp" className="text-xs font-medium text-slate-300">
                      6-Digit Authenticator Code or Recovery Code (XXXX-XXXX)
                    </label>
                    <Input
                      id="totp"
                      type="text"
                      pattern="(\d{6}|[A-Za-z0-9]{4}-?[A-Za-z0-9]{4})"
                      maxLength={9}
                      value={totpCode}
                      onChange={(e) => setTotpCode(e.target.value)}
                      placeholder="123456 or A1B2-C3D4"
                      className="font-mono tracking-widest"
                    />
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setShowMfa(true)}
                    className="text-xs text-slate-400 hover:text-slate-200"
                  >
                    Have 2FA enabled? Enter TOTP or recovery code
                  </button>
                )}

                <Button type="submit" className="w-full" disabled={submitting}>
                  {submitting ? "Authenticating…" : "Sign In"}
                </Button>

                <div className="flex items-center justify-between border-t border-border pt-3 text-xs text-slate-400">
                  <span>
                    New here?{" "}
                    <Link
                      href="/register"
                      className="font-medium text-sky-400 hover:text-sky-300"
                    >
                      Create account
                    </Link>
                  </span>
                  <Link href="/verify-email" className="text-slate-400 hover:text-slate-200">
                    Verify email token
                  </Link>
                </div>
              </form>
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-surface/70 p-4 text-[11px] leading-relaxed text-slate-400 space-y-2">
            <div className="flex items-center gap-1.5 font-semibold text-slate-200">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
              Non-Custodial Custody &amp; Session Guarantees
            </div>
            <p>
              Sessions use short-lived <code className="text-slate-300">HttpOnly</code> cookies,
              rotating refresh tokens, and double-submit CSRF protection—zero bearer tokens or
              brokerage secrets ever touch browser storage.
            </p>
            <div className="flex items-start gap-1.5 border-t border-border/70 pt-2 text-slate-400">
              <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" />
              <span>
                Funds stay in your Coinbase, Alpaca, tastytrade, Tradier, or Interactive Brokers
                account. Both Scalping and Options live-order switches default to{" "}
                <strong className="text-slate-300">disabled</strong>; trading involves substantial
                risk of financial loss.
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
