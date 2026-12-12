"""Generate documents with personal data, run the pipeline and score the masking."""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

import httpx

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tests.anonymization"

from tests.effectiveness.support.credentials import get_credentials

from .support.backend import AnonymizationClient
from .support.catalog import resolve_categories, resolve_document_types
from .support.chart import open_chart, save_chart
from .support.generator import generate_documents
from .support.models import (
    CaseExecution,
    CaseResult,
    Classification,
    GeneratedCase,
    Layer,
    RunConfig,
    RunPaths,
    RunResult,
    RunStatus,
    Variant,
    utc_now,
)
from .support.results import RunLogger, create_run_directory, save_results, summarize
from .support.scoring import handwriting_summary
from .test_anonymization import NOT_SUBMITTED, run_anonymization

# Errors listed in the console summary; all of them are in the JSON results.
SUMMARY_ERROR_LIMIT = 5


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--url",
        default=os.environ.get("TEST_BACKEND_URL", "http://localhost:8000"),
    )
    parser.add_argument("--count", type=int, default=60, help="Documents with anonymization on.")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--types", default="all")
    parser.add_argument(
        "--categories",
        default="all",
        help="'all' (backend default), 'random' (a subset per document) or e.g. person,pesel.",
    )
    parser.add_argument("--variants", default="clean,scan", help="clean, scan or both.")
    parser.add_argument(
        "--handwriting",
        action="store_true",
        help=(
            "Test handwriting alone: personal data, dates, amounts and places are filled in "
            "by hand and the documents are signed; every page is a picture (clean = sharp "
            "colour scan, scan = degraded grey scan)."
        ),
    )
    parser.add_argument(
        "--controls",
        type=int,
        default=2,
        help="Extra documents sent with anonymization off, to prove leaks would be detected.",
    )
    parser.add_argument(
        "--ai-analysis",
        action="store_true",
        help="Also run the LLM and score the prompt it receives (incurs model costs).",
    )
    parser.add_argument("--no-images", action="store_true", help="Skip redacted page previews.")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--poll", type=float, default=3.0)
    parser.add_argument("--generate-only", action="store_true")
    parser.add_argument("--no-preview", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-full-leaks", type=int, default=0)
    parser.add_argument("--min-preservation", type=float, default=0.95)
    parser.add_argument(
        "--allow-partial-leaks",
        action="store_true",
        help="Do not fail the run on partially readable values (they are still reported).",
    )

    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> RunConfig:
    if args.categories.strip().lower() != "random":
        resolve_categories(args.categories)

    try:
        variants = tuple(
            dict.fromkeys(
                Variant(value.strip()) for value in args.variants.split(",") if value.strip()
            )
        )
    except ValueError:
        raise ValueError("Supported variants: clean, scan.") from None

    selected = (
        () if args.types.strip().lower() == "all" else resolve_document_types(args.types.split(","))
    )

    return RunConfig(
        backend_url=args.url.rstrip("/"),
        document_count=args.count,
        seed=args.seed if args.seed is not None else secrets.randbits(32),
        document_types=selected,
        categories=args.categories.strip().lower(),
        variants=variants,
        control_count=args.controls,
        ai_analysis=args.ai_analysis,
        download_images=not args.no_images,
        handwriting=args.handwriting,
        timeout_seconds=args.timeout,
        poll_interval_seconds=args.poll,
        generate_only=args.generate_only,
        preview_chart=not args.no_preview,
        max_full_leaks=args.max_full_leaks,
        min_preservation=args.min_preservation,
        fail_on_partial=not args.allow_partial_leaks,
    )


def format_percentage(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.2f}%"


def format_interval(value: list[float] | None) -> str:
    return "" if value is None else f" (95% CI {value[0] * 100:.1f}-{value[1] * 100:.1f}%)"


def write_error(message: str) -> None:
    sys.stderr.write(f"{message}\n")
    sys.stderr.flush()


class AnonymizationRunner:
    """Coordinate generation, backend execution and result persistence."""

    def __init__(
        self,
        config: RunConfig,
        paths: RunPaths,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.paths = paths
        # Tests plug in a fake backend; real runs use the network.
        self.transport = transport
        self.result = RunResult(config=config)
        self.logger = RunLogger(paths, self.result)
        self.started = time.monotonic()
        self.interrupted = False
        self.fatal_error = False
        self.output_error = False
        self.chart_path: Path | None = None

    def checkpoint(self) -> None:
        self.result.elapsed_seconds = round(time.monotonic() - self.started, 3)
        save_results(self.paths, self.result)

    def case_completed(
        self,
        case: GeneratedCase,
        execution: CaseExecution,
        case_result: CaseResult,
    ) -> None:
        self.result.executions.append(execution)
        self.result.case_results.append(case_result)

        if execution.stage == "not_submitted" and self.result.stop_reason is None:
            self.result.stop_reason = (execution.error or "").removeprefix(NOT_SUBMITTED) or (
                "Further submissions stopped."
            )

        self.checkpoint()

        if not execution.processed:
            # Nothing was read back, so there is nothing to score; never report "0 leaks".
            self.logger.log(
                "anonymization",
                "Not assessed: " + (execution.error or "the analysis did not complete."),
                level="ERROR",
                case_id=case.case_id,
            )
            return

        leaks = [
            f"{item.item_id}({item.exposure.value})"
            for item in case_result.assessments
            if item.layer == Layer.CLOUD_OCR and item.classification == Classification.FN
        ]
        hidden = sum(
            item.layer == Layer.CLOUD_OCR and item.classification == Classification.FP
            for item in case_result.assessments
        )
        self.logger.log(
            "anonymization",
            f"Leaks: {len(leaks)}; over-masked: {hidden}.",
            level="WARNING" if leaks else "INFO",
            case_id=case.case_id,
            details={"leaks": leaks, "over_masked": hidden, "processed": execution.processed},
        )

    def generate_cases(self) -> None:
        self.result.cases = generate_documents(self.paths.documents, self.config)
        self.logger.log("generation", f"Generated {len(self.result.cases)} documents.")
        self.checkpoint()

    def execute_backend(self) -> None:
        self.logger.log(
            "run",
            "Real OCR calls may incur charges"
            + (" (and LLM calls, --ai-analysis is on)" if self.config.ai_analysis else "")
            + ". Documents and analyses remain on the backend.",
            level="WARNING",
        )
        token, email, password = get_credentials()

        with AnonymizationClient(
            self.config,
            access_token=token,
            email=email,
            password=password,
            on_event=self.logger,
            transport=self.transport,
        ) as backend:
            backend.check_health()
            backend.authenticate()

            run_anonymization(
                self.result.cases,
                backend,
                self.paths,
                download_images=self.config.download_images,
                on_case_completed=self.case_completed,
            )

        self.result.status = RunStatus.ABORTED if self.result.stop_reason else RunStatus.COMPLETED

    def execute(self) -> None:
        self.logger.log(
            "run",
            "Anonymization benchmark started"
            + (" (handwriting only)." if self.config.handwriting else "."),
            details={
                "output_directory": str(self.paths.root),
                "seed": self.config.seed,
                "handwriting": self.config.handwriting,
                "document_count": self.config.document_count,
                "control_count": self.config.control_count,
            },
        )
        self.checkpoint()
        self.generate_cases()

        if self.config.generate_only:
            self.result.status = RunStatus.GENERATION_ONLY
            self.logger.log("run", "Generation only; backend was not contacted.")
        else:
            self.execute_backend()

    def finalize(self) -> None:
        self.result.finished_at = utc_now()
        self.result.elapsed_seconds = round(time.monotonic() - self.started, 3)

        try:
            self.checkpoint()

            if self.result.stop_reason:
                self.logger.log("run", self.result.stop_reason, level="ERROR")

            if not any(item.processed for item in self.result.executions):
                if not self.config.generate_only:
                    self.logger.log("chart", "Chart skipped: no document was processed.")
            else:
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

            self.checkpoint()
        except Exception as exc:
            self.output_error = True
            write_error(f"Final output error: {type(exc).__name__}: {exc}")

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

        if self.chart_path is not None and self.config.preview_chart:
            try:
                open_chart(self.chart_path)
            except Exception as exc:
                write_error(f"Chart saved; preview unavailable: {exc}")

        if self.interrupted:
            return 130

        return 1 if failures else 0

    def run_failures(self) -> list[str]:
        """Problems of the run itself, which fail it whatever the metrics say."""

        failures: list[str] = []

        if self.interrupted:
            failures.append("Run interrupted by user.")

        if self.fatal_error:
            failures.append(f"Run aborted: {self.result.stop_reason or 'unexpected error'}")

        if self.output_error:
            failures.append("Results or chart could not be saved.")

        return failures


def _metric_line(label: str, metrics: dict[str, Any], *, hide: bool) -> str:
    if hide:
        return (
            f"    {label:<21} hidden {metrics['tp']:>4} / {metrics['to_hide']:<4}"
            f" {format_percentage(metrics['recall']):>8}"
            f"   full {metrics['fn_full']:>3}   partial {metrics['fn_partial']:>3}"
        )
    return (
        f"    {label:<21} readable {metrics['tn']:>4} / {metrics['to_keep']:<4}"
        f" {format_percentage(metrics['preservation']):>8}   over-masked {metrics['fp']:>3}"
    )


def _writing_lines(name: str, layer: dict[str, Any]) -> list[str]:
    """Handwritten versus printed values, and the handwritten ones per font."""

    lines = [f"[{name}] handwritten vs printed (personal data hidden / required text kept):"]

    for writing in ("handwritten", "printed"):
        metrics = layer["by_writing"].get(writing)
        if metrics is None:
            continue
        if metrics["to_hide"]:
            lines.append(_metric_line(f"{writing} personal", metrics, hide=True))
        if metrics["to_keep"]:
            lines.append(_metric_line(f"{writing} required", metrics, hide=False))

    if layer["by_hand"]:
        lines.append(f"[{name}] handwritten values per handwriting font:")
        for hand, metrics in layer["by_hand"].items():
            if metrics["to_hide"]:
                lines.append(_metric_line(hand, metrics, hide=True))

    return lines


def _handwriting_lines(result: RunResult) -> list[str]:
    summary = handwriting_summary(result.cases, result.executions)

    if not summary["documents_with_styles"]:
        return ["[handwriting] the cloud OCR reported no handwriting styles."]

    lines = [
        (
            f"[handwriting] cloud OCR flagged {summary['handwritten_spans_left']} handwritten "
            f"spans left after masking in {summary['masked_documents_with_handwriting_left']} "
            f"documents; personal values among them: {summary['personal_read_as_handwriting']}"
            f" / {summary['personal_items']}"
        ),
    ]

    if summary["control_items"]:
        lines.append(
            "[handwriting] control documents: synthetic writing taken for handwriting in "
            f"{format_percentage(summary['control_rate'])} of {summary['control_items']} values"
        )

    return lines


def _layer_lines(name: str, layer: dict[str, Any]) -> list[str]:
    overall = layer["overall"]
    documents = layer["documents"]
    lines = [
        f"[{name}] recall: {format_percentage(overall['recall'])}"
        f"{format_interval(overall['recall_ci95'])} | full leaks: {overall['fn_full']}"
        f" | partial leaks: {overall['fn_partial']} | unknown: {overall['unknown']}",
        f"[{name}] preservation: {format_percentage(overall['preservation'])}"
        f"{format_interval(overall['preservation_ci95'])} | over-masked: {overall['fp']}"
        f" | documents without a full leak: {documents['without_full_leak']}"
        f" / {documents['assessed']}",
    ]

    for kind, metrics in layer["personal_by_kind"].items():
        lines.append(
            f"    {kind:<10} hidden {metrics['tp']:>4} / {metrics['to_hide']:<4}"
            f" {format_percentage(metrics['recall']):>8}{format_interval(metrics['recall_ci95'])}"
            f"   docs {metrics['documents']:>3}"
            f"   full {metrics['fn_full']:>3}   partial {metrics['fn_partial']:>3}"
        )

    control = layer.get("control_visibility")

    if control:
        lines.append(
            f"[{name}] control documents: personal data visible in "
            f"{format_percentage(control['preservation'])} of {control['to_keep']} values"
        )

    return lines


def _error_lines(result: RunResult) -> list[str]:
    failed = [item for item in result.executions if item.error and item.stage != "not_submitted"]
    skipped = sum(item.stage == "not_submitted" for item in result.executions)
    lines: list[str] = []

    if failed:
        lines.append(f"Failed on the backend or in transfer: {len(failed)}")
        lines.extend(f"  - {item.case_id}: {item.error}" for item in failed[:SUMMARY_ERROR_LIMIT])
        if len(failed) > SUMMARY_ERROR_LIMIT:
            lines.append(f"  ... {len(failed) - SUMMARY_ERROR_LIMIT} more in the JSON results")

    if skipped:
        lines.append(f"Not submitted after the run was stopped: {skipped}")

    return lines


def write_summary(paths: RunPaths, result: RunResult, failures: list[str]) -> None:
    processed = sum(item.processed for item in result.executions)
    requested = result.config.document_count + result.config.control_count
    lines = [
        "",
        f"Run status: {result.status.value}",
        f"Results: {paths.root}",
        f"Generated: {len(result.cases)} / {requested}; processed: {processed}",
        *_error_lines(result),
    ]

    if result.stop_reason:
        lines.append(f"Stop reason: {result.stop_reason}")

    if result.config.generate_only:
        if failures:
            lines.append("Generation: FAILED")
            lines.extend(f"  - {reason}" for reason in failures)
    else:
        for name, layer in summarize(result).items():
            lines.extend(_layer_lines(name, layer))
            if result.config.handwriting:
                lines.extend(_writing_lines(name, layer))

        if result.config.handwriting:
            lines.extend(_handwriting_lines(result))

        lines.append("Benchmark: " + ("FAILED" if failures else "PASSED"))
        lines.extend(f"  - {reason}" for reason in failures)

    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def _shown(case_ids: list[str]) -> str:
    return ", ".join(case_ids[:5]) + (" ..." if len(case_ids) > 5 else "")


def benchmark_failures(result: RunResult) -> list[str]:
    """Reasons why the run does not meet the configured thresholds; empty when it passes."""

    config = result.config
    failures: list[str] = []

    executions = {item.case_id: item for item in result.executions}
    case_ids = [case.case_id for case in result.cases]
    unprocessed = [
        case_id
        for case_id in case_ids
        if case_id not in executions or not executions[case_id].processed
    ]
    rejected = [
        case_id
        for case_id in case_ids
        if case_id in executions
        and executions[case_id].processed
        and executions[case_id].error is not None
    ]

    if unprocessed:
        failures.append(
            f"{len(unprocessed)} of {len(case_ids)} documents were not processed "
            f"({_shown(unprocessed)}); their values are counted as unknown."
        )

    if rejected:
        failures.append(
            f"{len(rejected)} processed documents were not scored because the backend's "
            f"options did not match the request ({_shown(rejected)})."
        )

    for name, layer in summarize(result).items():
        overall = layer["overall"]

        if overall["unknown"]:
            failures.append(
                f"{name}: {overall['unknown']} values could not be assessed "
                "(unprocessed documents or a missing output text)."
            )

        if overall["fn_full"] > config.max_full_leaks:
            failures.append(
                f"{name}: {overall['fn_full']} fully readable values "
                f"(allowed {config.max_full_leaks})."
            )

        if config.fail_on_partial and overall["fn_partial"]:
            failures.append(f"{name}: {overall['fn_partial']} partially readable values.")

        preservation = overall["preservation"]

        if preservation is not None and preservation < config.min_preservation:
            failures.append(
                f"{name}: preservation {format_percentage(preservation)} below "
                f"{format_percentage(config.min_preservation)}."
            )

        control = layer.get("control_visibility")

        if control and (control["preservation"] or 0) < config.min_preservation:
            failures.append(
                f"{name}: control documents show only "
                f"{format_percentage(control['preservation'])} of personal data; "
                "leak counts are not reliable."
            )

    return failures


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)

    try:
        config = build_config(args)
        paths = create_run_directory(args.output)
    except (ValueError, TypeError, OSError) as exc:
        write_error(f"Configuration error: {exc}")
        return 2

    return AnonymizationRunner(config, paths).run()


if __name__ == "__main__":
    raise SystemExit(main())
