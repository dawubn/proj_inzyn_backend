"""Add private validation profiles and revision numbers."""

import sqlalchemy as sa
from alembic import op

revision = "custom_profiles_001"
down_revision = "email_verification_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("validation_profiles", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.add_column(
        "validation_profiles",
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_foreign_key(
        "fk_validation_profiles_owner_id",
        "validation_profiles",
        "users",
        ["owner_id"],
        ["id"],
        ondelete="CASCADE",
    )
    # Some local databases lost this constraint, so drop it only if it is there.
    op.execute(
        "ALTER TABLE validation_profiles DROP CONSTRAINT IF EXISTS uq_validation_profiles_name"
    )
    op.create_index(
        "uq_validation_profiles_system_name",
        "validation_profiles",
        ["name"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NULL"),
    )
    op.create_index(
        "uq_validation_profiles_owner_name",
        "validation_profiles",
        ["owner_id", "name"],
        unique=True,
        postgresql_where=sa.text("owner_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM validation_profiles WHERE owner_id IS NOT NULL")
    op.drop_index("uq_validation_profiles_owner_name", table_name="validation_profiles")
    op.drop_index("uq_validation_profiles_system_name", table_name="validation_profiles")
    op.create_unique_constraint("uq_validation_profiles_name", "validation_profiles", ["name"])
    op.drop_constraint("fk_validation_profiles_owner_id", "validation_profiles", type_="foreignkey")
    op.drop_column("validation_profiles", "revision")
    op.drop_column("validation_profiles", "owner_id")
