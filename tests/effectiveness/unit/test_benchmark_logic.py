"""Offline checks of the effectiveness benchmark: scoring, ground truth, metrics, HTTP client.

None of these tests contacts a backend or spends OCR/LLM credits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from tests.effectiveness.run import benchmark_failures, write_summary
from tests.effectiveness.support.backend import (
    BackendClient,
    FailureGuard,
    OptionsIgnoredError,
    check_ai_analysis,
)
from tests.effectiveness.support.generator import generate_documents
from tests.effectiveness.support.models import (
    AnalysisResult,
    BenchmarkResult,
    Classification,
    DefectKind,
    ExpectedField,
    GeneratedCase,
    Outcome,
    ReportCheckResult,
    RunConfig,
    RunPaths,
)
from tests.effectiveness.support.results import (
    build_result_payload,
    classification_summary,
    normalize_document_type,
    refresh_metrics,
)
from tests.effectiveness.support.scoring import classify_absence, evaluate_fields
from tests.effectiveness.support.stats import clustered_interval, wilson_interval

FAKE_TOKEN = "fake-token"


# --------------------------------------------------------------------------- scoring


def _field(
    expected: Outcome = Outcome.PASS,
    defect: DefectKind | None = None,
    *,
    scored: bool = True,
) -> ExpectedField:
    return ExpectedField(
        field_key="has_date", label="Data", expected=expected, defect_kind=defect, scored=scored
    )


@pytest.mark.parametrize(
    ("expected", "actual", "classification"),
    [
        (_field(Outcome.FAIL, DefectKind.MISSING), Outcome.FAIL, Classification.TP),
        (_field(Outcome.FAIL, DefectKind.MISSING), Outcome.PASS, Classification.FN),
        (_field(Outcome.FAIL, DefectKind.MISSING), Outcome.UNKNOWN, Classification.FN),
        (_field(), Outcome.FAIL, Classification.FP),
        (_field(), Outcome.PASS, Classification.TN),
        (_field(), Outcome.UNKNOWN, Classification.UNRESOLVED_PRESENT),
        (_field(Outcome.FAIL, DefectKind.INVALID_DATE), Outcome.FAIL, Classification.NOT_SCORED),
        (_field(scored=False), Outcome.FAIL, Classification.NOT_SCORED),
    ],
)
def test_classify_absence(
    expected: ExpectedField, actual: Outcome, classification: Classification
) -> None:
    assert classify_absence(expected, actual) == classification


def _case(*fields: ExpectedField) -> GeneratedCase:
    return GeneratedCase(
        case_id="c1", document_type="contract", filename="c1.pdf", expected_fields=fields
    )


def test_missing_or_duplicate_rule_results_are_errors_not_passes() -> None:
    case = _case(
        _field(),
        ExpectedField(field_key="has_subject_section", label="Przedmiot", expected=Outcome.PASS),
    )
    results = [
        {"field_name": "has_date", "outcome": "pass"},
        {"field_name": "has_date", "outcome": "pass"},
    ]

    assessments = evaluate_fields(case, results).assessments

    assert [item.actual for item in assessments] == [Outcome.ERROR, Outcome.ERROR]
    assert not any(item.exact_match for item in assessments)


def test_processing_error_overrides_results() -> None:
    result = evaluate_fields(
        _case(_field()), [{"field_name": "has_date", "outcome": "pass"}], "timeout"
    )

    assert result.assessments[0].actual == Outcome.ERROR
    assert result.assessments[0].reason_codes == ("BENCHMARK_RESULT_UNAVAILABLE",)


# --------------------------------------------------------------------------- ground truth


def test_ground_truth_matches_rendered_pdf(tmp_path: Path) -> None:
    """Omitted fields are absent from the PDF, present fields are printed with their label."""

    import pymupdf

    from tests.effectiveness.support.catalog import get_fields

    config = RunConfig(document_count=21, seed=4, min_defects=1, max_defects=3)

    for case in generate_documents(tmp_path, config):
        with pymupdf.open(str(tmp_path / case.filename)) as pdf:
            text = " ".join(" ".join(page.get_text() for page in pdf).split())

        defects = {defect.field_key: defect for defect in case.defects if defect.field_key}

        for field in get_fields(case.document_type):
            defect = defects.get(field.key)

            if defect is not None and defect.mutation_style == "omitted":
                assert field.label not in text, (case.case_id, field.key)
            else:
                assert field.label in text, (case.case_id, field.key)

            if defect is not None and defect.kind == DefectKind.INVALID_DATE:
                assert defect.description in text


# --------------------------------------------------------------------------- metrics


def test_report_consistency_uses_one_definition_everywhere() -> None:
    """Console, JSON and chart all report passed / processed documents."""

    cases = [
        _case(_field()),
        *(GeneratedCase(f"c{i}", "contract", f"c{i}.pdf", ()) for i in (2, 3)),
    ]
    result = BenchmarkResult(config=RunConfig(), cases=cases)
    result.analyses = [
        AnalysisResult("c1", "contract", processed=True, report_payload={}),
        AnalysisResult("c2", "contract", processed=True, report_payload={}),
        AnalysisResult("c3", "contract", processed=False, error="timeout"),
    ]
    result.report_results = [
        ReportCheckResult("c1", available=True, checked=True),
        ReportCheckResult("c2", available=True, checked=True, differences=()),
        ReportCheckResult("c3", available=False, checked=False),
    ]

    payload = build_result_payload(result)
    refresh_metrics(result)

    assert payload["summary"]["reports"]["success_rate"] == 1.0
    assert result.report_metrics.success_rate == payload["summary"]["reports"]["success_rate"]
    assert result.report_metrics.to_dict()["processed"] == 2


# --------------------------------------------------------------------------- HTTP client


def test_client_skips_the_unscored_llm_by_default(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(202, json={"analysis_id": "a1"})

    config = RunConfig(backend_url="http://backend.test")

    with BackendClient(
        config,
        access_token=FAKE_TOKEN,
        analysis_params={"ai_analysis": config.ai_analysis},
        transport=httpx.MockTransport(handle),
    ) as client:
        client.authenticate()
        assert client.trigger_analysis("d1", case_id="c1") == "a1"
        client.trigger_analysis("d2", case_id="c2", options={"ai_analysis": True})

    assert sent[0].url.params["ai_analysis"] == "false"
    assert sent[0].url.params["document_id"] == "d1"
    assert sent[1].url.params["ai_analysis"] == "true"
    assert sent[0].headers["Authorization"] == f"Bearer {FAKE_TOKEN}"


# --------------------------------------------------------------------------- ai_analysis proof


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"options": {"ai_analysis_enabled": False}, "legal_analysis_result": {"skipped": True}},
            False,
        ),
        (
            {"options": {"ai_analysis_enabled": True}, "legal_analysis_result": {"skipped": False}},
            True,
        ),
    ],
)
def test_ai_analysis_check_accepts_what_was_requested(
    payload: dict[str, Any], expected: bool
) -> None:
    check_ai_analysis(payload, expected)


@pytest.mark.parametrize(
    "payload",
    [
        {"options": {"ai_analysis_enabled": True}, "legal_analysis_result": {"skipped": False}},
        {"legal_analysis_result": {"summary": "x"}},
    ],
)
def test_ai_analysis_check_rejects_an_ignored_flag(payload: dict[str, Any]) -> None:
    with pytest.raises(OptionsIgnoredError):
        check_ai_analysis(payload, False)


# --------------------------------------------------------------------------- verdict


def _result_with(analyses: list[AnalysisResult]) -> BenchmarkResult:
    cases = [GeneratedCase(f"c{i}", "contract", f"c{i}.pdf", ()) for i in (1, 2)]
    result = BenchmarkResult(config=RunConfig(), cases=cases)
    result.analyses = analyses
    return result


def test_failures_are_counted_by_case_id() -> None:
    done = AnalysisResult("c1", "contract", processed=True, report_payload={}, pdf_downloaded=True)
    result = _result_with([done, done, AnalysisResult("zz", "contract")])

    failures = benchmark_failures(result)

    assert any("2 of 2 documents" in failure for failure in failures)
    assert any("duplicated c1" in failure and "unknown zz" in failure for failure in failures)
    assert any("No report check for 2 documents" in failure for failure in failures)


def test_summary_requires_the_failures_it_prints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result_with([])

    write_summary(RunPaths(tmp_path), result, ["Results or chart could not be saved."])

    output = capsys.readouterr().out
    assert "Benchmark: FAILED" in output
    assert "Results or chart could not be saved." in output
    with pytest.raises(TypeError):
        cast(Any, write_summary)(RunPaths(tmp_path), result)


# --------------------------------------------------------------------------- classification


def _poa_case_result(
    case_id: str, payload: dict[str, Any], *, processed: bool = True
) -> AnalysisResult:
    return AnalysisResult(
        case_id, "power_of_attorney", processed=processed, analysis_payload=payload
    )


def _poa_benchmark(count: int) -> BenchmarkResult:
    cases = [
        GeneratedCase(f"c{i}", "power_of_attorney", f"c{i}.pdf", ()) for i in range(1, count + 1)
    ]
    return BenchmarkResult(config=RunConfig(), cases=cases)


def test_classification_normalizes_names_and_counts_missing_types() -> None:
    result = _poa_benchmark(3)
    result.analyses = [
        _poa_case_result(
            "c1",
            {"detected_document_type": "Power of Attorney", "classification_confidence": 0.9},
        ),
        _poa_case_result(
            "c2",
            {"detected_document_type": "contract", "classification_confidence": 0.8},
        ),
        _poa_case_result("c3", {}),
    ]

    summary = classification_summary(result)

    assert (summary["correct"], summary["not_reported"], summary["processed"]) == (1, 1, 3)
    assert summary["classified"] == 2
    assert normalize_document_type(" POWER-of attorney ") == "power_of_attorney"


def test_classification_does_not_count_fallback_or_unverified_as_correct() -> None:
    result = _poa_benchmark(2)
    result.analyses = [
        _poa_case_result(
            "c1",
            {"detected_document_type": "power_of_attorney", "classification_confidence": 0.0},
        ),
        _poa_case_result("c2", {"detected_document_type": "power_of_attorney"}),
    ]

    summary = classification_summary(result)

    assert summary["correct"] == 0
    assert summary["fallback"] == 1
    assert summary["unverified"] == 1
    assert summary["accuracy"] == 0.0


def test_classification_accepts_camel_case_confidence_and_ignores_booleans() -> None:
    result = _poa_benchmark(2)
    result.analyses = [
        _poa_case_result(
            "c1",
            {"detected_document_type": "power_of_attorney", "classificationConfidence": 0.7},
        ),
        _poa_case_result(
            "c2",
            {"detected_document_type": "power_of_attorney", "classification_confidence": True},
        ),
    ]

    summary = classification_summary(result)

    assert summary["correct"] == 1
    assert summary["unverified"] == 1


# --------------------------------------------------------------------------- intervals


def test_clustered_interval_matches_wilson_for_independent_documents() -> None:
    per_document = [(1, 1)] * 90 + [(0, 1)] * 10

    clustered = clustered_interval(per_document)
    independent = wilson_interval(90, 100)

    assert clustered is not None and independent is not None
    assert clustered == pytest.approx(independent, abs=0.001)


def test_clustered_interval_is_wider_when_errors_come_in_whole_documents() -> None:
    clustered = clustered_interval([(10, 10)] * 9 + [(0, 10)])
    independent = wilson_interval(90, 100)

    assert clustered is not None and independent is not None
    assert clustered[0] < independent[0]


def test_clustered_interval_at_100_percent_counts_documents() -> None:
    assert clustered_interval([(10, 10)] * 14) == wilson_interval(14, 14)
    assert clustered_interval([(0, 0)]) is None


@pytest.mark.parametrize(
    ("worse", "better"),
    [
        ([(19, 20)] + [(20, 20)] * 59, [(20, 20)] * 60),
        ([(19, 20), (19, 20)] + [(20, 20)] * 58, [(19, 20)] + [(20, 20)] * 59),
        ([(0, 20)] + [(20, 20)] * 59, [(19, 20)] + [(20, 20)] * 59),
        ([(1, 1)] * 89 + [(0, 1)] * 11, [(1, 1)] * 90 + [(0, 1)] * 10),
    ],
)
def test_an_extra_error_never_raises_the_lower_bound(
    worse: list[tuple[int, int]], better: list[tuple[int, int]]
) -> None:
    worse_interval = clustered_interval(worse)
    better_interval = clustered_interval(better)

    assert worse_interval is not None and better_interval is not None
    assert worse_interval[0] <= better_interval[0]
    assert worse_interval[1] <= better_interval[1]


# --------------------------------------------------------------------------- failed analyses


def test_failed_analyses_stop_only_after_three_in_a_row() -> None:
    guard = FailureGuard()

    assert guard.stop_reason(analysis_failed=True, error="e1") is None
    assert guard.stop_reason(analysis_failed=True, error="e2") is None
    assert guard.stop_reason(analysis_failed=False, error=None) is None
    assert guard.stop_reason(analysis_failed=True, error="e3") is None
    assert guard.stop_reason(analysis_failed=True, error="e4") is None
    reason = guard.stop_reason(analysis_failed=True, error="e5")

    assert reason is not None and "3 failed analyses in a row" in reason and "e5" in reason


def test_a_backend_failed_analysis_does_not_stop_the_effectiveness_run_by_itself() -> None:
    failed = AnalysisResult("c1", "contract", stage="processing", error="x", analysis_failed=True)
    timed_out = AnalysisResult("c1", "contract", stage="processing", error="timeout")

    assert not BackendClient.must_stop(failed)
    assert BackendClient.must_stop(timed_out)
