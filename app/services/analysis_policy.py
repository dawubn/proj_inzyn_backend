"""Apply the administrator's stage and model settings to the options of a new analysis.

The flags are checked twice: here, when the analysis is started, and again by the worker
right before each stage (a change made while the analysis waits in the queue applies too).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.enums.admin import AnalysisStage, StageOutcome, StageSkipReason
from app.enums.document import DocumentType
from app.services.system_settings import StageFlags, SystemSettingsService

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.schemas.analysis_options import AnalysisOptions

PENDING = "pending"


def stage_entry(status: str, reason: StageSkipReason | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"status": status}
    if reason is not None:
        entry["reason"] = str(reason)
    return entry


def skipped(reason: StageSkipReason) -> dict[str, Any]:
    return stage_entry(StageOutcome.SKIPPED, reason)


def completed() -> dict[str, Any]:
    return stage_entry(StageOutcome.COMPLETED)


async def _apply_ai_policy(
    system: SystemSettingsService, ai: StageFlags, options: AnalysisOptions
) -> tuple[AnalysisOptions, dict[str, Any]]:
    if not ai.enabled:
        options = options.model_copy(update={"ai_analysis_enabled": False, "ai_model": None})
        stage = skipped(StageSkipReason.DISABLED_BY_ADMIN)
    elif not options.ai_analysis_enabled:
        if ai.user_can_skip:
            stage = skipped(StageSkipReason.DISABLED_BY_USER)
        elif not settings.ai_analysis_available:
            stage = skipped(StageSkipReason.NOT_CONFIGURED)
        else:
            raise ValidationError(
                "The AI analysis is required by the administrator and cannot be turned off.",
                code="ai_analysis_required",
            )
    elif settings.ai_analysis_available:
        # Stored resolved, so the analysis keeps its model when the default changes
        model = await system.resolve_model(options.ai_model)
        options = options.model_copy(update={"ai_model": model})
        stage = stage_entry(PENDING)
    else:
        # Without Azure OpenAI the analysis runs without AI; a wrong model is still an error
        requested = options.ai_model
        if requested is not None and requested not in {
            available.name for available in await system.available_models()
        }:
            raise ValidationError(f"AI model '{requested}' is not available")
        options = options.model_copy(update={"ai_model": requested or await system.default_model()})
        stage = skipped(StageSkipReason.NOT_CONFIGURED)

    return options, stage


async def apply_admin_policy(
    session: AsyncSession, options: AnalysisOptions
) -> tuple[AnalysisOptions, dict[str, Any]]:
    """Return the options adjusted to the settings and the initial state of each stage.

    Raises ValidationError when the user skips a stage they are not allowed to skip or
    picks a model that is disabled.
    """
    system = SystemSettingsService(session)
    flags = await system.stage_flags()
    stages: dict[str, Any] = {}

    anonymization = flags[AnalysisStage.ANONYMIZATION]
    if not anonymization.enabled:
        options = options.model_copy(
            update={"anonymization_enabled": False, "redaction_categories": []}
        )
        stages[AnalysisStage.ANONYMIZATION] = skipped(StageSkipReason.DISABLED_BY_ADMIN)
    elif not options.anonymization_enabled:
        if not anonymization.user_can_skip:
            raise ValidationError(
                "Anonymization is required by the administrator and cannot be turned off.",
                code="anonymization_required",
            )
        stages[AnalysisStage.ANONYMIZATION] = skipped(StageSkipReason.DISABLED_BY_USER)
    else:
        stages[AnalysisStage.ANONYMIZATION] = stage_entry(PENDING)

    options, stages[AnalysisStage.AI_ANALYSIS] = await _apply_ai_policy(
        system, flags[AnalysisStage.AI_ANALYSIS], options
    )

    for stage in (AnalysisStage.STRICT_RULES, AnalysisStage.TYPE_DETECTION):
        stages[stage] = (
            stage_entry(PENDING)
            if flags[stage].enabled
            else skipped(StageSkipReason.DISABLED_BY_ADMIN)
        )
    return options, {str(key): value for key, value in stages.items()}


def require_document_type(
    flags: dict[AnalysisStage, StageFlags],
    document_type: DocumentType | str | None,
    *,
    custom_profile: bool,
) -> None:
    """Without auto-detection the formal validation needs a document type chosen by the user."""
    if custom_profile:
        return
    if flags[AnalysisStage.TYPE_DETECTION].enabled or not flags[AnalysisStage.STRICT_RULES].enabled:
        return
    if document_type in (None, DocumentType.UNKNOWN, DocumentType.UNKNOWN.value):
        raise ValidationError(
            "Automatic document type detection is turned off. "
            "Choose the document type before starting the analysis.",
            code="document_type_required",
        )
