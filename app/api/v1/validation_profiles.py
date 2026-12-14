import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user, require_admin
from app.api.dependencies.scope import OwnerFilter, access_owner_id, owner_filter
from app.api.rate_limit import Limit, rate_limit
from app.db.session import get_db
from app.enums.admin import AuditAction, AuditEntityType
from app.models.user import User
from app.models.validation_profile import ValidationProfile
from app.repositories.validation_profile import ValidationProfileRepository
from app.schemas.admin import (
    AdminPrivateProfileSummary,
    GlobalProfileAdminResponse,
    ProfileBlockUpdate,
    ProfileRef,
    ProfileStatusResponse,
    ProfileStatusUpdate,
    RuleStatusResponse,
    RuleStatusUpdate,
)
from app.schemas.custom_validation_profile import (
    DocumentRuleGenerationRequest,
    DocumentRuleGenerationResponse,
    PrivateProfileResponse,
    PrivateProfileUpdate,
    PrivateProfileWrite,
    ProfileTemplateCatalog,
    RuleExampleResult,
    RuleGenerationRequest,
    RuleGenerationResponse,
    RuleTestRequest,
)
from app.schemas.validation_profile import ValidationProfileCreate, ValidationRuleResponse
from app.services.admin import AdminService
from app.services.admin_audit import AdminAuditService
from app.services.custom_validation_profile import (
    CustomValidationProfileService,
    evaluate_rule_examples,
    get_template_catalog,
)
from app.services.validation_profile import ValidationProfileService
from app.services.validation_rule_generation import generate_document_rule, generate_rule

router = APIRouter()


def _validation_profile_service(db: AsyncSession = Depends(get_db)) -> ValidationProfileService:
    return ValidationProfileService(ValidationProfileRepository(db))


def _custom_service(db: AsyncSession = Depends(get_db)) -> CustomValidationProfileService:
    return CustomValidationProfileService(ValidationProfileRepository(db))


@router.get("/templates")  # type: ignore[misc]
async def list_templates(_: User = Depends(get_current_user)) -> ProfileTemplateCatalog:
    return get_template_catalog()


async def _audit_private(
    db: AsyncSession,
    user: User,
    profile: ValidationProfile,
    action: AuditAction,
    **values: object,
) -> None:
    """Changes made by an administrator to another user's profile go to the history."""
    if profile.owner_id == user.id:
        return
    await AdminAuditService(db).record(
        user,
        action,
        AuditEntityType.USER_PROFILE,
        profile.id,
        label=profile.name,
        target_user_id=profile.owner_id,
        **values,  # type: ignore[arg-type]
    )


@router.get("/custom")  # type: ignore[misc]
async def list_custom_profiles(
    owners: OwnerFilter = Depends(owner_filter),
    svc: CustomValidationProfileService = Depends(_custom_service),
    db: AsyncSession = Depends(get_db),
) -> list[AdminPrivateProfileSummary]:
    """Private profiles with their rule and usage counts.

    Users get their own; administrators can add `scope=all` or `owner_id`.
    """
    return await AdminService(db).private_profiles(await svc.list(owners.owner_id))


@router.post("/custom", status_code=status.HTTP_201_CREATED)  # type: ignore[misc]
async def create_custom_profile(
    data: PrivateProfileWrite,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
) -> PrivateProfileResponse:
    return await svc.create(data, user.id)


@router.get("/custom/{profile_id}")  # type: ignore[misc]
async def get_custom_profile(
    profile_id: uuid.UUID,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
) -> PrivateProfileResponse:
    """A private profile; the owner or an administrator."""
    return await svc.get(profile_id, access_owner_id(user))


@router.put("/custom/{profile_id}")  # type: ignore[misc]
async def update_custom_profile(
    profile_id: uuid.UUID,
    data: PrivateProfileUpdate,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
    db: AsyncSession = Depends(get_db),
) -> PrivateProfileResponse:
    """Save a private profile; the owner or an administrator (logged in the history).

    The administrator's block stays as it is.
    """
    response = await svc.update(profile_id, data, access_owner_id(user))
    profile = await svc.get_model(profile_id)
    await _audit_private(
        db, user, profile, AuditAction.UPDATED, details={"revision": response.revision}
    )
    return response


@router.delete("/custom/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)  # type: ignore[misc]
async def delete_custom_profile(
    profile_id: uuid.UUID,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Delete a private profile; the owner or an administrator (logged in the history)."""
    profile = await svc.delete(profile_id, access_owner_id(user))
    await _audit_private(db, user, profile, AuditAction.DELETED)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch(
    "/custom/{profile_id}/block",
    responses={403: {"description": "Admin only"}, 404: {"description": "Profile not found"}},
)  # type: ignore[misc]
async def block_custom_profile(
    profile_id: uuid.UUID,
    body: ProfileBlockUpdate,
    admin: User = Depends(require_admin),
    svc: CustomValidationProfileService = Depends(_custom_service),
    db: AsyncSession = Depends(get_db),
) -> AdminPrivateProfileSummary:
    """Block or unblock a user's profile (admin only).

    A blocked profile stays visible to its owner but cannot start an analysis
    (409, code: profile_blocked). Saving the profile by its owner keeps the block.
    """
    profile = await svc.get_model(profile_id)
    was_blocked = profile.blocked_by_admin
    profile = await svc.set_blocked(profile_id, blocked=body.blocked)
    if was_blocked != body.blocked:
        await AdminAuditService(db).record(
            admin,
            AuditAction.BLOCKED if body.blocked else AuditAction.UNBLOCKED,
            AuditEntityType.USER_PROFILE,
            profile.id,
            label=profile.name,
            setting_key="profile.blocked_by_admin",
            old_value=was_blocked,
            new_value=body.blocked,
            target_user_id=profile.owner_id,
        )
    [item] = await AdminService(db).private_profiles([profile])
    return item


@router.post("/rules/test")  # type: ignore[misc]
def test_custom_rule(
    data: RuleTestRequest, _: User = Depends(get_current_user)
) -> list[RuleExampleResult]:
    return evaluate_rule_examples(data)


@router.post(  # type: ignore[misc]
    "/rules/generate",
    dependencies=[
        Depends(rate_limit(Limit("validation_rule_generation", requests=10, seconds=60)))
    ],
)
async def generate_custom_rule(
    data: RuleGenerationRequest, _: User = Depends(get_current_user)
) -> RuleGenerationResponse:
    return await generate_rule(data)


@router.post(  # type: ignore[misc]
    "/rules/generate-document",
    dependencies=[
        Depends(rate_limit(Limit("validation_rule_generation", requests=10, seconds=60)))
    ],
)
async def draft_document_rule(
    data: DocumentRuleGenerationRequest, _: User = Depends(get_current_user)
) -> DocumentRuleGenerationResponse:
    return await generate_document_rule(data)


@router.post(  # type: ignore[misc]
    "",
    response_model=GlobalProfileAdminResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_profile(
    data: ValidationProfileCreate,
    admin: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
    db: AsyncSession = Depends(get_db),
) -> GlobalProfileAdminResponse:
    """Create a global profile (admin only).

    When its document type already has an enabled profile, the new one starts disabled;
    switch to it with `PATCH /{profile_id}/status` and `replace: true`.
    """
    profile = await svc.create_profile(data)
    await AdminAuditService(db).record(
        admin,
        AuditAction.CREATED,
        AuditEntityType.GLOBAL_PROFILE,
        profile.id,
        label=profile.name,
        new_value={"is_active": profile.is_active, "document_type": profile.document_type},
    )
    [response] = await AdminService(db).global_profiles([profile])
    return response


@router.get("", response_model=list[GlobalProfileAdminResponse])  # type: ignore[misc]
async def list_profiles(
    _: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
    db: AsyncSession = Depends(get_db),
) -> list[GlobalProfileAdminResponse]:
    """Global profiles with their rules, rule and usage counts (admin only)."""
    return await AdminService(db).global_profiles(await svc.list_profiles())


@router.get(
    "/{profile_id}",
    response_model=GlobalProfileAdminResponse,
    responses={403: {"description": "Admin only"}, 404: {"description": "Not found"}},
)  # type: ignore[misc]
async def get_global_profile(
    profile_id: uuid.UUID,
    _: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
    db: AsyncSession = Depends(get_db),
) -> GlobalProfileAdminResponse:
    """Preview of a global profile and its rules (read-only)."""
    [response] = await AdminService(db).global_profiles([await svc.get_profile(profile_id)])
    return response


@router.patch(
    "/{profile_id}/status",
    response_model=ProfileStatusResponse,
    responses={
        403: {"description": "Admin only"},
        404: {"description": "Not found"},
        409: {
            "description": (
                "Another profile is enabled for this document type "
                "(code: active_profile_exists, conflicting_profile)"
            )
        },
    },
)  # type: ignore[misc]
async def set_global_profile_status(
    profile_id: uuid.UUID,
    body: ProfileStatusUpdate,
    admin: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
    db: AsyncSession = Depends(get_db),
) -> ProfileStatusResponse:
    """Enable or disable a global profile (admin only). Its contents stay unchanged.

    A document type without an enabled profile gets no formal validation; its reports
    say that no active profile exists.
    """
    before = (await svc.get_profile(profile_id)).is_active
    profile, replaced = await svc.set_profile_active(
        profile_id, active=body.is_active, replace=body.replace
    )
    audit = AdminAuditService(db)
    if before != profile.is_active:
        await audit.record(
            admin,
            AuditAction.ENABLED if profile.is_active else AuditAction.DISABLED,
            AuditEntityType.GLOBAL_PROFILE,
            profile.id,
            label=profile.name,
            setting_key=f"config.profiles.{profile.document_type}.{profile.id}",
            old_value=before,
            new_value=profile.is_active,
        )
    if replaced is not None:
        await audit.record(
            admin,
            AuditAction.DISABLED,
            AuditEntityType.GLOBAL_PROFILE,
            replaced.id,
            label=replaced.name,
            setting_key=f"config.profiles.{replaced.document_type}.{replaced.id}",
            old_value=True,
            new_value=False,
            details={"replaced_by": str(profile.id)},
        )
    [response] = await AdminService(db).global_profiles([await svc.get_profile(profile_id)])
    return ProfileStatusResponse(
        profile=response,
        replaced_profile=ProfileRef(id=replaced.id, name=replaced.name) if replaced else None,
    )


@router.patch(
    "/{profile_id}/rules/{rule_id}/status",
    response_model=RuleStatusResponse,
    responses={
        403: {"description": "Admin only"},
        404: {"description": "Not found"},
        409: {
            "description": (
                "Other rules depend on this one (code: rule_has_dependents, dependents) or it "
                "needs disabled rules (code: rule_has_disabled_dependencies, dependencies); "
                "repeat with force: true to change them together"
            )
        },
    },
)  # type: ignore[misc]
async def set_global_rule_status(  # noqa: PLR0913 - FastAPI dependencies
    profile_id: uuid.UUID,
    rule_id: uuid.UUID,
    body: RuleStatusUpdate,
    admin: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
    db: AsyncSession = Depends(get_db),
) -> RuleStatusResponse:
    """Enable or disable one rule of a global profile (admin only)."""
    changed = await svc.set_rule_active(
        profile_id, rule_id, active=body.is_active, force=body.force
    )
    profile = await svc.get_profile(profile_id)
    audit = AdminAuditService(db)
    for rule in changed:
        await audit.record(
            admin,
            AuditAction.ENABLED if rule.is_active else AuditAction.DISABLED,
            AuditEntityType.GLOBAL_RULE,
            rule.id,
            label=f"{profile.name} / {rule.name}",
            setting_key=f"config.profiles.{profile.id}.rules.{rule.id}",
            old_value=not rule.is_active,
            new_value=rule.is_active,
            details={"profile_id": str(profile.id), "cascade": rule.id != rule_id},
        )
    if changed:
        # The profile's "last changed" time covers changes of its rules
        await audit.record(
            admin,
            AuditAction.UPDATED,
            AuditEntityType.GLOBAL_PROFILE,
            profile.id,
            label=profile.name,
            details={"rules_changed": [str(rule.id) for rule in changed]},
        )
    return RuleStatusResponse(
        profile_id=profile_id,
        changed_rules=[ValidationRuleResponse.model_validate(rule) for rule in changed],
    )
