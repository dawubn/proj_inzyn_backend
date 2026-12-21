"""Global profiles live in the database; the seeds must match the built-in definitions."""

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.enums.document import DocumentType
from app.services.mvp_validation_profiles import get_mvp_profile_definition

VERSIONS = Path(__file__).parents[2] / "alembic" / "versions"


def _migration(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("profile", _migration("admin_003_seed_global_profiles").PROFILES)
def test_seeded_profile_matches_the_definition(profile: dict[str, Any]) -> None:
    definition = get_mvp_profile_definition(DocumentType(profile["document_type"]))
    assert definition is not None
    assert profile["name"] == definition.name
    assert [
        (name, field_name, message, order, severity)
        for _, name, field_name, message, order, severity in profile["rules"]
    ] == [
        (rule.name, rule.field_name, rule.message, rule.order, rule.severity.value)
        for rule in definition.rules
    ]


def test_every_document_type_has_a_seeded_global_profile() -> None:
    seeded = {p["document_type"] for p in _migration("admin_003_seed_global_profiles").PROFILES}
    # Contract, lawsuit and power of attorney were seeded by 3f4a5b6c7d8e
    seeded |= {"contract", "lawsuit", "power_of_attorney"}
    assert seeded == {kind.value for kind in DocumentType if kind != DocumentType.UNKNOWN}
