"""Add AI Trading Studio tables (projects, datasets, feature sets, strategies,
experiments, registered models, deployments, monitoring alerts, GenAI sessions)

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "studio_projects",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("candle_interval", sa.String(length=8), nullable=False),
        sa.Column("default_dataset_id", sa.UUID(), nullable=True),
        sa.Column("default_feature_set_id", sa.UUID(), nullable=True),
        sa.Column("target_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_type", sa.String(length=32), nullable=False),
        sa.Column("training_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_archived", sa.Boolean(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_projects_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_projects")),
        sa.UniqueConstraint("user_id", "name", name=op.f("uq_studio_projects_user_id_name")),
    )
    op.create_index(
        "ix_studio_projects_user_created",
        "studio_projects",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_datasets",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("candle_interval", sa.String(length=8), nullable=False),
        sa.Column("data_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("missing_bars_count", sa.Integer(), nullable=False),
        sa.Column("gap_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("quality_report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_datasets_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_datasets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_datasets")),
        sa.UniqueConstraint(
            "user_id",
            "name",
            "version",
            name=op.f("uq_studio_datasets_user_id_name_version"),
        ),
    )
    op.create_index(
        "ix_studio_datasets_user_created",
        "studio_datasets",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_feature_sets",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("builtin_features", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("custom_transforms", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("feature_names", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("feature_hash", sa.String(length=64), nullable=False),
        sa.Column("leakage_check_passed", sa.Boolean(), nullable=False),
        sa.Column("leakage_report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_feature_sets_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_feature_sets_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_feature_sets")),
        sa.UniqueConstraint(
            "user_id",
            "name",
            "version",
            name=op.f("uq_studio_feature_sets_user_id_name_version"),
        ),
    )
    op.create_index(
        "ix_studio_feature_sets_user_created",
        "studio_feature_sets",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_foreign_key(
        "fk_studio_projects_default_dataset",
        "studio_projects",
        "studio_datasets",
        ["default_dataset_id"],
        ["id"],
        ondelete="SET NULL",
        use_alter=True,
    )
    op.create_foreign_key(
        "fk_studio_projects_default_feature_set",
        "studio_projects",
        "studio_feature_sets",
        ["default_feature_set_id"],
        ["id"],
        ondelete="SET NULL",
        use_alter=True,
    )

    op.create_table(
        "studio_strategies",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "creation_method",
            sa.Enum(
                "visual",
                "python",
                "genai",
                name="strategy_creation_method",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("supported_instruments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("graph_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("python_code", sa.Text(), nullable=True),
        sa.Column("params_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("default_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("risk_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "validation_status",
            sa.Enum(
                "draft",
                "validated",
                "tested",
                "invalid",
                name="studio_validation_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("validation_report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("test_results", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("code_sha256", sa.String(length=64), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_strategies_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_strategies_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_strategies")),
        sa.UniqueConstraint(
            "user_id",
            "code",
            "version",
            name=op.f("uq_studio_strategies_user_id_code_version"),
        ),
    )
    op.create_index(
        "ix_studio_strategies_user_created",
        "studio_strategies",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_experiments",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("dataset_id", sa.UUID(), nullable=False),
        sa.Column("feature_set_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("experiment_group", sa.String(length=120), nullable=False),
        sa.Column("run_name", sa.String(length=120), nullable=False),
        sa.Column("run_type", sa.String(length=32), nullable=False),
        sa.Column("model_type", sa.String(length=32), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("target_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("hyperparams", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("training_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("hpo_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("hpo_trials", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("split_spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "completed",
                "failed",
                "canceled",
                name="run_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("train_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("val_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("test_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("trading_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("walk_forward_report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("feature_importances", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("artifact_uri", sa.Text(), nullable=True),
        sa.Column("artifact_sha256", sa.String(length=64), nullable=True),
        sa.Column("code_version", sa.String(length=64), nullable=False),
        sa.Column("logs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("resource_usage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["studio_datasets.id"],
            name=op.f("fk_studio_experiments_dataset_id_studio_datasets"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["feature_set_id"],
            ["studio_feature_sets.id"],
            name=op.f("fk_studio_experiments_feature_set_id_studio_feature_sets"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["background_jobs.id"],
            name=op.f("fk_studio_experiments_job_id_background_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_experiments_project_id_studio_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_experiments_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_experiments")),
    )
    op.create_index(
        "ix_studio_experiments_project_created",
        "studio_experiments",
        ["project_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_studio_experiments_user_created",
        "studio_experiments",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_registered_models",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("experiment_id", sa.UUID(), nullable=True),
        sa.Column("core_model_version_id", sa.UUID(), nullable=True),
        sa.Column("dataset_id", sa.UUID(), nullable=True),
        sa.Column("feature_set_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("model_type", sa.String(length=32), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("dataset_version_label", sa.String(length=160), nullable=False),
        sa.Column("feature_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("training_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("evaluation_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("trading_metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("artifact_uri", sa.Text(), nullable=False),
        sa.Column("artifact_sha256", sa.String(length=64), nullable=False),
        sa.Column("code_version", sa.String(length=64), nullable=False),
        sa.Column("trained_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "lifecycle_stage",
            sa.Enum(
                "draft",
                "training",
                "evaluated",
                "registered",
                "approved",
                "deployed",
                "archived",
                name="model_lifecycle_stage",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "approval_status",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                name="model_approval_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("approved_by_user_id", sa.UUID(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_notes", sa.Text(), nullable=True),
        sa.Column("supported_instruments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supported_strategies", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("immutable_hash", sa.String(length=64), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"],
            ["users.id"],
            name=op.f("fk_studio_registered_models_approved_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["core_model_version_id"],
            ["model_versions.id"],
            name=op.f("fk_studio_registered_models_core_model_version_id_model_versions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["studio_datasets.id"],
            name=op.f("fk_studio_registered_models_dataset_id_studio_datasets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["experiment_id"],
            ["studio_experiments.id"],
            name=op.f("fk_studio_registered_models_experiment_id_studio_experiments"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["feature_set_id"],
            ["studio_feature_sets.id"],
            name=op.f("fk_studio_registered_models_feature_set_id_studio_feature_sets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_registered_models_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_registered_models_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_registered_models")),
        sa.UniqueConstraint(
            "user_id",
            "name",
            "version",
            name=op.f("uq_studio_registered_models_user_id_name_version"),
        ),
    )
    op.create_index(
        "ix_studio_reg_models_user_created",
        "studio_registered_models",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_deployments",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("registered_model_id", sa.UUID(), nullable=False),
        sa.Column("previous_registered_model_id", sa.UUID(), nullable=True),
        sa.Column("studio_strategy_id", sa.UUID(), nullable=True),
        sa.Column("builtin_strategy_code", sa.String(length=64), nullable=True),
        sa.Column("bot_id", sa.UUID(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column(
            "mode",
            sa.Enum(
                "paper",
                "sandbox",
                "live",
                name="trading_mode",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending_validation",
                "active",
                "paused",
                "stopped",
                "rolled_back",
                "failed",
                name="deployment_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("inference_frequency", sa.String(length=16), nullable=False),
        sa.Column("capital_allocation_quote", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("risk_parameters", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("precheck_report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("live_approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("logs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["bot_id"],
            ["bots.id"],
            name=op.f("fk_studio_deployments_bot_id_bots"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["previous_registered_model_id"],
            ["studio_registered_models.id"],
            name=op.f(
                "fk_studio_deployments_previous_registered_model_id_studio_registered_models"
            ),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_deployments_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["registered_model_id"],
            ["studio_registered_models.id"],
            name=op.f("fk_studio_deployments_registered_model_id_studio_registered_models"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["studio_strategy_id"],
            ["studio_strategies.id"],
            name=op.f("fk_studio_deployments_studio_strategy_id_studio_strategies"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_deployments_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_deployments")),
    )
    op.create_index(
        "ix_studio_deployments_user_created",
        "studio_deployments",
        ["user_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "studio_monitoring_alerts",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("deployment_id", sa.UUID(), nullable=False),
        sa.Column("max_feature_psi", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_prediction_psi", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("min_confidence_mean", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_latency_ms", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("max_error_rate", sa.Numeric(precision=38, scale=18), nullable=False),
        sa.Column("auto_suspend_on_breach", sa.Boolean(), nullable=False),
        sa.Column("active_breaches", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("latest_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["studio_deployments.id"],
            name=op.f("fk_studio_monitoring_alerts_deployment_id_studio_deployments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_monitoring_alerts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_monitoring_alerts")),
        sa.UniqueConstraint(
            "deployment_id", name=op.f("uq_studio_monitoring_alerts_deployment_id")
        ),
    )

    op.create_table(
        "studio_genai_conversations",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("project_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("capability", sa.String(length=48), nullable=False),
        sa.Column("messages", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["studio_projects.id"],
            name=op.f("fk_studio_genai_conversations_project_id_studio_projects"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_studio_genai_conversations_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_studio_genai_conversations")),
    )
    op.create_index(
        "ix_studio_genai_user_created",
        "studio_genai_conversations",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_studio_genai_user_created", table_name="studio_genai_conversations")
    op.drop_table("studio_genai_conversations")
    op.drop_table("studio_monitoring_alerts")
    op.drop_index("ix_studio_deployments_user_created", table_name="studio_deployments")
    op.drop_table("studio_deployments")
    op.drop_index("ix_studio_reg_models_user_created", table_name="studio_registered_models")
    op.drop_table("studio_registered_models")
    op.drop_index("ix_studio_experiments_user_created", table_name="studio_experiments")
    op.drop_index("ix_studio_experiments_project_created", table_name="studio_experiments")
    op.drop_table("studio_experiments")
    op.drop_index("ix_studio_strategies_user_created", table_name="studio_strategies")
    op.drop_table("studio_strategies")
    op.drop_constraint(
        "fk_studio_projects_default_feature_set", "studio_projects", type_="foreignkey"
    )
    op.drop_constraint("fk_studio_projects_default_dataset", "studio_projects", type_="foreignkey")
    op.drop_index("ix_studio_feature_sets_user_created", table_name="studio_feature_sets")
    op.drop_table("studio_feature_sets")
    op.drop_index("ix_studio_datasets_user_created", table_name="studio_datasets")
    op.drop_table("studio_datasets")
    op.drop_index("ix_studio_projects_user_created", table_name="studio_projects")
    op.drop_table("studio_projects")
