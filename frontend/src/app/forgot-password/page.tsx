"use client";

import { Mail } from "lucide-react";
import Link from "next/link";
import React, { useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await apiFetch<{ message: string }>("/api/auth/forgot-password", {
        method: "POST",
        body: JSON.stringify({ email }),
      });
      setMessage(res.message);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Request failed.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-6">
      <Card className="w-full max-w-md">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Mail className="h-4 w-4 text-sky-400" />
            Request Password Reset
          </CardTitle>
        </CardHeader>
        <CardContent>
          {message ? (
            <div className="space-y-4 text-xs">
              <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3.5 text-emerald-200">
                {message}
              </div>
              <div className="flex gap-2">
                <Link href="/reset-password" className="flex-1">
                  <Button variant="secondary" className="w-full">
                    Enter Reset Token
                  </Button>
                </Link>
                <Link href="/login" className="flex-1">
                  <Button className="w-full">Back to Sign In</Button>
                </Link>
              </div>
            </div>
          ) : (
            <form onSubmit={handleSubmit} className="space-y-4">
              <ErrorBanner message={error} />
              <div className="space-y-1.5">
                <label htmlFor="fp-email" className="text-xs font-medium text-slate-300">
                  Account Email
                </label>
                <Input
                  id="fp-email"
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="trader@example.com"
                />
              </div>
              <Button type="submit" className="w-full" disabled={submitting}>
                {submitting ? "Sending…" : "Send Reset Link"}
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
    </div>
  );
}
