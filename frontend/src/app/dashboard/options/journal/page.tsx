"use client";

import { BookOpen, Plus, Trash2 } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiClientError, apiFetch } from "@/lib/api";
import type { OptionsJournalEntry } from "@/lib/options-types";

export default function OptionsJournalPage() {
  const [entries, setEntries] = useState<OptionsJournalEntry[]>([]);
  const [occSymbol, setOccSymbol] = useState("");
  const [setupTag, setSetupTag] = useState("vwap_breakout_retest");
  const [emotionTag, setEmotionTag] = useState("disciplined");
  const [rating, setRating] = useState("4");
  const [adhered, setAdhered] = useState(true);
  const [notes, setNotes] = useState("");
  const [lessons, setLessons] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setEntries(await apiFetch<OptionsJournalEntry[]>("/api/options/journal"));
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load options journal.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const submitEntry = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!notes.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await apiFetch<OptionsJournalEntry>("/api/options/journal", {
        method: "POST",
        body: JSON.stringify({
          occ_symbol: occSymbol.trim() || null,
          setup_tag: setupTag || null,
          emotion_tag: emotionTag || null,
          rating: rating ? Number(rating) : null,
          notes: notes.trim(),
          lessons_learned: lessons.trim() || null,
          adhered_to_plan: adhered,
        }),
      });
      setNotes("");
      setLessons("");
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to save journal entry.");
    } finally {
      setBusy(false);
    }
  };

  const removeEntry = async (id: string) => {
    setBusy(true);
    setError(null);
    try {
      await apiFetch<void>(`/api/options/journal/${id}`, { method: "DELETE" });
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to delete journal entry.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-bold tracking-tight">Options Trade Journal</h1>
        <p className="text-xs text-slate-400">
          Record setup execution quality, risk plan adherence, and post-trade lessons exclusively
          for Options trades.
        </p>
      </div>

      <ErrorBanner message={error} />

      <Card>
        <CardHeader>
          <CardTitle className="text-sm">New Options Journal Entry</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={submitEntry} className="space-y-3 text-xs">
            <div className="grid gap-2.5 sm:grid-cols-4">
              <div>
                <label className="block text-slate-400">OCC Contract (Optional)</label>
                <input
                  value={occSymbol}
                  onChange={(e) => setOccSymbol(e.target.value)}
                  placeholder="F     261231C00011000"
                  className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5 font-mono"
                />
              </div>
              <div>
                <label className="block text-slate-400">Setup Tag</label>
                <input
                  value={setupTag}
                  onChange={(e) => setSetupTag(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                />
              </div>
              <div>
                <label className="block text-slate-400">Execution State</label>
                <select
                  value={emotionTag}
                  onChange={(e) => setEmotionTag(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                >
                  <option value="disciplined">Disciplined</option>
                  <option value="patient">Patient</option>
                  <option value="hesitant">Hesitant</option>
                  <option value="fomo">Chased / FOMO</option>
                </select>
              </div>
              <div>
                <label className="block text-slate-400">Execution Rating (1-5)</label>
                <select
                  value={rating}
                  onChange={(e) => setRating(e.target.value)}
                  className="mt-1 w-full rounded border border-border bg-elevated px-2 py-1.5"
                >
                  <option value="5">5 — Textbook</option>
                  <option value="4">4 — Solid</option>
                  <option value="3">3 — Acceptable</option>
                  <option value="2">2 — Suboptimal</option>
                  <option value="1">1 — Rule Violation</option>
                </select>
              </div>
            </div>

            <div>
              <label className="block text-slate-400">Trade Notes &amp; Market Context</label>
              <textarea
                rows={3}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Document VWAP/EMA alignment, bid/ask spread at entry, and exit execution..."
                className="mt-1 w-full rounded border border-border bg-elevated p-2"
                required
              />
            </div>

            <div>
              <label className="block text-slate-400">Lessons Learned</label>
              <input
                value={lessons}
                onChange={(e) => setLessons(e.target.value)}
                placeholder="Key takeaway for next session"
                className="mt-1 w-full rounded border border-border bg-elevated px-2.5 py-1.5"
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="flex items-center gap-1.5 text-slate-300">
                <input
                  type="checkbox"
                  checked={adhered}
                  onChange={(e) => setAdhered(e.target.checked)}
                />
                Adhered 100% to Options Risk Profile &amp; Stop Rules
              </label>
              <Button type="submit" size="sm" disabled={busy}>
                <Plus className="h-3.5 w-3.5" /> Save Journal Entry
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-sm flex items-center gap-1.5">
            <BookOpen className="h-4 w-4 text-violet-300" /> Recorded Entries ({entries.length})
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          {entries.length === 0 ? (
            <p className="text-slate-400">No options journal entries yet.</p>
          ) : (
            entries.map((en) => (
              <div
                key={en.id}
                className="rounded-lg border border-border bg-elevated/40 p-3 space-y-1.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {en.occ_symbol && (
                      <span className="font-mono font-semibold text-slate-100">
                        {en.occ_symbol}
                      </span>
                    )}
                    {en.setup_tag && <Badge variant="sky">{en.setup_tag}</Badge>}
                    {en.emotion_tag && <Badge variant="neutral">{en.emotion_tag}</Badge>}
                    <Badge variant={en.adhered_to_plan ? "emerald" : "rose"}>
                      {en.adhered_to_plan ? "Plan Followed" : "Plan Violated"}
                    </Badge>
                    {en.rating && <Badge variant="amber">{en.rating}/5</Badge>}
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] text-slate-500">
                      {new Date(en.created_at).toLocaleString()}
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void removeEntry(en.id)}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-rose-300" />
                    </Button>
                  </div>
                </div>
                <p className="text-slate-200 whitespace-pre-wrap">{en.notes}</p>
                {en.lessons_learned && (
                  <div className="text-[11px] text-violet-200">
                    Lesson: {en.lessons_learned}
                  </div>
                )}
              </div>
            ))
          )}
        </CardContent>
      </Card>
    </div>
  );
}
