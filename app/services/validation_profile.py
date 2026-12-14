"""Global validation profiles: the built-in checks for each document type.

Their contents are read-only in the admin panel; an administrator only turns profiles and
their rules on and off. At most one profile per document type is enabled at a time.
"""

import uuid
from graphlib import TopologicalSorter

from app.core.exceptions import ConflictError, NotFoundError
from app.models.validation_profile import ValidationProfile
from app.models.validation_rule import ValidationRule
from app.repositories.validation_profile import ValidationProfileRepository
from app.schemas.validation_profile import ValidationProfileCreate


def _dependencies(rule: ValidationRule) -> list[str]:
    config = rule.rule_config if isinstance(rule.rule_config, dict) else {}
    names = config.get("depends_on", [])
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []


def _dependents_of(rule: ValidationRule, rules: list[ValidationRule]) -> list[ValidationRule]:
    """Active rules that depend on `rule`, directly or through other rules."""
    found: dict[uuid.UUID, ValidationRule] = {}
    pending = [rule.name]
    while pending:
        name = pending.pop()
        for candidate in rules:
            if (
                candidate.is_active
                and candidate.id not in found
                and candidate.id != rule.id
                and name in _dependencies(candidate)
            ):
                found[candidate.id] = candidate
                pending.append(candidate.name)
    return sorted(found.values(), key=lambda item: item.order)


def _prerequisites_of(rule: ValidationRule, rules: list[ValidationRule]) -> list[ValidationRule]:
    """Inactive rules that `rule` needs, directly or through other rules."""
    by_name = {candidate.name: candidate for candidate in rules}
    graph = {candidate.name: _dependencies(candidate) for candidate in rules}
    needed: set[str] = set()
    pending = list(graph.get(rule.name, []))
    while pending:
        name = pending.pop()
        if name in needed or name not in by_name:
            continue
        needed.add(name)
        pending.extend(graph.get(name, []))
    order = list(TopologicalSorter({name: graph.get(name, []) for name in needed}).static_order())
    return [by_name[name] for name in order if name in needed and not by_name[name].is_active]


def _rule_refs(rules: list[ValidationRule]) -> list[dict[str, str]]:
    return [{"id": str(rule.id), "name": rule.name} for rule in rules]


class ValidationProfileService:
    def __init__(self, profile_repo: ValidationProfileRepository) -> None:
        self._profiles = profile_repo

    async def create_profile(self, data: ValidationProfileCreate) -> ValidationProfile:
        """Create a global profile. It starts disabled when its type already has an enabled one."""
        existing = await self._profiles.get_by_name(data.name)
        if existing:
            raise ConflictError("Validation profile with this name already exists")

        active = await self._profiles.get_active_global_for_type(data.document_type)
        profile = ValidationProfile(
            name=data.name,
            description=data.description,
            document_type=data.document_type,
            is_active=active is None,
        )
        profile.rules = [
            ValidationRule(
                name=rule.name,
                description=rule.description,
                rule_type=rule.rule_type,
                field_name=rule.field_name,
                rule_config=rule.rule_config,
                severity=rule.severity,
                is_active=True,
                order=rule.order,
            )
            for rule in data.rules
        ]

        created = await self._profiles.create(profile)
        loaded = await self._profiles.get_with_rules(created.id)
        if not loaded:
            raise NotFoundError("Validation profile not found after creation")
        return loaded

    async def list_profiles(self) -> list[ValidationProfile]:
        return await self._profiles.list_with_rules()

    async def get_profile(self, profile_id: uuid.UUID, *, lock: bool = False) -> ValidationProfile:
        profile = await self._profiles.get_global(profile_id, lock=lock)
        if profile is None:
            raise NotFoundError("Global validation profile not found")
        return profile

    async def set_profile_active(
        self, profile_id: uuid.UUID, *, active: bool, replace: bool = False
    ) -> tuple[ValidationProfile, ValidationProfile | None]:
        """Turn a global profile on or off.

        Turning one on while another profile of the same type is enabled needs `replace`,
        which turns the other one off. Returns the profile and the one it replaced.
        """
        profile = await self.get_profile(profile_id, lock=True)
        replaced = None
        if active and not profile.is_active and profile.document_type is not None:
            other = await self._profiles.get_active_global_for_type(
                profile.document_type, exclude_id=profile.id
            )
            if other is not None:
                if not replace:
                    raise ConflictError(
                        "Another profile is already enabled for this document type.",
                        code="active_profile_exists",
                        extra={"conflicting_profile": {"id": str(other.id), "name": other.name}},
                    )
                other.is_active = False
                # The unique index allows one enabled profile per type at any moment
                await self._profiles.session.flush()
                replaced = other
        profile.is_active = active
        await self._profiles.session.flush()
        return profile, replaced

    async def set_rule_active(
        self, profile_id: uuid.UUID, rule_id: uuid.UUID, *, active: bool, force: bool = False
    ) -> list[ValidationRule]:
        """Turn a rule of a global profile on or off. Returns every rule that changed.

        A rule other rules depend on is turned off only with `force`, which turns the
        dependent rules off too; a rule whose prerequisites are off is turned on only with
        `force`, which turns them on too. Without `force` the response lists them.
        """
        profile = await self.get_profile(profile_id, lock=True)
        rules = list(profile.rules)
        rule = next((item for item in rules if item.id == rule_id), None)
        if rule is None:
            raise NotFoundError("Validation rule not found")
        if rule.is_active == active:
            return []

        related = _prerequisites_of(rule, rules) if active else _dependents_of(rule, rules)
        if related and not force:
            if active:
                raise ConflictError(
                    "This rule needs rules that are turned off. Turn them on as well?",
                    code="rule_has_disabled_dependencies",
                    extra={"dependencies": _rule_refs(related)},
                )
            raise ConflictError(
                "Other rules depend on this rule. Turning it off turns them off as well.",
                code="rule_has_dependents",
                extra={"dependents": _rule_refs(related)},
            )

        changed = [rule, *related]
        for item in changed:
            item.is_active = active
        await self._profiles.session.flush()
        return changed
