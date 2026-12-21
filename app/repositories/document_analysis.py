import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import String, and_, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.analysis import ACTIVE_STATUSES, AnalysisStatus
from app.models.analysis_report import AnalysisReport
from app.models.document import Document
from app.models.document_analysis import DocumentAnalysis
from app.models.user import User
from app.repositories.base import BaseRepository

# Model name of an analysis: the one that produced the result, else the one it was started with
ANALYSIS_MODEL = func.coalesce(
    DocumentAnalysis.legal_analysis_result["model"].astext,
    DocumentAnalysis.pipeline_params["options"]["ai_model"].astext,
)
# Value of the model filter for analyses that ran without the AI analysis
NO_MODEL = "none"


@dataclass
class AnalysisFilters:
    """Filters of the analysis lists in the admin panel. Empty values do not filter."""

    owner_id: uuid.UUID | None = None
    statuses: Sequence[AnalysisStatus] = field(default_factory=tuple)
    model: str | None = None
    search: str | None = None
    created_after: datetime | None = None
    document_id: uuid.UUID | None = None


@dataclass
class AnalysisRow:
    """An analysis with what the lists show next to it."""

    analysis: DocumentAnalysis
    document_filename: str
    owner: User
    formal_error_count: int | None
    formal_warning_count: int | None


class DocumentAnalysisRepository(BaseRepository[DocumentAnalysis]):
    model = DocumentAnalysis

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def get_by_document(self, document_id: uuid.UUID) -> list[DocumentAnalysis]:
        result = await self.session.execute(
            select(DocumentAnalysis)
            .where(DocumentAnalysis.document_id == document_id)
            .order_by(DocumentAnalysis.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_by_task_id(self, task_id: str) -> DocumentAnalysis | None:
        result = await self.session.execute(
            select(DocumentAnalysis).where(DocumentAnalysis.task_id == task_id)
        )
        return result.scalar_one_or_none()

    async def lock_owner(self, owner_id: uuid.UUID) -> None:
        """Serialize queue operations for an owner until the transaction ends."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:owner_id AS text), 0))"),
            {"owner_id": str(owner_id)},
        )

    async def get_by_id_for_update(
        self,
        analysis_id: uuid.UUID,
    ) -> DocumentAnalysis | None:
        result = await self.session.execute(
            select(DocumentAnalysis)
            .where(DocumentAnalysis.id == analysis_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_active_for_owner(
        self,
        owner_id: uuid.UUID,
    ) -> DocumentAnalysis | None:
        result = await self.session.execute(
            select(DocumentAnalysis)
            .where(
                DocumentAnalysis.owner_id == owner_id,
                DocumentAnalysis.status.in_(ACTIVE_STATUSES),
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_next_queued_for_owner(
        self,
        owner_id: uuid.UUID,
    ) -> DocumentAnalysis | None:
        """Call after lock_owner within the same transaction."""
        result = await self.session.execute(
            select(DocumentAnalysis)
            .where(
                DocumentAnalysis.owner_id == owner_id,
                DocumentAnalysis.status == AnalysisStatus.QUEUED,
            )
            .order_by(
                DocumentAnalysis.queued_at.asc().nulls_last(),
                DocumentAnalysis.id.asc(),
            )
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def count_queued_before(self, analysis: DocumentAnalysis) -> int:
        """Count waiting entries preceding this analysis in its owner's queue."""
        if analysis.status != AnalysisStatus.QUEUED:
            return 0

        if analysis.queued_at is None:
            precedes = or_(
                DocumentAnalysis.queued_at.is_not(None),
                and_(
                    DocumentAnalysis.queued_at.is_(None),
                    DocumentAnalysis.id < analysis.id,
                ),
            )
        else:
            precedes = or_(
                DocumentAnalysis.queued_at < analysis.queued_at,
                and_(
                    DocumentAnalysis.queued_at == analysis.queued_at,
                    DocumentAnalysis.id < analysis.id,
                ),
            )

        result = await self.session.execute(
            select(func.count())
            .select_from(DocumentAnalysis)
            .where(
                DocumentAnalysis.owner_id == analysis.owner_id,
                DocumentAnalysis.status == AnalysisStatus.QUEUED,
                precedes,
            )
        )
        return int(result.scalar_one())

    async def get_queue_position(
        self,
        analysis: DocumentAnalysis,
    ) -> int | None:
        """Return a one-based position among waiting entries, or None."""
        if analysis.status != AnalysisStatus.QUEUED:
            return None

        return await self.count_queued_before(analysis) + 1

    async def list_owners_with_queued(self) -> list[uuid.UUID]:
        result = await self.session.execute(
            select(DocumentAnalysis.owner_id)
            .where(DocumentAnalysis.status == AnalysisStatus.QUEUED)
            .distinct()
            .order_by(DocumentAnalysis.owner_id.asc())
        )
        return list(result.scalars().all())

    async def list_with_context(
        self, filters: AnalysisFilters, *, offset: int = 0, limit: int | None = 20
    ) -> tuple[list[AnalysisRow], int]:
        """Analyses with their document name, owner and report counts, newest first."""
        stmt = (
            select(
                DocumentAnalysis,
                Document.original_filename,
                User,
                AnalysisReport.error_count,
                AnalysisReport.warning_count,
            )
            .join(Document, DocumentAnalysis.document_id == Document.id)
            .join(User, DocumentAnalysis.owner_id == User.id)
            .outerjoin(AnalysisReport, AnalysisReport.analysis_id == DocumentAnalysis.id)
        )
        if filters.owner_id is not None:
            stmt = stmt.where(DocumentAnalysis.owner_id == filters.owner_id)
        if filters.document_id is not None:
            stmt = stmt.where(DocumentAnalysis.document_id == filters.document_id)
        if filters.statuses:
            stmt = stmt.where(DocumentAnalysis.status.in_(list(filters.statuses)))
        if filters.created_after is not None:
            stmt = stmt.where(DocumentAnalysis.created_at >= filters.created_after)
        if filters.model == NO_MODEL:
            stmt = stmt.where(ANALYSIS_MODEL.is_(None))
        elif filters.model:
            stmt = stmt.where(ANALYSIS_MODEL.is_not_distinct_from(filters.model))
        if filters.search:
            pattern = f"%{filters.search.strip()}%"
            stmt = stmt.where(
                or_(
                    Document.original_filename.ilike(pattern),
                    cast(DocumentAnalysis.id, String).ilike(f"{filters.search.strip()}%"),
                    User.email.ilike(pattern),
                )
            )

        total = (
            await self.session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        stmt = stmt.order_by(DocumentAnalysis.created_at.desc(), DocumentAnalysis.id.desc())
        stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self.session.execute(stmt)).all()
        return [
            AnalysisRow(
                analysis=analysis,
                document_filename=filename,
                owner=owner,
                formal_error_count=errors,
                formal_warning_count=warnings,
            )
            for analysis, filename, owner, errors, warnings in rows
        ], int(total)
