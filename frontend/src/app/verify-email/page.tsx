"use client";

import { CheckCircle2 } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import React, { Suspense, useState } from "react";
import { useAuth } from "@/components/auth-provider";
import { ErrorBanner } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";

function VerifyEmailForm() {
  const searchParams = useSearchParams();
  const { refreshUser } = useAuth();
  const [token, setToken] = useState(searchParams.get("token") ?? "");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await apiFetch("/api/auth/verify-email", {
        method: "POST",
        body: JSON.stringify({ token: token.trim() }),
      });
      await refreshUser();
      setDone(true);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Email verification failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card className="w-full max-w-md">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <CheckCircle2 className="h-4 w-4 text-emerald-400" />
          Verify Email Address
        </CardTitle>
      </CardHeader>
      <CardContent>
        {done ? (
          <div className="space-y-4 text-xs">
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-emerald-200">
              Email verified. You can now create bots and connect Coinbase API keys.
            </div>
            <Link href="/dashboard" className="block">
              <Button className="w-full">Continue to Dashboard</Button>
            </Link>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <ErrorBanner message={error} />
            <div className="space-y-1.5">
              <label htmlFor="verify-token" className="text-xs font-medium text-slate-300">
                Verification Token
              </label>
              <Input
                id="verify-token"
                required
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="Paste verification token from email"
                className="font-mono text-xs"
              />
            </div>
            <Button type="submit" className="w-full" disabled={submitting}>
              {submitting ? "Verifying…" : "Verify Email"}
            </Button>
            <div className="text-center text-xs text-slate-400">
              <Link href="/login" className="text-sky-400 hover:text-sky-300">
                Back to Sign In
              </Link>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}

export default function VerifyEmailPage() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6">
      <Suspense fallback={<div className="text-xs text-slate-400">Loading…</div>}>
        <VerifyEmailForm />
      </Suspense>
    </div>
  );
}
