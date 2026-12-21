"""Admin panel: settings, global profiles, access to every user's data, users and logs."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.admin_audit_log import AdminAuditLog
from app.models.document_analysis import DocumentAnalysis
from app.models.user import User
from app.models.validation_profile import ValidationProfile
from tests.api.test_analysis_options import _login, _upload
from tests.api.test_custom_validation_profiles import _profile

ADMIN = "/api/v1/admin"
PROFILES = "/api/v1/validation-profiles"
TRIGGER = "/api/v1/redactions/legal-analysis"


@pytest.fixture(autouse=True)
def _ai_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setattr(settings, "AZURE_OPENAI_KEY", "key")
    monkeypatch.setattr(settings, "AZURE_OPENAI_DEFAULT_MODEL", "gpt-4.1")
    monkeypatch.setattr(settings, "AZURE_OPENAI_MODELS", ["gpt-4.1", "gpt-6-luna"])


async def _login_admin(client: AsyncClient, db: AsyncSession, email: str) -> uuid.UUID:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Str0ngPass!", "name": "Admin", "surname": "Panel"},
    )
    await db.execute(update(User).where(User.email == email).values(role="admin"))
    await db.flush()
    await client.post("/api/v1/auth/login", json={"email": email, "password": "Str0ngPass!"})
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    return user.id


async def _user_id(db: AsyncSession, email: str) -> uuid.UUID:
    return (await db.execute(select(User.id).where(User.email == email))).scalar_one()


def _global_profile(name: str, *, depends: bool = False) -> dict[str, Any]:
    return {
        "name": name,
        "document_type": "invoice",
        "rules": [
            {"name": "Numer", "rule_type": "required_field", "field_name": "has_invoice_number"},
            {
                "name": "Data",
                "rule_type": "required_field",
                "field_name": "has_issue_date",
                "rule_config": {"depends_on": ["Numer"]} if depends else {},
                "order": 1,
            },
        ],
    }


@pytest.mark.asyncio
async def test_admin_endpoints_need_the_admin_role(client: AsyncClient) -> None:
    await _login(client, "admin_forbidden@example.com")

    for path in ("/settings", "/overview", "/users", "/analyses", "/logs", "/audit"):
        assert (await client.get(f"{ADMIN}{path}")).status_code == 403, path
    assert (await client.get("/api/v1/documents", params={"scope": "all"})).status_code == 403
    assert (await client.get("/api/v1/redactions", params={"scope": "all"})).status_code == 403
    other = str(uuid.uuid4())
    assert (await client.get(f"{PROFILES}/custom", params={"owner_id": other})).status_code == 403


@pytest.mark.asyncio
async def test_models_can_be_disabled_but_not_the_default(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login_admin(client, db_session, "admin_models@example.com")
    synced = await client.post(f"{ADMIN}/ai-models/sync")
    assert [m["name"] for m in synced.json()] == ["gpt-4.1", "gpt-6-luna"]
    assert synced.json()[0]["is_default"] is True

    refused = await client.patch(f"{ADMIN}/ai-models/gpt-4.1", json={"enabled": False})
    assert refused.status_code == 409
    assert refused.json()["code"] == "default_model"

    disabled = await client.patch(f"{ADMIN}/ai-models/gpt-6-luna", json={"enabled": False})
    assert disabled.status_code == 200
    assert disabled.json()["available"] is False

    # Hidden from users and rejected when picked
    await _login(client, "admin_models_user@example.com")
    options = (await client.get("/api/v1/redactions/options")).json()
    assert [m["name"] for m in options["ai_models"]] == ["gpt-4.1"]
    document_id = await _upload(client)
    picked = await client.post(
        TRIGGER, params={"document_id": document_id, "ai_model": "gpt-6-luna"}
    )
    assert picked.status_code == 422

    await _login(client, "admin_models@example.com")
    assert (
        await client.put(f"{ADMIN}/ai-models/default", json={"name": "gpt-6-luna"})
    ).status_code == 409
    await client.patch(f"{ADMIN}/ai-models/gpt-6-luna", json={"enabled": True})
    default = await client.put(f"{ADMIN}/ai-models/default", json={"name": "gpt-6-luna"})
    assert default.status_code == 200
    assert default.json()["is_default"] is True
    settings_page = (await client.get(f"{ADMIN}/settings")).json()
    assert settings_page["default_model"] == "gpt-6-luna"
    assert settings_page["last_change"]["setting_key"] == "config.models.default"


@pytest.mark.asyncio
async def test_stage_flags_shape_new_analyses(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login_admin(client, db_session, "admin_stages@example.com")
    assert (await client.get(f"{ADMIN}/stages")).status_code == 200

    assert (
        await client.patch(f"{ADMIN}/stages/strict_rules", json={"user_can_skip": True})
    ).status_code == 422

    await client.patch(f"{ADMIN}/stages/anonymization", json={"user_can_skip": False})
    await client.patch(f"{ADMIN}/stages/ai_analysis", json={"enabled": False})
    await client.patch(f"{ADMIN}/stages/type_detection", json={"enabled": False})
    pipeline = (await client.get(f"{ADMIN}/settings")).json()["effective_pipeline"]
    assert [step["status"] for step in pipeline] == ["always_on", "on", "skipped", "on", "skipped"]
    status = (await client.get(f"{ADMIN}/status")).json()
    assert {"type_detection_off", "ai_analysis_off", "anonymization_enforced"} <= set(
        status["notices"]
    )

    await _login(client, "admin_stages_user@example.com")
    options = (await client.get("/api/v1/redactions/options")).json()
    assert options["anonymization_can_be_disabled"] is False
    assert options["ai_analysis_available"] is False
    assert options["type_detection_enabled"] is False

    document_id = await _upload(client)
    no_anonymization = await client.post(
        TRIGGER, params={"document_id": document_id, "anonymize": "false"}
    )
    assert no_anonymization.status_code == 422
    assert no_anonymization.json()["code"] == "anonymization_required"
    # Without type detection the user has to choose the type first
    no_type = await client.post(TRIGGER, params={"document_id": document_id})
    assert no_type.status_code == 422
    assert no_type.json()["code"] == "document_type_required"

    await client.patch(f"/api/v1/documents/{document_id}", json={"document_type": "contract"})
    started = await client.post(TRIGGER, params={"document_id": document_id})
    assert started.status_code == 202, started.text
    details = (await client.get(f"/api/v1/redactions/{started.json()['analysis_id']}")).json()
    assert details["options"]["ai_analysis_enabled"] is False
    assert details["stages"]["ai_analysis"] == {"status": "skipped", "reason": "disabled_by_admin"}
    assert details["stages"]["type_detection"]["status"] == "skipped"

    entries = (await db_session.execute(select(AdminAuditLog))).scalars().all()
    assert {entry.setting_key for entry in entries} >= {
        "config.stages.ai_analysis",
        "config.stages.type_detection",
        "config.stages.anonymization.user_can_skip",
    }


@pytest.mark.asyncio
async def test_one_enabled_global_profile_per_type_and_rule_dependencies(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login_admin(client, db_session, "admin_profiles@example.com")
    first = await client.post(PROFILES, json=_global_profile("Faktura A", depends=True))
    assert first.status_code == 201, first.text
    assert first.json()["is_active"] is True
    second = await client.post(PROFILES, json=_global_profile("Faktura B"))
    assert second.json()["is_active"] is False

    second_id = second.json()["id"]
    conflict = await client.patch(f"{PROFILES}/{second_id}/status", json={"is_active": True})
    assert conflict.status_code == 409
    assert conflict.json()["conflicting_profile"]["name"] == "Faktura A"
    replaced = await client.patch(
        f"{PROFILES}/{second_id}/status", json={"is_active": True, "replace": True}
    )
    assert replaced.status_code == 200
    assert replaced.json()["replaced_profile"]["name"] == "Faktura A"
    listing = {p["name"]: p for p in (await client.get(PROFILES)).json()}
    assert listing["Faktura A"]["is_active"] is False
    assert listing["Faktura B"]["is_active"] is True
    assert listing["Faktura A"]["rule_count"] == 2

    profile_id = first.json()["id"]
    rules = {rule["name"]: rule["id"] for rule in first.json()["rules"]}
    url = f"{PROFILES}/{profile_id}/rules/{rules['Numer']}/status"
    warned = await client.patch(url, json={"is_active": False})
    assert warned.status_code == 409
    assert warned.json()["code"] == "rule_has_dependents"
    assert [rule["name"] for rule in warned.json()["dependents"]] == ["Data"]
    cascaded = await client.patch(url, json={"is_active": False, "force": True})
    assert sorted(rule["name"] for rule in cascaded.json()["changed_rules"]) == ["Data", "Numer"]

    enable_dependent = await client.patch(
        f"{PROFILES}/{profile_id}/rules/{rules['Data']}/status", json={"is_active": True}
    )
    assert enable_dependent.status_code == 409
    assert enable_dependent.json()["code"] == "rule_has_disabled_dependencies"


@pytest.mark.asyncio
async def test_admin_sees_and_manages_other_users_data(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    await _login(client, "admin_target@example.com")
    document_id = await _upload(client)
    profile = await client.post(f"{PROFILES}/custom", json=_profile())
    profile_id = profile.json()["id"]
    target_id = await _user_id(db_session, "admin_target@example.com")

    admin_id = await _login_admin(client, db_session, "admin_manager@example.com")
    documents = await client.get("/api/v1/documents", params={"scope": "all"})
    mine_only = await client.get("/api/v1/documents")
    assert documents.json()["total"] >= 1
    assert mine_only.json()["total"] == 0
    item = next(d for d in documents.json()["items"] if d["id"] == document_id)
    assert item["owner"]["email"] == "admin_target@example.com"

    profiles = (await client.get(f"{PROFILES}/custom", params={"owner_id": str(target_id)})).json()
    assert [p["id"] for p in profiles] == [profile_id]
    assert profiles[0]["rule_count"] == 2
    assert profiles[0]["owner"]["email"] == "admin_target@example.com"

    # The analysis runs in the owner's queue and remembers who started it
    started = await client.post(
        TRIGGER, params={"document_id": document_id, "validation_profile_id": profile_id}
    )
    assert started.status_code == 202, started.text
    analysis = await db_session.get(DocumentAnalysis, uuid.UUID(started.json()["analysis_id"]))
    assert analysis is not None
    assert analysis.owner_id == target_id
    assert analysis.requested_by_id == admin_id
    listed = await client.get("/api/v1/redactions", params={"owner_id": str(target_id)})
    assert listed.headers["X-Total-Count"] == "1"
    assert listed.json()[0]["owner"]["email"] == "admin_target@example.com"
    assert listed.json()[0]["document_filename"] == "umowa.pdf"
    table = (await client.get(f"{ADMIN}/analyses", params={"q": "umowa"})).json()
    assert table["items"][0]["owner"]["id"] == str(target_id)

    blocked = await client.patch(f"{PROFILES}/custom/{profile_id}/block", json={"blocked": True})
    assert blocked.json()["blocked_by_admin"] is True
    renamed = {**_profile(), "name": "Zmienione przez admina", "revision": 1}
    assert (await client.put(f"{PROFILES}/custom/{profile_id}", json=renamed)).status_code == 200

    history = (await client.get(f"{ADMIN}/audit", params={"user_id": str(target_id)})).json()
    assert {entry["action"] for entry in history["items"]} >= {"started", "blocked", "updated"}

    # The owner keeps the profile, but cannot use it; saving it does not lift the block
    await _login(client, "admin_target@example.com")
    saved = await client.put(f"{PROFILES}/custom/{profile_id}", json={**_profile(), "revision": 2})
    assert saved.status_code == 200
    assert saved.json()["blocked_by_admin"] is True
    refused = await client.post(
        TRIGGER, params={"document_id": document_id, "validation_profile_id": profile_id}
    )
    assert refused.status_code == 409
    assert refused.json()["code"] == "profile_blocked"
    stored = await db_session.get(ValidationProfile, uuid.UUID(profile_id))
    assert stored is not None and stored.blocked_by_admin is True


@pytest.mark.asyncio
async def test_users_table_and_detail(client: AsyncClient, db_session: AsyncSession) -> None:
    await _login(client, "admin_listed@example.com")
    await _upload(client)
    admin_id = await _login_admin(client, db_session, "admin_users@example.com")

    page = (await client.get(f"{ADMIN}/users", params={"q": "admin_listed"})).json()
    assert page["total"] == 1
    row = page["items"][0]
    assert row["documents_count"] == 1
    assert row["status"] == "verified"
    assert row["last_active_at"] is not None

    detail = (await client.get(f"{ADMIN}/users/{row['id']}")).json()
    assert detail["irregularities_count"] == 0
    assert (await client.get(f"/api/v1/users/{row['id']}")).json()["email"] == row["email"]

    self_lock = await client.patch(f"{ADMIN}/users/{admin_id}", json={"is_active": False})
    assert self_lock.status_code == 409
    deactivated = await client.patch(f"{ADMIN}/users/{row['id']}", json={"is_active": False})
    assert deactivated.json()["status"] == "inactive"


@pytest.mark.asyncio
async def test_log_viewer_reads_masked_lines(
    client: AsyncClient, db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "LOG_DIR", str(tmp_path))
    now = datetime.now(UTC)
    lines = [
        {
            "timestamp": (now - timedelta(seconds=10)).isoformat(),
            "level": "info",
            "source": "tasks.legal_analysis",
            "event": "analysis queued",
            "user": "jan.kowalski@firma.pl",
            "document": "faktura_FV_118.pdf",
        },
        {
            "timestamp": now.isoformat(),
            "level": "error",
            "source": "adapters.azure_ocr",
            "event": "request timed out",
        },
    ]
    log_file = tmp_path / f"worker-{now.date().isoformat()}.log"
    log_file.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")

    await _login_admin(client, db_session, "admin_logs@example.com")
    page = (await client.get(f"{ADMIN}/logs")).json()
    assert [item["message"] for item in page["items"]] == ["request timed out", "analysis queued"]
    assert page["items"][1]["fields"] == {"user": "j***@firma.pl", "document": "fak….pdf"}
    assert page["items"][0]["service"] == "worker"

    errors = (await client.get(f"{ADMIN}/logs", params={"level": "error"})).json()
    assert len(errors["items"]) == 1
    older = (await client.get(f"{ADMIN}/logs", params={"limit": 1})).json()
    assert older["next_before"] is not None
    assert "tasks.legal_analysis" in (await client.get(f"{ADMIN}/logs/sources")).json()
    download = await client.get(f"{ADMIN}/logs/download")
    assert "jan.kowalski" not in download.text
    assert "request timed out" in download.text.splitlines()[0]
