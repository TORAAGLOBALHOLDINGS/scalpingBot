import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AITradingStudioPage from "@/app/dashboard/studio/page";

describe("AI Trading Studio 10-section workbench UI", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_studio; path=/";
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders all 10 Studio navigation sections, toggles Dark/Light themes, validates strategies, and runs GenAI & Deployment flows", async () => {
    const user = userEvent.setup();

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();

      if (url.endsWith("/api/studio/overview")) {
        return new Response(
          JSON.stringify({
            counts: {
              projects: 1,
              datasets: 1,
              feature_sets: 1,
              strategies: 1,
              experiments: 1,
              registered_models: 1,
              deployments: 1,
            },
            active_jobs: 0,
            capabilities: {
              algorithms: [
                {
                  model_type: "xgboost",
                  display_name: "XGBoost",
                  tasks: ["classification", "regression"],
                  native_installed: true,
                  engine: "xgboost",
                  default_hyperparams: {},
                },
              ],
              default_hpo_spaces: {},
              feature_catalog: [
                {
                  name: "ema_spread_pct",
                  category: "technical",
                  description: "EMA9-EMA21 spread",
                },
                {
                  name: "rsi_14",
                  category: "momentum",
                  description: "14-bar RSI",
                },
              ],
              genai_capabilities: ["research_assistance", "strategy_generation"],
              default_visual_graph: {
                nodes: [
                  {
                    id: "md_1",
                    type: "market_data",
                    label: "BTC/USD Stream",
                    position: { x: 40, y: 100 },
                    params: { symbol: "BTC/USD" },
                  },
                ],
                edges: [],
              },
              runtime_flags: {
                optuna_installed: false,
                lightgbm_installed: false,
                pytorch_installed: false,
                mlflow_installed: false,
                mlflow_tracking_configured: false,
                genai_provider: "grounded_local",
                live_trading_enabled: false,
                live_approved_symbols: ["BTC/USD"],
                sandbox_timeout_s: 8,
                sandbox_max_mem_mb: 384,
              },
            },
            instruments: [
              {
                symbol: "BTC/USD",
                exchange: "coinbase",
                asset_class: "crypto",
                live_trading_approved: true,
              },
              {
                symbol: "ETH/USD",
                exchange: "coinbase",
                asset_class: "crypto",
                live_trading_approved: false,
              },
            ],
          }),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/projects") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "proj-1",
              name: "BTC Alpha Studio",
              description: null,
              exchange: "coinbase",
              symbol: "BTC/USD",
              candle_interval: "1m",
              default_dataset_id: null,
              default_feature_set_id: null,
              model_type: "xgboost",
              target_spec: {},
              training_config: {},
              tags: [],
              is_archived: false,
              created_at: "2026-12-08T00:00:00Z",
              updated_at: "2026-12-08T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/datasets") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "ds-1",
              project_id: "proj-1",
              name: "btc_1m_dec",
              version: 1,
              exchange: "coinbase",
              symbol: "BTC/USD",
              candle_interval: "1m",
              data_start: "2026-12-07T00:00:00Z",
              data_end: "2026-12-08T00:00:00Z",
              row_count: 1440,
              missing_bars_count: 0,
              gap_summary: [],
              quality_report: {},
              content_sha256: "abcdef1234567890abcdef1234567890",
              spec: {},
              created_at: "2026-12-08T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/features") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "fs-1",
              project_id: "proj-1",
              name: "causal_19",
              version: 1,
              builtin_features: ["ema_spread_pct", "rsi_14"],
              custom_transforms: [],
              feature_names: ["ema_spread_pct", "rsi_14"],
              feature_hash: "fhash123456",
              leakage_check_passed: true,
              leakage_report: { passed: true },
              created_at: "2026-12-08T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/strategies") && method === "GET") {
        return new Response(JSON.stringify([]), { status: 200 });
      }

      if (url.endsWith("/api/studio/strategies/validate") && method === "POST") {
        return new Response(
          JSON.stringify({
            valid: true,
            report: { errors: [], warnings: [] },
            unit_tests: [{ name: "contract_valid_signal_schema", passed: true, detail: "OK" }],
          }),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/experiments") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "exp-1",
              project_id: "proj-1",
              dataset_id: "ds-1",
              feature_set_id: "fs-1",
              job_id: "job-1",
              experiment_group: "default",
              run_name: "xgb_run_1",
              run_type: "training",
              model_type: "xgboost",
              task_type: "classification",
              target_spec: {},
              hyperparams: {},
              training_config: {},
              hpo_spec: {},
              hpo_trials: [],
              split_spec: {},
              status: "completed",
              progress_pct: 100,
              cancel_requested: false,
              train_metrics: {},
              val_metrics: { roc_auc: 0.61 },
              test_metrics: { roc_auc: 0.59, brier_score: 0.23, ece: 0.04 },
              trading_metrics: { net_pnl_after_costs: "48.20", trade_count: 14, win_rate: 0.64 },
              walk_forward_report: {},
              feature_importances: { ema_spread_pct: 0.62, rsi_14: 0.38 },
              artifact_sha256: "sha_exp_1",
              code_version: "v0.3.0",
              logs: ["[2026-12-08] Training completed."],
              resource_usage: { duration_ms: 142 },
              error: null,
              started_at: "2026-12-08T00:00:00Z",
              finished_at: "2026-12-08T00:01:00Z",
              created_at: "2026-12-08T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/models") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "mod-1",
              project_id: "proj-1",
              experiment_id: "exp-1",
              core_model_version_id: null,
              dataset_id: "ds-1",
              feature_set_id: "fs-1",
              name: "btc_studio_meta",
              version: 1,
              model_type: "xgboost",
              task_type: "classification",
              dataset_version_label: "btc_1m_dec:v1",
              feature_config: {},
              training_params: {},
              evaluation_metrics: { val: { roc_auc: 0.61 } },
              trading_metrics: { net_pnl_after_costs: "48.20" },
              artifact_sha256: "abcdef0123456789abcdef0123456789",
              code_version: "v0.3.0",
              trained_at: "2026-12-08T00:01:00Z",
              lifecycle_stage: "registered",
              approval_status: "pending",
              approved_at: null,
              approval_notes: null,
              supported_instruments: ["BTC/USD"],
              supported_strategies: ["ema_scalper"],
              immutable_hash: "imm_hash_0123456789abcdef",
              created_at: "2026-12-08T00:01:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/deployments") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "dep-1",
              project_id: "proj-1",
              registered_model_id: "mod-1",
              previous_registered_model_id: null,
              studio_strategy_id: null,
              builtin_strategy_code: "ema_scalper",
              bot_id: "bot-1",
              name: "BTC Paper Alpha",
              exchange: "coinbase",
              symbol: "BTC/USD",
              mode: "paper",
              status: "active",
              inference_frequency: "1m",
              capital_allocation_quote: "1000",
              risk_parameters: { stop_loss_pct: "0.25" },
              precheck_report: { passed: true },
              live_approved_at: null,
              deployed_at: "2026-12-08T00:05:00Z",
              stopped_at: null,
              logs: ["[2026-12-08] Deployed to PAPER."],
              created_at: "2026-12-08T00:05:00Z",
            },
          ]),
          { status: 200 }
        );
      }

      if (url.endsWith("/api/studio/genai/chat") && method === "POST") {
        return new Response(
          JSON.stringify({
            conversation_id: "conv-1",
            capability: "research_assistance",
            reply: "Workspace has 1 completed XGBoost experiment with val ROC-AUC 0.61.",
            blocked: false,
            tool_calls: [{ tool: "inspect_user_experiments", records_found: 1 }],
            artifacts: {},
          }),
          { status: 200 }
        );
      }

      if (url.includes("/api/studio/monitoring/dep-1")) {
        return new Response(
          JSON.stringify({
            deployment_id: "dep-1",
            deployment_name: "BTC Paper Alpha",
            deployment_status: "active",
            symbol: "BTC/USD",
            mode: "paper",
            model: {
              id: "mod-1",
              name: "btc_studio_meta",
              version: 1,
              model_type: "xgboost",
              task_type: "classification",
            },
            telemetry: {
              prediction_count_24h: 120,
              predictions_per_hour: 5.0,
              inference_latency_ms: 1.4,
              mean_confidence: 0.58,
              inference_errors: 0,
              error_rate: 0.0,
            },
            drift: {
              max_feature_psi: 0.04,
              prediction_psi: 0.03,
              feature_distributions: [
                {
                  feature: "ema_spread_pct",
                  live_mean: 0.02,
                  live_std: 0.1,
                  psi: 0.04,
                  status: "stable",
                },
              ],
            },
            model_performance: { realized_or_oos_accuracy: 0.61, realized_or_oos_brier: 0.23 },
            trading_performance: {
              hypothetical: true,
              trade_count: 6,
              win_rate: 0.66,
              net_pnl_quote: "19.50",
              fees_quote: "1.20",
              risk_violations_blocked: 0,
            },
            independent_risk_controls: {
              active: true,
              kill_switch_engaged: false,
              risk_parameters: {},
              note: "Independent pre-trade RiskEngine & KillSwitch protections remain enforced regardless of model state.",
            },
            alerts: {
              thresholds: {
                max_feature_psi: 0.25,
                max_prediction_psi: 0.25,
                min_confidence_mean: 0.45,
                max_latency_ms: 250,
                max_error_rate: 0.05,
                auto_suspend_on_breach: false,
              },
              active_breaches: [],
              auto_suspended: false,
            },
            evaluated_at: "2026-12-08T00:10:00Z",
          }),
          { status: 200 }
        );
      }

      throw new Error(`Unhandled Studio fetch: ${method} ${url}`);
    });

    vi.stubGlobal("fetch", fetchMock);

    const { container } = render(<AITradingStudioPage />);

    // Verify all 10 Studio sections are rendered in the navigation bar
    for (const navLabel of [
      "Overview",
      "Strategy Lab",
      "Data & Features",
      "ML Studio",
      "Experiment Tracking",
      "GenAI Studio",
      "Model Registry",
      "Deployment Center",
      "Model Monitoring",
      "Settings",
    ]) {
      expect(screen.getByRole("button", { name: navLabel })).toBeInTheDocument();
    }

    // Theme toggle (Dark -> Light)
    expect(container.querySelector("[data-studio-theme='dark']")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: /Toggle Studio theme/i }));
    expect(container.querySelector("[data-studio-theme='light']")).toBeTruthy();

    // Strategy Lab -> Python Strategy Editor + validation
    await user.click(screen.getByRole("button", { name: "Strategy Lab" }));
    await user.click(screen.getByRole("button", { name: /Python Strategy Editor/i }));
    await user.click(screen.getByRole("button", { name: /Validate & Run Unit Tests/i }));
    await waitFor(() => {
      expect(screen.getByText(/VALIDATED/i)).toBeInTheDocument();
    });

    // GenAI Studio -> grounded chat with tool-call badge
    await user.click(screen.getByRole("button", { name: "GenAI Studio" }));
    await user.click(screen.getByRole("button", { name: /Ask Assistant/i }));
    await waitFor(() => {
      expect(screen.getByText(/val ROC-AUC 0\.61/i)).toBeInTheDocument();
      expect(screen.getByText(/inspect_user_experiments \(1\)/i)).toBeInTheDocument();
    });

    // Model Monitoring -> PSI drift & independent RiskEngine banner
    await user.click(screen.getByRole("button", { name: "Model Monitoring" }));
    await waitFor(() => {
      expect(screen.getByText(/RiskEngine Active/i)).toBeInTheDocument();
      expect(screen.getByText(/1\.4 ms/i)).toBeInTheDocument();
    });
  });
});
