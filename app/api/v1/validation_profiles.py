import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user, require_admin
from app.api.rate_limit import Limit, rate_limit
from app.db.session import get_db
from app.models.user import User
from app.repositories.validation_profile import ValidationProfileRepository
from app.schemas.custom_validation_profile import (
    DocumentRuleGenerationRequest,
    DocumentRuleGenerationResponse,
    PrivateProfileResponse,
    PrivateProfileSummary,
    PrivateProfileUpdate,
    PrivateProfileWrite,
    ProfileTemplateCatalog,
    RuleExampleResult,
    RuleGenerationRequest,
    RuleGenerationResponse,
    RuleTestRequest,
)
from app.schemas.validation_profile import ValidationProfileCreate, ValidationProfileResponse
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


@router.get("/custom")  # type: ignore[misc]
async def list_custom_profiles(
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
) -> list[PrivateProfileSummary]:
    return [PrivateProfileSummary.model_validate(profile) for profile in await svc.list(user.id)]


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
    return await svc.get(profile_id, user.id)


@router.put("/custom/{profile_id}")  # type: ignore[misc]
async def update_custom_profile(
    profile_id: uuid.UUID,
    data: PrivateProfileUpdate,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
) -> PrivateProfileResponse:
    return await svc.update(profile_id, data, user.id)


@router.delete("/custom/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)  # type: ignore[misc]
async def archive_custom_profile(
    profile_id: uuid.UUID,
    user: User = Depends(get_current_user),
    svc: CustomValidationProfileService = Depends(_custom_service),
) -> Response:
    await svc.archive(profile_id, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    response_model=ValidationProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_profile(
    data: ValidationProfileCreate,
    _: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
) -> ValidationProfileResponse:
    profile = await svc.create_profile(data)
    return ValidationProfileResponse.model_validate(profile)


@router.get("", response_model=list[ValidationProfileResponse])  # type: ignore[misc]
async def list_profiles(
    _: User = Depends(require_admin),
    svc: ValidationProfileService = Depends(_validation_profile_service),
) -> list[ValidationProfileResponse]:
    profiles = await svc.list_profiles()
    return [ValidationProfileResponse.model_validate(profile) for profile in profiles]
