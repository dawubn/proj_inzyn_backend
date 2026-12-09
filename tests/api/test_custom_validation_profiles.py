import json
import uuid
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from httpx import AsyncClient, MockTransport, Request, Response
from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.enums.document import DocumentType
from app.models.document import Document
from app.models.document_analysis import DocumentAnalysis
from app.models.validation_profile import ValidationProfile
from app.models.validation_rule import ValidationRule
from app.schemas.custom_validation_profile import PROFILE_SNAPSHOT_PARAM
from app.services import validation_rule_generation
from app.services.validation import RuleEngineService
from app.tasks.analysis import _validate_and_save_report
from tests.api.test_analysis_options import _login
from tests.services.test_formal_validation_v2 import azure

ROOT = "/api/v1/validation-profiles"
REGEX = {
    "kind": "regex_match",
    "name": "Format numeru",
    "severity": "warning",
    "message": "Nieprawidłowy format numeru.",
    "field_name": "has_invoice_number",
    "pattern": "FV/[0-9]{4}/[0-9]{4}",
}
TEMPLATE = {
    "kind": "template",
    "template_key": "invoice.required_field.has_invoice_number",
    "name": "Numer faktury",
}


def _profile() -> dict[str, Any]:
    return {"name": "Faktury firmy", "document_type": "invoice", "rules": [TEMPLATE, REGEX]}


@pytest.mark.asyncio
async def test_deleting_a_private_profile_removes_its_rules_and_frees_its_name(
    client: AsyncClient, db_session: AsyncSession
):
    assert (await client.get(f"{ROOT}/custom")).status_code == 401
    await _login(client, "profiles_owner@example.com")
    saved = await client.post(f"{ROOT}/custom", json=_profile())
    assert saved.status_code == 201, saved.text
    profile_id = saved.json()["id"]
    assert (await client.get(f"{ROOT}/custom")).json()[0]["id"] == profile_id
    assert (await client.get(f"{ROOT}/custom/{profile_id}")).json()["rules"][0][
        "kind"
    ] == "template"
    await _login(client, "profiles_other@example.com")
    assert (await client.get(f"{ROOT}/custom")).json() == []
    assert (await client.get(f"{ROOT}/custom/{profile_id}")).status_code == 404
    assert (
        await client.put(f"{ROOT}/custom/{profile_id}", json={**_profile(), "revision": 1})
    ).status_code == 404
    assert (await client.delete(f"{ROOT}/custom/{profile_id}")).status_code == 404
    assert (await client.post(f"{ROOT}/custom", json=_profile())).status_code == 201

    await _login(client, "profiles_owner@example.com")
    assert (await client.delete(f"{ROOT}/custom/{profile_id}")).status_code == 204
    assert (await client.get(f"{ROOT}/custom")).json() == []
    deleted_id = uuid.UUID(profile_id)
    assert await db_session.get(ValidationProfile, deleted_id) is None
    remaining = await db_session.scalars(
        select(ValidationRule.id).where(ValidationRule.profile_id == deleted_id)
    )
    assert remaining.all() == []
    recreated = await client.post(f"{ROOT}/custom", json=_profile())
    assert recreated.status_code == 201, recreated.text
    assert recreated.json()["id"] != profile_id

    await _login(client, "profiles_other@example.com")
    assert (await client.post(f"{ROOT}/custom", json=_profile())).status_code == 409


@pytest.mark.asyncio
async def test_a_previously_archived_profile_does_not_reserve_its_name(
    client: AsyncClient, db_session: AsyncSession
):
    await _login(client, "profiles_archived@example.com")
    saved = await client.post(f"{ROOT}/custom", json=_profile())
    assert saved.status_code == 201, saved.text
    profile = await db_session.get(ValidationProfile, uuid.UUID(saved.json()["id"]))
    assert profile is not None
    profile.is_active = False
    await db_session.flush()

    recreated = await client.post(f"{ROOT}/custom", json=_profile())
    assert recreated.status_code == 201, recreated.text
    assert [item["id"] for item in (await client.get(f"{ROOT}/custom")).json()] == [
        recreated.json()["id"]
    ]


@pytest.mark.asyncio
async def test_template_and_regex_constraints_are_enforced_on_save(client: AsyncClient):
    await _login(client, "profiles_validation@example.com")
    catalog = (await client.get(f"{ROOT}/templates")).json()
    assert len(catalog["profiles"]) == 7
    assert (
        await client.post(f"{ROOT}/custom", json={**_profile(), "document_type": "contract"})
    ).status_code == 422
    bad = {**REGEX, "pattern": "["}
    assert (
        await client.post(f"{ROOT}/custom", json={**_profile(), "rules": [bad]})
    ).status_code == 422
    unrelated_field = {**REGEX, "field_name": "has_court_section"}
    assert (
        await client.post(f"{ROOT}/custom", json={**_profile(), "rules": [unrelated_field]})
    ).status_code == 422


@pytest.mark.asyncio
async def test_generation_and_manual_test_return_deterministic_results(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    await _login(client, "profiles_examples@example.com")
    examples = [
        {"value": "FV/2026/0042", "expected": "pass"},
        {"value": "ABC/42", "expected": "fail"},
    ]
    payload = {"document_type": "invoice", "examples": examples}
    test = await client.post(f"{ROOT}/rules/test", json={**payload, "rule": REGEX})
    assert test.status_code == 200
    assert [item["outcome"] for item in test.json()] == ["pass", "fail"]

    def azure_reply(request: Request) -> Response:
        assert request.url.path == "/openai/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "validation-test-deployment"
        assert body["response_format"]["type"] == "json_schema"
        assert json.loads(body["messages"][1]["content"])["field"] == "Numer faktury"
        return Response(
            200,
            json={
                "id": "draft-pattern",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"pattern": REGEX["pattern"], "explanation": "Proponowany format."}
                            ),
                        },
                    }
                ],
            },
        )

    def azure_client(**kwargs):
        return AsyncOpenAI(http_client=AsyncClient(transport=MockTransport(azure_reply)), **kwargs)

    monkeypatch.setattr(validation_rule_generation, "AsyncOpenAI", azure_client)
    monkeypatch.setattr(settings, "AZURE_OPENAI_KEY", "local-test")
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://azure.example.com")
    monkeypatch.setattr(
        settings,
        "AZURE_OPENAI_DEFAULT_MODEL",
        "validation-test-deployment",
    )
    monkeypatch.setattr(settings, "AZURE_OPENAI_RULE_GENERATION_MODEL", None)
    generated = await client.post(
        f"{ROOT}/rules/generate",
        json={
            **payload,
            "field_name": "has_invoice_number",
            "description": "Format FV/RRRR/NNNN.",
        },
    )
    assert generated.status_code == 200
    assert generated.json()["examples"] == test.json()


@pytest.mark.asyncio
async def test_queued_analysis_uses_profile_snapshot_after_edit_and_delete(
    client: AsyncClient, db_session: AsyncSession
):
    await _login(client, "profiles_snapshots@example.com")
    created = await client.post(f"{ROOT}/custom", json=_profile())
    assert created.status_code == 201, created.text
    profile_id = created.json()["id"]
    direct_upload = await client.post(
        "/api/v1/redactions/legal-analysis",
        params={"validation_profile_id": profile_id},
        files={"file": ("test.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert direct_upload.status_code == 422

    async def queue(kind: str):
        doc = await client.post(
            "/api/v1/documents",
            data={"document_type": kind},
            files={"file": ("test.pdf", b"%PDF-1.4 test", "application/pdf")},
        )
        assert doc.status_code == 201, doc.text
        return await client.post(
            "/api/v1/redactions/legal-analysis",
            params={"document_id": doc.json()["id"], "validation_profile_id": profile_id},
        )

    response = await queue("contract")
    assert response.status_code == 202, response.text
    analysis_id = uuid.UUID(response.json()["analysis_id"])
    analysis = await db_session.get(DocumentAnalysis, analysis_id)
    assert analysis is not None

    update = {**_profile(), "name": "Druga wersja", "revision": 1, "rules": [TEMPLATE]}
    assert (await client.put(f"{ROOT}/custom/{profile_id}", json=update)).json()["revision"] == 2
    assert (await client.put(f"{ROOT}/custom/{profile_id}", json=update)).status_code == 409
    assert (await client.delete(f"{ROOT}/custom/{profile_id}")).status_code == 204

    snapshot = analysis.pipeline_params[PROFILE_SNAPSHOT_PARAM]
    assert snapshot["revision"] == 1
    # An analysis already queued by the old editor only has the profile type.
    for rule in snapshot["rules"]:
        rule["rule_config"].pop("source_document_type", None)
    analysis.ocr_raw_result = azure("FAKTURA VAT\nNumer faktury: XX/2026/0042\nData: 25.11.2026")
    with patch("app.tasks.analysis._upsert_report") as save:
        _validate_and_save_report(
            MagicMock(),
            analysis,
            Document(document_type=DocumentType.CONTRACT),
            DocumentType.INVOICE,
            0.99,
        )
    summary = save.call_args.args[-1]
    assert summary["custom_profile_id"] == profile_id
    assert summary["profile_name"] == "Faktury firmy"
    assert summary["custom_profile_revision"] == 1
    assert [(r["outcome"], r["reason_code"]) for r in summary["rule_results"]] == [
        ("pass", "VALUE_FOUND"),
        ("fail", "PATTERN_MISMATCH"),
    ]
    assert summary["rule_results"][1]["message"] == REGEX["message"]


@pytest.mark.asyncio
async def test_document_phrase_and_template_format_round_trip(
    client: AsyncClient, db_session: AsyncSession
):
    await _login(client, "profiles_text_condition@example.com")
    text_rule = {
        "kind": "document_contains",
        "name": "Nazwa firmy",
        "phrase": "KarbiPol Sp. z o.o.",
        "message": "W dokumencie brakuje nazwy KarbiPol.",
    }
    format_rule = {
        **TEMPLATE,
        "format_pattern": REGEX["pattern"],
        "format_description": "Format FV/RRRR/NNNN.",
    }
    response = await client.post(
        f"{ROOT}/custom", json={**_profile(), "rules": [text_rule, format_rule]}
    )
    assert response.status_code == 201, response.text
    saved = response.json()
    reopened = (await client.get(f"{ROOT}/custom/{saved['id']}")).json()["rules"]
    assert reopened[0]["phrase"] == text_rule["phrase"]
    assert reopened[1]["format_pattern"] == format_rule["format_pattern"]
    assert reopened[1]["format_description"] == format_rule["format_description"]

    samples = await client.post(
        f"{ROOT}/rules/test",
        json={
            "document_type": "invoice",
            "rule": text_rule,
            "examples": [
                {"value": "KARBIPOL\nSp. z o.o.", "expected": "pass"},
                {"value": "AntyKarbiPol Sp. z o.o.", "expected": "fail"},
                {"value": "KarbiPol Sp! z o!o!", "expected": "fail"},
            ],
        },
    )
    assert samples.status_code == 200, samples.text
    assert [item["outcome"] for item in samples.json()] == ["pass", "fail", "fail"]

    doc = await client.post(
        "/api/v1/documents",
        data={"document_type": "invoice"},
        files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    queued = await client.post(
        "/api/v1/redactions/legal-analysis",
        params={"document_id": doc.json()["id"], "validation_profile_id": saved["id"]},
    )
    assert queued.status_code == 202, queued.text
    analysis = await db_session.get(DocumentAnalysis, uuid.UUID(queued.json()["analysis_id"]))
    assert analysis is not None
    analysis.ocr_raw_result = azure(
        "FAKTURA VAT\nNumer faktury: XX/2026/0042\nSprzedawca: KarbiPol Sp. z o.o."
    )
    with patch("app.tasks.analysis._upsert_report") as save:
        _validate_and_save_report(
            MagicMock(),
            analysis,
            Document(document_type=DocumentType.INVOICE),
            DocumentType.INVOICE,
            0.99,
        )
    results = save.call_args.args[-1]["rule_results"]
    assert [(r["outcome"], r["reason_code"]) for r in results] == [
        ("pass", "DOCUMENT_PHRASE_FOUND"),
        ("fail", "PATTERN_MISMATCH"),
    ]
    assert "format" in results[1]["message"]


def test_additional_condition_preserves_missing_and_masked_field_outcomes():
    rule = ValidationRule(
        name="Numer faktury",
        rule_type="required_field",
        field_name="has_invoice_number",
        rule_config={"message": "Brakuje numeru.", "format_pattern": REGEX["pattern"]},
        severity="error",
        order=0,
        is_active=True,
    )
    engine = RuleEngineService()
    for state, value, outcome in (
        ("missing", None, "fail"),
        ("masked", None, "unknown"),
        ("present", "FV/2026/0042", "pass"),
    ):
        [result] = engine.evaluate(
            [rule], {"observations": {rule.field_name: {"state": state, "value": value}}}
        )
        assert result.outcome == outcome
    text_rule = ValidationRule(
        name="Nazwa firmy",
        rule_type="document_contains",
        rule_config={"phrase": "KarbiPol"},
        order=0,
        is_active=True,
    )
    [result] = engine.evaluate(
        [text_rule], {"document_text": "Sprzedawca: [UKRYTO]", "redaction_labels": ["person"]}
    )
    assert (result.outcome, result.reason_code) == ("unknown", "DOCUMENT_PHRASE_UNVERIFIED")


@pytest.mark.asyncio
async def test_generate_save_and_run_a_complete_document_rule(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
):
    await _login(client, "profiles_generated_document@example.com")
    spec: dict[str, Any] = {
        "name": "Numer opłaconej faktury",
        "message": "Faktura musi mieć numer i nie może być szkicem.",
        "assertion": {
            "mode": "all",
            "checks": [
                {
                    "kind": "regex",
                    "value": r"\bFV/[0-9]{4}/[0-9]{4}\b",
                    "present": True,
                    "line_label": "Numer",
                    "redacted_data_type": "identifier",
                },
                {"kind": "phrase", "value": "Szkic", "present": False},
            ],
        },
    }

    def azure_reply(request: Request) -> Response:
        body = json.loads(request.content)
        assert body["model"] == "rule-generation-deployment"
        assert body["response_format"]["type"] == "json_schema"
        schema = body["response_format"]["json_schema"]["schema"]
        assert "maxLength" not in json.dumps(schema)
        assert "maxItems" not in json.dumps(schema)
        assert '"when"' not in json.dumps(schema)
        assert json.loads(body["messages"][1]["content"])["document_type"] is None
        return Response(
            200,
            json={
                "id": "rule-draft",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(
                                {"rule": spec, "explanation": "Sprawdza numer i status."}
                            ),
                        },
                    }
                ],
            },
        )

    def azure_client(**kwargs):
        return AsyncOpenAI(http_client=AsyncClient(transport=MockTransport(azure_reply)), **kwargs)

    monkeypatch.setattr(validation_rule_generation, "AsyncOpenAI", azure_client)
    monkeypatch.setattr(settings, "AZURE_OPENAI_KEY", "local-test")
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://azure.example.com")
    monkeypatch.setattr(
        settings,
        "AZURE_OPENAI_RULE_GENERATION_MODEL",
        "rule-generation-deployment",
    )
    generated = await client.post(
        f"{ROOT}/rules/generate-document",
        json={
            "description": "Wymagaj numeru FV/RRRR/NNNN i zabroń frazy Szkic.",
            "examples": [
                {"value": "Invoice\nNumer: FV/2026/0042", "expected": "pass"},
                {"value": "Faktura\nNumer: FV/2026/0042\nSzkic", "expected": "fail"},
            ],
        },
    )
    assert generated.status_code == 200, generated.text
    draft = generated.json()["rule"]
    assert draft["when"] is None
    assert draft["assertion"]["checks"][0] == spec["assertion"]["checks"][0]
    assert [r["outcome"] for r in generated.json()["examples"]] == ["pass", "fail"]
    legacy = {
        **draft,
        "when": {
            "mode": "all",
            "checks": [{"kind": "phrase", "value": "Faktura", "present": True}],
        },
    }
    tested = await client.post(
        f"{ROOT}/rules/test",
        json={"rule": legacy, "examples": [{"value": "Umowa", "expected": "not_applicable"}]},
    )
    assert tested.status_code == 200
    assert tested.json()[0]["outcome"] == "not_applicable"
    saved = await client.post(f"{ROOT}/custom", json={**_profile(), "rules": [draft]})
    assert saved.status_code == 201, saved.text
    profile_id = saved.json()["id"]
    assert (await client.get(f"{ROOT}/custom/{profile_id}")).json()["rules"] == [draft]

    doc = await client.post(
        "/api/v1/documents",
        data={"document_type": "invoice"},
        files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert doc.status_code == 201, doc.text
    queued = await client.post(
        "/api/v1/redactions/legal-analysis",
        params={"document_id": doc.json()["id"], "validation_profile_id": profile_id},
    )
    assert queued.status_code == 202, queued.text
    analysis = await db_session.get(DocumentAnalysis, uuid.UUID(queued.json()["analysis_id"]))
    assert analysis is not None
    analysis.ocr_raw_result = azure(
        "Faktura VAT\nNumer faktury: FV/2026/0042\nDokument jest kopią roboczą: Szkic"
    )
    with patch("app.tasks.analysis._upsert_report") as save:
        _validate_and_save_report(
            MagicMock(),
            analysis,
            Document(document_type=DocumentType.INVOICE),
            DocumentType.INVOICE,
            0.99,
        )
    [result] = save.call_args.args[-1]["rule_results"]
    assert (result["outcome"], result["reason_code"]) == ("fail", "DOCUMENT_RULE_FAILED")
    assert result["message"] == spec["message"]

    spec["assertion"]["checks"][0]["value"] = "["
    invalid = await client.post(
        f"{ROOT}/rules/generate-document",
        json={"description": "Sprawdź numer i status"},
    )
    assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_universal_profile_can_run_with_auto_or_a_selected_type(
    client: AsyncClient, db_session: AsyncSession
):
    await _login(client, "profiles_any_type@example.com")
    rule = {"kind": "document_contains", "name": "Nazwa", "phrase": "KarPol"}
    typed_profile = await client.post(f"{ROOT}/custom", json={**_profile(), "rules": [rule]})
    assert typed_profile.status_code == 201
    assert (
        await client.put(
            f"{ROOT}/custom/{typed_profile.json()['id']}",
            json={"name": "Dowolny dokument", "revision": 1, "rules": [rule]},
        )
    ).json()["document_type"] is None
    saved = await client.post(f"{ROOT}/custom", json={"name": "Uniwersalny", "rules": [rule]})
    assert saved.status_code == 201, saved.text
    profile_id = saved.json()["id"]
    assert saved.json()["document_type"] is None
    rejected = await client.post(f"{ROOT}/custom", json={"name": "Uniwersalny", "rules": [REGEX]})
    assert rejected.status_code == 422

    for kind in (DocumentType.UNKNOWN, DocumentType.INVOICE):
        doc = await client.post(
            "/api/v1/documents",
            data={"document_type": kind.value},
            files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
        )
        assert doc.status_code == 201, doc.text
        queued = await client.post(
            "/api/v1/redactions/legal-analysis",
            params={"document_id": doc.json()["id"], "validation_profile_id": profile_id},
        )
        assert queued.status_code == 202, queued.text
        analysis = await db_session.get(DocumentAnalysis, uuid.UUID(queued.json()["analysis_id"]))
        assert analysis is not None
        assert analysis.pipeline_params[PROFILE_SNAPSHOT_PARAM]["document_type"] is None
        analysis.ocr_raw_result = azure(
            "KarPol\nPotwierdzenie odbioru zestawu do pracowni. Materiały dostarczono rano."
        )
        with patch("app.tasks.analysis._upsert_report") as save:
            _validate_and_save_report(
                MagicMock(), analysis, Document(document_type=kind), DocumentType.UNKNOWN, 0.0
            )
        summary = save.call_args.args[-1]
        assert summary["effective_document_type"] == kind.value
        assert summary["validation_profile_available"]
        assert summary["rule_results"][0]["outcome"] == "pass"


@pytest.mark.asyncio
async def test_custom_document_type_runs_all_imported_checks_on_one_document(
    client: AsyncClient, db_session: AsyncSession
):
    await _login(client, "profiles_scoped_templates@example.com")
    general = {"kind": "document_contains", "name": "Nazwa", "phrase": "KarPol"}
    templates = [
        {**TEMPLATE, "source_document_type": "invoice"},
        {
            "kind": "template",
            "template_key": "lawsuit.required_field.has_claim_section",
            "name": "Żądanie pozwu",
        },
        {
            "kind": "template",
            "template_key": "contract.required_field.has_date",
            "name": "Data dokumentu",
        },
        {
            "kind": "template",
            "template_key": "lawsuit.required_field.has_date",
            "name": "Data dokumentu",
        },
    ]
    profile = {"name": "Pakiet KarPol", "rules": [general, *templates]}
    invalid_template = {**TEMPLATE, "source_document_type": "contract"}
    assert (
        await client.post(f"{ROOT}/custom", json={**profile, "rules": [invalid_template]})
    ).status_code == 422
    saved = await client.post(f"{ROOT}/custom", json=profile)
    assert saved.status_code == 201, saved.text
    profile_id = saved.json()["id"]
    reread = (await client.get(f"{ROOT}/custom/{profile_id}")).json()
    assert [rule["source_document_type"] for rule in reread["rules"][1:]] == [
        "invoice",
        "lawsuit",
        "contract",
        "lawsuit",
    ]

    doc = await client.post(
        "/api/v1/documents",
        files={"file": ("sample.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert doc.status_code == 201, doc.text
    queued = await client.post(
        "/api/v1/redactions/legal-analysis",
        params={"document_id": doc.json()["id"], "validation_profile_id": profile_id},
    )
    assert queued.status_code == 202, queued.text
    analysis = await db_session.get(DocumentAnalysis, uuid.UUID(queued.json()["analysis_id"]))
    assert analysis is not None
    details = await client.get(f"/api/v1/redactions/{analysis.id}")
    assert details.json()["custom_document_type_name"] == "Pakiet KarPol"

    def run_report(content: str, detected: DocumentType) -> dict[str, Any]:
        analysis.ocr_raw_result = azure(content)
        with patch("app.tasks.analysis._upsert_report") as save:
            _validate_and_save_report(
                MagicMock(), analysis, Document(document_type=DocumentType.UNKNOWN), detected, 0.95
            )
        return cast(dict[str, Any], save.call_args.args[-1])

    lawsuit = (
        "KarPol\nData sporządzenia: 25.11.2026\n"
        "Żądanie pozwu: Wnoszę o zasądzenie kwoty 1 230 zł na rzecz powoda."
    )
    combined = lawsuit + "\nNumer faktury: FV/2026/0042"
    for detected in (DocumentType.INVOICE, DocumentType.UNKNOWN):
        summary = run_report(combined, detected)
        assert summary["effective_document_type"] == detected.value
        assert summary["profile_name"] == "Pakiet KarPol"
        assert [
            (r["rule_name"], r["source_document_type"], r["outcome"])
            for r in summary["rule_results"]
        ] == [
            ("Nazwa", None, "pass"),
            ("Numer faktury", "invoice", "pass"),
            ("Żądanie pozwu", "lawsuit", "pass"),
            ("Data dokumentu", "contract", "pass"),
            ("Data dokumentu", "lawsuit", "pass"),
        ]

    incomplete = run_report(lawsuit, DocumentType.LAWSUIT)
    assert incomplete["rule_results"][1]["outcome"] == "fail"
    assert incomplete["rule_results"][2]["outcome"] == "pass"
