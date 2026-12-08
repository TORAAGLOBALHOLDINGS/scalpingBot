import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AIInsightsPage from "@/app/dashboard/ai/page";

vi.mock("@/components/auth-provider", () => ({
  useAuth: () => ({
    user: {
      id: "admin-1",
      email: "admin@example.com",
      display_name: "Admin",
      role: "admin",
      email_verified: true,
      mfa_enabled: true,
      preferences: {},
      created_at: "2026-12-07T00:00:00Z",
    },
    loading: false,
    refreshUser: vi.fn(),
    logout: vi.fn(),
  }),
}));

const TRAINED_MODEL_V2 = {
  id: "mv-2",
  name: "btc_scalper_meta",
  version: 2,
  algorithm: "xgboost",
  calibration: "isotonic",
  status: "active",
  feature_set_hash: "abc123",
  feature_names: ["atr_pct", "realized_vol_30", "close_to_vwap_pct"],
  label_spec: { take_profit_pct: "0.30", stop_loss_pct: "0.20", horizon_bars: 15 },
  hyperparams: {},
  train_start: "2026-11-07T00:00:00Z",
  train_end: "2026-11-25T00:00:00Z",
  val_start: "2026-11-25T00:15:00Z",
  val_end: "2026-12-01T00:00:00Z",
  test_start: "2026-12-01T00:15:00Z",
  test_end: "2026-12-07T00:00:00Z",
  artifact_sha256: "e69f16cbce55ec3847be122471d8254cb937fd13d0f0b72f2d56d6e8410a0a80",
  promoted_at: "2026-12-07T22:35:00Z",
  notes: null,
  created_at: "2026-12-07T22:35:00Z",
  metrics: {
    train: {
      sample_count: 25860,
      positive_count: 4109,
      positive_rate: 0.158894,
      roc_auc: 0.74257,
      pr_auc: 0.315296,
      log_loss: 0.38887,
      brier_score: 0.121141,
      climatology_brier: 0.133647,
      ece: 0.020531,
    },
    val: {
      sample_count: 8595,
      positive_count: 1159,
      positive_rate: 0.134846,
      roc_auc: 0.698426,
      pr_auc: 0.247383,
      log_loss: 0.365864,
      brier_score: 0.10946,
      climatology_brier: 0.116662,
      ece: 0.000067,
    },
    test: {
      sample_count: 8611,
      positive_count: 2409,
      positive_rate: 0.279758,
      roc_auc: 0.569541,
      pr_auc: 0.310992,
      log_loss: 0.584676,
      brier_score: 0.198648,
      climatology_brier: 0.201494,
      ece: 0.040323,
      reliability_curve: [
        {
          count: 2862,
          bin_low: 0.2,
          bin_high: 0.3,
          empirical_rate: 0.313767,
          mean_predicted: 0.263843,
        },
      ],
    },
    purged_split: {
      embargo_bars: 15,
      purged_train_samples: 15,
      purged_val_samples: 15,
    },
    economic_test: {
      hypothetical: true,
      baseline_trades: 177,
      filtered_trades: 24,
      baseline_net_pnl: "-263.42",
      filtered_net_pnl: "41.80",
      net_pnl_lift: "305.22",
    },
    promotion_gate: {
      passed: true,
      reasons: ["passed held-out statistical, calibration, and economic gates"],
    },
    feature_importances: {
      atr_pct: 0.270555,
      realized_vol_30: 0.12155,
      close_to_vwap_pct: 0.074122,
    },
  },
};

describe("AIInsightsPage admin retrain & metrics visualization", () => {
  beforeEach(() => {
    document.cookie = "sc_csrf=csrf_ai; path=/";
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("parses direct ModelVersionOut response from POST /api/ai/retrain and renders full fold, reliability, economic, and feature metrics", async () => {
    const user = userEvent.setup();
    let models = [
      { ...TRAINED_MODEL_V2, id: "mv-1", version: 1 },
    ];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/ai/retrain") && method === "POST") {
          models = [TRAINED_MODEL_V2, ...models];
          // Backend returns ModelVersionOut directly (HTTP 201)
          return new Response(JSON.stringify(TRAINED_MODEL_V2), { status: 201 });
        }
        if (url.includes("/api/ai/model-status")) {
          return new Response(
            JSON.stringify({
              role_note: "Decision-support filter only",
              active_model: models[0],
              latest_version: models[0],
              market_regime: {
                symbol: "BTC/USD",
                data_available: true,
                trend: "uptrend",
                volatility_regime: "normal",
                atr_pct: 0.08,
                realized_vol_1h: 0.42,
                rsi_14: 58.2,
                latest_model_confidence: "0.34",
                as_of: "2026-12-07T22:35:00Z",
              },
              recent_prediction_stats: {
                total_predictions: 10,
                realized_count: 8,
                recent_accuracy: 0.75,
                passed_precision: 0.66,
                empirical_win_rate: 0.30,
                brier_score: 0.184,
                mean_probability: 0.31,
              },
              risk_warnings: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/ai/predictions")) {
          return new Response(
            JSON.stringify({
              items: [],
              stats: {
                total_predictions: 10,
                realized_count: 8,
                recent_accuracy: 0.75,
                passed_precision: 0.66,
                empirical_win_rate: 0.30,
                brier_score: 0.184,
                mean_probability: 0.31,
              },
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/ai/models")) {
          return new Response(JSON.stringify(models), { status: 200 });
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    render(<AIInsightsPage />);

    const trainBtn = await screen.findByTestId("train-model-btn");
    await user.click(trainBtn);

    await waitFor(() => {
      expect(
        screen.getByText(/Trained btc_scalper_meta v2 \(ACTIVE · Test ROC-AUC 0\.5695\)/i)
      ).toBeInTheDocument();
    });

    expect(screen.queryByText(/Model training failed/i)).not.toBeInTheDocument();

    const inspector = screen.getByTestId("model-deep-inspector");
    expect(inspector).toHaveTextContent("Purged Test (20% · Out-of-Sample Gate)");
    expect(inspector).toHaveTextContent("+$305.22");
    expect(inspector).toHaveTextContent("Bin 20–30%");
    expect(inspector).toHaveTextContent("atr_pct");
    expect(inspector).toHaveTextContent("27.06%");
  });

  it("polls 202 Accepted background retrain jobs via GET /api/ai/jobs/{job_id} until completed", async () => {
    const user = userEvent.setup();
    let models: Array<typeof TRAINED_MODEL_V2> = [];
    let jobPolls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.endsWith("/api/ai/retrain") && method === "POST") {
          return new Response(
            JSON.stringify({
              job_id: "job-123",
              status: "pending",
              error: null,
              model_version: null,
              created_at: "2026-12-08T00:00:00Z",
              started_at: null,
              finished_at: null,
            }),
            { status: 202 }
          );
        }
        if (url.endsWith("/api/ai/jobs/job-123")) {
          jobPolls += 1;
          models = [TRAINED_MODEL_V2];
          return new Response(
            JSON.stringify({
              job_id: "job-123",
              status: "completed",
              error: null,
              model_version: TRAINED_MODEL_V2,
              created_at: "2026-12-08T00:00:00Z",
              started_at: "2026-12-08T00:00:01Z",
              finished_at: "2026-12-08T00:00:03Z",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/ai/model-status")) {
          return new Response(
            JSON.stringify({
              role_note: "Decision-support filter only",
              active_model: models[0] ?? null,
              latest_version: models[0] ?? null,
              market_regime: {
                symbol: "BTC/USD",
                data_available: true,
                trend: "uptrend",
                volatility_regime: "normal",
                atr_pct: 0.08,
                realized_vol_1h: 0.42,
                rsi_14: 58.2,
                latest_model_confidence: "0.34",
                as_of: "2026-12-08T00:00:03Z",
              },
              recent_prediction_stats: {
                total_predictions: 0,
                realized_count: 0,
                recent_accuracy: null,
                passed_precision: null,
                empirical_win_rate: null,
                brier_score: null,
                mean_probability: null,
              },
              risk_warnings: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/ai/predictions")) {
          return new Response(
            JSON.stringify({
              items: [],
              stats: {
                total_predictions: 0,
                realized_count: 0,
                recent_accuracy: null,
                passed_precision: null,
                empirical_win_rate: null,
                brier_score: null,
                mean_probability: null,
              },
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/ai/models")) {
          return new Response(JSON.stringify(models), { status: 200 });
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    render(<AIInsightsPage />);

    const trainBtn = await screen.findByTestId("train-model-btn");
    await user.click(trainBtn);

    await waitFor(
      () => {
        expect(jobPolls).toBeGreaterThanOrEqual(1);
        expect(
          screen.getByText(/Trained btc_scalper_meta v2 \(ACTIVE · Test ROC-AUC 0\.5695\)/i)
        ).toBeInTheDocument();
      },
      { timeout: 4000 }
    );
  });
});
