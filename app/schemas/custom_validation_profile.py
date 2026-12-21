import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.enums.analysis import ValidationSeverity
from app.enums.document import DocumentType
from app.schemas.validation_profile import ValidationRuleCreate

PROFILE_SNAPSHOT_PARAM = "validation_profile"
RULE_SOURCE_TYPE = "source_document_type"


def custom_document_type_name(pipeline_params: dict[str, Any] | None) -> str | None:
    snapshot = (pipeline_params or {}).get(PROFILE_SNAPSHOT_PARAM)
    name = snapshot.get("name") if isinstance(snapshot, dict) else None
    return name if isinstance(name, str) else None


class DraftRule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(None, max_length=1000)
    severity: ValidationSeverity = ValidationSeverity.ERROR
    message: str | None = Field(None, max_length=500)


class FieldRuleDraft(DraftRule):
    source_document_type: DocumentType | None = None


class TemplateRuleDraft(FieldRuleDraft):
    kind: Literal["template"]
    template_key: str = Field(min_length=1, max_length=150)
    source_document_type: DocumentType | None = Field(
        None, validation_alias=AliasChoices("source_document_type", "applies_to")
    )
    format_pattern: str | None = Field(None, min_length=1, max_length=256)
    format_description: str | None = Field(None, max_length=1000)


class TextRuleDraft(DraftRule):
    kind: Literal["document_contains"]
    phrase: str = Field(min_length=1, max_length=256)


# Azure's structured output schema omits size constraints. DocumentRuleDraft enforces them.
RedactedDataType = Literal["date", "person", "email", "phone", "address", "identifier", "signature"]


class CheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["phrase", "regex"]
    value: str
    present: bool
    line_label: str | None = None
    redacted_data_type: RedactedDataType | None = None


class DocumentCheck(CheckSpec):
    value: str = Field(min_length=1, max_length=256)
    line_label: str | None = Field(None, max_length=120)


class ClauseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["all", "any"]
    checks: list[CheckSpec]


class DocumentClause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["all", "any"]
    checks: list[DocumentCheck] = Field(min_length=1, max_length=6)


class DocumentRuleDraft(DraftRule):
    kind: Literal["document_rule"]
    assertion: DocumentClause
    when: DocumentClause | None = None


class RequiredRuleDraft(FieldRuleDraft):
    kind: Literal["required_field"]
    field_name: str = Field(min_length=1, max_length=100)


class RegexRuleDraft(FieldRuleDraft):
    kind: Literal["regex_match"]
    field_name: str = Field(min_length=1, max_length=100)
    pattern: str = Field(min_length=1, max_length=256)


RuleDraft = Annotated[
    TemplateRuleDraft | RequiredRuleDraft | RegexRuleDraft | TextRuleDraft | DocumentRuleDraft,
    Field(discriminator="kind"),
]


class PrivateProfileWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(None, max_length=1000)
    document_type: DocumentType | None = None
    rules: list[RuleDraft] = Field(min_length=1, max_length=40)


class PrivateProfileUpdate(PrivateProfileWrite):
    revision: int = Field(ge=1)


class PrivateProfileSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID | None = None
    name: str
    description: str | None
    document_type: DocumentType | None
    revision: int
    # Blocked by an administrator: visible to the owner, but cannot start an analysis
    blocked_by_admin: bool = False
    blocked_at: datetime | None = None
    updated_at: datetime | None = None


class PrivateProfileResponse(PrivateProfileSummary):
    rules: list[RuleDraft]


class TemplateRule(BaseModel):
    key: str
    name: str
    description: str | None
    field_name: str
    rule_type: str
    severity: ValidationSeverity
    message: str
    supports_format: bool


class ProfileField(BaseModel):
    key: str
    label: str
    supports_regex: bool


class ProfileTemplate(BaseModel):
    document_type: DocumentType
    rules: list[TemplateRule]
    fields: list[ProfileField]


class ProfileTemplateCatalog(BaseModel):
    profiles: list[ProfileTemplate]
    generation_available: bool


class RuleExample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str | None = Field(max_length=4096)
    expected: Literal["pass", "fail", "not_applicable"] | None = None


class RuleTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: DocumentType | None = None
    rule: Annotated[RegexRuleDraft | TextRuleDraft | DocumentRuleDraft, Field(discriminator="kind")]
    examples: list[RuleExample] = Field(min_length=1, max_length=6)


class RuleExampleResult(BaseModel):
    outcome: str
    reason_code: str
    expected: str | None


class RuleGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_type: DocumentType
    field_name: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=3, max_length=1200)
    examples: list[RuleExample] = Field(default_factory=list, max_length=6)


class GeneratedPattern(BaseModel):
    pattern: str | None
    explanation: str


class RuleGenerationResponse(GeneratedPattern):
    examples: list[RuleExampleResult]


class DocumentRuleGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_type: DocumentType | None = None
    description: str = Field(min_length=3, max_length=1000)
    examples: list[RuleExample] = Field(default_factory=list, max_length=6)


class DocumentRuleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    message: str
    assertion: ClauseSpec


class GeneratedDocumentRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule: DocumentRuleSpec | None
    explanation: str


class DocumentRuleGenerationResponse(BaseModel):
    rule: DocumentRuleDraft | None
    explanation: str
    examples: list[RuleExampleResult]


class ProfileSnapshot(BaseModel):
    profile_id: uuid.UUID
    name: str
    revision: int
    document_type: DocumentType | None
    rules: list[ValidationRuleCreate]
