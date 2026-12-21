"""AI models and analysis stages that an administrator can turn on and off.

The API reads them through `SystemSettingsService` (async). Celery workers read them
with the `*_sync` functions right before a stage runs, so a change made in the admin
panel also applies to analyses that are already queued.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import select

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.enums.admin import GLOBALLY_REQUIRED_STAGES, USER_SKIPPABLE_STAGES, AnalysisStage
from app.models.system_settings import AiModelSetting, AnalysisStageSetting

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session

logger = structlog.get_logger("admin.config")


@dataclass(frozen=True)
class StageFlags:
    enabled: bool
    user_can_skip: bool


# Used when a stage has no row yet; equal to the behaviour before the admin panel
DEFAULT_STAGE_FLAGS: dict[AnalysisStage, StageFlags] = {
    AnalysisStage.ANONYMIZATION: StageFlags(enabled=True, user_can_skip=True),
    AnalysisStage.AI_ANALYSIS: StageFlags(enabled=True, user_can_skip=True),
    AnalysisStage.STRICT_RULES: StageFlags(enabled=True, user_can_skip=False),
    AnalysisStage.TYPE_DETECTION: StageFlags(enabled=True, user_can_skip=False),
}


def _stage_flags(rows: list[AnalysisStageSetting]) -> dict[AnalysisStage, StageFlags]:
    flags = dict(DEFAULT_STAGE_FLAGS)
    for row in rows:
        try:
            stage = AnalysisStage(row.stage)
        except ValueError:
            continue
        flags[stage] = StageFlags(
            enabled=bool(row.enabled) or stage in GLOBALLY_REQUIRED_STAGES,
            user_can_skip=bool(row.user_can_skip) and stage in USER_SKIPPABLE_STAGES,
        )
    return flags


def load_stage_flags_sync(session: Session) -> dict[AnalysisStage, StageFlags]:
    """Current stage flags for a Celery worker."""
    rows = session.execute(select(AnalysisStageSetting)).scalars().all()
    return _stage_flags([row for row in rows if isinstance(row, AnalysisStageSetting)])


def is_model_blocked_sync(session: Session, name: str) -> bool:
    """True when an administrator disabled the model. Models without a row are not blocked."""
    enabled = session.execute(
        select(AiModelSetting.enabled).where(AiModelSetting.name == name)
    ).scalar_one_or_none()
    return enabled is False


@dataclass(frozen=True)
class AiModelState:
    name: str
    enabled: bool
    is_default: bool
    # Listed in AZURE_OPENAI_MODELS; a model removed from .env keeps its row but cannot run
    configured: bool

    @property
    def available(self) -> bool:
        return self.enabled and self.configured


class SystemSettingsService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # AI models

    async def sync_ai_models_from_env(self) -> list[str]:
        """Add models from AZURE_OPENAI_MODELS that have no row yet. Flags are not changed."""
        rows = await self._model_rows()
        known = {row.name for row in rows}
        added = []
        for name in settings.ai_models:
            if name not in known:
                row = AiModelSetting(name=name, enabled=True, is_default=False)
                self._session.add(row)
                rows.append(row)
                added.append(name)
        if not any(row.is_default for row in rows):
            default = next(
                (row for row in rows if row.name == settings.AZURE_OPENAI_DEFAULT_MODEL), None
            ) or next((row for row in rows if row.enabled), None)
            if default is not None:
                default.is_default = True
                default.enabled = True
        await self._session.flush()
        if added:
            logger.info("AI models added from configuration", models=added)
        return added

    async def _model_rows(self) -> list[AiModelSetting]:
        result = await self._session.execute(select(AiModelSetting).order_by(AiModelSetting.name))
        return list(result.scalars().all())

    async def list_models(self) -> list[AiModelState]:
        """Every known model: the ones from .env first, in their order, then the others."""
        rows = {row.name: row for row in await self._model_rows()}
        order = [*settings.ai_models, *sorted(set(rows) - set(settings.ai_models))]
        states = []
        for name in order:
            row = rows.get(name)
            states.append(
                AiModelState(
                    name=name,
                    # Before the first sync every configured model counts as enabled
                    enabled=row.enabled if row else True,
                    is_default=(
                        row.is_default
                        if row
                        else not rows and name == settings.AZURE_OPENAI_DEFAULT_MODEL
                    ),
                    configured=name in settings.ai_models,
                )
            )
        return states

    async def available_models(self) -> list[AiModelState]:
        """Models users can pick, the default one first."""
        models = [model for model in await self.list_models() if model.available]
        return sorted(models, key=lambda model: not model.is_default)

    async def default_model(self) -> str | None:
        """The model used when a user does not pick one; None when every model is disabled."""
        available = await self.available_models()
        return available[0].name if available else None

    async def resolve_model(self, requested: str | None) -> str:
        """Model for a new analysis, rejecting ones that are unknown or disabled."""
        if requested is None:
            default = await self.default_model()
            if default is None:
                raise ValidationError(
                    "No AI model is available. Turn the AI analysis off or ask an administrator."
                )
            return default
        if requested not in {model.name for model in await self.available_models()}:
            raise ValidationError(f"AI model '{requested}' is not available")
        return requested

    async def _get_model_row(self, name: str) -> AiModelSetting:
        result = await self._session.execute(
            select(AiModelSetting).where(AiModelSetting.name == name).with_for_update()
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"AI model '{name}' not found")
        return row

    async def set_model_enabled(self, name: str, *, enabled: bool) -> AiModelSetting:
        row = await self._get_model_row(name)
        if not enabled and row.is_default:
            raise ConflictError(
                "The default model cannot be disabled. Set another default first.",
                code="default_model",
            )
        if enabled and name not in settings.ai_models:
            raise ConflictError(
                f"Model '{name}' is not listed in AZURE_OPENAI_MODELS and cannot be enabled.",
                code="model_not_configured",
            )
        row.enabled = enabled
        await self._session.flush()
        return row

    async def set_default_model(self, name: str) -> tuple[AiModelSetting, str | None]:
        """Make the model the default one. Returns it and the name of the previous default."""
        row = await self._get_model_row(name)
        if not row.enabled or name not in settings.ai_models:
            raise ConflictError(
                "Only an enabled model from AZURE_OPENAI_MODELS can be the default one.",
                code="model_not_available",
            )
        previous = None
        for other in await self._model_rows():
            if other.is_default and other.name != name:
                previous = other.name
                other.is_default = False
        # Clear the old default first, so the two rows never break the unique default
        await self._session.flush()
        row.is_default = True
        await self._session.flush()
        return row, previous

    # Analysis stages

    async def stage_flags(self) -> dict[AnalysisStage, StageFlags]:
        result = await self._session.execute(select(AnalysisStageSetting))
        return _stage_flags(list(result.scalars().all()))

    async def update_stage(
        self,
        stage: AnalysisStage,
        *,
        enabled: bool | None = None,
        user_can_skip: bool | None = None,
    ) -> tuple[StageFlags, StageFlags]:
        """Change the flags of a stage. Returns the flags before and after the change."""
        if enabled is False and stage in GLOBALLY_REQUIRED_STAGES:
            raise ConflictError(
                "This stage cannot be turned off for everyone. "
                "Decide only whether users may skip it.",
                code="stage_required",
            )
        if user_can_skip is not None and stage not in USER_SKIPPABLE_STAGES:
            raise ValidationError("Users cannot skip this stage.")

        result = await self._session.execute(
            select(AnalysisStageSetting)
            .where(AnalysisStageSetting.stage == stage)
            .with_for_update()
        )
        row = result.scalar_one_or_none()
        before = DEFAULT_STAGE_FLAGS[stage] if row is None else _stage_flags([row])[stage]
        if row is None:
            row = AnalysisStageSetting(
                stage=stage, enabled=before.enabled, user_can_skip=before.user_can_skip
            )
            self._session.add(row)
        if enabled is not None:
            row.enabled = enabled
        if user_can_skip is not None:
            row.user_can_skip = user_can_skip
        await self._session.flush()
        return before, _stage_flags([row])[stage]
