"""Settings an administrator changes at runtime: AI models and analysis stages."""

from __future__ import annotations

from sqlalchemy import Boolean, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.enums.admin import AnalysisStage
from app.models.base import BaseModel


class AiModelSetting(BaseModel):
    """An Azure OpenAI deployment and whether users may pick it.

    Rows are added from AZURE_OPENAI_MODELS when the API starts. Existing rows keep
    their flags, so an administrator's decision survives restarts and .env changes.
    """

    __tablename__ = "ai_models"
    __table_args__ = (
        # One default model at a time
        Index(
            "uq_ai_models_default", "is_default", unique=True, postgresql_where=text("is_default")
        ),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    def __repr__(self) -> str:
        return f"<AiModelSetting name={self.name} enabled={self.enabled} default={self.is_default}>"


class AnalysisStageSetting(BaseModel):
    """Whether a stage of the analysis runs, for all users."""

    __tablename__ = "analysis_stage_settings"

    stage: Mapped[AnalysisStage] = mapped_column(
        String(50), nullable=False, unique=True, index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Whether a user may skip the stage for a single analysis (anonymization, AI analysis)
    user_can_skip: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    def __repr__(self) -> str:
        return f"<AnalysisStageSetting stage={self.stage} enabled={self.enabled}>"
