from enum import StrEnum


class AnalysisStage(StrEnum):
    """Analysis stages an administrator can turn on and off, in pipeline order."""

    ANONYMIZATION = "anonymization"
    AI_ANALYSIS = "ai_analysis"
    STRICT_RULES = "strict_rules"
    TYPE_DETECTION = "type_detection"


# Pipeline order shown in the admin panel (OCR always runs and is not configurable)
ANALYSIS_STAGE_ORDER: tuple[AnalysisStage, ...] = (
    AnalysisStage.ANONYMIZATION,
    AnalysisStage.AI_ANALYSIS,
    AnalysisStage.STRICT_RULES,
    AnalysisStage.TYPE_DETECTION,
)

# Stages a user can skip for a single analysis (when the administrator allows it)
USER_SKIPPABLE_STAGES: frozenset[AnalysisStage] = frozenset(
    {AnalysisStage.ANONYMIZATION, AnalysisStage.AI_ANALYSIS}
)

# Stages that cannot be turned off for everyone. For these the administrator only decides
# whether a user may skip them. Remove a stage from here to allow turning it off globally.
GLOBALLY_REQUIRED_STAGES: frozenset[AnalysisStage] = frozenset()


class StageOutcome(StrEnum):
    COMPLETED = "completed"
    SKIPPED = "skipped"


class StageSkipReason(StrEnum):
    # Turned off in the admin panel for all users
    DISABLED_BY_ADMIN = "disabled_by_admin"
    # Turned off by the user in the analysis settings
    DISABLED_BY_USER = "disabled_by_user"
    # The chosen AI model was blocked by an administrator after the analysis was queued
    MODEL_DISABLED = "model_disabled"
    # Azure OpenAI is not configured
    NOT_CONFIGURED = "not_configured"
    # A custom profile was chosen, so the document type is not needed
    CUSTOM_PROFILE = "custom_profile"


class OwnerScope(StrEnum):
    """Whose data a list endpoint returns. Only administrators may ask for `all`."""

    MINE = "mine"
    ALL = "all"


class AuditEntityType(StrEnum):
    AI_MODEL = "ai_model"
    ANALYSIS_STAGE = "analysis_stage"
    GLOBAL_PROFILE = "global_profile"
    GLOBAL_RULE = "global_rule"
    USER_PROFILE = "user_profile"
    USER = "user"
    DOCUMENT = "document"
    ANALYSIS = "analysis"


class AuditAction(StrEnum):
    ENABLED = "enabled"
    DISABLED = "disabled"
    SET_DEFAULT = "set_default"
    UPDATED = "updated"
    DELETED = "deleted"
    CREATED = "created"
    BLOCKED = "blocked"
    UNBLOCKED = "unblocked"
    STARTED = "started"
    CANCELLED = "cancelled"
