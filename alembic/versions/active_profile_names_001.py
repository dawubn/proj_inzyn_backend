"""Allow reuse of names held by previously archived profiles."""

import sqlalchemy as sa
from alembic import op

revision = "active_profile_names_001"
down_revision = "universal_profiles_001"
branch_labels = None
depends_on = None

INDEX_NAME = "uq_validation_profiles_owner_name"


def upgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="validation_profiles")
    op.create_index(
        INDEX_NAME,
        "validation_profiles",
        ["owner_id", "name"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NOT NULL AND is_active"),
    )


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="validation_profiles")
    op.create_index(
        INDEX_NAME,
        "validation_profiles",
        ["owner_id", "name"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NOT NULL"),
    )
