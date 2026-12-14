"""Admin panel: AI models, analysis stages, change history and admin flags

Revision ID: admin_001_system_settings
Revises: active_profile_names_001
Create Date: 2026-12-14 00:00:00.000000

- ai_models: which Azure OpenAI deployments users may pick (rows are added from
  AZURE_OPENAI_MODELS when the API starts, existing flags are kept)
- analysis_stage_settings: anonymization, AI analysis, strict rules and type detection
- admin_audit_logs: changes made in the admin panel
- users.last_login_at, document_analyses.requested_by_id and .stages,
  validation_profiles.blocked_by_admin and .blocked_at
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "admin_001_system_settings"
down_revision: str | None = "active_profile_names_001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# stage, enabled, user_can_skip: the behaviour before the admin panel
_STAGES = (
    ("anonymization", True, True),
    ("ai_analysis", True, True),
    ("strict_rules", True, False),
    ("type_detection", True, False),
)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "ai_models",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
    )
    op.create_index("ix_ai_models_name", "ai_models", ["name"], unique=True)
    op.create_index(
        "uq_ai_models_default",
        "ai_models",
        ["is_default"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )

    op.create_table(
        "analysis_stage_settings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("stage", sa.String(50), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("user_can_skip", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
    )
    op.create_index(
        "ix_analysis_stage_settings_stage", "analysis_stage_settings", ["stage"], unique=True
    )
    for stage, enabled, user_can_skip in _STAGES:
        op.execute(
            sa.text(
                "INSERT INTO analysis_stage_settings (id, stage, enabled, user_can_skip) "
                "VALUES (gen_random_uuid(), :stage, :enabled, :user_can_skip)"
            ).bindparams(stage=stage, enabled=enabled, user_can_skip=user_can_skip)
        )

    op.create_table(
        "admin_audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor_email", sa.String(255), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("entity_type", sa.String(50), nullable=False),
        sa.Column("entity_id", sa.String(255), nullable=False),
        sa.Column("entity_label", sa.String(500), nullable=True),
        sa.Column("setting_key", sa.String(255), nullable=True),
        sa.Column("old_value", postgresql.JSONB(), nullable=True),
        sa.Column("new_value", postgresql.JSONB(), nullable=True),
        sa.Column(
            "target_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("details", postgresql.JSONB(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_admin_audit_logs_actor_id", "admin_audit_logs", ["actor_id"])
    op.create_index("ix_admin_audit_logs_target_user_id", "admin_audit_logs", ["target_user_id"])
    op.create_index("ix_admin_audit_logs_created_at", "admin_audit_logs", ["created_at"])
    op.create_index("ix_admin_audit_logs_entity", "admin_audit_logs", ["entity_type", "entity_id"])

    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column(
        "document_analyses",
        sa.Column(
            "requested_by_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                ondelete="SET NULL",
                name="fk_document_analyses_requested_by_id_users",
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "document_analyses",
        sa.Column(
            "stages",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.add_column(
        "validation_profiles",
        sa.Column("blocked_by_admin", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "validation_profiles",
        sa.Column("blocked_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("validation_profiles", "blocked_at")
    op.drop_column("validation_profiles", "blocked_by_admin")
    op.drop_column("document_analyses", "stages")
    op.drop_constraint(
        "fk_document_analyses_requested_by_id_users", "document_analyses", type_="foreignkey"
    )
    op.drop_column("document_analyses", "requested_by_id")
    op.drop_column("users", "last_login_at")
    op.drop_table("admin_audit_logs")
    op.drop_table("analysis_stage_settings")
    op.drop_table("ai_models")
