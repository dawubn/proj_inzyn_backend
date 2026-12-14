"""Translate editable profile rules into the existing validation engine contract."""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.enums.document import DocumentType
from app.models.validation_profile import ValidationProfile
from app.models.validation_rule import ValidationRule
from app.repositories.validation_profile import ValidationProfileRepository
from app.schemas.custom_validation_profile import (
    RULE_SOURCE_TYPE,
    DocumentRuleDraft,
    PrivateProfileResponse,
    PrivateProfileUpdate,
    PrivateProfileWrite,
    ProfileField,
    ProfileSnapshot,
    ProfileTemplate,
    ProfileTemplateCatalog,
    RegexRuleDraft,
    RequiredRuleDraft,
    RuleDraft,
    RuleExampleResult,
    RuleTestRequest,
    TemplateRule,
    TemplateRuleDraft,
    TextRuleDraft,
)
from app.schemas.validation_profile import ValidationProfileCreate, ValidationRuleCreate
from app.services.custom_regex import InvalidCustomPatternError, compile_custom_pattern
from app.services.formal_validation import FormalDocumentExtractor, FormalExtractionResult
from app.services.mvp_validation_profiles import (
    ValidationRuleDefinition,
    get_mvp_profile_definition,
)
from app.services.validation import RuleEngineService, RuleResult

_PRESENCE_ONLY_FIELDS = {"has_signature", "has_parties_section", "has_attachments_section"}

_SYSTEM_PROFILES = {
    kind: profile
    for kind in DocumentType
    if (profile := get_mvp_profile_definition(kind)) is not None
}


def _template_key(kind: DocumentType, rule: ValidationRuleDefinition) -> str:
    return f"{kind.value}.{rule.rule_type}.{rule.field_name}"


_RULE_TEMPLATES = {
    _template_key(kind, rule): rule
    for kind, profile in _SYSTEM_PROFILES.items()
    for rule in profile.rules
}


def _supports_template(kind: DocumentType | None, rule: ValidationRuleDefinition) -> bool:
    profile = _SYSTEM_PROFILES.get(kind) if kind is not None else None
    return bool(
        profile
        and any(
            candidate.field_name == rule.field_name and candidate.rule_type == rule.rule_type
            for candidate in profile.rules
        )
    )


def _supports_format(rule: ValidationRuleDefinition) -> bool:
    return rule.rule_type == "required_field" and rule.field_name not in _PRESENCE_ONLY_FIELDS


def get_template_catalog() -> ProfileTemplateCatalog:
    return ProfileTemplateCatalog(
        generation_available=settings.ai_analysis_available,
        profiles=[
            ProfileTemplate(
                document_type=kind,
                rules=[
                    TemplateRule(
                        key=_template_key(kind, rule),
                        name=rule.name,
                        description=rule.description,
                        field_name=rule.field_name,
                        rule_type=rule.rule_type,
                        message=rule.message,
                        severity=rule.severity,
                        supports_format=_supports_format(rule),
                    )
                    for rule in profile.rules
                ],
                fields=[
                    ProfileField(
                        key=rule.field_name,
                        label=rule.name,
                        supports_regex=rule.field_name not in _PRESENCE_ONLY_FIELDS,
                    )
                    for rule in profile.rules
                ],
            )
            for kind, profile in _SYSTEM_PROFILES.items()
        ],
    )


def check_field(
    kind: DocumentType | None, key: str, *, regex: bool = False
) -> ValidationRuleDefinition:
    profile = _SYSTEM_PROFILES.get(kind) if kind is not None else None
    field = (
        next((rule for rule in profile.rules if rule.field_name == key), None) if profile else None
    )
    if not field or (regex and key in _PRESENCE_ONLY_FIELDS):
        raise ValidationError(
            "Choose a field that supports this check for the selected document type."
        )
    return field


def _validate_pattern(pattern: str) -> None:
    try:
        compile_custom_pattern(pattern)
    except InvalidCustomPatternError as exc:
        raise ValidationError(str(exc)) from exc


def validate_document_rule(draft: DocumentRuleDraft) -> None:
    for clause in (draft.assertion, draft.when):
        if clause is not None:
            for check in clause.checks:
                if check.kind == "regex":
                    _validate_pattern(check.value)


def _compile_rule(kind: DocumentType | None, draft: RuleDraft, order: int) -> ValidationRuleCreate:
    config: dict[str, object]
    if isinstance(draft, TemplateRuleDraft):
        template = _RULE_TEMPLATES.get(draft.template_key)
        if template is None:
            raise ValidationError("This built-in check is unavailable.")
        source = (
            draft.source_document_type or kind or DocumentType(draft.template_key.split(".", 1)[0])
        )
        if not _supports_template(source, template):
            raise ValidationError("This built-in check cannot use the selected source type.")
        config = {**template.config(), "template_key": draft.template_key}
        config[RULE_SOURCE_TYPE] = source.value
        field_name, rule_type = template.field_name, template.rule_type
        if draft.format_pattern is not None:
            if not _supports_format(template):
                raise ValidationError("This template does not support an additional format check.")
            _validate_pattern(draft.format_pattern)
            config["format_pattern"] = draft.format_pattern
            if draft.format_description:
                config["format_description"] = draft.format_description
    elif isinstance(draft, TextRuleDraft):
        field_name, rule_type = None, draft.kind
        config = {"phrase": draft.phrase}
    elif isinstance(draft, DocumentRuleDraft):
        validate_document_rule(draft)
        field_name, rule_type = None, draft.kind
        config = {
            "assertion": draft.assertion.model_dump(),
            "prerequisite": draft.when.model_dump() if draft.when else None,
        }
    else:
        field_name, rule_type = draft.field_name, draft.kind
        field_source = draft.source_document_type or kind
        field = check_field(field_source, field_name, regex=isinstance(draft, RegexRuleDraft))
        config = {"message": field.message}
        if isinstance(draft, RegexRuleDraft):
            _validate_pattern(draft.pattern)
            config = {
                "message": f"Pole „{field.name}” ma nieprawidłowy format.",
                "pattern": draft.pattern,
                "regex_engine": "re2",
            }
        if field_source is not None:
            config[RULE_SOURCE_TYPE] = field_source.value
    if draft.message:
        config["message"] = draft.message
        config["custom_message"] = True
    return ValidationRuleCreate(
        name=draft.name,
        description=draft.description,
        field_name=field_name,
        rule_type=rule_type,
        rule_config=config,
        severity=draft.severity,
        order=order,
    )


def _compile_profile(data: PrivateProfileWrite) -> list[ValidationRuleCreate]:
    rules = [_compile_rule(data.document_type, rule, i) for i, rule in enumerate(data.rules)]
    groups: dict[DocumentType | None, list[ValidationRuleCreate]] = {}
    for rule in rules:
        groups.setdefault(_rule_source(rule, data.document_type), []).append(rule)
    for source, group in groups.items():
        _validate_rule_group(data, source or DocumentType.UNKNOWN, group)
    return rules


def _validate_rule_group(
    data: PrivateProfileWrite, kind: DocumentType, rules: list[ValidationRuleCreate]
) -> None:
    if len({rule.name.casefold() for rule in rules}) != len(rules):
        raise ValidationError("Rule names must be unique among checks for the same document type.")
    templates = [(key, rule) for rule in rules if (key := rule.rule_config.get("template_key"))]
    if len({key for key, _ in templates}) != len(templates):
        raise ValidationError("Each template can be added once per document type.")
    names_by_template_group = {
        (key.split(".", 1)[0], _RULE_TEMPLATES[key].name): rule.name for key, rule in templates
    }
    for rule in rules:
        source = rule.rule_config.get("template_key")
        dependencies = rule.rule_config.get("depends_on")
        if source and dependencies:
            group = source.split(".", 1)[0]
            try:
                rule.rule_config["depends_on"] = [
                    names_by_template_group[group, d] for d in dependencies
                ]
            except KeyError as exc:
                raise ValidationError(
                    "Add the other rules required by the selected template."
                ) from exc
    try:
        ValidationProfileCreate(
            name=data.name,
            description=data.description,
            document_type=kind,
            rules=rules,
        )
    except ValueError as exc:
        raise ValidationError("Check the rule conditions and dependencies.") from exc


def _write_rules(data: list[ValidationRuleCreate]) -> list[ValidationRule]:
    return [ValidationRule(**rule.model_dump(), is_active=True) for rule in data]


def _rule_source(
    rule: ValidationRule | ValidationRuleCreate, legacy_type: DocumentType | None
) -> DocumentType | None:
    if rule.field_name is None:
        return None
    config = rule.rule_config
    source = config.get(RULE_SOURCE_TYPE) or config.get("applies_to") or legacy_type
    if source:
        return DocumentType(source)
    if key := config.get("template_key"):
        return DocumentType(key.split(".", 1)[0])
    return None


def _rule_draft(rule: ValidationRule, legacy_type: DocumentType | None) -> RuleDraft:
    config = rule.rule_config
    common = {
        "name": rule.name,
        "description": rule.description,
        "severity": rule.severity,
        "message": config.get("message") if config.get("custom_message") else None,
    }
    if key := config.get("template_key"):
        return TemplateRuleDraft(
            kind="template",
            template_key=key,
            source_document_type=_rule_source(rule, legacy_type),
            format_pattern=config.get("format_pattern"),
            format_description=config.get("format_description"),
            **common,
        )
    if rule.rule_type == "document_contains":
        return TextRuleDraft(kind="document_contains", phrase=config["phrase"], **common)
    field_name = cast(str, rule.field_name)
    if rule.rule_type == "regex_match":
        return RegexRuleDraft(
            kind="regex_match",
            field_name=field_name,
            pattern=config["pattern"],
            source_document_type=_rule_source(rule, legacy_type),
            **common,
        )
    if rule.rule_type == "document_rule":
        return DocumentRuleDraft(
            kind="document_rule",
            assertion=config["assertion"],
            when=config.get("prerequisite"),
            **common,
        )
    return RequiredRuleDraft(
        kind="required_field",
        field_name=field_name,
        source_document_type=_rule_source(rule, legacy_type),
        **common,
    )


def _response(profile: ValidationProfile) -> PrivateProfileResponse:
    return PrivateProfileResponse(
        id=profile.id,
        owner_id=profile.owner_id,
        name=profile.name,
        description=profile.description,
        document_type=profile.document_type,
        revision=profile.revision,
        blocked_by_admin=profile.blocked_by_admin,
        blocked_at=profile.blocked_at,
        updated_at=profile.updated_at,
        rules=[
            _rule_draft(rule, profile.document_type)
            for rule in sorted(profile.rules, key=lambda rule: rule.order)
        ],
    )


class CustomValidationProfileService:
    def __init__(self, repo: ValidationProfileRepository) -> None:
        self._repo = repo

    async def _get(
        self, profile_id: uuid.UUID, owner_id: uuid.UUID | None, *, lock: bool = False
    ) -> ValidationProfile:
        """A private profile of the owner; `owner_id=None` accepts any owner (administrators)."""
        profile = await self._repo.get_owned(profile_id, owner_id, lock=lock)
        if profile is None:
            raise NotFoundError("Validation profile not found.")
        return profile

    async def list(self, owner_id: uuid.UUID | None) -> list[ValidationProfile]:
        """Private profiles of the owner, or of every user when `owner_id` is None."""
        return await self._repo.list_owned(owner_id)

    async def get(
        self, profile_id: uuid.UUID, owner_id: uuid.UUID | None
    ) -> PrivateProfileResponse:
        return _response(await self._get(profile_id, owner_id))

    async def get_model(self, profile_id: uuid.UUID) -> ValidationProfile:
        """Any private profile, for administrators."""
        return await self._get(profile_id, None)

    async def set_blocked(self, profile_id: uuid.UUID, *, blocked: bool) -> ValidationProfile:
        """Block or unblock a private profile. Saving the profile by its owner keeps the flag."""
        profile = await self._get(profile_id, None, lock=True)
        if profile.blocked_by_admin != blocked:
            profile.blocked_by_admin = blocked
            profile.blocked_at = datetime.now(UTC) if blocked else None
            await self._repo.session.flush()
            await self._repo.session.refresh(profile, attribute_names=["updated_at"])
        return profile

    async def _flush(self, profile: ValidationProfile) -> None:
        try:
            await self._repo.session.flush()
        except IntegrityError as exc:
            await self._repo.session.rollback()
            raise ConflictError("You already have a profile with that name.") from exc
        # Timestamps are set by the database; load them for the response
        await self._repo.session.refresh(profile, attribute_names=["created_at", "updated_at"])

    async def create(
        self, data: PrivateProfileWrite, owner_id: uuid.UUID
    ) -> PrivateProfileResponse:
        profile = ValidationProfile(
            name=data.name,
            description=data.description,
            owner_id=owner_id,
            document_type=data.document_type,
            revision=1,
            rules=_write_rules(_compile_profile(data)),
        )
        self._repo.session.add(profile)
        await self._flush(profile)
        return _response(profile)

    async def update(
        self, profile_id: uuid.UUID, data: PrivateProfileUpdate, owner_id: uuid.UUID | None
    ) -> PrivateProfileResponse:
        profile = await self._get(profile_id, owner_id, lock=True)
        if profile.revision != data.revision:
            raise ConflictError("The profile was edited elsewhere. Reopen it and try again.")
        rules = _write_rules(_compile_profile(data))
        profile.name = data.name
        profile.description = data.description
        profile.document_type = data.document_type
        profile.revision += 1
        profile.rules = rules
        await self._flush(profile)
        return _response(profile)

    async def delete(self, profile_id: uuid.UUID, owner_id: uuid.UUID | None) -> ValidationProfile:
        profile = await self._get(profile_id, owner_id, lock=True)
        await self._repo.delete(profile)
        return profile

    async def snapshot(self, profile_id: uuid.UUID, owner_id: uuid.UUID | None) -> ProfileSnapshot:
        profile = await self._get(profile_id, owner_id)
        if profile.blocked_by_admin:
            raise ConflictError(
                "This profile was blocked by an administrator and cannot be used.",
                code="profile_blocked",
            )
        return ProfileSnapshot(
            profile_id=profile.id,
            name=profile.name,
            revision=profile.revision,
            document_type=profile.document_type,
            rules=[
                ValidationRuleCreate(
                    name=rule.name,
                    description=rule.description,
                    field_name=rule.field_name,
                    rule_type=rule.rule_type,
                    rule_config=rule.rule_config,
                    severity=rule.severity,
                    order=rule.order,
                )
                for rule in profile.rules
                if rule.is_active
            ],
        )


def evaluate_profile_rules(
    rules: list[ValidationRule],
    legacy_type: DocumentType | None,
    extraction: FormalExtractionResult,
    ocr_result: dict[str, Any] | None,
) -> list[RuleResult]:
    groups: dict[DocumentType | None, list[ValidationRule]] = {}
    for rule in sorted((rule for rule in rules if rule.is_active), key=lambda rule: rule.order):
        groups.setdefault(_rule_source(rule, legacy_type), []).append(rule)
    engine = RuleEngineService()
    extractor = FormalDocumentExtractor()
    results = []
    for source, group in groups.items():
        fields = extraction.fields
        if source is not None and source != extraction.validation_document_type:
            fields = extractor.extract(ocr_result, source).fields
        for rule, result in zip(group, engine.evaluate(group, fields), strict=True):
            result.source_document_type = source
            results.append((rule.order, result))
    return [result for _, result in sorted(results, key=lambda entry: entry[0])]


def evaluate_rule_examples(data: RuleTestRequest) -> list[RuleExampleResult]:
    record = ValidationRule(
        **_compile_rule(data.document_type, data.rule, 0).model_dump(), is_active=True
    )
    engine = RuleEngineService()
    results = []
    for example in data.examples:
        value = example.value
        fields: dict[str, object]
        if isinstance(data.rule, TextRuleDraft | DocumentRuleDraft):
            fields = {"document_text": value}
        else:
            fields = {
                "observations": {
                    data.rule.field_name: {
                        "state": "present" if value and value.strip() else "empty",
                        "value": value,
                    }
                }
            }
        [result] = engine.evaluate([record], fields)
        results.append(
            RuleExampleResult(
                outcome=result.outcome, reason_code=result.reason_code, expected=example.expected
            )
        )
    return results
