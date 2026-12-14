import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user, require_admin
from app.api.dependencies.pagination import PaginationParams
from app.api.dependencies.scope import OwnerFilter, access_owner_id, owner_filter
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.enums.admin import AuditAction, AuditEntityType
from app.enums.document import DocumentType
from app.models.document import Document
from app.models.user import User
from app.repositories.document import DocumentRepository
from app.schemas.common import PaginatedResponse
from app.schemas.document import DocumentCreate, DocumentResponse, DocumentUpdate
from app.services.admin_audit import AdminAuditService
from app.services.document import DocumentService

router = APIRouter()

# Common error responses for authenticated endpoints
COMMON_RESPONSES = {
    401: {"description": "Unauthorized - missing or invalid access token"},
    403: {"description": "Forbidden - insufficient permissions (admin only)"},
    404: {"description": "Not found - document does not exist or access denied"},
}


def _document_service(db: AsyncSession = Depends(get_db)) -> DocumentService:
    return DocumentService(DocumentRepository(db))


async def _paginated(
    repo: DocumentRepository,
    owner_id: uuid.UUID | None,
    pagination: PaginationParams,
    search: str | None = None,
) -> PaginatedResponse[DocumentResponse]:
    offset = (pagination.page - 1) * pagination.page_size
    docs, total = await repo.list_documents(
        owner_id, offset=offset, limit=pagination.page_size, search=search
    )
    return PaginatedResponse(
        items=[DocumentResponse.model_validate(d) for d in docs],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        pages=-(-total // pagination.page_size),
    )


async def _audit_if_foreign(
    db: AsyncSession,
    user: User,
    doc: Document,
    action: AuditAction,
    changes: dict[str, object] | None = None,
) -> None:
    """Changes made by an administrator to another user's document go to the history."""
    if doc.owner_id == user.id:
        return
    await AdminAuditService(db).record(
        user,
        action,
        AuditEntityType.DOCUMENT,
        doc.id,
        label=doc.original_filename,
        new_value=changes,
        target_user_id=doc.owner_id,
    )


@router.get(
    "",
    response_model=PaginatedResponse[DocumentResponse],
    responses={401: COMMON_RESPONSES[401], 403: COMMON_RESPONSES[403]},
)  # type: ignore[misc]
async def list_user_documents(
    pagination: PaginationParams = Depends(),
    owners: OwnerFilter = Depends(owner_filter),
    q: str | None = Query(None, max_length=200, description="Part of the file name"),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[DocumentResponse]:
    """List documents, newest first.

    Users get their own documents. Administrators can add `scope=all` or `owner_id`;
    every item carries its owner.
    """
    return await _paginated(DocumentRepository(db), owners.owner_id, pagination, q)


@router.post("", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)  # type: ignore[misc]
async def upload_document(
    file: UploadFile = File(...),
    description: str | None = Form(default=None),
    document_type: DocumentType = Form(default=DocumentType.UNKNOWN),
    current_user: User = Depends(get_current_user),
    svc: DocumentService = Depends(_document_service),
) -> DocumentResponse:
    """Upload document (PDF, PNG, JPG/JPEG).

    Returns document metadata with ID and status.
    Supports up to 20 MB files.
    """
    content = await file.read()
    doc = await svc.upload(
        owner_id=current_user.id,
        filename=file.filename or "unnamed",
        content=content,
        content_type=file.content_type or "application/octet-stream",
        metadata=DocumentCreate(description=description, document_type=document_type),
    )
    return DocumentResponse.model_validate(doc)


@router.get(
    "/admin/all",
    response_model=PaginatedResponse[DocumentResponse],
    responses={401: COMMON_RESPONSES[401], 403: COMMON_RESPONSES[403]},
    deprecated=True,
)  # type: ignore[misc]
async def list_all_documents_admin(
    pagination: PaginationParams = Depends(),
    _admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[DocumentResponse]:
    """List all documents across all users (admin only). Use `GET /documents?scope=all`."""
    return await _paginated(DocumentRepository(db), None, pagination)


@router.get("/{document_id}", response_model=DocumentResponse, responses=COMMON_RESPONSES)  # type: ignore[misc]
async def get_document(
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """Get document details by ID; owner or admin only. The response carries the owner."""
    doc = await DocumentRepository(db).get_with_owner(document_id)
    owner_id = access_owner_id(current_user)
    if not doc or (owner_id is not None and doc.owner_id != owner_id):
        raise NotFoundError("Document not found")
    return DocumentResponse.model_validate(doc)


@router.get(
    "/{document_id}/download",
    responses={401: COMMON_RESPONSES[401], 404: COMMON_RESPONSES[404]},
)  # type: ignore[misc]
async def download_document(
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    svc: DocumentService = Depends(_document_service),
) -> FileResponse:
    """Download/view document file.

    Only document owner or admin can download.
    Returns binary file content for display or download in frontend.
    """
    doc = await svc.get_or_raise(document_id, access_owner_id(current_user))

    file_path = Path(doc.storage_path)
    if not file_path.exists():
        raise NotFoundError("Document file not found on storage")

    return FileResponse(
        path=str(file_path),
        media_type=doc.mime_type,
        filename=doc.original_filename,
    )


@router.patch("/{document_id}", response_model=DocumentResponse, responses=COMMON_RESPONSES)  # type: ignore[misc]
async def update_document(
    document_id: uuid.UUID,
    body: DocumentUpdate,
    current_user: User = Depends(get_current_user),
    svc: DocumentService = Depends(_document_service),
    db: AsyncSession = Depends(get_db),
) -> DocumentResponse:
    """Update document fields; owner or admin.

    Returns 403 when the caller neither owns the document nor is an administrator.
    """
    owner_id = access_owner_id(current_user)
    if body.document_type is not None:
        doc = await svc.update_document_type(document_id, owner_id, body.document_type)
    elif body.suggested_document_type is not None:
        doc = await svc.update_suggested_document_type(
            document_id, owner_id, body.suggested_document_type
        )
    else:
        doc = await svc.get_or_raise(document_id, owner_id)
    if "description" in body.model_fields_set:
        doc = await svc.update_description(document_id, owner_id, body.description)

    changes = body.model_dump(exclude_unset=True, mode="json")
    if changes:
        await _audit_if_foreign(db, current_user, doc, AuditAction.UPDATED, changes)
    return DocumentResponse.model_validate(doc)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT, responses=COMMON_RESPONSES)  # type: ignore[misc]
async def delete_document(
    document_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete a document by ID; owner or admin.

    Deletes document and all associated analyses.
    """
    repo = DocumentRepository(db)
    doc = await repo.get_by_id(document_id)
    owner_id = access_owner_id(current_user)
    if not doc or (owner_id is not None and doc.owner_id != owner_id):
        raise NotFoundError("Document not found")

    await _audit_if_foreign(db, current_user, doc, AuditAction.DELETED)
    await repo.delete(doc)
