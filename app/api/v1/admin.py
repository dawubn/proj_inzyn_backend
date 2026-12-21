"""Admin panel: overview, settings (AI models, analysis stages), users, change history, logs.

Global profiles are switched on and off under /validation-profiles, and the data of every
user is reachable through the usual endpoints with `?scope=all` or `?owner_id=`.
"""

import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_admin
from app.api.dependencies.pagination import PaginationParams
from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError
from app.db.session import get_db
from app.enums.admin import AnalysisStage, AuditAction, AuditEntityType
from app.enums.analysis import AnalysisStatus, UserRole
from app.models.user import User
from app.repositories.document_analysis import AnalysisFilters, DocumentAnalysisRepository
from app.repositories.user import UserRepository
from app.schemas.admin import (
    AdminAnalysisItem,
    AdminSettingsResponse,
    AdminUserDetail,
    AdminUserListItem,
    AdminUserUpdate,
    AiModelAdminResponse,
    AiModelUpdate,
    AuditEntryResponse,
    DefaultModelUpdate,
    LogEntry,
    LogPage,
    OverviewCounts,
    OverviewResponse,
    StageResponse,
    StageUpdate,
    SystemStatus,
    UserSort,
    UserStatusFilter,
)
from app.schemas.common import PaginatedResponse
from app.services.admin import AdminService, analysis_item, effective_pipeline
from app.services.admin_audit import AdminAuditService
from app.services.log_reader import LogQuery, LogReader, normalize_level
from app.services.system_settings import SystemSettingsService

router = APIRouter(dependencies=[Depends(require_admin)])
logger = structlog.get_logger("admin.config")

ADMIN_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"description": "Unauthorized - missing or invalid access token"},
    403: {"description": "Forbidden - admin only"},
}
MAX_LOG_LINES = 1000


def _page(items: Sequence[object], total: int, pagination: PaginationParams) -> dict[str, Any]:
    return {
        "items": items,
        "total": total,
        "page": pagination.page,
        "page_size": pagination.page_size,
        "pages": -(-total // pagination.page_size),
    }


def _offset(pagination: PaginationParams) -> int:
    return (pagination.page - 1) * pagination.page_size


# Overview


@router.get("/status", response_model=SystemStatus, responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def get_system_status(db: AsyncSession = Depends(get_db)) -> SystemStatus:
    """Pipeline state and notices shown in the sidebar of every admin page."""
    return await AdminService(db).system_status()


@router.get("/overview", response_model=OverviewResponse, responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def get_overview(db: AsyncSession = Depends(get_db)) -> OverviewResponse:
    """Counters, stage summary and the last configuration change.

    The table of recent analyses comes from `GET /admin/analyses?since_hours=24`.
    """
    service = AdminService(db)
    flags = await SystemSettingsService(db).stage_flags()
    last = await AdminAuditService(db).latest()
    return OverviewResponse(
        status=await service.system_status(flags),
        counts=OverviewCounts(**await service.overview_counts()),
        stages=await service.stages(),
        log_lines_today=LogReader(Path(settings.log_dir)).lines_today(),
        last_change=AuditEntryResponse.model_validate(last) if last else None,
    )


@router.get(
    "/analyses",
    response_model=PaginatedResponse[AdminAnalysisItem],
    responses=ADMIN_RESPONSES,
)  # type: ignore[misc]
async def list_analyses(  # noqa: PLR0913 - filters of the analyses table
    pagination: PaginationParams = Depends(),
    q: str | None = Query(None, max_length=200, description="File name, analysis id or e-mail"),
    owner_id: uuid.UUID | None = Query(None),
    document_id: uuid.UUID | None = Query(None),
    status: list[AnalysisStatus] | None = Query(None, description="One or more statuses"),
    model: str | None = Query(None, description="AI model; `none` for analyses without AI"),
    since_hours: int | None = Query(None, ge=1, le=24 * 365, description="Created within"),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[AdminAnalysisItem]:
    """Analyses of every user, newest first, with document, owner, model and issue counts."""
    filters = AnalysisFilters(
        owner_id=owner_id,
        document_id=document_id,
        statuses=status or (),
        model=model,
        search=q,
        created_after=(datetime.now(UTC) - timedelta(hours=since_hours) if since_hours else None),
    )
    rows, total = await DocumentAnalysisRepository(db).list_with_context(
        filters, offset=_offset(pagination), limit=pagination.page_size
    )
    return PaginatedResponse(**_page([analysis_item(row) for row in rows], total, pagination))


# Global settings


@router.get("/settings", response_model=AdminSettingsResponse, responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def get_settings(db: AsyncSession = Depends(get_db)) -> AdminSettingsResponse:
    """Everything on the Global settings page in one response."""
    service = AdminService(db)
    system = SystemSettingsService(db)
    last = await AdminAuditService(db).latest()
    return AdminSettingsResponse(
        models=await service.models(),
        default_model=await system.default_model(),
        stages=await service.stages(),
        global_profiles=await service.global_profiles(),
        effective_pipeline=effective_pipeline(await system.stage_flags()),
        last_change=AuditEntryResponse.model_validate(last) if last else None,
    )


@router.get("/ai-models", response_model=list[AiModelAdminResponse], responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def list_ai_models(db: AsyncSession = Depends(get_db)) -> list[AiModelAdminResponse]:
    return await AdminService(db).models()


@router.post(
    "/ai-models/sync", response_model=list[AiModelAdminResponse], responses=ADMIN_RESPONSES
)  # type: ignore[misc]
async def sync_ai_models(db: AsyncSession = Depends(get_db)) -> list[AiModelAdminResponse]:
    """Add models listed in AZURE_OPENAI_MODELS that are not known yet (done at start-up too)."""
    await SystemSettingsService(db).sync_ai_models_from_env()
    return await AdminService(db).models()


async def _model_response(db: AsyncSession, name: str) -> AiModelAdminResponse:
    for model in await AdminService(db).models():
        if model.name == name:
            return model
    raise NotFoundError(f"AI model '{name}' not found")


@router.put(
    "/ai-models/default",
    response_model=AiModelAdminResponse,
    responses={**ADMIN_RESPONSES, 404: {"description": "Unknown model"}, 409: {}},
)  # type: ignore[misc]
async def set_default_ai_model(
    body: DefaultModelUpdate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AiModelAdminResponse:
    """Make an enabled model the default one."""
    _, previous = await SystemSettingsService(db).set_default_model(body.name)
    if previous != body.name:
        await AdminAuditService(db).record(
            admin,
            AuditAction.SET_DEFAULT,
            AuditEntityType.AI_MODEL,
            body.name,
            label=body.name,
            setting_key="config.models.default",
            old_value=previous,
            new_value=body.name,
        )
    return await _model_response(db, body.name)


@router.patch(
    "/ai-models/{name}",
    response_model=AiModelAdminResponse,
    responses={
        **ADMIN_RESPONSES,
        404: {"description": "Unknown model"},
        409: {"description": "The default model cannot be disabled (code: default_model)"},
    },
)  # type: ignore[misc]
async def update_ai_model(
    name: str,
    body: AiModelUpdate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AiModelAdminResponse:
    """Enable or disable a model. A disabled model is hidden from users and never called,
    also for analyses that were queued with it (their AI stage is marked as skipped)."""
    system = SystemSettingsService(db)
    before = next((m for m in await system.list_models() if m.name == name), None)
    await system.set_model_enabled(name, enabled=body.enabled)
    if before is not None and before.enabled != body.enabled:
        await AdminAuditService(db).record(
            admin,
            AuditAction.ENABLED if body.enabled else AuditAction.DISABLED,
            AuditEntityType.AI_MODEL,
            name,
            label=name,
            setting_key=f"config.models.{name}.enabled",
            old_value=before.enabled,
            new_value=body.enabled,
        )
        logger.info("model toggled", model=name, value=body.enabled, by=admin.email)
    return await _model_response(db, name)


@router.get("/stages", response_model=list[StageResponse], responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def list_stages(db: AsyncSession = Depends(get_db)) -> list[StageResponse]:
    return await AdminService(db).stages()


@router.patch(
    "/stages/{stage}",
    response_model=StageResponse,
    responses={
        **ADMIN_RESPONSES,
        409: {"description": "Anonymization cannot be turned off (code: stage_required)"},
        422: {"description": "Users cannot skip this stage"},
    },
)  # type: ignore[misc]
async def update_stage(
    stage: AnalysisStage,
    body: StageUpdate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> StageResponse:
    """Turn a stage on or off for everyone, or decide whether users may skip it.

    A disabled stage is marked as skipped in new analyses and in queued ones that have not
    reached it yet.
    """
    before, after = await SystemSettingsService(db).update_stage(
        stage, enabled=body.enabled, user_can_skip=body.user_can_skip
    )
    audit = AdminAuditService(db)
    if before.enabled != after.enabled:
        await audit.record(
            admin,
            AuditAction.ENABLED if after.enabled else AuditAction.DISABLED,
            AuditEntityType.ANALYSIS_STAGE,
            stage.value,
            label=stage.value,
            setting_key=f"config.stages.{stage.value}",
            old_value=before.enabled,
            new_value=after.enabled,
        )
        logger.info("stage toggled", stage=stage.value, value=after.enabled, by=admin.email)
    if before.user_can_skip != after.user_can_skip:
        await audit.record(
            admin,
            AuditAction.UPDATED,
            AuditEntityType.ANALYSIS_STAGE,
            stage.value,
            label=stage.value,
            setting_key=f"config.stages.{stage.value}.user_can_skip",
            old_value=before.user_can_skip,
            new_value=after.user_can_skip,
        )
    stages = await AdminService(db).stages()
    return next(item for item in stages if item.stage == stage)


# Users


@router.get(
    "/users", response_model=PaginatedResponse[AdminUserListItem], responses=ADMIN_RESPONSES
)  # type: ignore[misc]
async def list_users(  # noqa: PLR0913 - filters of the users table
    pagination: PaginationParams = Depends(),
    q: str | None = Query(None, max_length=200, description="Name or e-mail"),
    role: UserRole | None = Query(None),
    status: UserStatusFilter | None = Query(None),
    sort: UserSort = Query("last_active"),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[AdminUserListItem]:
    """All accounts with their numbers of documents, analyses and profiles."""
    items, total = await AdminService(db).list_users(
        offset=_offset(pagination),
        limit=pagination.page_size,
        search=q,
        role=role,
        status=status,
        sort=sort,
    )
    return PaginatedResponse(**_page(items, total, pagination))


@router.get(
    "/users/{user_id}",
    response_model=AdminUserDetail,
    responses={**ADMIN_RESPONSES, 404: {"description": "User not found"}},
)  # type: ignore[misc]
async def get_user_detail(
    user_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> AdminUserDetail:
    """A user with the counters of the user page.

    Analysis history: `GET /admin/analyses?owner_id=`; profiles:
    `GET /validation-profiles/custom?owner_id=`; documents: `GET /documents?owner_id=`.
    """
    return await AdminService(db).user_detail(user_id)


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserDetail,
    responses={**ADMIN_RESPONSES, 404: {}, 409: {"description": "Cannot change own account"}},
)  # type: ignore[misc]
async def update_user(
    user_id: uuid.UUID,
    body: AdminUserUpdate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminUserDetail:
    """Deactivate or reactivate an account, or change its role."""
    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise NotFoundError("User not found")
    if user.id == admin.id and (body.is_active is False or body.role == UserRole.USER):
        raise ConflictError(
            "You cannot deactivate your own account or remove your own admin role.",
            code="own_account",
        )
    audit = AdminAuditService(db)
    for field in ("is_active", "role"):
        value = getattr(body, field)
        old = getattr(user, field)
        if value is None or value == old:
            continue
        setattr(user, field, value)
        action = AuditAction.UPDATED
        if field == "is_active":
            action = AuditAction.ENABLED if value else AuditAction.DISABLED
        await audit.record(
            admin,
            action,
            AuditEntityType.USER,
            user.id,
            label=user.email,
            setting_key=f"user.{field}",
            old_value=str(old) if field == "role" else old,
            new_value=str(value) if field == "role" else value,
            target_user_id=user.id,
        )
    await db.flush()
    return await AdminService(db).user_detail(user_id)


# Change history


@router.get(
    "/audit", response_model=PaginatedResponse[AuditEntryResponse], responses=ADMIN_RESPONSES
)  # type: ignore[misc]
async def list_audit(
    pagination: PaginationParams = Depends(),
    entity_type: AuditEntityType | None = Query(None),
    entity_id: str | None = Query(None, max_length=255),
    user_id: uuid.UUID | None = Query(
        None, description="Changes made by this user or to this user's data"
    ),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[AuditEntryResponse]:
    """Changes made in the admin panel, newest first."""
    entries, total = await AdminAuditService(db).list_entries(
        offset=_offset(pagination),
        limit=pagination.page_size,
        entity_type=entity_type,
        entity_id=entity_id,
        user_id=user_id,
    )
    items = [AuditEntryResponse.model_validate(entry) for entry in entries]
    return PaginatedResponse(**_page(items, total, pagination))


# Logs


def _log_query(  # noqa: PLR0913 - filters of the log viewer
    level: list[str] | None = Query(None, description="debug, info, warning, error, critical"),
    source: list[str] | None = Query(None, description="Source or its prefix, e.g. tasks"),
    service: list[str] | None = Query(None, description="api, worker, beat"),
    q: str | None = Query(None, max_length=200, description="Text in the message or fields"),
    since_minutes: int | None = Query(
        None, ge=1, le=60 * 24 * 31, description="Only lines from the last N minutes"
    ),
    before: datetime | None = Query(None, description="Cursor: lines older than this time"),
) -> LogQuery:
    return LogQuery(
        levels={normalize_level(item) for item in level or []},
        sources=set(source or []),
        services=set(service or []),
        search=q,
        since=(datetime.now(UTC) - timedelta(minutes=since_minutes)) if since_minutes else None,
        before=before if before is None or before.tzinfo else before.replace(tzinfo=UTC),
    )


@router.get("/logs", response_model=LogPage, responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def read_logs(
    query: LogQuery = Depends(_log_query),
    limit: int = Query(200, ge=1, le=MAX_LOG_LINES),
) -> LogPage:
    """Application log of the API and the workers, newest first (read-only).

    E-mail addresses and document names are partially masked. Lines are kept for
    LOG_RETENTION_DAYS days.
    """
    reader = LogReader(Path(settings.log_dir))
    records, next_before = reader.read(query, limit)
    return LogPage(
        items=[
            LogEntry(
                timestamp=record.timestamp,
                level=record.level,
                source=record.source,
                service=record.service,
                message=record.message,
                fields=record.fields,
            )
            for record in records
        ],
        next_before=next_before,
        lines_today=reader.lines_today(),
    )


@router.get("/logs/sources", response_model=list[str], responses=ADMIN_RESPONSES)  # type: ignore[misc]
async def list_log_sources() -> list[str]:
    """Sources seen in the most recent lines, for the source filter."""
    return LogReader(Path(settings.log_dir)).sources()


@router.get(
    "/logs/download",
    response_class=StreamingResponse,
    responses={**ADMIN_RESPONSES, 200: {"content": {"text/plain": {}}}},
)  # type: ignore[misc]
async def download_logs(query: LogQuery = Depends(_log_query)) -> StreamingResponse:
    """The filtered log as a plain-text .log file, newest line first."""
    reader = LogReader(Path(settings.log_dir))

    def lines() -> Iterator[str]:
        for record in reader.iter_records(query):
            yield record.as_line() + "\n"

    filename = f"cerberdoc-{datetime.now(UTC):%Y%m%d-%H%M}.log"
    return StreamingResponse(
        lines(),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
