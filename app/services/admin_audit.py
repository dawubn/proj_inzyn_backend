"""Change history of the admin panel."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import func, or_, select

from app.models.admin_audit_log import AdminAuditLog

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.enums.admin import AuditAction, AuditEntityType
    from app.models.user import User

logger = structlog.get_logger("audit")


class AdminAuditService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(  # noqa: PLR0913 - one entry describes the whole change
        self,
        actor: User,
        action: AuditAction,
        entity_type: AuditEntityType,
        entity_id: uuid.UUID | str,
        *,
        label: str | None = None,
        setting_key: str | None = None,
        old_value: object = None,
        new_value: object = None,
        target_user_id: uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
    ) -> AdminAuditLog:
        entry = AdminAuditLog(
            # Set here rather than by the database: now() is the same for every change
            # made in one transaction, which would leave their order undefined
            created_at=datetime.now(UTC),
            actor_id=actor.id,
            actor_email=actor.email,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            entity_label=label,
            setting_key=setting_key,
            old_value=old_value,
            new_value=new_value,
            target_user_id=target_user_id,
            details=details,
        )
        self._session.add(entry)
        await self._session.flush()
        logger.info(
            "config change recorded",
            action=str(action),
            entity=f"{entity_type}:{entity_id}",
            key=setting_key,
            old=old_value,
            new=new_value,
            by=actor.email,
        )
        return entry

    async def list_entries(
        self,
        *,
        offset: int,
        limit: int,
        entity_type: AuditEntityType | None = None,
        entity_id: str | None = None,
        user_id: uuid.UUID | None = None,
    ) -> tuple[list[AdminAuditLog], int]:
        """Newest first. `user_id` keeps changes made by the user or to the user's data."""
        stmt = select(AdminAuditLog)
        if entity_type is not None:
            stmt = stmt.where(AdminAuditLog.entity_type == entity_type)
        if entity_id is not None:
            stmt = stmt.where(AdminAuditLog.entity_id == entity_id)
        if user_id is not None:
            stmt = stmt.where(
                or_(
                    AdminAuditLog.target_user_id == user_id,
                    AdminAuditLog.actor_id == user_id,
                )
            )
        total = (
            await self._session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        result = await self._session.execute(
            stmt.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.scalars().all()), total

    async def latest(self) -> AdminAuditLog | None:
        result = await self._session.execute(
            select(AdminAuditLog)
            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def last_change_times(
        self, entity_type: AuditEntityType, entity_ids: list[str]
    ) -> dict[str, Any]:
        """When each entity was last changed, e.g. to show 'disabled since'."""
        if not entity_ids:
            return {}
        result = await self._session.execute(
            select(AdminAuditLog.entity_id, func.max(AdminAuditLog.created_at))
            .where(
                AdminAuditLog.entity_type == entity_type,
                AdminAuditLog.entity_id.in_(entity_ids),
            )
            .group_by(AdminAuditLog.entity_id)
        )
        return dict(result.tuples().all())
