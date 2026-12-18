from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TypeVar

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user, require_admin
from app.api.dependencies.scope import OwnerFilter, access_owner_id, owner_filter
from app.core.ai_models import AI_MODEL_PROFILES, TEST_DOCUMENT, TEST_ISSUES_TOTAL
from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.db.session import get_db
from app.enums.admin import AnalysisStage, AuditAction, AuditEntityType
from app.enums.analysis import TERMINAL_STATUSES, RedactionCategory, UserRole
from app.models.document import Document
from app.models.document_analysis import DocumentAnalysis
from app.models.user import User
from app.repositories.document import DocumentRepository
from app.repositories.document_analysis import (
    AnalysisFilters,
    AnalysisRow,
    DocumentAnalysisRepository,
)
from app.schemas.analysis_options import (
    ALL_REDACTION_CATEGORIES,
    AiModelOption,
    AiModelTestResult,
    AnalysisOptions,
    AnalysisOptionsResponse,
)
from app.schemas.document import DocumentCreate
from app.schemas.document_analysis import (
    DocumentAnalysisListResponse,
    DocumentAnalysisResponse,
    PageInfo,
    PagesManifestResponse,
    TriggerAnalysisResponse,
)
from app.schemas.user import UserSummary
from app.services.admin_audit import AdminAuditService
from app.services.analysis_policy import apply_admin_policy
from app.services.document import DocumentService
from app.services.document_analysis import DocumentAnalysisService
from app.services.global_notices import restriction_notices
from app.services.page_preview import PagePreviewService, PreviewSize, PreviewVariant
from app.services.system_settings import SystemSettingsService

# A list response or its subclass with the full results
ListItemT = TypeVar("ListItemT", bound=DocumentAnalysisListResponse)

router = APIRouter()

ALLOWED_CONTENT_TYPES: frozenset[str] = frozenset(
    {"application/pdf", "image/png", "image/jpeg", "image/jpg"}
)

COMMON_RESPONSES = {
    401: {"description": "Unauthorized - missing or invalid access token"},
    403: {"description": "Forbidden - insufficient permissions"},
    404: {"description": "Not found - resource does not exist or access denied"},
}

CONFLICT_RESPONSE = {
    409: {"description": "Processing state conflicts with the requested operation"},
}


def _analysis_service(db: AsyncSession = Depends(get_db)) -> DocumentAnalysisService:
    return DocumentAnalysisService(
        DocumentAnalysisRepository(db),
        DocumentRepository(db),
    )


def _document_service(db: AsyncSession = Depends(get_db)) -> DocumentService:
    return DocumentService(DocumentRepository(db))


async def _get_or_upload_document(
    document_id: uuid.UUID | None,
    file: UploadFile | None,
    current_user: User,
    doc_svc: DocumentService,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Resolve an owned document or upload a new one. Returns the document and its owner.

    Administrators may pass the document of another user; the analysis then goes to
    that user's queue and history.
    """
    if document_id is not None and file is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot provide both document_id and file.",
        )

    if document_id is not None:
        doc = await doc_svc.get_or_raise(document_id, access_owner_id(current_user))
        return document_id, doc.owner_id

    if file is not None:
        content = await file.read()
        doc = await doc_svc.upload(
            owner_id=current_user.id,
            filename=file.filename or "unnamed",
            content=content,
            content_type=file.content_type or "application/octet-stream",
            metadata=DocumentCreate(),
        )
        return doc.id, current_user.id

    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Must provide either document_id or file.",
    )


async def _trigger_response(
    analysis: DocumentAnalysis,
    svc: DocumentAnalysisService,
) -> TriggerAnalysisResponse:
    return TriggerAnalysisResponse(
        analysis_id=analysis.id,
        task_id=analysis.task_id,
        status=analysis.status,
        queue_position=await svc.get_queue_position(analysis),
        queued_at=analysis.queued_at,
        message="Waiting for analysis",
    )


def _ai_model_option(name: str) -> AiModelOption:
    profile = AI_MODEL_PROFILES.get(name)
    if profile is None:
        return AiModelOption(name=name)
    return AiModelOption(
        name=name,
        recommended=profile.recommended,
        description=profile.description,
        cost=profile.cost,
        speed=profile.speed,
        quality=profile.quality,
        test_result=AiModelTestResult(
            document=TEST_DOCUMENT,
            issues_found=profile.test_issues_found,
            issues_total=TEST_ISSUES_TOTAL,
            cost_usd=profile.test_cost_usd,
            seconds=profile.test_seconds,
        ),
    )


def _analysis_options(
    anonymize: bool = Query(True, description="Mask personal data before the document is sent on"),
    redaction_categories: list[RedactionCategory] | None = Query(
        None, description="Kinds of personal data to mask; all kinds when omitted"
    ),
    ai_analysis: bool = Query(True, description="Run the legal analysis with the AI model"),
    ai_model: str | None = Query(
        None, description="AI model for the legal analysis; the default one when omitted"
    ),
) -> AnalysisOptions:
    """Build the options of a new analysis from the request.

    The model and the stages are checked against the administrator's settings when the
    analysis is queued (apply_admin_policy).
    """
    try:
        return AnalysisOptions(
            anonymization_enabled=anonymize,
            redaction_categories=(
                list(ALL_REDACTION_CATEGORIES)
                if redaction_categories is None
                else redaction_categories
            ),
            ai_analysis_enabled=ai_analysis,
            ai_model=ai_model,
        )
    except ValueError as exc:
        raise ValidationError(
            "Select at least one data category or turn anonymization off"
        ) from exc


async def _detail_response(
    analysis: DocumentAnalysis,
    svc: DocumentAnalysisService,
) -> DocumentAnalysisResponse:
    response = DocumentAnalysisResponse.model_validate(analysis)
    response.queue_position = await svc.get_queue_position(analysis)
    return response


@router.post(
    "",
    status_code=status.HTTP_200_OK,
    deprecated=True,
    responses={
        **COMMON_RESPONSES,
        409: {"description": "Inline processing disabled; use asynchronous processing"},
    },
)  # type: ignore[misc]
async def redact_local_ocr(
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    """
    Inline processing is disabled to prevent bypassing the per-user queue.

    Use POST /redactions/local-ocr and poll GET /redactions/{analysis_id}.
    """
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            "Inline processing is disabled. Use /api/v1/redactions/local-ocr for queued processing."
        ),
    )


@router.post(  # type: ignore[misc]
    "/local-ocr",
    response_model=TriggerAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={401: COMMON_RESPONSES[401], 404: COMMON_RESPONSES[404]},
)
async def trigger_local_ocr_async(
    document_id: uuid.UUID | None = Query(None),
    file: UploadFile | None = File(None),
    current_user: User = Depends(get_current_user),
    doc_svc: DocumentService = Depends(_document_service),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
) -> TriggerAnalysisResponse:
    """Queue local OCR processing for an existing or uploaded document."""
    doc_id, owner_id = await _get_or_upload_document(
        document_id,
        file,
        current_user,
        doc_svc,
    )
    analysis = await analysis_svc.trigger_local_ocr(doc_id, owner_id)
    return await _trigger_response(analysis, analysis_svc)


@router.post(  # type: ignore[misc]
    "/full-ocr",
    response_model=TriggerAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={401: COMMON_RESPONSES[401], 404: COMMON_RESPONSES[404]},
)
async def trigger_full_ocr(
    document_id: uuid.UUID | None = Query(None),
    file: UploadFile | None = File(None),
    current_user: User = Depends(get_current_user),
    doc_svc: DocumentService = Depends(_document_service),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
) -> TriggerAnalysisResponse:
    """Queue local OCR, redaction and Azure OCR processing."""
    doc_id, owner_id = await _get_or_upload_document(
        document_id,
        file,
        current_user,
        doc_svc,
    )
    analysis = await analysis_svc.trigger_analysis_with_redaction(
        doc_id,
        owner_id,
    )
    return await _trigger_response(analysis, analysis_svc)


@router.post(  # type: ignore[misc]
    "/azure-ocr",
    response_model=TriggerAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={401: COMMON_RESPONSES[401], 404: COMMON_RESPONSES[404]},
)
async def trigger_azure_ocr(
    document_id: uuid.UUID | None = Query(None),
    file: UploadFile | None = File(None),
    current_user: User = Depends(get_current_user),
    doc_svc: DocumentService = Depends(_document_service),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
) -> TriggerAnalysisResponse:
    """Queue Azure OCR processing without local OCR or redaction."""
    doc_id, owner_id = await _get_or_upload_document(
        document_id,
        file,
        current_user,
        doc_svc,
    )
    analysis = await analysis_svc.trigger_azure_ocr(doc_id, owner_id)
    return await _trigger_response(analysis, analysis_svc)


@router.post(  # type: ignore[misc]
    "/legal-analysis",
    response_model=TriggerAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={401: COMMON_RESPONSES[401], 404: COMMON_RESPONSES[404]},
)
async def trigger_legal_analysis(  # noqa: PLR0913 - FastAPI dependencies
    document_id: uuid.UUID | None = Query(None),
    file: UploadFile | None = File(None),
    options: AnalysisOptions = Depends(_analysis_options),
    validation_profile_id: uuid.UUID | None = Query(None),
    current_user: User = Depends(get_current_user),
    doc_svc: DocumentService = Depends(_document_service),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
    db: AsyncSession = Depends(get_db),
) -> TriggerAnalysisResponse:
    """Queue local OCR, redaction, Azure OCR and legal processing.

    Without the option parameters the full pipeline runs: all kinds of personal data
    are masked and the legal analysis uses the default AI model. Stages turned off by an
    administrator are marked as skipped; skipping a stage the administrator requires or
    picking a disabled model answers 422 (codes: anonymization_required,
    ai_analysis_required, document_type_required).

    Administrators may start the analysis on another user's document (`document_id`);
    it runs in the owner's queue and may use the owner's private profile.
    """
    if validation_profile_id is not None and document_id is None:
        raise ValidationError("Upload the document before choosing a custom profile.")

    options, stages = await apply_admin_policy(db, options)
    doc_id, owner_id = await _get_or_upload_document(
        document_id,
        file,
        current_user,
        doc_svc,
    )
    analysis = await analysis_svc.trigger_legal_analysis(
        doc_id,
        owner_id,
        options,
        validation_profile_id=validation_profile_id,
        requested_by_id=current_user.id,
        stages=stages,
    )
    if owner_id != current_user.id:
        doc = await doc_svc.get_or_raise(doc_id)
        await AdminAuditService(db).record(
            current_user,
            AuditAction.STARTED,
            AuditEntityType.ANALYSIS,
            analysis.id,
            label=doc.original_filename,
            target_user_id=owner_id,
            details={"document_id": str(doc_id)},
        )
    return await _trigger_response(analysis, analysis_svc)


@router.get(
    "/options",
    response_model=AnalysisOptionsResponse,
    responses={401: COMMON_RESPONSES[401]},
)  # type: ignore[misc]
async def get_analysis_options(
    _current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AnalysisOptionsResponse:
    """Describe what can be configured when an analysis is started.

    Models disabled by an administrator are left out. The stage flags say which switches
    the settings panel shows: a stage that is off for everyone or required cannot be
    changed by the user.
    """
    system = SystemSettingsService(db)
    flags = await system.stage_flags()
    models = await system.available_models()
    ai = flags[AnalysisStage.AI_ANALYSIS]
    anonymization = flags[AnalysisStage.ANONYMIZATION]
    return AnalysisOptionsResponse(
        redaction_categories=list(ALL_REDACTION_CATEGORIES),
        ai_analysis_available=settings.ai_analysis_available and ai.enabled and bool(models),
        ai_models=[_ai_model_option(model.name) for model in models],
        default_ai_model=models[0].name if models else settings.AZURE_OPENAI_DEFAULT_MODEL,
        anonymization_enabled=anonymization.enabled,
        anonymization_can_be_disabled=anonymization.user_can_skip,
        ai_analysis_can_be_disabled=ai.user_can_skip,
        type_detection_enabled=flags[AnalysisStage.TYPE_DETECTION].enabled,
        strict_rules_enabled=flags[AnalysisStage.STRICT_RULES].enabled,
        notices=await restriction_notices(db),
    )


# TypeVar instead of `def f[T]`: the pre-commit hooks may run on Python 3.10
def _list_item(row: AnalysisRow, response_cls: type[ListItemT]) -> ListItemT:
    item = response_cls.model_validate(row.analysis)
    item.owner = UserSummary.model_validate(row.owner)
    item.document_filename = row.document_filename
    item.formal_error_count = row.formal_error_count
    item.formal_warning_count = row.formal_warning_count
    return item


@router.get(
    "",
    response_model=list[DocumentAnalysisListResponse],
    responses={401: COMMON_RESPONSES[401], 403: COMMON_RESPONSES[403]},
)  # type: ignore[misc]
async def list_redactions(  # noqa: PLR0913 - FastAPI dependencies
    response: Response,
    owners: OwnerFilter = Depends(owner_filter),
    document_id: uuid.UUID | None = Query(None, description="Only analyses of this document"),
    limit: int | None = Query(None, ge=1, le=500, description="At most this many items"),
    offset: int = Query(0, ge=0),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
    db: AsyncSession = Depends(get_db),
) -> list[DocumentAnalysisListResponse]:
    """List processing requests, newest first, with their owner and document name.

    Users get their own; administrators can add `scope=all` or `owner_id`. Without
    `limit` every item is returned; the total is in the X-Total-Count header.
    """
    rows, total = await DocumentAnalysisRepository(db).list_with_context(
        AnalysisFilters(owner_id=owners.owner_id, document_id=document_id),
        offset=offset,
        limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)

    responses: list[DocumentAnalysisListResponse] = []
    for row in rows:
        item = _list_item(row, DocumentAnalysisListResponse)
        item.queue_position = await analysis_svc.get_queue_position(row.analysis)
        responses.append(item)

    return responses


@router.get(
    "/admin/all",
    response_model=list[DocumentAnalysisResponse],
    responses={401: COMMON_RESPONSES[401], 403: COMMON_RESPONSES[403]},
    deprecated=True,
)  # type: ignore[misc]
async def list_all_redactions_admin(
    _admin: User = Depends(require_admin),
    analysis_svc: DocumentAnalysisService = Depends(_analysis_service),
    db: AsyncSession = Depends(get_db),
) -> list[DocumentAnalysisResponse]:
    """List processing requests across all users; admin only.

    Use `GET /admin/analyses` (paginated) or `GET /redactions?scope=all` instead.
    """
    rows, _ = await DocumentAnalysisRepository(db).list_with_context(
        AnalysisFilters(), offset=0, limit=None
    )
    responses: list[DocumentAnalysisResponse] = []
    for row in rows:
        item = _list_item(row, DocumentAnalysisResponse)
        item.queue_position = await analysis_svc.get_queue_position(row.analysis)
        responses.append(item)

    return responses


@router.post(
    "/{analysis_id}/cancel",
    response_model=DocumentAnalysisResponse,
    status_code=status.HTTP_200_OK,
    responses={**COMMON_RESPONSES, **CONFLICT_RESPONSE},
)  # type: ignore[misc]
async def cancel_redaction(
    analysis_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    svc: DocumentAnalysisService = Depends(_analysis_service),
) -> DocumentAnalysisResponse:
    """
    Cancel waiting processing or request cancellation of running processing.

    Running processing retains its slot until a worker confirms cancellation.
    Only the owner or an admin can cancel processing.
    """
    owner_id = None if current_user.role == UserRole.ADMIN else current_user.id

    analysis = await svc.cancel_processing(analysis_id, owner_id)
    if analysis.owner_id != current_user.id:
        await AdminAuditService(svc._analyses.session).record(
            current_user,
            AuditAction.CANCELLED,
            AuditEntityType.ANALYSIS,
            analysis.id,
            target_user_id=analysis.owner_id,
        )
    return await _detail_response(analysis, svc)


@router.get(
    "/{analysis_id}",
    response_model=DocumentAnalysisResponse,
    responses=COMMON_RESPONSES,
)  # type: ignore[misc]
async def get_redaction(
    analysis_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    svc: DocumentAnalysisService = Depends(_analysis_service),
) -> DocumentAnalysisResponse:
    """Get processing status and results; owner or admin only."""
    owner_id = None if current_user.role == UserRole.ADMIN else current_user.id

    analysis = await svc.get_or_raise(analysis_id, owner_id)
    return await _detail_response(analysis, svc)


async def _preview_service(
    analysis_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PagePreviewService:
    """Previews of an analysis the current user may access (owner or admin)."""
    svc = DocumentAnalysisService(
        DocumentAnalysisRepository(db),
        DocumentRepository(db),
    )
    owner_id = None if current_user.role == UserRole.ADMIN else current_user.id
    analysis = await svc.get_or_raise(analysis_id, owner_id)

    doc = await db.get(Document, analysis.document_id)
    if not doc:
        raise NotFoundError("Document not found")

    return PagePreviewService(
        Path(doc.storage_path),
        doc.mime_type,
        str(analysis.id),
    )


@router.get(
    "/{analysis_id}/pages",
    response_model=PagesManifestResponse,
    responses=COMMON_RESPONSES,
)  # type: ignore[misc]
async def get_pages_manifest(
    previews: PagePreviewService = Depends(_preview_service),
) -> PagesManifestResponse:
    """
    List document pages with their dimensions and the available preview variants.

    Coordinates in legal analysis error `locations` are relative (0-1) to these pages.
    """
    page_sizes = await asyncio.to_thread(previews.page_sizes)
    return PagesManifestResponse(
        variants=previews.available_variants(),
        pages=[PageInfo(page=p.page, width=p.width, height=p.height) for p in page_sizes],
    )


@router.get(
    "/{analysis_id}/pages/{page}/image",
    response_class=FileResponse,
    responses={
        **COMMON_RESPONSES,
        200: {"description": "Page preview", "content": {"image/webp": {}}},
    },
)  # type: ignore[misc]
async def get_page_image(
    page: int,
    variant: PreviewVariant = Query("redacted"),
    size: PreviewSize = Query("lg"),
    previews: PagePreviewService = Depends(_preview_service),
) -> FileResponse:
    """WebP preview of a single page (1-based); rendered on first request, then cached."""
    path = await asyncio.to_thread(previews.get_preview, variant, page, size)
    return FileResponse(
        path,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.delete(
    "/{analysis_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**COMMON_RESPONSES, **CONFLICT_RESPONSE},
)  # type: ignore[misc]
async def delete_redaction(
    analysis_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete finished processing; the document owner or an administrator."""
    repo = DocumentAnalysisRepository(db)

    analysis = await repo.get_by_id(analysis_id)
    if not analysis:
        raise NotFoundError("Analysis not found")

    doc = await db.get(Document, analysis.document_id)
    owner_id = access_owner_id(current_user)
    if not doc or (owner_id is not None and doc.owner_id != owner_id):
        raise NotFoundError("Analysis not found")

    await repo.lock_owner(analysis.owner_id)

    locked_analysis = await repo.get_by_id_for_update(analysis_id)
    if not locked_analysis:
        raise NotFoundError("Analysis not found")

    if locked_analysis.status not in TERMINAL_STATUSES:
        raise ConflictError("Cancel processing and wait for it to stop before deleting.")

    PagePreviewService(
        Path(doc.storage_path),
        doc.mime_type,
        str(locked_analysis.id),
    ).delete()

    if doc.owner_id != current_user.id:
        await AdminAuditService(db).record(
            current_user,
            AuditAction.DELETED,
            AuditEntityType.ANALYSIS,
            locked_analysis.id,
            label=doc.original_filename,
            target_user_id=doc.owner_id,
        )
    await repo.delete(locked_analysis)
