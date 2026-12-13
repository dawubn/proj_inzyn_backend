"""Persist anonymization results; JSON writing is shared with the effectiveness benchmark."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from tests.effectiveness.support import results as shared
from tests.effectiveness.support.stats import wilson_interval

from .models import CaseResult, Layer, LogEvent, RunPaths, RunResult
from .scoring import all_assessments, handwriting_summary, scored_layers, summarize_layer

DEFAULT_RESULT_DIRECTORY = Path(__file__).resolve().parents[1] / "result"
SCHEMA_VERSION = "1.0"
LOG_WARNING_INTERVAL = 15.0

METRICS_SCOPE = {
    "unit": "value: one piece of personal data or required text in one document",
    "recall": "tp / (tp + fn); partially readable personal data counts as a leak",
    "full_leak_rate": "fn_full / (tp + fn); every critical fragment readable",
    "preservation": "tn / (tn + fp); text that had to stay readable and did",
    "ci95": (
        "Wilson interval with n = number of documents: values of one document are "
        "correlated, so each document counts as one trial (conservative, monotonic)"
    ),
    "layers": {
        Layer.CLOUD_OCR.value: "text the cloud OCR read from the masked pages",
        Layer.LLM_PROMPT.value: "text sent to the language model (only with --ai-analysis)",
    },
    "groups": {
        "personal": "personal data of selected categories: must be hidden",
        "unselected": "personal data of categories turned off: must stay readable",
        "context": "titles, captions, dates, amounts and clauses: must stay readable",
        "control": "documents sent with anonymization off: shows that leaks would be seen",
    },
    "writing": {
        "by_writing": "values written by hand (pictures of ink) versus printed",
        "by_hand": "handwritten values per handwriting font of the document",
        "handwriting": (
            "only with --handwriting: what the cloud OCR itself flagged as handwritten "
            "(styles[].isHandwritten), on masked and on control documents"
        ),
    },
    "note": (
        "A value is readable when its words or digits can be found in the output text. "
        "Spacing, separators and diacritics are ignored. Words of 5+ letters tolerate one "
        "misread letter; numbers never do, except identifiers of 9+ characters, which "
        "tolerate one misread character. Mask labels such as "
        "[UTAJNIONO: PESEL] are removed before searching. Dates stay visible by design "
        "of the backend (it masks no dates, even with the 'date' category selected) and "
        "are scored as required text."
    ),
}


def create_run_directory(base_directory: Path | None = None) -> RunPaths:
    paths = shared.create_run_directory(base_directory or DEFAULT_RESULT_DIRECTORY)
    return RunPaths(root=paths.root)


def _index(items: list[Any], name: str) -> dict[str, Any]:
    indexed: dict[str, Any] = {}

    for item in items:
        if item.case_id in indexed:
            raise ValueError(f"Duplicate case {item.case_id!r} in {name}.")
        indexed[item.case_id] = item

    return indexed


def summarize(result: RunResult) -> dict[str, Any]:
    assessments = all_assessments(result.case_results)
    layers = sorted(
        {layer for case in result.cases for layer in scored_layers(case)},
        key=list(Layer).index,
    )
    return {layer.value: summarize_layer(assessments, layer) for layer in layers}


# Confusion table labels for answers that are not the classifier's own detection.
FALLBACK = "(fallback)"
UNVERIFIED = "(confidence not reported)"


def _classification_summary(result: RunResult) -> dict[str, Any]:
    """Document type the backend detected compared with the generated type.

    The benchmark sends the true type on upload, and the backend returns it with
    confidence 0.0 when it cannot classify the document itself (no OCR text, a
    classifier error, too few keyword cues). Such an echo is not a detection: it is
    counted as a fallback, never as correct. Without a reported confidence an echo
    cannot be told from a detection, so those documents are not counted as correct
    either.
    """

    cases = _index(result.cases, "cases")
    processed = 0
    classified = 0
    correct = 0
    fallback = 0
    unverified = 0
    not_reported = 0
    confusion: dict[str, dict[str, int]] = {}

    for item in result.executions:
        if not item.processed or item.case_id not in cases:
            continue

        expected = shared.normalize_document_type(cases[item.case_id].document_type) or ""
        detected = shared.normalize_document_type(item.detected_document_type)
        confidence = item.classification_confidence
        processed += 1

        if detected is None:
            not_reported += 1
            label = shared.NOT_REPORTED
        elif confidence is None:
            unverified += 1
            label = UNVERIFIED
        elif confidence <= 0:
            fallback += 1
            label = FALLBACK
        else:
            classified += 1
            correct += int(detected == expected)
            label = detected

        row = confusion.setdefault(expected, {})
        row[label] = row.get(label, 0) + 1

    return {
        "processed": processed,
        "classified": classified,
        "correct": correct,
        "fallback": fallback,
        "unverified": unverified,
        "not_reported": not_reported,
        # Fallbacks and unverified answers count as not detected.
        "accuracy": correct / processed if processed else None,
        "accuracy_ci95": wilson_interval(correct, processed),
        # Accuracy of the documents the classifier really decided.
        "accuracy_when_classified": correct / classified if classified else None,
        "accuracy_when_classified_ci95": wilson_interval(correct, classified),
        "confusion": dict(sorted(confusion.items())),
        "note": (
            "Document type detected from masked pages; masking may hide the cues. "
            "The true type is sent on upload and echoed with confidence 0.0 when the "
            "backend cannot classify: such answers are counted as fallback, not correct."
        ),
    }


def build_result_payload(result: RunResult) -> dict[str, Any]:
    cases = _index(result.cases, "cases")
    executions = _index(result.executions, "executions")
    case_results: dict[str, CaseResult] = _index(result.case_results, "case_results")

    unknown = (executions.keys() | case_results.keys()) - cases.keys()

    if unknown:
        raise ValueError("Unknown case IDs: " + ", ".join(sorted(unknown)))

    documents = []

    for case in result.cases:
        execution = executions.get(case.case_id)
        case_result = case_results.get(case.case_id)
        documents.append(
            {
                "case_id": case.case_id,
                "document_type": case.document_type,
                "filename": case.filename,
                "variant": case.variant,
                "options": case.options,
                "metadata": case.metadata,
                "items": case.items,
                "document_text": case.text,
                "execution": execution,
                "labels_found": case_result.labels_found if case_result else None,
                "assessments": case_result.assessments if case_result else None,
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "configuration": result.config,
        "execution": {
            "status": result.status,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "elapsed_seconds": result.elapsed_seconds,
            "stop_reason": result.stop_reason,
            "documents_requested": result.config.document_count + result.config.control_count,
            "documents_generated": len(result.cases),
            "documents_recorded": len(result.executions),
            "documents_processed": sum(item.processed for item in result.executions),
            "errors": [
                {
                    "case_id": item.case_id,
                    "stage": item.stage,
                    "error": item.error,
                    "image_error": item.image_error,
                }
                for item in result.executions
                if item.error or item.image_error
            ],
        },
        "summary": summarize(result),
        "handwriting": (
            handwriting_summary(result.cases, result.executions)
            if result.config.handwriting
            else None
        ),
        "classification": _classification_summary(result),
        "metrics_scope": METRICS_SCOPE,
        "documents": documents,
    }


def build_log_payload(result: RunResult) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "configuration": result.config,
        "status": result.status,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "elapsed_seconds": result.elapsed_seconds,
        "stop_reason": result.stop_reason,
        "events": result.events,
    }


def _write_warning(message: str) -> None:
    sys.stderr.write(f"WARNING: {message}\n")
    sys.stderr.flush()


def save_results(paths: RunPaths, result: RunResult) -> None:
    # Result snapshot failures remain fatal: do not silently lose results.
    shared.save_json(paths.result, build_result_payload(result))

    try:
        shared.save_json(paths.log, build_log_payload(result))
    except OSError as exc:
        _write_warning(f"Log snapshot could not be replaced: {exc}")


class RunLogger:
    def __init__(self, paths: RunPaths, result: RunResult, *, console: bool = True) -> None:
        self.paths = paths
        self.result = result
        self.console = console
        self._last_flush_warning = 0.0

    def __call__(self, event: LogEvent) -> None:
        self.result.events.append(event)

        if self.console:
            case = f" [{event.case_id}]" if event.case_id else ""
            sys.stdout.write(
                f"[{event.timestamp}] {event.level} [{event.stage}]{case} {event.message}\n"
            )
            sys.stdout.flush()

        self.flush()

    def log(
        self,
        stage: str,
        message: str,
        *,
        level: str = "INFO",
        case_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self(
            LogEvent(
                stage=stage,
                message=message,
                level=level,
                case_id=case_id,
                details=details or {},
            )
        )

    def flush(self) -> None:
        try:
            shared.save_json(self.paths.log, build_log_payload(self.result))
        except OSError as exc:
            now = time.monotonic()

            if now - self._last_flush_warning >= LOG_WARNING_INTERVAL:
                _write_warning(
                    f"Log write failed; events remain in memory. Next flush will retry. {exc}"
                )
                self._last_flush_warning = now
