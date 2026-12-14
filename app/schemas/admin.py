"""Responses and requests of the admin panel (/api/v1/admin and the admin parts of
/validation-profiles)."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.core.ai_models import CostLevel, QualityLevel, SpeedLevel
from app.enums.admin import AnalysisStage, AuditAction, AuditEntityType
from app.enums.analysis import AnalysisStatus, ProcessingStage, UserRole
from app.schemas.common import OrmBase
from app.schemas.custom_validation_profile import PrivateProfileSummary
from app.schemas.user import UserSummary
from app.schemas.validation_profile import ValidationProfileResponse, ValidationRuleResponse

# AI models


class AiModelAdminResponse(BaseModel):
    name: str
    enabled: bool
    is_default: bool
    # Listed in AZURE_OPENAI_MODELS. A model removed from .env stays listed but cannot run
    configured: bool
    # Enabled and configured: users can pick it
    available: bool
    # Analyses whose AI analysis ran (or is to run) on this model
    usage_count: int
    recommended: bool = False
    description: str | None = None
    cost: CostLevel | None = None
    speed: SpeedLevel | None = None
    quality: QualityLevel | None = None


class AiModelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class DefaultModelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)


# Analysis stages


class StageResponse(BaseModel):
    stage: AnalysisStage
    enabled: bool
    # Whether a user may skip the stage for one analysis
    user_can_skip: bool
    # False for stages that cannot be turned off for everyone (anonymization)
    can_disable: bool
    # Whether user_can_skip applies to this stage at all
    user_skippable: bool
    last_changed_at: datetime | None = None


class StageUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    user_can_skip: bool | None = None


class PipelineStep(BaseModel):
    """One step of the pipeline as users get it now."""

    key: Literal["ocr", "anonymization", "ai_analysis", "strict_rules", "type_detection"]
    # always_on: cannot be configured (OCR); on; user_choice: on, users may skip it;
    # skipped: turned off for everyone
    status: Literal["always_on", "on", "user_choice", "skipped"]


# Global profiles


class GlobalProfileAdminResponse(ValidationProfileResponse):
    rule_count: int = 0
    active_rule_count: int = 0
    # Active rules with the error severity
    critical_rule_count: int = 0
    usage_count: int = 0
    # Last time an administrator turned the profile or one of its rules on or off
    last_changed_at: datetime | None = None


class ProfileStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
    # Turn off the profile currently enabled for the same document type
    replace: bool = False


class RuleStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
    # Also turn off dependent rules (or turn on required rules) instead of answering 409
    force: bool = False


class ProfileRef(BaseModel):
    id: uuid.UUID
    name: str


class ProfileStatusResponse(BaseModel):
    profile: GlobalProfileAdminResponse
    replaced_profile: ProfileRef | None = None


class RuleStatusResponse(BaseModel):
    profile_id: uuid.UUID
    # The rule and the dependent (or required) rules that changed with it
    changed_rules: list[ValidationRuleResponse]


# Private profiles


class ProfileBlockUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    blocked: bool


class AdminPrivateProfileSummary(PrivateProfileSummary):
    owner: UserSummary | None = None
    rule_count: int = 0
    critical_rule_count: int = 0
    usage_count: int = 0


# Change history


class AuditEntryResponse(OrmBase):
    id: uuid.UUID
    created_at: datetime
    actor_id: uuid.UUID | None
    actor_email: str
    action: AuditAction
    entity_type: AuditEntityType
    entity_id: str
    entity_label: str | None
    setting_key: str | None
    old_value: Any = None
    new_value: Any = None
    target_user_id: uuid.UUID | None
    details: dict[str, Any] | None = None


# Settings page and overview


class AdminSettingsResponse(BaseModel):
    models: list[AiModelAdminResponse]
    default_model: str | None
    stages: list[StageResponse]
    global_profiles: list[GlobalProfileAdminResponse]
    effective_pipeline: list[PipelineStep]
    last_change: AuditEntryResponse | None = None


class SystemStatus(BaseModel):
    """Shown in the sidebar of every admin page."""

    # degraded: many recent analyses failed or the AI analysis has no model to run on
    pipeline_status: Literal["operational", "degraded"]
    # Short codes of what users notice: type_detection_off, ai_analysis_off,
    # strict_rules_off, anonymization_enforced, no_ai_models
    notices: list[str]


class OverviewCounts(BaseModel):
    analyses_24h: int
    failed_24h: int
    users: int
    models_enabled: int
    models_total: int
    global_profiles_enabled: int
    global_profiles_total: int


class OverviewResponse(BaseModel):
    status: SystemStatus
    counts: OverviewCounts
    stages: list[StageResponse]
    log_lines_today: int
    last_change: AuditEntryResponse | None = None


# Analyses


class AdminAnalysisItem(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    document_filename: str
    owner: UserSummary
    requested_by_id: uuid.UUID | None
    status: AnalysisStatus
    processing_stage: ProcessingStage
    detected_document_type: str | None
    # None when the AI analysis was turned off or did not run
    ai_model: str | None
    ai_analysis_skipped: bool
    custom_profile_name: str | None
    irregularities_count: dict[str, int]
    formal_error_count: int | None
    formal_warning_count: int | None
    stages: dict[str, Any]
    error_message: str | None
    created_at: datetime
    queued_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None

    @computed_field
    def duration_seconds(self) -> float | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return round((self.finished_at - self.started_at).total_seconds(), 1)


# Users


class AdminUserListItem(BaseModel):
    id: uuid.UUID
    email: str
    name: str
    surname: str | None
    company: str | None
    role: UserRole
    is_active: bool
    is_verified: bool
    created_at: datetime
    last_login_at: datetime | None
    # Latest of the last sign-in, document upload and analysis
    last_active_at: datetime | None
    documents_count: int
    analyses_count: int
    profiles_count: int

    @computed_field
    def status(self) -> Literal["inactive", "unverified", "verified"]:
        if not self.is_active:
            return "inactive"
        return "verified" if self.is_verified else "unverified"


class AdminUserDetail(AdminUserListItem):
    failed_analyses_count: int
    # Issues of the formal validation (errors and warnings) in all reports
    formal_issues_count: int
    # Issues found by the AI analysis
    ai_issues_count: int

    @computed_field
    def irregularities_count(self) -> int:
        return self.formal_issues_count + self.ai_issues_count


class AdminUserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool | None = None
    role: UserRole | None = None


UserSort = Literal["last_active", "created", "email", "analyses"]
UserStatusFilter = Literal["verified", "unverified", "inactive"]


# Logs


class LogEntry(BaseModel):
    timestamp: datetime
    level: str
    source: str
    service: str
    message: str
    # Other fields of the record (ids, counts); e-mails and file names are masked
    fields: dict[str, Any]


class LogPage(BaseModel):
    items: list[LogEntry]
    # Pass as `before` to load older lines; None when there are none
    next_before: datetime | None
    lines_today: int
