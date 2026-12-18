"""Read models of the admin panel: overview, users and settings with their statistics."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Integer, case, cast, func, or_, select

from app.core.ai_models import AI_MODEL_PROFILES
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.enums.admin import (
    ANALYSIS_STAGE_ORDER,
    GLOBALLY_REQUIRED_STAGES,
    USER_SKIPPABLE_STAGES,
    AnalysisStage,
    AuditEntityType,
)
from app.enums.analysis import AnalysisStatus
from app.models.analysis_report import AnalysisReport
from app.models.document import Document
from app.models.document_analysis import DocumentAnalysis
from app.models.user import User
from app.models.validation_profile import ValidationProfile
from app.repositories.document_analysis import ANALYSIS_MODEL, AnalysisRow
from app.repositories.validation_profile import ValidationProfileRepository
from app.schemas.admin import (
    AdminAnalysisItem,
    AdminPrivateProfileSummary,
    AdminUserDetail,
    AdminUserListItem,
    AiModelAdminResponse,
    GlobalProfileAdminResponse,
    PipelineStep,
    StageResponse,
    SystemStatus,
    UserSort,
    UserStatusFilter,
)
from app.schemas.analysis_options import AnalysisOptions
from app.schemas.custom_validation_profile import custom_document_type_name
from app.schemas.document_analysis import ai_issue_counts
from app.schemas.user import UserSummary
from app.services.admin_audit import AdminAuditService
from app.services.global_notices import restriction_notices
from app.services.system_settings import StageFlags, SystemSettingsService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

FAILED_STATUSES = (AnalysisStatus.FAILED, AnalysisStatus.OCR_FAILED)
# Share of failed analyses in the last 24 hours above which the pipeline is "degraded"
DEGRADED_FAILURE_SHARE = 0.5
DEGRADED_MIN_ANALYSES = 4


def analysis_item(row: AnalysisRow) -> AdminAnalysisItem:
    analysis = row.analysis
    result = analysis.legal_analysis_result
    if not isinstance(result, dict):
        result = {}
    options = AnalysisOptions.from_pipeline_params(analysis.pipeline_params)
    model = result.get("model") if "model" in result else options.ai_model
    skipped = bool(result.get("skipped")) if result else not options.ai_analysis_enabled
    return AdminAnalysisItem(
        id=analysis.id,
        document_id=analysis.document_id,
        document_filename=row.document_filename,
        owner=UserSummary.model_validate(row.owner),
        requested_by_id=analysis.requested_by_id,
        status=analysis.status,
        processing_stage=analysis.processing_stage,
        detected_document_type=analysis.detected_document_type,
        ai_model=model if isinstance(model, str) else None,
        ai_analysis_skipped=skipped,
        custom_profile_name=custom_document_type_name(analysis.pipeline_params),
        irregularities_count=ai_issue_counts(analysis.legal_analysis_result),
        formal_error_count=row.formal_error_count,
        formal_warning_count=row.formal_warning_count,
        stages=analysis.stages or {},
        error_message=analysis.error_message,
        created_at=analysis.created_at,
        queued_at=analysis.queued_at,
        started_at=analysis.started_at,
        finished_at=analysis.finished_at,
    )


def stage_responses(
    flags: dict[AnalysisStage, StageFlags], changed: dict[str, Any] | None = None
) -> list[StageResponse]:
    changed = changed or {}
    return [
        StageResponse(
            stage=stage,
            enabled=flags[stage].enabled,
            user_can_skip=flags[stage].user_can_skip,
            can_disable=stage not in GLOBALLY_REQUIRED_STAGES,
            user_skippable=stage in USER_SKIPPABLE_STAGES,
            last_changed_at=changed.get(str(stage)),
        )
        for stage in ANALYSIS_STAGE_ORDER
    ]


def effective_pipeline(flags: dict[AnalysisStage, StageFlags]) -> list[PipelineStep]:
    steps = [PipelineStep(key="ocr", status="always_on")]
    for stage in ANALYSIS_STAGE_ORDER:
        flag = flags[stage]
        if not flag.enabled:
            status = "skipped"
        elif flag.user_can_skip:
            status = "user_choice"
        else:
            status = "on"
        steps.append(PipelineStep(key=stage.value, status=status))
    return steps


class AdminService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._system = SystemSettingsService(session)
        self._audit = AdminAuditService(session)
        self._profiles = ValidationProfileRepository(session)

    # Settings

    async def models(self) -> list[AiModelAdminResponse]:
        states = await self._system.list_models()
        usage = dict(
            (
                await self._session.execute(
                    select(ANALYSIS_MODEL, func.count())
                    .where(ANALYSIS_MODEL.is_not(None))
                    .group_by(ANALYSIS_MODEL)
                )
            ).all()
        )
        responses = []
        for state in states:
            profile = AI_MODEL_PROFILES.get(state.name)
            responses.append(
                AiModelAdminResponse(
                    name=state.name,
                    enabled=state.enabled,
                    is_default=state.is_default,
                    configured=state.configured,
                    available=state.available,
                    usage_count=usage.get(state.name, 0),
                    recommended=profile.recommended if profile else False,
                    description=profile.description if profile else None,
                    cost=profile.cost if profile else None,
                    speed=profile.speed if profile else None,
                    quality=profile.quality if profile else None,
                )
            )
        return responses

    async def stages(self) -> list[StageResponse]:
        flags = await self._system.stage_flags()
        changed = await self._audit.last_change_times(
            AuditEntityType.ANALYSIS_STAGE, [stage.value for stage in ANALYSIS_STAGE_ORDER]
        )
        return stage_responses(flags, changed)

    async def global_profiles(
        self, profiles: list[ValidationProfile] | None = None
    ) -> list[GlobalProfileAdminResponse]:
        if profiles is None:
            profiles = await self._profiles.list_with_rules()
        ids = [profile.id for profile in profiles]
        counts = await self._profiles.rule_counts(ids)
        usage = await self._profiles.global_usage_counts(profiles)
        changed = await self._audit.last_change_times(
            AuditEntityType.GLOBAL_PROFILE, [str(profile_id) for profile_id in ids]
        )
        responses = []
        for profile in profiles:
            count = counts.get(profile.id)
            response = GlobalProfileAdminResponse.model_validate(profile)
            response.rule_count = count.total if count else 0
            response.active_rule_count = count.active if count else 0
            response.critical_rule_count = count.critical if count else 0
            response.usage_count = usage.get(profile.id, 0)
            response.last_changed_at = changed.get(str(profile.id))
            responses.append(response)
        return responses

    async def system_status(
        self, flags: dict[AnalysisStage, StageFlags] | None = None
    ) -> SystemStatus:
        flags = flags or await self._system.stage_flags()
        notices = []
        if not flags[AnalysisStage.TYPE_DETECTION].enabled:
            notices.append("type_detection_off")
        if not flags[AnalysisStage.AI_ANALYSIS].enabled:
            notices.append("ai_analysis_off")
        if not flags[AnalysisStage.STRICT_RULES].enabled:
            notices.append("strict_rules_off")
        if not flags[AnalysisStage.ANONYMIZATION].user_can_skip:
            notices.append("anonymization_enforced")
        no_models = (
            flags[AnalysisStage.AI_ANALYSIS].enabled
            and settings.ai_analysis_available
            and not await self._system.available_models()
        )
        if no_models:
            notices.append("no_ai_models")
        notices.extend(await restriction_notices(self._session))

        total, failed = await self._analysis_counts(datetime.now(UTC) - timedelta(hours=24))
        degraded = no_models or (
            total >= DEGRADED_MIN_ANALYSES and failed / total >= DEGRADED_FAILURE_SHARE
        )
        return SystemStatus(
            pipeline_status="degraded" if degraded else "operational", notices=notices
        )

    async def _analysis_counts(self, since: datetime) -> tuple[int, int]:
        result = await self._session.execute(
            select(
                func.count(),
                func.count().filter(DocumentAnalysis.status.in_(FAILED_STATUSES)),
            ).where(DocumentAnalysis.created_at >= since)
        )
        total, failed = result.one()
        return int(total), int(failed)

    async def overview_counts(self) -> dict[str, int]:
        total, failed = await self._analysis_counts(datetime.now(UTC) - timedelta(hours=24))
        users = (await self._session.execute(select(func.count()).select_from(User))).scalar_one()
        models = await self._system.list_models()
        profiles = (
            await self._session.execute(
                select(
                    func.count(),
                    func.count().filter(ValidationProfile.is_active.is_(True)),
                ).where(ValidationProfile.owner_id.is_(None))
            )
        ).one()
        return {
            "analyses_24h": total,
            "failed_24h": failed,
            "users": int(users),
            "models_enabled": sum(model.available for model in models),
            "models_total": sum(model.configured for model in models),
            "global_profiles_total": int(profiles[0]),
            "global_profiles_enabled": int(profiles[1]),
        }

    # Users

    def _user_columns(self) -> tuple[Any, ...]:
        documents = (
            select(func.count())
            .where(Document.owner_id == User.id)
            .correlate(User)
            .scalar_subquery()
        )
        last_document = (
            select(func.max(Document.created_at))
            .where(Document.owner_id == User.id)
            .correlate(User)
            .scalar_subquery()
        )
        analyses = (
            select(func.count())
            .where(DocumentAnalysis.owner_id == User.id)
            .correlate(User)
            .scalar_subquery()
        )
        last_analysis = (
            select(func.max(DocumentAnalysis.created_at))
            .where(DocumentAnalysis.owner_id == User.id)
            .correlate(User)
            .scalar_subquery()
        )
        profiles = (
            select(func.count())
            .where(ValidationProfile.owner_id == User.id, ValidationProfile.is_active.is_(True))
            .correlate(User)
            .scalar_subquery()
        )
        # GREATEST ignores NULLs in PostgreSQL
        last_active = func.greatest(User.last_login_at, last_document, last_analysis)
        return (
            documents.label("documents_count"),
            analyses.label("analyses_count"),
            profiles.label("profiles_count"),
            last_active.label("last_active_at"),
        )

    @staticmethod
    def _user_item(*values: Any) -> dict[str, Any]:  # noqa: ANN401 - one row of the query
        user, documents, analyses, profiles, last = values
        return {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "surname": user.surname,
            "company": user.company,
            "role": user.role,
            "is_active": user.is_active,
            "is_verified": user.is_verified,
            "created_at": user.created_at,
            "last_login_at": user.last_login_at,
            "last_active_at": last,
            "documents_count": int(documents or 0),
            "analyses_count": int(analyses or 0),
            "profiles_count": int(profiles or 0),
        }

    async def list_users(  # noqa: PLR0913 - filters of the users table
        self,
        *,
        offset: int,
        limit: int | None,
        search: str | None = None,
        role: str | None = None,
        status: UserStatusFilter | None = None,
        sort: UserSort = "last_active",
    ) -> tuple[list[AdminUserListItem], int]:
        documents, analyses, profiles, last_active = self._user_columns()
        stmt = select(User, documents, analyses, profiles, last_active)
        if search:
            pattern = f"%{search.strip()}%"
            stmt = stmt.where(
                or_(
                    User.email.ilike(pattern),
                    User.name.ilike(pattern),
                    User.surname.ilike(pattern),
                    (User.name + " " + func.coalesce(User.surname, "")).ilike(pattern),
                )
            )
        if role:
            stmt = stmt.where(User.role == role)
        if status == "inactive":
            stmt = stmt.where(User.is_active.is_(False))
        elif status == "verified":
            stmt = stmt.where(User.is_active.is_(True), User.is_verified.is_(True))
        elif status == "unverified":
            stmt = stmt.where(User.is_active.is_(True), User.is_verified.is_(False))

        total = (
            await self._session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar_one()
        order = {
            "last_active": (last_active.desc().nulls_last(), User.created_at.desc()),
            "created": (User.created_at.desc(),),
            "email": (User.email.asc(),),
            "analyses": (analyses.desc(), User.email.asc()),
        }[sort]
        stmt = stmt.order_by(*order, User.id).offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.execute(stmt)).all()
        return [AdminUserListItem(**self._user_item(*row.tuple())) for row in rows], int(total)

    async def user_detail(self, user_id: uuid.UUID) -> AdminUserDetail:
        documents, analyses, profiles, last_active = self._user_columns()
        row = (
            await self._session.execute(
                select(User, documents, analyses, profiles, last_active).where(User.id == user_id)
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError("User not found")

        ai_errors = func.coalesce(
            func.jsonb_array_length(
                case(
                    (
                        func.jsonb_typeof(DocumentAnalysis.legal_analysis_result["errors"])
                        == "array",
                        DocumentAnalysis.legal_analysis_result["errors"],
                    ),
                    else_=None,
                )
            ),
            0,
        )
        stats = (
            await self._session.execute(
                select(
                    func.count().filter(DocumentAnalysis.status.in_(FAILED_STATUSES)),
                    func.coalesce(
                        func.sum(
                            func.coalesce(AnalysisReport.error_count, 0)
                            + func.coalesce(AnalysisReport.warning_count, 0)
                        ),
                        0,
                    ),
                    func.coalesce(func.sum(cast(ai_errors, Integer)), 0),
                )
                .select_from(DocumentAnalysis)
                .outerjoin(AnalysisReport, AnalysisReport.analysis_id == DocumentAnalysis.id)
                .where(DocumentAnalysis.owner_id == user_id)
            )
        ).one()
        return AdminUserDetail(
            **self._user_item(*row.tuple()),
            failed_analyses_count=int(stats[0]),
            formal_issues_count=int(stats[1]),
            ai_issues_count=int(stats[2]),
        )

    # Private profiles

    async def private_profiles(
        self, profiles: list[ValidationProfile]
    ) -> list[AdminPrivateProfileSummary]:
        ids = [profile.id for profile in profiles]
        counts = await self._profiles.rule_counts(ids)
        usage = await self._profiles.private_usage_counts(ids)
        owner_ids = {profile.owner_id for profile in profiles if profile.owner_id}
        owners = {}
        if owner_ids:
            result = await self._session.execute(select(User).where(User.id.in_(owner_ids)))
            owners = {user.id: user for user in result.scalars().all()}
        items = []
        for profile in profiles:
            count = counts.get(profile.id)
            item = AdminPrivateProfileSummary.model_validate(profile)
            owner = owners.get(profile.owner_id) if profile.owner_id else None
            item.owner = UserSummary.model_validate(owner) if owner else None
            item.rule_count = count.total if count else 0
            item.critical_rule_count = count.critical if count else 0
            item.usage_count = usage.get(profile.id, 0)
            items.append(item)
        return items
