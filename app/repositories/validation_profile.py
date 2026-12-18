import uuid
from dataclasses import dataclass
from typing import cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.enums.analysis import ValidationSeverity
from app.enums.document import DocumentType
from app.models.analysis_report import AnalysisReport
from app.models.document_analysis import DocumentAnalysis
from app.models.validation_profile import ValidationProfile
from app.models.validation_rule import ValidationRule
from app.repositories.base import BaseRepository
from app.schemas.custom_validation_profile import PROFILE_SNAPSHOT_PARAM


@dataclass(frozen=True)
class RuleCounts:
    total: int
    active: int
    # Active rules with the error severity
    critical: int


class ValidationProfileRepository(BaseRepository[ValidationProfile]):
    model = ValidationProfile

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def get_by_name(self, name: str) -> ValidationProfile | None:
        result = await self.session.execute(
            select(ValidationProfile).where(
                ValidationProfile.owner_id.is_(None), ValidationProfile.name == name
            )
        )
        return result.scalar_one_or_none()

    async def get_with_rules(self, profile_id: uuid.UUID) -> ValidationProfile | None:
        result = await self.session.execute(
            select(ValidationProfile)
            .options(selectinload(ValidationProfile.rules))
            .where(ValidationProfile.id == profile_id)
            # Reload the rules of a profile that is already in the session
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_with_rules(self) -> list[ValidationProfile]:
        result = await self.session.execute(
            select(ValidationProfile)
            .options(selectinload(ValidationProfile.rules))
            .where(ValidationProfile.owner_id.is_(None))
            .order_by(ValidationProfile.document_type, ValidationProfile.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_active_by_document_type(
        self, document_type: DocumentType
    ) -> ValidationProfile | None:
        result = await self.session.execute(
            select(ValidationProfile)
            .options(selectinload(ValidationProfile.rules))
            .where(
                ValidationProfile.document_type == document_type,
                ValidationProfile.owner_id.is_(None),
                ValidationProfile.is_active.is_(True),
            )
            .order_by(ValidationProfile.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_owned(self, owner_id: uuid.UUID | None) -> list[ValidationProfile]:
        """Private profiles of the owner; of every user when `owner_id` is None."""
        stmt = select(ValidationProfile).where(
            ValidationProfile.owner_id.is_not(None), ValidationProfile.is_active.is_(True)
        )
        if owner_id is not None:
            stmt = stmt.where(ValidationProfile.owner_id == owner_id)
        result = await self.session.execute(
            stmt.order_by(ValidationProfile.name, ValidationProfile.id)
        )
        return list(result.scalars())

    async def get_owned(
        self, profile_id: uuid.UUID, owner_id: uuid.UUID | None, *, lock: bool = False
    ) -> ValidationProfile | None:
        """A private profile; `owner_id=None` accepts any owner."""
        query = (
            select(ValidationProfile)
            .where(
                ValidationProfile.id == profile_id,
                ValidationProfile.owner_id.is_not(None),
                ValidationProfile.is_active.is_(True),
            )
            .options(joinedload(ValidationProfile.rules))
        )
        if owner_id is not None:
            query = query.where(ValidationProfile.owner_id == owner_id)
        if lock:
            query = query.with_for_update(of=ValidationProfile)
        result = await self.session.execute(query)
        return result.unique().scalar_one_or_none()

    async def get_global(
        self, profile_id: uuid.UUID, *, lock: bool = False
    ) -> ValidationProfile | None:
        query = (
            select(ValidationProfile)
            .where(ValidationProfile.id == profile_id, ValidationProfile.owner_id.is_(None))
            .options(selectinload(ValidationProfile.rules))
            .execution_options(populate_existing=True)
        )
        if lock:
            query = query.with_for_update(of=ValidationProfile)
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def get_active_global_for_type(
        self, document_type: DocumentType, *, exclude_id: uuid.UUID | None = None
    ) -> ValidationProfile | None:
        query = select(ValidationProfile).where(
            ValidationProfile.owner_id.is_(None),
            ValidationProfile.document_type == document_type,
            ValidationProfile.is_active.is_(True),
        )
        if exclude_id is not None:
            query = query.where(ValidationProfile.id != exclude_id)
        result = await self.session.execute(query.with_for_update())
        return result.scalars().first()

    async def rule_counts(self, profile_ids: list[uuid.UUID]) -> dict[uuid.UUID, RuleCounts]:
        """Number of rules, of active ones and of active error rules per profile."""
        if not profile_ids:
            return {}
        result = await self.session.execute(
            select(
                ValidationRule.profile_id,
                func.count(),
                func.count().filter(ValidationRule.is_active.is_(True)),
                func.count().filter(
                    ValidationRule.is_active.is_(True),
                    ValidationRule.severity == ValidationSeverity.ERROR,
                ),
            )
            .where(ValidationRule.profile_id.in_(profile_ids))
            .group_by(ValidationRule.profile_id)
        )
        return {
            uuid.UUID(str(profile_id)): RuleCounts(
                total=int(total), active=int(active), critical=int(critical)
            )
            for profile_id, total, active, critical in result.all()
        }

    async def private_usage_counts(self, profile_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Analyses started with each private profile (the profile is copied into them)."""
        if not profile_ids:
            return {}
        profile_key = DocumentAnalysis.pipeline_params[PROFILE_SNAPSHOT_PARAM]["profile_id"].astext
        ids = [str(profile_id) for profile_id in profile_ids]
        result = await self.session.execute(
            select(profile_key, func.count()).where(profile_key.in_(ids)).group_by(profile_key)
        )
        return {uuid.UUID(str(key)): cast(int, count) for key, count in result.all()}

    async def global_usage_counts(self, profiles: list[ValidationProfile]) -> dict[uuid.UUID, int]:
        """Reports produced with each global profile.

        Newer reports keep the profile id; older ones only its name, which is unique among
        global profiles.
        """
        if not profiles:
            return {}
        summary = AnalysisReport.summary
        by_id = summary["validation_profile_id"].astext
        by_name = summary["profile_name"].astext
        counts: dict[uuid.UUID, int] = {}
        for profile in profiles:
            result = await self.session.execute(
                select(func.count())
                .select_from(AnalysisReport)
                .where(
                    or_(
                        by_id == str(profile.id),
                        and_(
                            by_id.is_(None),
                            summary["custom_profile_id"].astext.is_(None),
                            by_name == profile.name,
                        ),
                    )
                )
            )
            counts[profile.id] = int(result.scalar_one())
        return counts
