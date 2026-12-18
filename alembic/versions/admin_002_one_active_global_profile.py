"""At most one enabled global profile per document type

Revision ID: admin_002_one_active_global
Revises: admin_001_system_settings
Create Date: 2026-12-14 00:00:01.000000

If a type has several enabled global profiles, the newest one stays enabled and the
others are disabled (the validation already used only the newest one).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "admin_002_one_active_global"
down_revision: str | None = "admin_001_system_settings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "uq_validation_profiles_active_system_type"


def upgrade() -> None:
    op.execute(
        """
        UPDATE validation_profiles AS profile
        SET is_active = false
        FROM (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY document_type ORDER BY created_at DESC, id DESC
                   ) AS position
            FROM validation_profiles
            WHERE owner_id IS NULL AND is_active
        ) AS ranked
        WHERE profile.id = ranked.id AND ranked.position > 1
        """
    )
    op.create_index(
        INDEX_NAME,
        "validation_profiles",
        ["document_type"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NULL AND is_active"),
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="validation_profiles")
