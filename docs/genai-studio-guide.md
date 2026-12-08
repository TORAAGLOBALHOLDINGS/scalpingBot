# GenAI Studio Guide

## 1. Overview & Grounding Policy

**GenAI Studio** (`/dashboard/studio` → **GenAI Studio**, `POST /api/studio/genai/chat`) is an integrated research and development assistant grounded strictly in the authenticated user's actual workspace records.

- **Data-Grounded Claims Only**: Before generating an answer, GenAI Studio executes authorized read-only queries (`inspect_user_datasets`, `inspect_user_experiments`, `inspect_registered_models`, `inspect_user_strategies`, `inspect_trading_results`) scoped to `user_id == current_user.id` and surfaces transparent tool-call badges in the chat transcript.
- When an account has zero experiments or trades, the assistant explicitly states `0` records rather than fabricating performance metrics.

---

## 2. Supported Capabilities

1. **`strategy_generation`**: Converts natural-language specifications into a validated Visual DAG (`graph_spec`) + AST-checked Python strategy (`python_code`) + unit tests (`test_*`), accompanied by entry/exit explanations, fee/regime risk disclosures, and suggested backtest parameters.
2. **`pipeline_generation`**: Generates a causal feature set selection, cost-aware triple-barrier target specification, purged chronological split, and HPO configuration ready to apply in ML Studio.
3. **`code_assistance`**: Authors and AST-verifies custom Python strategies, custom feature transformations (`compute_feature`), and unit tests.
4. **`experiment_analysis`**: Compares completed runs in the user's project, contrasting purged validation scores against locked OOS trading net P&L and fee/slippage drag.
5. **`research_assistance`**: Answers portfolio, dataset completeness, and strategy inventory questions using stored DB state.
6. **`workflow_generation`**: Produces a 6-stage checklist (`Data Preparation → Feature Engineering → Training/HPO → Evaluation → Model Registration → Paper Deployment`) reflecting current project progress.

---

## 3. External LLM Provider Configuration (Optional)

By default (`SCALPER_GENAI_PROVIDER=grounded_local`), GenAI Studio runs deterministically with zero external network calls. To enable prose narration via an OpenAI-compatible endpoint while locking quantitative claims to workspace JSON context:

```env
SCALPER_GENAI_PROVIDER=openai_compatible
SCALPER_GENAI_BASE_URL=https://api.openai.com/v1
SCALPER_GENAI_MODEL=gpt-4o-mini
SCALPER_GENAI_API_KEY=<your-llm-api-key>
```

---

## 4. Hard Security Guardrails

Prompts attempting to access API secrets/private keys, execute shell/OS commands, bypass `RiskEngine` / `KillSwitch`, or deploy unapproved models are intercepted prior to tool or LLM execution, logged to `audit_logs` (`studio.genai.guardrail_blocked`), and refused.
