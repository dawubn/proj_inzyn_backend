"""Generate documents, execute analyses and evaluate each case immediately."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tests.effectiveness"

from .support.backend import BackendClient
from .support.catalog import resolve_document_types
from .support.chart import open_chart, save_chart
from .support.credentials import get_credentials
from .support.generator import generate_documents
from .support.models import (
    AnalysisResult,
    BenchmarkResult,
    DefectKind,
    GeneratedCase,
    MissingFieldsResult,
    RunConfig,
    RunPaths,
    RunStatus,
    utc_now,
)
from .support.results import RunLogger, classification_summary, create_run_directory, save_results
from .support.scoring import missing_fields_summary, summary_by_document_type
from .test_missing_fields import NOT_SUBMITTED, run_missing_fields
from .test_report_generation import run_report_generation

ReferenceSummaries = dict[str, dict[str, Any]]


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--url",
        default=os.environ.get("TEST_BACKEND_URL", "http://localhost:8000"),
    )
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--min-defects", type=int, default=0)
    parser.add_argument("--max-defects", type=int, default=3)
    parser.add_argument("--kinds", default="missing,invalid_date,grammar")
    parser.add_argument("--types", default="all")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--poll", type=float, default=3.0)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--no-preview", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference-summaries", type=Path)
    parser.add_argument(
        "--ai-analysis",
        action="store_true",
        help="Also run the LLM legal analysis. It is not scored here and only adds cost.",
    )

    return parser.parse_args()


def build_config(args: argparse.Namespace) -> RunConfig:
    try:
        kinds = tuple(
            dict.fromkeys(
                DefectKind(value.strip()) for value in args.kinds.split(",") if value.strip()
            )
        )
    except ValueError:
        raise ValueError("Supported defect kinds: missing, invalid_date, grammar.") from None

    selected = (
        () if args.types.strip().lower() == "all" else resolve_document_types(args.types.split(","))
    )

    return RunConfig(
        backend_url=args.url.rstrip("/"),
        document_count=args.count,
        seed=args.seed if args.seed is not None else secrets.randbits(32),
        min_defects=args.min_defects,
        max_defects=args.max_defects,
        defect_kinds=kinds,
        document_types=selected,
        timeout_seconds=args.timeout,
        poll_interval_seconds=args.poll,
        generate_only=args.generate_only,
        preview_chart=not args.no_preview,
        ai_analysis=args.ai_analysis,
    )


def load_reference_summaries(path: Path | None) -> ReferenceSummaries:
    if path is None:
        return {}

    with path.open("r", encoding="utf-8") as stream:
        payload = json.load(stream)

    if not isinstance(payload, dict):
        raise TypeError("Reference summaries must be a JSON object.")

    references: ReferenceSummaries = {}

    for case_id, summary in payload.items():
        if (
            not isinstance(case_id, str)
            or not isinstance(summary, dict)
            or not isinstance(summary.get("rule_results"), list)
        ):
            raise TypeError(
                "Each reference must map a case ID to a summary containing rule_results."
            )

        references[case_id] = summary

    return references


def format_percentage(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.2f}%"


def write_error(message: str) -> None:
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


class BenchmarkRunner:
    """Coordinate generation, backend execution and result persistence."""

    def __init__(
        self,
        config: RunConfig,
        paths: RunPaths,
        references: ReferenceSummaries,
    ) -> None:
        self.config = config
        self.paths = paths
        self.references = references
        self.result = BenchmarkResult(config=config)
        self.logger = RunLogger(paths, self.result)
        self.started = time.monotonic()
        self.interrupted = False
        self.fatal_error = False
        self.output_error = False
        self.chart_path: Path | None = None
        self.cases_by_id: dict[str, GeneratedCase] = {}

    def checkpoint(self) -> None:
        self.result.elapsed_seconds = round(time.monotonic() - self.started, 3)
        save_results(self.paths, self.result)

    def case_completed(
        self,
        analysis: AnalysisResult,
        field_result: MissingFieldsResult,
    ) -> None:
        self.result.analyses.append(analysis)
        self.result.missing_fields_results.append(field_result)

        backend_stop = BackendClient.must_stop(analysis)

        if backend_stop and self.result.stop_reason is None:
            self.result.stop_reason = analysis.error or "Further submissions stopped."

        # Repeated backend failures stop the run from the next document on.
        if analysis.stage == "not_submitted" and self.result.stop_reason is None:
            self.result.stop_reason = (analysis.error or "").removeprefix(NOT_SUBMITTED) or (
                "Further submissions stopped."
            )

        # Persist the analysis before report validation can fail.
        self.checkpoint()

        case = self.cases_by_id[analysis.case_id]
        case_references = (
            {case.case_id: self.references[case.case_id]} if case.case_id in self.references else {}
        )

        report_results = run_report_generation(
            [case],
            [analysis],
            reference_summaries=case_references,
        )
        report_check = report_results[0]
        self.result.report_results.append(report_check)

        # Persist checks before logging can fail.
        self.checkpoint()

        metrics = field_result.metrics
        self.logger.log(
            "missing_fields",
            f"TP={metrics.tp}; FN={metrics.fn}; FP={metrics.fp}.",
            case_id=case.case_id,
        )

        report_status = (
            "PASS" if report_check.passed else "FAIL" if report_check.checked else "NOT_CHECKED"
        )
        self.logger.log(
            "report_validation",
            f"Report consistency: {report_status}.",
            case_id=case.case_id,
            details={
                "available": report_check.available,
                "checked": report_check.checked,
                "passed": report_check.passed,
                "difference_count": len(report_check.differences),
                "stop_submissions": backend_stop,
            },
        )

    def generate_cases(self) -> None:
        generated = generate_documents(self.paths.documents, self.config)

        if not isinstance(generated, list):
            raise TypeError(
                "generate_documents() must return a list, "
                f"received {type(generated).__name__}. "
                "Check the saved generator.py and its final return cases."
            )

        self.result.cases = generated
        self.cases_by_id = {case.case_id: case for case in generated}

        unknown = self.references.keys() - self.cases_by_id.keys()

        if unknown:
            raise ValueError("Unknown reference case IDs: " + ", ".join(sorted(unknown)))

        self.logger.log(
            "generation",
            f"Generated {len(self.result.cases)} documents.",
        )
        self.checkpoint()

    def execute_backend(self) -> None:
        self.logger.log(
            "run",
            ("Real OCR/LLM calls" if self.config.ai_analysis else "Real OCR calls")
            + " may incur charges. Documents and analyses remain on the backend.",
            level="WARNING",
        )
        token, email, password = get_credentials()

        with BackendClient(
            self.config,
            access_token=token,
            email=email,
            password=password,
            on_event=self.logger,
            analysis_params={"ai_analysis": self.config.ai_analysis},
        ) as backend:
            backend.check_health()
            backend.authenticate()

            run_missing_fields(
                self.result.cases,
                backend,
                self.paths,
                on_case_completed=self.case_completed,
            )

        self.result.status = RunStatus.ABORTED if self.result.stop_reason else RunStatus.COMPLETED

    def execute(self) -> None:
        self.logger.log(
            "run",
            "Benchmark started.",
            details={
                "output_directory": str(self.paths.root),
                "seed": self.config.seed,
                "document_count": self.config.document_count,
            },
        )
        self.checkpoint()
        self.generate_cases()

        if self.config.generate_only:
            self.result.status = RunStatus.GENERATION_ONLY
            self.logger.log("run", "Generation only; backend was not contacted.")
        else:
            self.execute_backend()

    def save_final_chart(self) -> None:
        if not self.result.cases or self.config.generate_only:
            return

        try:
            self.chart_path = save_chart(self.paths, self.result)
            self.logger.log("chart", "Chart saved.")
        except Exception as exc:
            self.output_error = True
            self.logger.log(
                "chart",
                "Chart generation failed.",
                level="ERROR",
                details={"error": f"{type(exc).__name__}: {exc}"},
            )

    def finalize(self) -> None:
        self.result.finished_at = utc_now()
        self.result.elapsed_seconds = round(time.monotonic() - self.started, 3)

        try:
            self.checkpoint()

            if self.result.stop_reason:
                self.logger.log("run", self.result.stop_reason, level="ERROR")

            self.save_final_chart()
            self.checkpoint()
        except Exception as exc:
            self.output_error = True
            write_error(f"Final output error: {type(exc).__name__}: {exc}")

    def preview_chart(self) -> None:
        if self.chart_path is None or not self.config.preview_chart:
            return

        try:
            open_chart(self.chart_path)
        except Exception as exc:
            write_error(f"Chart saved; preview unavailable: {exc}")

    def run(self) -> int:
        try:
            self.execute()
        except KeyboardInterrupt:
            self.interrupted = True
            self.result.status = RunStatus.INTERRUPTED
            self.result.stop_reason = (
                "Interrupted by user. Submitted analyses may still be running."
            )
        except Exception as exc:
            self.fatal_error = True
            self.result.status = RunStatus.ABORTED
            self.result.stop_reason = f"{type(exc).__name__}: {exc}"
        finally:
            self.finalize()

        failures = self.run_failures()

        if not self.config.generate_only:
            failures += benchmark_failures(self.result)

        # The printed verdict and the exit code come from the same list.
        write_summary(self.paths, self.result, failures)
        self.preview_chart()

        if self.interrupted:
            return 130

        return 1 if failures else 0

    def run_failures(self) -> list[str]:
        """Problems of the run itself, which fail it whatever the metrics say."""

        failures: list[str] = []

        if self.interrupted:
            failures.append("Run interrupted by user.")

        if self.fatal_error or self.result.status == RunStatus.ABORTED:
            failures.append(f"Run aborted: {self.result.stop_reason or 'unexpected error'}")

        if self.output_error:
            failures.append("Results or chart could not be saved.")

        return failures


def format_interval(value: list[float] | None) -> str:
    return "" if value is None else f" (95% CI {value[0] * 100:.1f}-{value[1] * 100:.1f}%)"


def write_summary(
    paths: RunPaths,
    result: BenchmarkResult,
    failures: list[str],
) -> None:
    processed = sum(item.processed for item in result.analyses)
    lines = [
        "",
        f"Run status: {result.status.value}",
        f"Results: {paths.root}",
        f"Generated: {len(result.cases)} / {result.config.document_count}; processed: {processed}",
    ]

    if result.config.generate_only:
        if failures:
            lines.append("Generation: FAILED")
            lines.extend(f"  - {reason}" for reason in failures)
    else:
        reports = result.report_metrics
        overall = missing_fields_summary(result.missing_fields_results)
        classification = classification_summary(result)

        lines.extend(
            [
                f"TP: {overall['tp']} | FN: {overall['fn']} | FP: {overall['fp']}"
                f" | documents: {overall['documents']}",
                f"Recall: {format_percentage(overall['recall'])}"
                f"{format_interval(overall['recall_ci95'])} | "
                f"Precision: {format_percentage(overall['precision'])}"
                f"{format_interval(overall['precision_ci95'])}",
                f"Reports passed: {reports.passed} / {reports.processed}; "
                f"checked: {reports.checked}; "
                f"consistency: {format_percentage(reports.success_rate)}",
                f"Document type detected correctly: {classification['correct']}"
                f" / {classification['processed']}"
                f" ({format_percentage(classification['accuracy'])}"
                f"; not reported: {classification['not_reported']}; not scored)",
                "Per document type (n = documents; small n gives wide intervals):",
            ]
        )

        document_types = {case.case_id: case.document_type for case in result.cases}

        for name, summary in summary_by_document_type(
            result.missing_fields_results, document_types
        ).items():
            lines.append(
                f"    {name:<18} n={summary['documents']:<3}"
                f" recall {format_percentage(summary['recall']):>8}"
                f"{format_interval(summary['recall_ci95'])}"
                f"   precision {format_percentage(summary['precision']):>8}"
                f"{format_interval(summary['precision_ci95'])}"
            )

        lines.append("Benchmark: " + ("FAILED" if failures else "PASSED"))
        lines.extend(f"  - {reason}" for reason in failures)

    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _shown(case_ids: list[str]) -> str:
    return ", ".join(case_ids[:5]) + (" ..." if len(case_ids) > 5 else "")


def benchmark_failures(result: BenchmarkResult) -> list[str]:
    """Reasons why the metrics do not pass; empty when they do.

    Everything is counted by case ID, so duplicates or extra records cannot
    hide a missing document.
    """

    failures: list[str] = []
    case_ids = [case.case_id for case in result.cases]
    recorded: dict[str, list[AnalysisResult]] = {}

    for analysis in result.analyses:
        recorded.setdefault(analysis.case_id, []).append(analysis)

    duplicates = sorted(case_id for case_id, items in recorded.items() if len(items) > 1)
    unknown = sorted(set(recorded) - set(case_ids))
    complete = {
        case_id
        for case_id, items in recorded.items()
        if len(items) == 1
        and items[0].processed
        and items[0].report_available
        and items[0].pdf_downloaded
        and items[0].error is None
        and items[0].export_error is None
    }
    incomplete = [case_id for case_id in case_ids if case_id not in complete]

    if incomplete:
        failures.append(
            f"Execution incomplete: {len(incomplete)} of {len(case_ids)} documents without a "
            f"processed analysis, report and PDF ({_shown(incomplete)})."
        )

    if duplicates or unknown:
        failures.append(
            f"Unexpected analysis records: duplicated {_shown(duplicates) or 'none'}; "
            f"unknown {_shown(unknown) or 'none'}."
        )

    assessed = {item.case_id for item in result.missing_fields_results}
    unassessed = [case_id for case_id in case_ids if case_id not in assessed]

    if unassessed:
        failures.append(
            f"No field assessment for {len(unassessed)} documents ({_shown(unassessed)})."
        )

    mismatches = [
        f"{assessment.case_id}.{assessment.field_key}"
        for item in result.missing_fields_results
        for assessment in item.assessments
        if (assessment.absence_scored or assessment.defect_kind == DefectKind.INVALID_DATE)
        and not assessment.exact_match
    ]

    if mismatches:
        failures.append(
            f"{len(mismatches)} scored fields differ from ground truth: {_shown(mismatches)}"
        )

    reports = result.report_metrics
    checked = {item.case_id for item in result.report_results}
    unchecked = [case_id for case_id in case_ids if case_id not in checked]

    if unchecked:
        failures.append(f"No report check for {len(unchecked)} documents ({_shown(unchecked)}).")

    if reports.expected == 0:
        failures.append("No report was expected, so report consistency was not verified.")
    elif reports.passed != reports.expected:
        failures.append(f"Reports passed: {reports.passed} of {reports.expected} documents.")

    return failures


def main() -> int:
    args = parse_arguments()

    try:
        config = build_config(args)
        references = load_reference_summaries(args.reference_summaries)
        paths = create_run_directory(args.output)
    except (ValueError, TypeError, OSError) as exc:
        write_error(f"Configuration error: {exc}")
        return 2

    return BenchmarkRunner(config, paths, references).run()


if __name__ == "__main__":
    raise SystemExit(main())
