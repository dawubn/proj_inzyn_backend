"""The worker checks the administrator's stage and model flags right before each stage."""

from __future__ import annotations

import contextlib
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app.core.config import settings
from app.enums.admin import AnalysisStage
from app.enums.analysis import RedactionCategory
from app.enums.document import DocumentType
from app.services.system_settings import DEFAULT_STAGE_FLAGS, StageFlags
from app.tasks import analysis as analysis_task
from tests.tasks.test_legal_analysis_classification import (
    _build_db_objects,
    _make_extraction,
    _make_ocr_result,
    _make_temp_pdf,
    _run_task_with_patches,
)


@pytest.fixture(autouse=True)
def _azure_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com")
    monkeypatch.setattr(settings, "AZURE_OPENAI_KEY", "key")
    monkeypatch.setattr(settings, "AZURE_OPENAI_DEFAULT_MODEL", "gpt-4.1")


def _run(
    flags: dict[AnalysisStage, StageFlags],
    options: dict[str, Any] | None = None,
    *,
    model_blocked: bool = False,
) -> tuple[MagicMock, dict[str, MagicMock], MagicMock, MagicMock]:
    ocr_text = "Umowa najmu lokalu mieszkalnego"
    session = MagicMock()
    tmp_path = _make_temp_pdf()
    try:
        fake_doc, fake_analysis = _build_db_objects(session, tmp_path)
        fake_doc.document_type = DocumentType.CONTRACT
        fake_analysis.stages = {}
        if options is not None:
            fake_analysis.pipeline_params = {"options": options}
        extractor = MagicMock()
        extractor.extract.return_value = _make_extraction(DocumentType.UNKNOWN, ocr_text, 0.3)
        classifier = MagicMock()
        classifier.classify.return_value = (DocumentType.INVOICE, 0.9, {"invoice": 0.9})
        mocks: dict[str, MagicMock] = {}
        with (
            patch("app.tasks.legal_analysis.load_stage_flags_sync", return_value=flags),
            patch("app.tasks.legal_analysis.is_model_blocked_sync", return_value=model_blocked),
            patch(
                "app.tasks.analysis._save_skipped_report",
                wraps=analysis_task._save_skipped_report,
            ) as skipped_report,
        ):
            # The helper checks that exactly one report is written
            result = _run_task_with_patches(
                _make_ocr_result(ocr_text),
                extractor,
                MagicMock(return_value=classifier),
                session,
                fake_analysis,
                mocks=mocks,
            )
        assert result["status"] == "success", result
        return fake_analysis, mocks, classifier, skipped_report
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp_path.unlink()


def _flags(**changes: StageFlags) -> dict[AnalysisStage, StageFlags]:
    flags = dict(DEFAULT_STAGE_FLAGS)
    flags.update({AnalysisStage(key): value for key, value in changes.items()})
    return flags


def test_ai_stage_disabled_by_admin_skips_the_model() -> None:
    analysis, mocks, _, report = _run(
        _flags(ai_analysis=StageFlags(enabled=False, user_can_skip=True))
    )

    mocks["llm"].assert_not_called()
    assert analysis.legal_analysis_result["skip_reason"] == "disabled_by_admin"
    assert analysis.legal_analysis_result["model"] is None
    assert analysis.stages["ai_analysis"] == {"status": "skipped", "reason": "disabled_by_admin"}
    assert analysis.stages["anonymization"] == {"status": "completed"}
    report.assert_not_called()


def test_blocked_model_is_not_called() -> None:
    analysis, mocks, _, _ = _run(_flags(), model_blocked=True)

    mocks["llm"].assert_not_called()
    assert analysis.stages["ai_analysis"] == {"status": "skipped", "reason": "model_disabled"}


def test_type_detection_disabled_uses_the_users_type() -> None:
    analysis, _, classifier, _ = _run(
        _flags(type_detection=StageFlags(enabled=False, user_can_skip=False))
    )

    classifier.classify.assert_not_called()
    assert analysis.detected_document_type == DocumentType.CONTRACT.value
    assert analysis.stages["type_detection"] == {
        "status": "skipped",
        "reason": "disabled_by_admin",
    }


def test_anonymization_required_after_queueing_masks_everything() -> None:
    _, mocks, _, _ = _run(
        _flags(anonymization=StageFlags(enabled=True, user_can_skip=False)),
        {"anonymization_enabled": False},
    )

    categories = mocks["redaction"].anonymize_file.call_args.kwargs["categories"]
    assert set(categories) == set(RedactionCategory)


def test_strict_rules_disabled_saves_a_skipped_report() -> None:
    analysis, _, _, report = _run(
        _flags(strict_rules=StageFlags(enabled=False, user_can_skip=False))
    )

    report.assert_called_once()
    assert analysis.stages["strict_rules"] == {"status": "skipped", "reason": "disabled_by_admin"}
