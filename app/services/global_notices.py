"""Global settings that limit what users can do, as short codes.

The admin panel shows them in its status, and every user gets them with the analysis
options, so the "!" in the header can say that something is switched off.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import exists, func, select

from app.models.validation_profile import ValidationProfile
from app.models.validation_rule import ValidationRule
from app.services.system_settings import SystemSettingsService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

MODELS_BLOCKED = "models_blocked"
PROFILES_BLOCKED = "profiles_blocked"
RULES_BLOCKED = "rules_blocked"


async def _any_model_disabled(session: AsyncSession) -> bool:
    models = await SystemSettingsService(session).list_models()
    # A model missing from AZURE_OPENAI_MODELS is a configuration matter, not a decision
    return any(model.configured and not model.enabled for model in models)


async def _any_document_type_without_profile(session: AsyncSession) -> bool:
    """A document type whose every global profile is disabled.

    Only one global profile per type can be enabled, so a disabled spare profile next to
    an enabled one does not count.
    """
    per_type = (
        select(ValidationProfile.document_type)
        .where(ValidationProfile.owner_id.is_(None))
        .group_by(ValidationProfile.document_type)
        .having(func.bool_or(ValidationProfile.is_active).is_(False))
    )
    return bool((await session.execute(select(exists(per_type)))).scalar())


async def _any_rule_disabled(session: AsyncSession) -> bool:
    """A disabled rule in an enabled global profile (rules of a disabled profile do not run)."""
    query = (
        select(ValidationRule.id)
        .join(ValidationProfile, ValidationRule.profile_id == ValidationProfile.id)
        .where(
            ValidationProfile.owner_id.is_(None),
            ValidationProfile.is_active.is_(True),
            ValidationRule.is_active.is_(False),
        )
    )
    return bool((await session.execute(select(exists(query)))).scalar())


async def restriction_notices(session: AsyncSession) -> list[str]:
    """Codes of the models, profiles and rules an administrator switched off."""
    notices: list[str] = []
    if await _any_model_disabled(session):
        notices.append(MODELS_BLOCKED)
    if await _any_document_type_without_profile(session):
        notices.append(PROFILES_BLOCKED)
    if await _any_rule_disabled(session):
        notices.append(RULES_BLOCKED)
    return notices
