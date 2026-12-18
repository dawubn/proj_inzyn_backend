from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.enums.admin import AuditAction, AuditEntityType
from app.models.base import BaseModel


class AdminAuditLog(BaseModel):
    """One change made by an administrator, shown in the change history of the panel.

    `target_user_id` is the user whose data was changed (a profile, a document), so the
    change also appears in that user's history. Actor email and entity label are copied,
    so an entry stays readable after the user or the entity is deleted.
    """

    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        Index("ix_admin_audit_logs_created_at", "created_at"),
        Index("ix_admin_audit_logs_entity", "entity_type", "entity_id"),
    )

    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_email: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[AuditAction] = mapped_column(String(50), nullable=False)
    entity_type: Mapped[AuditEntityType] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(255), nullable=False)
    entity_label: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Dotted key of the changed setting, e.g. config.stages.type_detection
    setting_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    def __repr__(self) -> str:
        return f"<AdminAuditLog action={self.action} entity={self.entity_type}:{self.entity_id}>"
