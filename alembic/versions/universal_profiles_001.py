"""Allow private validation profiles that apply to any document type."""

import sqlalchemy as sa
from alembic import op

revision = "universal_profiles_001"
down_revision = "custom_profiles_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "validation_profiles", "document_type", existing_type=sa.String(50), nullable=True
    )
    op.create_check_constraint(
        "ck_validation_profiles_system_type",
        "validation_profiles",
        "owner_id IS NOT NULL OR document_type IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_validation_profiles_system_type", "validation_profiles", type_="check")
    op.execute(
        sa.text(
            "UPDATE validation_profiles SET document_type = 'unknown' WHERE document_type IS NULL"
        )
    )
    op.alter_column(
        "validation_profiles", "document_type", existing_type=sa.String(50), nullable=False
    )
