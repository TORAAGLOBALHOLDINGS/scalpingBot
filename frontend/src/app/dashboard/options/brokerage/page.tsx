"use client";

import { KeyRound, RefreshCw, Trash2 } from "lucide-react";
import React, { useCallback, useEffect, useState } from "react";
import { OptionsReadinessCard } from "@/components/options-readiness-card";
import { ErrorBanner } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Select } from "@/components/ui/input";
import { ApiClientError, apiFetch } from "@/lib/api";
import type {
  OptionsBalances,
  OptionsBrokerageAccount,
  OptionsChainSummary,
  OptionsConnectResponse,
  OptionsEnvironment,
  OptionsLiveReadiness,
  OptionsSupportedBroker,
} from "@/lib/options-types";

export default function OptionsBrokeragePage() {
  const [brokers, setBrokers] = useState<OptionsSupportedBroker[]>([]);
  const [accounts, setAccounts] = useState<OptionsBrokerageAccount[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const [brokerId, setBrokerId] = useState("tastytrade");
  const [environment, setEnvironment] = useState<OptionsEnvironment>("sandbox");
  const [label, setLabel] = useState("tastytrade-sandbox");
  const [clientId, setClientId] = useState("");
  // Write-only secrets: held only in component state until submit, then cleared.
  const [clientSecret, setClientSecret] = useState("");
  const [refreshToken, setRefreshToken] = useState("");

  const [balances, setBalances] = useState<Record<string, OptionsBalances>>({});
  const [chainSymbol, setChainSymbol] = useState("SPY");
  const [chain, setChain] = useState<OptionsChainSummary | null>(null);
  const [readiness, setReadiness] = useState<OptionsLiveReadiness | null>(null);
  const [livePhrase, setLivePhrase] = useState<Record<string, string>>({});
  const [liveCheck, setLiveCheck] = useState<Record<string, boolean>>({});

  const load = useCallback(async () => {
    setError(null);
    try {
      const [b, a, rdy] = await Promise.all([
        apiFetch<OptionsSupportedBroker[]>("/api/options/brokers/supported"),
        apiFetch<OptionsBrokerageAccount[]>("/api/options/brokers"),
        apiFetch<OptionsLiveReadiness>("/api/options/readiness").catch(() => null),
      ]);
      setBrokers(b);
      setAccounts(a);
      if (rdy) setReadiness(rdy);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Failed to load brokerage settings.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const spec = brokers.find((b) => b.id === brokerId);
  const fieldSpec = (name: string) => spec?.credential_fields.find((f) => f.name === name);
  const cidSpec = fieldSpec("client_id");
  const secSpec = fieldSpec("client_secret");
  const refSpec = fieldSpec("refresh_token");

  const handleBrokerChange = (nextId: string) => {
    setBrokerId(nextId);
    if (label === `${brokerId}-${environment}`) {
      setLabel(`${nextId}-${environment}`);
    }
  };

  const handleEnvChange = (nextEnv: OptionsEnvironment) => {
    if (label === `${brokerId}-${environment}`) {
      setLabel(`${brokerId}-${nextEnv}`);
    }
    setEnvironment(nextEnv);
  };

  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setStatus(null);
    setWarnings([]);
    setBusy(true);
    const payload = {
      broker: brokerId,
      environment,
      label,
      client_id: clientId,
      client_secret: clientSecret,
      refresh_token: refreshToken,
    };
    setClientSecret("");
    setRefreshToken("");
    try {
      const res = await apiFetch<OptionsConnectResponse>("/api/options/brokers/connect", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setStatus(
        `Connected ${res.account.broker} (${res.account.environment}). Mode: ${res.account.trading_mode.toUpperCase()}.`
      );
      setWarnings(res.warnings);
      await load();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Brokerage connection failed.");
    } finally {
      setBusy(false);
    }
  };

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : "Request failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <h1 className="text-lg font-bold tracking-tight">Options Brokerage Settings</h1>
      <ErrorBanner message={error} />
      {status && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-200">
          {status}
        </div>
      )}
      {warnings.map((w) => (
        <div key={w} className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-2 text-xs text-amber-200">
          {w}
        </div>
      ))}

      <OptionsReadinessCard readiness={readiness} />

      <Card>
        <CardHeader>
          <CardTitle>Connect a brokerage</CardTitle>
        </CardHeader>
        <CardContent>
          {spec && (
            <ol className="mb-4 list-decimal space-y-1 pl-5 text-xs text-slate-400">
              {spec.setup_instructions.map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ol>
          )}
          <form onSubmit={handleConnect} className="grid gap-3 sm:grid-cols-2" autoComplete="off">
            <label className="text-xs text-slate-400">
              Brokerage
              <Select
                aria-label="Brokerage"
                value={brokerId}
                onChange={(e) => handleBrokerChange(e.target.value)}
              >
                {brokers.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.display_name}
                  </option>
                ))}
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Environment
              <Select
                aria-label="Environment"
                value={environment}
                onChange={(e) => handleEnvChange(e.target.value as OptionsEnvironment)}
              >
                <option value="sandbox">Sandbox (certification)</option>
                <option value="production">Production (real account)</option>
              </Select>
            </label>
            <label className="text-xs text-slate-400">
              Label
              <Input aria-label="Label" value={label} onChange={(e) => setLabel(e.target.value)} required />
            </label>
            <label className="text-xs text-slate-400">
              {cidSpec?.label ?? "OAuth Client ID"}
              <Input
                aria-label={cidSpec?.label ?? "OAuth Client ID"}
                value={clientId}
                onChange={(e) => setClientId(e.target.value)}
                required={cidSpec?.required ?? true}
              />
              {cidSpec?.help && <span className="mt-0.5 block text-[10px] text-slate-500">{cidSpec.help}</span>}
            </label>
            <label className="text-xs text-slate-400">
              {secSpec?.label ?? "OAuth Client Secret"}
              <Input
                aria-label={secSpec?.label ?? "OAuth Client Secret"}
                type="password"
                autoComplete="new-password"
                value={clientSecret}
                onChange={(e) => setClientSecret(e.target.value)}
                required={secSpec?.required ?? true}
              />
              {secSpec?.help && <span className="mt-0.5 block text-[10px] text-slate-500">{secSpec.help}</span>}
            </label>
            <label className="text-xs text-slate-400">
              {refSpec?.label ?? "Refresh Token"}
              <Input
                aria-label={refSpec?.label ?? "Refresh Token"}
                type="password"
                autoComplete="new-password"
                value={refreshToken}
                onChange={(e) => setRefreshToken(e.target.value)}
                required={refSpec?.required ?? true}
              />
              {refSpec?.help && <span className="mt-0.5 block text-[10px] text-slate-500">{refSpec.help}</span>}
            </label>
            <div className="sm:col-span-2 flex items-center justify-between gap-3">
              <p className="text-[11px] text-slate-500">{spec?.security_notice}</p>
              <Button type="submit" disabled={busy}>
                <KeyRound className="h-4 w-4" /> Validate & Connect
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Connected options brokerages</CardTitle>
        </CardHeader>
        <CardContent>
          {accounts.length === 0 ? (
            <p className="text-xs text-slate-400">No options brokerage connected.</p>
          ) : (
            <div className="space-y-3">
              {accounts.map((a) => {
                const bal = balances[a.id];
                return (
                  <div key={a.id} data-testid="options-broker-account" className="rounded-lg border border-border p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span className="font-semibold">{a.label}</span>
                        <Badge variant="sky">{a.broker}</Badge>
                        <Badge variant={a.environment === "production" ? "amber" : "neutral"}>{a.environment}</Badge>
                        <Badge variant={a.status === "active" ? "emerald" : "rose"}>{a.status}</Badge>
                        <Badge variant={a.trading_mode === "live" ? "rose" : "emerald"}>
                          {a.trading_mode.toUpperCase()}
                        </Badge>
                        <span className="font-mono text-xs text-slate-400">
                          acct {a.broker_account_number ?? "not selected"} · {a.account_type ?? "?"} · key …{a.key_hint}
                        </span>
                      </div>
                      <div className="flex gap-2">
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              const b = await apiFetch<OptionsBalances>(`/api/options/brokers/${a.id}/balances`);
                              setBalances((prev) => ({ ...prev, [a.id]: b }));
                            })
                          }
                        >
                          Fetch balances
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              await apiFetch(`/api/options/brokers/${a.id}/validate`, { method: "POST" });
                              await load();
                            })
                          }
                        >
                          <RefreshCw className="h-3.5 w-3.5" /> Revalidate
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              if (!window.confirm("Disconnect and destroy stored credentials?")) return;
                              await apiFetch(`/api/options/brokers/${a.id}`, { method: "DELETE" });
                              await load();
                            })
                          }
                        >
                          <Trash2 className="h-3.5 w-3.5" /> Disconnect
                        </Button>
                      </div>
                    </div>

                    {!a.broker_account_number && a.available_accounts.length > 0 && (
                      <div className="mt-2 flex items-center gap-2 text-xs">
                        <span className="text-slate-400">Select account:</span>
                        {a.available_accounts.map((x) => (
                          <Button
                            key={x.account_number}
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              void run(async () => {
                                await apiFetch(`/api/options/brokers/${a.id}/account`, {
                                  method: "PUT",
                                  body: JSON.stringify({ account_number: x.account_number }),
                                });
                                await load();
                              })
                            }
                          >
                            {x.account_number} ({x.account_type ?? "?"})
                          </Button>
                        ))}
                      </div>
                    )}

                    {a.last_error && <p className="mt-2 text-xs text-rose-300">{a.last_error}</p>}

                    {bal && (
                      <div className="mt-3 grid gap-2 font-mono text-xs sm:grid-cols-3" data-testid="options-balances">
                        <div>Net liq: ${bal.net_liquidating_value}</div>
                        <div>Cash: ${bal.cash_balance}</div>
                        <div>Settled cash (est.): ${bal.settled_cash_estimate}</div>
                        <div>Options BP: ${bal.derivative_buying_power}</div>
                        <div>Pending cash: ${bal.pending_cash}</div>
                        <div>As of {new Date(bal.fetched_at).toLocaleTimeString()}</div>
                      </div>
                    )}

                    <div className="mt-3 flex items-center gap-2">
                      <Input
                        aria-label="Chain underlying"
                        className="w-28"
                        value={chainSymbol}
                        onChange={(e) => setChainSymbol(e.target.value.toUpperCase())}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            setChain(
                              await apiFetch<OptionsChainSummary>(
                                `/api/options/brokers/${a.id}/chains/${encodeURIComponent(chainSymbol)}/expirations`
                              )
                            );
                          })
                        }
                      >
                        Retrieve option chain
                      </Button>
                    </div>

                    <div className="mt-3 rounded-lg border border-border bg-elevated/40 p-2.5 text-xs">
                      {a.live_enabled ? (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-rose-200 font-semibold">
                            LIVE OPTIONS EXECUTION AUTHORIZED ON THIS ACCOUNT
                          </span>
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busy}
                            onClick={() =>
                              void run(async () => {
                                await apiFetch(`/api/options/brokers/${a.id}/disable-live`, {
                                  method: "POST",
                                });
                                await load();
                              })
                            }
                          >
                            Revert to PAPER Mode
                          </Button>
                        </div>
                      ) : (
                        <div className="space-y-2">
                          <div className="text-[11px] text-slate-400">
                            Live Execution Gate (Triple-Gated): requires TOTP MFA, server flag{" "}
                            <span className="font-mono">SCALPER_OPTIONS_LIVE_TRADING_ENABLED=true</span>,
                            and typing{" "}
                            <span className="font-mono text-slate-200">
                              I AUTHORIZE LIVE OPTIONS ORDERS
                            </span>
                            .
                          </div>
                          <div className="flex flex-wrap items-center gap-2">
                            <Input
                              aria-label="Live confirmation phrase"
                              placeholder="I AUTHORIZE LIVE OPTIONS ORDERS"
                              className="w-64 font-mono text-xs"
                              value={livePhrase[a.id] || ""}
                              onChange={(e) =>
                                setLivePhrase((p) => ({ ...p, [a.id]: e.target.value }))
                              }
                            />
                            <label className="flex items-center gap-1.5 text-[11px] text-slate-300">
                              <input
                                type="checkbox"
                                checked={Boolean(liveCheck[a.id])}
                                onChange={(e) =>
                                  setLiveCheck((p) => ({ ...p, [a.id]: e.target.checked }))
                                }
                              />
                              Confirm real-money risk
                            </label>
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={
                                busy ||
                                !liveCheck[a.id] ||
                                (livePhrase[a.id] || "").trim() !==
                                  "I AUTHORIZE LIVE OPTIONS ORDERS"
                              }
                              onClick={() =>
                                void run(async () => {
                                  await apiFetch(`/api/options/brokers/${a.id}/enable-live`, {
                                    method: "POST",
                                    body: JSON.stringify({
                                      confirmation_phrase: (livePhrase[a.id] || "").trim(),
                                      confirmed: true,
                                    }),
                                  });
                                  await load();
                                })
                              }
                            >
                              Authorize Live Execution
                            </Button>
                          </div>
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      {chain && (
        <Card>
          <CardHeader>
            <CardTitle>
              {chain.underlying_symbol} expirations ({chain.expirations.length})
            </CardTitle>
          </CardHeader>
          <CardContent>
            <p className="mb-2 text-[11px] text-slate-500">{chain.note}</p>
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500">
                <tr>
                  <th className="py-1">Expiration</th>
                  <th>DTE</th>
                  <th>Type</th>
                  <th>Strikes</th>
                  <th>Range</th>
                  <th>Profile DTE</th>
                </tr>
              </thead>
              <tbody className="font-mono">
                {chain.expirations.map((e) => (
                  <tr key={e.expiration} className="border-t border-border">
                    <td className="py-1">{e.expiration}</td>
                    <td>{e.days_to_expiration}</td>
                    <td>{e.expiration_type ?? "—"}</td>
                    <td>{e.strike_count}</td>
                    <td>
                      {e.min_strike ?? "—"} – {e.max_strike ?? "—"}
                    </td>
                    <td>{e.within_profile_dte ? <Badge variant="emerald">eligible</Badge> : <Badge>outside</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
