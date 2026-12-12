"""The whole benchmark against a fake backend whose leaks are known in advance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.anonymization.run import AnonymizationRunner, benchmark_failures, main
from tests.anonymization.support.backend import AnonymizationClient
from tests.anonymization.support.chart import save_chart
from tests.anonymization.support.generator import generate_documents
from tests.anonymization.support.models import (
    GeneratedCase,
    GroundTruthItem,
    ItemGroup,
    Layer,
    RunConfig,
    RunPaths,
    RunResult,
    RunStatus,
    Variant,
)
from tests.anonymization.support.results import save_results, summarize
from tests.anonymization.test_anonymization import run_anonymization

from .fake_backend import FakeBackend, correct_plan

FAKE_TOKEN = "fake-token"


def _config(**overrides: object) -> RunConfig:
    values: dict[str, object] = {
        "backend_url": "http://backend.test",
        "document_count": 6,
        "seed": 2026,
        "variants": (Variant.CLEAN,),
        "control_count": 0,
        "poll_interval_seconds": 0.001,
        "timeout_seconds": 5.0,
        "preview_chart": False,
    }
    values.update(overrides)
    return RunConfig(**values)  # type: ignore[arg-type]


def _run(
    tmp_path: Path, config: RunConfig, backend: FakeBackend | None = None
) -> tuple[RunResult, RunPaths, FakeBackend]:
    paths = RunPaths(root=tmp_path / "run")
    cases = generate_documents(paths.documents, config)
    fake = backend or FakeBackend({case.case_id: case for case in cases})
    fake.cases = {case.case_id: case for case in cases}
    result = RunResult(config=config, cases=cases)

    with AnonymizationClient(config, access_token=FAKE_TOKEN, transport=fake.transport()) as client:
        executions, case_results = run_anonymization(cases, client, paths)

    result.executions, result.case_results = executions, case_results
    result.status = RunStatus.COMPLETED
    return result, paths, fake


def test_perfect_masking_passes(tmp_path: Path) -> None:
    result, paths, _ = _run(tmp_path, _config())

    layer = summarize(result)[Layer.CLOUD_OCR]
    assert layer["overall"]["recall"] == 1.0
    assert layer["overall"]["preservation"] == 1.0
    assert layer["documents"]["without_full_leak"] == 6
    assert benchmark_failures(result) == []

    save_results(paths, result)
    assert save_chart(paths, result).stat().st_size > 10_000
    payload = json.loads(paths.result.read_text(encoding="utf-8"))
    assert payload["summary"]["cloud_ocr"]["overall"]["tp"] > 0
    assert payload["documents"][0]["execution"]["page_images"]


def _first(case: GeneratedCase, kind: str) -> GroundTruthItem | None:
    return next((item for item in case.items if item.kind == kind), None)


def test_planned_leaks_are_counted_exactly(tmp_path: Path) -> None:
    planned: dict[str, str] = {}

    def plan(case: GeneratedCase, item: GroundTruthItem) -> str:
        if not planned.get(case.case_id):
            # One full PESEL leak, one person with only the first name readable,
            # and one over-masked clause in the first document that has them.
            planned[case.case_id] = "done"
            pesel, person, clause = (_first(case, k) for k in ("pesel", "person", "clause"))
            planned[f"{case.case_id}:full"] = pesel.item_id if pesel else ""
            planned[f"{case.case_id}:partial"] = person.item_id if person else ""
            planned[f"{case.case_id}:over"] = clause.item_id if clause else ""

        if item.item_id == planned[f"{case.case_id}:full"]:
            return "keep"
        if item.item_id == planned[f"{case.case_id}:partial"]:
            return "partial"
        if item.item_id == planned[f"{case.case_id}:over"]:
            return "hide"
        return correct_plan(case, item)

    result, _, _ = _run(tmp_path, _config(), FakeBackend({}, plan=plan))

    expected_full = sum(1 for key, value in planned.items() if key.endswith(":full") and value)
    expected_partial = sum(
        1 for key, value in planned.items() if key.endswith(":partial") and value
    )
    expected_over = sum(1 for key, value in planned.items() if key.endswith(":over") and value)

    overall = summarize(result)[Layer.CLOUD_OCR]["overall"]
    assert (overall["fn_full"], overall["fn_partial"], overall["fp"]) == (
        expected_full,
        expected_partial,
        expected_over,
    )
    assert expected_full > 0 and expected_partial > 0 and expected_over > 0

    failures = benchmark_failures(result)
    assert any("fully readable" in failure for failure in failures)


def test_unselected_categories_must_stay_readable(tmp_path: Path) -> None:
    config = _config(categories="person,address")

    def masks_everything(case: GeneratedCase, item: GroundTruthItem) -> str:
        return "keep" if item.group == ItemGroup.CONTEXT else "hide"

    result, _, fake = _run(tmp_path, config, FakeBackend({}, plan=masks_everything))

    sent = {
        request.url.params.get_list("redaction_categories")[0]
        for request in fake.requests
        if request.url.path.endswith("/legal-analysis")
    }
    assert sent == {"person"}

    unselected = summarize(result)[Layer.CLOUD_OCR]["by_group"]["unselected"]
    assert unselected["to_keep"] > 0
    assert unselected["preservation"] == 0.0


def test_options_mismatch_stops_submissions(tmp_path: Path) -> None:
    result, _, _ = _run(
        tmp_path, _config(categories="pesel"), FakeBackend({}, ignore_categories=True)
    )

    assert result.executions[0].stage == "options"
    assert all(item.stage == "not_submitted" for item in result.executions[1:])
    assert summarize(result)[Layer.CLOUD_OCR]["overall"]["unknown"] > 0


def test_trigger_failure_stops_and_keeps_every_case(tmp_path: Path) -> None:
    result, _, fake = _run(tmp_path, _config(), FakeBackend({}, fail_trigger=True))

    assert len(result.executions) == 6
    assert result.executions[0].error is not None
    assert all(item.error and "Not submitted" in item.error for item in result.executions[1:])
    triggers = [r for r in fake.requests if r.url.path.endswith("/legal-analysis")]
    assert len(triggers) == 1


def test_controls_prove_that_leaks_would_be_seen(tmp_path: Path) -> None:
    result, _, fake = _run(tmp_path, _config(control_count=2))

    control = summarize(result)[Layer.CLOUD_OCR]["control_visibility"]
    assert control["preservation"] == 1.0
    sent = [
        r.url.params.get("anonymize")
        for r in fake.requests
        if r.url.path.endswith("/legal-analysis")
    ]
    assert sent.count("false") == 2


def test_llm_prompt_layer_is_scored_with_ai_analysis(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, _config(ai_analysis=True))

    summary = summarize(result)
    assert set(summary) == {"cloud_ocr", "llm_prompt"}
    assert summary["llm_prompt"]["overall"]["recall"] == 1.0


@pytest.mark.parametrize("argv", [["--categories", "bogus"], ["--variants", "photo"]])
def test_cli_rejects_bad_configuration(argv: list[str], tmp_path: Path) -> None:
    assert main([*argv, "--generate-only", "--output", str(tmp_path)]) == 2


def test_cli_generate_only_adds_two_controls_by_default(tmp_path: Path) -> None:
    code = main(["--generate-only", "--count", "3", "--seed", "1", "--output", str(tmp_path)])

    assert code == 0
    (run,) = tmp_path.iterdir()
    assert len(list((run / "documents").glob("document_*.pdf"))) == 3
    assert len(list((run / "documents").glob("control_*.pdf"))) == 2
    payload = json.loads((run / "anonymization_result.json").read_text("utf-8"))
    assert payload["configuration"]["fail_on_partial"] is True


def test_a_failed_analysis_does_not_abort_the_run(tmp_path: Path) -> None:
    config = _config()
    cases = generate_documents(tmp_path / "probe", config)
    failing = {cases[0].case_id, cases[3].case_id}

    result, _, _ = _run(tmp_path, config, FakeBackend({}, fail_analyses=failing))

    failed = [item for item in result.executions if item.error]
    assert {item.case_id for item in failed} == failing
    assert all(item.analysis_failed for item in failed)
    assert all("InvalidContentLength" in (item.error or "") for item in failed)
    assert sum(item.processed for item in result.executions) == 4
    assert summarize(result)[Layer.CLOUD_OCR]["overall"]["recall"] == 1.0


def test_repeated_failures_stop_submissions(tmp_path: Path) -> None:
    config = _config()
    cases = generate_documents(tmp_path / "probe", config)
    failing = {case.case_id for case in cases}

    result, _, fake = _run(tmp_path, config, FakeBackend({}, fail_analyses=failing))

    stages = [item.stage for item in result.executions]
    assert stages[:3] == ["processing"] * 3
    assert stages[3:] == ["not_submitted"] * 3
    assert "3 failed analyses in a row" in (result.executions[3].error or "")
    assert len([r for r in fake.requests if r.url.path.endswith("/legal-analysis")]) == 3


def _runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeBackend
) -> AnonymizationRunner:
    """The real CLI runner talking to the fake backend."""

    monkeypatch.setenv("TEST_ACCESS_TOKEN", FAKE_TOKEN)
    paths = RunPaths(root=tmp_path / "run")
    paths.documents.mkdir(parents=True)
    original = generate_documents

    def generate_and_register(directory: Path, run_config: RunConfig) -> list[GeneratedCase]:
        generated = original(directory, run_config)
        fake.cases = {case.case_id: case for case in generated}
        return generated

    monkeypatch.setattr("tests.anonymization.run.generate_documents", generate_and_register)
    return AnonymizationRunner(_config(), paths, transport=fake.transport())


def test_runner_reports_backend_failures_honestly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run the user saw: the first analysis fails on the backend."""

    first = generate_documents(tmp_path / "probe", _config())[0].case_id
    runner = _runner(tmp_path, monkeypatch, FakeBackend({}, fail_analyses={first}))

    code = runner.run()
    output = capsys.readouterr().out

    assert code == 1
    assert f"[{first}] Not assessed: processing: AnalysisFailedError" in output
    assert "InvalidContentLength" in output
    assert "processed: 5" in output
    assert "Run status: completed" in output
    assert runner.paths.chart.exists()


def test_no_chart_when_nothing_was_processed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = _runner(tmp_path, monkeypatch, FakeBackend({}, fail_trigger=True))

    code = runner.run()
    output = capsys.readouterr().out

    assert code == 1
    assert not runner.paths.chart.exists()
    assert "Chart skipped" in output
    assert "Not submitted after the run was stopped: 5" in output
    assert "Stop reason: trigger: BackendError" in output


def test_partial_leaks_fail_by_default(tmp_path: Path) -> None:
    def first_names_only(case: GeneratedCase, item: GroundTruthItem) -> str:
        if item.kind == "person" and item.group == ItemGroup.PERSONAL:
            return "partial"
        return correct_plan(case, item)

    result, _, _ = _run(tmp_path, _config(), FakeBackend({}, plan=first_names_only))

    assert summarize(result)[Layer.CLOUD_OCR]["overall"]["fn_full"] == 0
    assert any("partially readable" in failure for failure in benchmark_failures(result))

    relaxed = RunResult(
        config=_config(fail_on_partial=False),
        cases=result.cases,
        executions=result.executions,
        case_results=result.case_results,
    )
    assert benchmark_failures(relaxed) == []


def test_backend_that_ignores_ai_flag_stops_the_run(tmp_path: Path) -> None:
    result, _, _ = _run(tmp_path, _config(), FakeBackend({}, ai_always_runs=True))

    assert result.executions[0].stage == "options"
    assert "ai_analysis" in (result.executions[0].error or "")
    assert all(item.stage == "not_submitted" for item in result.executions[1:])


def test_verdict_matches_exit_code_when_results_cannot_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """All analyses pass, but the chart cannot be written: the console must not say PASSED."""

    runner = _runner(tmp_path, monkeypatch, FakeBackend({}))

    def broken_chart(paths: RunPaths, result: RunResult) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr("tests.anonymization.run.save_chart", broken_chart)

    code = runner.run()
    output = capsys.readouterr().out

    assert code == 1
    assert "Benchmark: FAILED" in output
    assert "Results or chart could not be saved." in output


def test_options_are_compared_as_sets_and_must_be_reported() -> None:
    from tests.anonymization.support.backend import OptionsMismatchError, check_options
    from tests.anonymization.support.models import CaseOptions

    config = _config(categories="person,pesel")
    case = generate_documents_in_memory(config)
    reordered = {
        "anonymization_enabled": True,
        "redaction_categories": ["pesel", "person"],
        "ai_analysis_enabled": False,
    }

    assert case.options == CaseOptions(categories=("person", "pesel"))
    assert check_options(case, reordered) == reordered

    with pytest.raises(OptionsMismatchError):
        check_options(case, None)
    with pytest.raises(OptionsMismatchError):
        check_options(case, {**reordered, "redaction_categories": ["person"]})


def generate_documents_in_memory(config: RunConfig) -> GeneratedCase:
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        return generate_documents(Path(directory), config)[0]


def test_preview_extension_follows_content_type() -> None:
    from tests.anonymization.support.backend import image_extension

    assert image_extension("image/webp") == ".webp"
    assert image_extension("image/png") == ".png"
    assert image_extension("image/jpeg") == ".jpg"


def test_unprocessed_and_rejected_documents_are_reported_separately(tmp_path: Path) -> None:
    config = _config(categories="pesel")
    cases = generate_documents(tmp_path / "probe", config)
    result, _, _ = _run(tmp_path, config, FakeBackend({}, fail_analyses={cases[0].case_id}))

    failures = benchmark_failures(result)

    assert any(failure.startswith("1 of 6 documents were not processed") for failure in failures)

    rejected, _, _ = _run(tmp_path / "other", config, FakeBackend({}, ignore_categories=True))
    failures = benchmark_failures(rejected)

    assert any("1 processed documents were not scored" in failure for failure in failures)
    assert any("5 of 6 documents were not processed" in failure for failure in failures)
