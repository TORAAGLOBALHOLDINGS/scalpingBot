# Implementation Prompt: AI Trading Studio — Full ML, Strategy, GenAI, and MLOps Platform

## Role

Act as a principal AI platform architect, senior full-stack engineer, quantitative developer, ML engineer, MLOps engineer, and cybersecurity specialist.

Your task is to extend the existing AI BTC scalping application into a comprehensive AI Trading Studio.

The platform must provide a complete user interface for:

- Designing trading strategies.
- Experimenting with machine-learning algorithms.
- Preparing datasets.
- Engineering features.
- Training models.
- Running hyperparameter optimization.
- Evaluating and comparing experiments.
- Using generative AI for research and development.
- Registering and versioning models.
- Deploying models and strategies.
- Monitoring deployed models.
- Managing model and strategy lifecycle.

The user must be able to perform these activities through the application UI without manually modifying backend source code for normal experimentation.

Advanced users must also have the option to write custom Python strategies and ML pipelines through a secure code editor.

## 1. Repository Inspection

Before implementation:

1. Inspect the entire existing repository.
2. Identify the current frontend and backend architecture.
3. Identify existing trading, strategy, AI, and exchange modules.
4. Identify existing authentication, database, and infrastructure.
5. Reuse existing functionality where appropriate.
6. Identify missing components.
7. Create an implementation plan.
8. Do not replace working application components unnecessarily.

Implement the platform incrementally.

## 2. AI Trading Studio UI

Create a dedicated AI Trading Studio section with the following navigation:

- Overview.
- Strategy Lab.
- Data & Features.
- ML Studio.
- Experiment Tracking.
- GenAI Studio.
- Model Registry.
- Deployment Center.
- Model Monitoring.
- Settings.

Use a professional trading and machine-learning workbench interface.

The interface must support:
- Dark and light themes.
- Responsive layouts.
- Interactive charts.
- Configurable data tables.
- Job status indicators.
- Training progress.
- Experiment comparison.
- Model version selection.
- Deployment controls.
- Logs and error details.

## 3. Strategy Lab

Implement a complete strategy experimentation workspace.

Provide three strategy creation methods:

### Visual Strategy Builder

Create a node-based editor that supports:
- Market data input.
- Technical indicators.
- Feature filters.
- AI prediction nodes.
- Entry conditions.
- Exit conditions.
- Stop-loss.
- Take-profit.
- Position sizing.
- Risk controls.

Allow users to connect nodes and configure their parameters.

Validate the strategy graph before execution.

### Python Strategy Editor

Provide a secure Python editor for advanced users.

Define a standard strategy interface.

Users must be able to:
- Write custom strategy logic.
- Configure parameters.
- Validate code.
- Run unit tests.
- Backtest strategies.
- Save strategy versions.

Execute user-generated code only in isolated workers.

Do not execute arbitrary strategy code inside the main API process.

### AI Strategy Builder

Integrate a generative AI assistant that can convert natural-language strategy descriptions into draft strategies.

The assistant must:
- Generate structured strategy definitions.
- Generate Python strategy code when requested.
- Explain entry and exit logic.
- Identify potential risks.
- Generate test cases.
- Suggest backtesting parameters.

Generated strategies must be reviewed and tested before deployment.

## 4. Data and Feature Engineering Studio

Implement a dataset management workspace.

Users must be able to:
- Select instruments.
- Select exchanges.
- Select historical date ranges.
- Select candle intervals.
- View available market data.
- Inspect missing data.
- Create datasets.
- Version datasets.
- Preview datasets.
- Export supported data formats.

Implement a feature engineering interface.

Support:
- Technical indicators.
- Rolling statistics.
- Momentum features.
- Volatility features.
- Volume features.
- Order-book features.
- Market regime features.
- Custom Python transformations.

Provide feature previews, distributions, correlations, and validation.

Prevent future-data leakage during feature generation.

## 5. ML Studio

Create a complete machine-learning experimentation interface.

Users must be able to:

### Create ML Projects

Each project should contain:
- Dataset.
- Feature configuration.
- Target definition.
- Model type.
- Training configuration.
- Experiments.
- Registered models.

### Configure Models

Support initial algorithms:
- Logistic Regression.
- Random Forest.
- XGBoost.
- LightGBM, where installed and supported.
- PyTorch models through an extensible interface.

Allow users to configure:
- Features.
- Hyperparameters.
- Training periods.
- Validation periods.
- Test periods.
- Target labels.
- Probability thresholds.
- Training parameters.

### Training Interface

Provide:
- Start training.
- Pause or cancel where supported.
- Training progress.
- Job status.
- Training logs.
- Resource usage.
- Validation metrics.
- Error details.

Training must execute asynchronously using isolated workers.

Do not block the API server during training.

### Hyperparameter Optimization

Integrate Optuna.

Users should be able to:
- Define search spaces.
- Set trial limits.
- Configure optimization objectives.
- Start optimization jobs.
- Compare trials.
- Select the best candidate.

Optimization must use chronological validation appropriate for financial time-series data.

## 6. Experiment Tracking

Integrate MLflow or an equivalent experiment tracking system.

Track:
- Experiment ID.
- Run ID.
- Dataset version.
- Feature version.
- Model type.
- Hyperparameters.
- Training configuration.
- Evaluation metrics.
- Model artifacts.
- Code version.
- Training logs.

Provide an experiment comparison interface.

Users must be able to compare multiple experiments and select candidates for model registration.

## 7. Model Evaluation

Implement comprehensive model evaluation.

Support:
- Classification metrics.
- Regression metrics.
- Probability calibration.
- Confusion matrices.
- Feature importance.
- Prediction distributions.
- Error analysis.
- Walk-forward validation.
- Out-of-sample testing.

For trading models, include:
- Net P&L after costs.
- Win rate.
- Profit factor.
- Maximum drawdown.
- Sharpe ratio where appropriate.
- Average trade return.
- Trade count.
- Fee impact.
- Slippage impact.
- Risk-adjusted performance.

Clearly distinguish model prediction metrics from actual trading performance.

Do not use the test dataset for model selection.

## 8. GenAI Studio

Create a dedicated generative AI workspace.

The assistant must be able to interact with the platform through authorized tools.

Provide capabilities for:

### Strategy Generation
Generate draft strategies from natural-language descriptions.

### ML Pipeline Generation
Generate draft feature engineering, training, and evaluation workflows.

### Code Assistance
Generate and explain Python code, tests, and documentation.

### Experiment Analysis
Analyze experiment results and explain differences between models.

### Research Assistance
Answer questions using the user's datasets, strategy definitions, experiments, and trading results.

### Workflow Generation
Generate proposed workflows for:
- Data preparation.
- Feature engineering.
- Training.
- Evaluation.
- Model registration.
- Paper deployment.

The assistant must use actual application data when making claims about performance.

Do not allow the LLM to directly execute arbitrary commands, access exchange credentials, bypass risk controls, or deploy models without explicit approval.

## 9. Model Registry

Implement a model registry with immutable versions.

Each model version must include:
- Model ID.
- Version.
- Model type.
- Dataset version.
- Feature configuration.
- Training parameters.
- Evaluation metrics.
- Model artifact location.
- Code version.
- Training timestamp.
- Approval status.
- Supported instruments.
- Supported strategies.

Support model lifecycle states:

Draft → Training → Evaluated → Registered → Approved → Deployed → Archived.

Provide a UI to inspect and compare model versions.

## 10. Deployment Center

Implement a model and strategy deployment interface.

Users must be able to:
- Select a model version.
- Select a strategy version.
- Select an instrument.
- Select an exchange.
- Select paper or live trading.
- Configure inference frequency.
- Configure capital allocation.
- Configure risk parameters.
- Deploy.
- Stop.
- Restart.
- Roll back.

Support:
- Paper deployment.
- Exchange sandbox deployment.
- Live deployment after explicit approval.

Implement pre-deployment validation.

A model must not be deployed if required evaluation, risk, compatibility, or approval checks fail.

Provide deployment status and logs.

## 11. Model Monitoring

Implement monitoring for deployed models.

Track:
- Prediction frequency.
- Prediction latency.
- Model confidence.
- Feature distributions.
- Feature drift.
- Prediction drift.
- Model performance.
- Trading performance.
- Risk violations.
- Inference errors.

Implement configurable alerts.

Support model rollback and deployment suspension.

A model performance issue must not disable independent trading risk controls.

## 12. Backend and Job Infrastructure

Extend the existing backend with asynchronous ML job processing.

Create services for:
- Dataset processing.
- Feature engineering.
- Model training.
- Hyperparameter optimization.
- Backtesting.
- Model evaluation.
- Model registration.
- Model deployment.
- Model monitoring.

Use a job queue and isolated workers.

Support:
- Job status.
- Progress tracking.
- Cancellation.
- Retries.
- Failure handling.
- Resource limits.
- Job logs.

Keep research jobs separate from live trading execution.

## 13. Security and User Control

Implement strict permissions.

Users must only access their own:
- Datasets.
- Experiments.
- Models.
- Strategies.
- Deployments.
- API credentials.
- Trading results.

Implement:
- Secure code execution.
- Container isolation.
- Resource quotas.
- Secret management.
- Audit logs.
- Approval workflows.
- Deployment permissions.

Never expose exchange credentials to training workers or GenAI prompts.

Never allow generated code to access unrestricted filesystem paths, network resources, or environment secrets.

## 14. Implementation Phases

Implement the platform in the following order.

Phase 1:
- Studio UI foundation.
- Project and dataset management.
- Strategy Lab.

Phase 2:
- Feature engineering.
- ML training.
- Experiment tracking.

Phase 3:
- Model evaluation.
- Model registry.
- Model versioning.

Phase 4:
- GenAI Studio.
- Strategy and pipeline generation.
- Experiment analysis.

Phase 5:
- Paper deployment.
- Model monitoring.
- Deployment Center.

Phase 6:
- Exchange sandbox deployment.
- Live deployment approval.
- Rollback and production hardening.

## 15. Required Documentation

Create:

- docs/ai-trading-studio-architecture.md
- docs/ml-experimentation-guide.md
- docs/strategy-development-guide.md
- docs/model-training-guide.md
- docs/genai-studio-guide.md
- docs/model-deployment-guide.md
- docs/model-monitoring-guide.md
- docs/security-and-code-execution.md

Document all APIs, database models, UI workflows, job types, and deployment requirements.

## 16. Acceptance Criteria

The implementation is complete when a user can:

1. Create an ML project from the UI.
2. Select a historical market dataset.
3. Configure features and target labels.
4. Select an ML algorithm.
5. Configure training parameters.
6. Start a training job.
7. Monitor training progress.
8. Compare experiment results.
9. Evaluate a model using chronological validation.
10. Register a model version.
11. Create a strategy using the visual builder or Python editor.
12. Use GenAI to generate a draft strategy or pipeline.
13. Backtest the strategy.
14. Deploy a model and strategy to paper trading.
15. Monitor deployment performance.
16. Stop or roll back a deployment.
17. Deploy to live trading only after explicit approval and successful risk checks.

Begin by inspecting the existing repository.

Produce a detailed implementation plan and identify missing dependencies and architecture changes.

Implement incrementally.

Do not replace existing working functionality unnecessarily.

Do not enable live trading automatically.

Prioritize correctness, security, reproducibility, and user control over superficial UI completeness.