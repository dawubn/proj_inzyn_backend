"""Global settings shown to every user, and the issue counts of the analyses list."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.enums.analysis import AnalysisStatus, ReportStatus
from app.models.analysis_report import AnalysisReport
from app.models.document_analysis import DocumentAnalysis
from tests.api.test_admin import ADMIN, PROFILES, TRIGGER, _global_profile, _login_admin
from tests.api.test_analysis_options import _login, _upload

OPTIONS = "/api/v1/redactions/options"
RESTRICTIONS = {"models_blocked", "profiles_blocked", "rules_blocked"}


@pytest.fixture(autouse=True)
def _ai_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setattr(settings, "AZURE_OPENAI_KEY", "key")
    monkeypatch.setattr(settings, "AZURE_OPENAI_DEFAULT_MODEL", "gpt-4.1")
    monkeypatch.setattr(settings, "AZURE_OPENAI_MODELS", ["gpt-4.1", "gpt-6-luna"])


async def _notices(client: AsyncClient) -> set[str]:
    return set((await client.get(f"{ADMIN}/status")).json()["notices"]) & RESTRICTIONS


@pytest.mark.asyncio
async def test_notices_follow_the_global_settings(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login_admin(client, db_session, "notices_admin@example.com")
    await client.post(f"{ADMIN}/ai-models/sync")
    first = (await client.post(PROFILES, json=_global_profile("Notices A"))).json()
    # A disabled spare profile of a type that has an enabled one is not a restriction
    spare = await client.post(PROFILES, json=_global_profile("Notices B"))
    assert spare.json()["is_active"] is False
    assert await _notices(client) == set()

    await client.patch(f"{ADMIN}/ai-models/gpt-6-luna", json={"enabled": False})
    rule = next(item for item in first["rules"] if item["name"] == "Data")
    turned_off = await client.patch(
        f"{PROFILES}/{first['id']}/rules/{rule['id']}/status", json={"is_active": False}
    )
    assert turned_off.status_code == 200, turned_off.text
    assert await _notices(client) == {"models_blocked", "rules_blocked"}

    # With its profile off the rule does not run, so only the profile is reported
    await client.patch(f"{PROFILES}/{first['id']}/status", json={"is_active": False})
    assert await _notices(client) == {"models_blocked", "profiles_blocked"}

    await _login(client, "notices_user@example.com")
    options = (await client.get(OPTIONS)).json()
    assert set(options["notices"]) == {"models_blocked", "profiles_blocked"}
    assert options["anonymization_enabled"] is True


@pytest.mark.asyncio
async def test_analyses_list_has_formal_errors_and_warnings(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login(client, "formal_counts@example.com")
    document_id = await _upload(client)
    started = await client.post(TRIGGER, params={"document_id": document_id})
    assert started.status_code == 202, started.text

    analysis_id = uuid.UUID(started.json()["analysis_id"])
    listed = (await client.get("/api/v1/redactions")).json()
    assert listed[0]["formal_error_count"] is None
    assert listed[0]["formal_warning_count"] is None

    analysis = await db_session.get(DocumentAnalysis, analysis_id)
    assert analysis is not None
    analysis.status = AnalysisStatus.COMPLETED
    db_session.add(
        AnalysisReport(
            analysis_id=analysis_id,
            status=ReportStatus.COMPLETED,
            errors=[{}, {}],
            warnings=[{}, {}, {}],
            infos=[],
            error_count=2,
            warning_count=3,
        )
    )
    await db_session.flush()

    item = (await client.get("/api/v1/redactions")).json()[0]
    assert item["formal_error_count"] == 2
    assert item["formal_warning_count"] == 3
