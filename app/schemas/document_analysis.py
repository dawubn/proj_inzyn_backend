import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, computed_field

from app.enums.analysis import AnalysisStatus, ProcessingStage
from app.schemas.analysis_options import AnalysisOptions
from app.schemas.common import OrmBase, TimestampSchema, UUIDSchema
from app.schemas.custom_validation_profile import custom_document_type_name
from app.schemas.user import UserSummary

AI_SEVERITIES = ("critical", "high", "medium")


def ai_issue_counts(legal_analysis_result: object) -> dict[str, int]:
    """Findings of the AI analysis by severity; unknown severities are not counted."""
    stats = dict.fromkeys(AI_SEVERITIES, 0)
    if not isinstance(legal_analysis_result, dict):
        return stats
    errors = legal_analysis_result.get("errors", [])
    if not isinstance(errors, list):
        return stats
    for error in errors:
        if isinstance(error, dict):
            severity = error.get("severity", "medium")
            if severity in stats:
                stats[severity] += 1
    return stats


class DocumentAnalysisListResponse(UUIDSchema, TimestampSchema):
    """Lightweight response for listing analyses (without raw results)."""

    document_id: uuid.UUID
    owner_id: uuid.UUID
    # Set when an administrator started the analysis on the owner's document
    requested_by_id: uuid.UUID | None = None
    # Filled in lists; None when not loaded
    owner: UserSummary | None = None
    document_filename: str | None = None
    task_id: str | None
    status: AnalysisStatus
    processing_stage: ProcessingStage
    processing_step: int
    ocr_provider: str | None
    ocr_scale: float
    detected_document_type: str | None
    classification_confidence: float | None
    error_message: str | None

    # Pozycję wylicza warstwa obsługująca kolejkę, nie model ORM.
    queue_position: int | None = Field(default=None, ge=1)
    queued_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    cancelled_at: datetime | None = None

    tesseract_words: list[dict[str, Any]] | None
    legal_analysis_result: dict[str, Any] | None = None
    # Outcome of each configurable stage: {"<stage>": {"status": "completed"|"skipped",
    # "reason": "disabled_by_admin"|...}}. Skipped stages are shown as such in the timeline.
    stages: dict[str, Any] = Field(default_factory=dict)

    # Issues of the formal validation report; None while there is no report yet.
    # Filled by the list endpoints, which load them together with the analysis.
    formal_error_count: int | None = None
    formal_warning_count: int | None = None

    # Internal queue data; only the analysis options from it are returned
    pipeline_params: dict[str, Any] = Field(default_factory=dict, exclude=True)

    @computed_field
    def options(self) -> AnalysisOptions:
        return AnalysisOptions.from_pipeline_params(self.pipeline_params)

    @computed_field
    def custom_document_type_name(self) -> str | None:
        return custom_document_type_name(self.pipeline_params)

    @computed_field
    def ai_model(self) -> str | None:
        """Model that produced the result, or the one the analysis was started with."""
        result = self.legal_analysis_result
        if isinstance(result, dict) and "model" in result:
            model = result.get("model")
            return model if isinstance(model, str) else None
        return AnalysisOptions.from_pipeline_params(self.pipeline_params).ai_model

    @property
    def progress_percent(self) -> int:
        if self.status == AnalysisStatus.COMPLETED:
            return 100

        if self.status in {
            AnalysisStatus.PENDING,
            AnalysisStatus.QUEUED,
            AnalysisStatus.CANCELLED,
        }:
            return 0

        return max(0, min(int((self.processing_step / 4) * 100), 95))

    @computed_field
    def irregularities_count(self) -> dict[str, int]:
        return ai_issue_counts(self.legal_analysis_result)


class DocumentAnalysisResponse(DocumentAnalysisListResponse):
    """Full response with detailed results (for detail endpoint)."""

    ocr_raw_result: dict[str, Any] | None
    extracted_fields: dict[str, Any] | None


class TriggerAnalysisResponse(OrmBase):
    analysis_id: uuid.UUID
    task_id: str | None = None
    status: AnalysisStatus
    queue_position: int | None = Field(default=None, ge=1)
    queued_at: datetime | None = None
    message: str


class PageInfo(OrmBase):
    """Page dimensions; clients use the aspect ratio to lay out previews before they load."""

    page: int
    width: float
    height: float


class PagesManifestResponse(OrmBase):
    variants: list[Literal["original", "redacted"]]
    pages: list[PageInfo]
