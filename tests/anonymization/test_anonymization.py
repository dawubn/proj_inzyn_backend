"""Execute cases and score how well personal data is masked.

Scoring reads the texts that left the local machine: what the cloud OCR read
from the masked pages and, with AI analysis on, the prompt sent to the model.

This module is invoked by run.py. Importing or collecting it with pytest
does not submit documents or contact external services.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from tests.effectiveness.support.backend import FailureGuard

from .support.backend import AnonymizationClient, must_stop
from .support.models import CaseExecution, CaseResult, GeneratedCase, RunPaths, utc_now
from .support.scoring import evaluate_case

CaseCompletedHandler = Callable[[GeneratedCase, CaseExecution, CaseResult], None]

NOT_SUBMITTED = "Not submitted: "


def run_anonymization(
    cases: Iterable[GeneratedCase],
    backend: AnonymizationClient,
    paths: RunPaths,
    *,
    download_images: bool = True,
    on_case_completed: CaseCompletedHandler | None = None,
) -> tuple[list[CaseExecution], list[CaseResult]]:
    """Process each document once and score it immediately.

    After a failure that would repeat for every document, the remaining
    documents are recorded as not submitted instead of disappearing.
    KeyboardInterrupt propagates to run.py.
    """

    selected = list(cases)
    identifiers = [case.case_id for case in selected]

    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Generated cases contain duplicate case IDs.")

    executions: list[CaseExecution] = []
    results: list[CaseResult] = []
    stop_reason: str | None = None
    guard = FailureGuard()

    for case in selected:
        if stop_reason is None:
            execution = backend.process_anonymization(case, paths, download_images=download_images)
        else:
            now = utc_now()
            execution = CaseExecution(
                case_id=case.case_id,
                document_type=case.document_type,
                stage="not_submitted",
                error=f"{NOT_SUBMITTED}{stop_reason}",
                started_at=now,
                finished_at=now,
            )

        result = evaluate_case(case, execution)
        executions.append(execution)
        results.append(result)

        if stop_reason is None:
            if must_stop(execution):
                stop_reason = execution.error or "Backend failure requires stopping submissions."
            else:
                stop_reason = guard.stop_reason(
                    analysis_failed=execution.analysis_failed, error=execution.error
                )

        if on_case_completed is not None:
            on_case_completed(case, execution, result)

    return executions, results
