from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.enums.document import DocumentType
from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.validation_rule import ValidationRule


class ValidationProfile(BaseModel):
    __tablename__ = "validation_profiles"
    __table_args__ = (
        sa.CheckConstraint(
            "owner_id IS NOT NULL OR document_type IS NOT NULL",
            name="ck_validation_profiles_system_type",
        ),
        Index(
            "uq_validation_profiles_system_name",
            "name",
            unique=True,
            postgresql_where=sa.text("owner_id IS NULL"),
        ),
        # At most one enabled global profile per document type
        Index(
            "uq_validation_profiles_active_system_type",
            "document_type",
            unique=True,
            postgresql_where=sa.text("owner_id IS NULL AND is_active"),
        ),
        Index(
            "uq_validation_profiles_owner_name",
            "owner_id",
            "name",
            unique=True,
            postgresql_where=sa.text("owner_id IS NOT NULL AND is_active"),
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    document_type: Mapped[DocumentType | None] = mapped_column(String(50), index=True)
    # Global profiles: enabled by an administrator. Private profiles: not archived.
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Private profiles blocked by an administrator cannot be used to start an analysis.
    # Kept apart from is_active, so saving the profile by its owner never clears it.
    blocked_by_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    rules: Mapped[list[ValidationRule]] = relationship(
        back_populates="profile", lazy="noload", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<ValidationProfile id={self.id} name={self.name} type={self.document_type}>"
