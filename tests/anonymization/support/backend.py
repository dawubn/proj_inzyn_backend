"""HTTP client for the anonymization benchmark.

Builds on the effectiveness client (authentication, uploads, polling, logging)
and adds the analysis options and the download of redacted page previews.
"""

from __future__ import annotations

import mimetypes
import time
from pathlib import Path
from typing import Any

from tests.effectiveness.support.backend import (
    AnalysisFailedError,
    BackendClient,
    BackendError,
    check_ai_analysis,
)

from .catalog import CATEGORIES
from .models import CaseExecution, GeneratedCase, JsonObject, RunPaths, utc_now
from .scoring import handwritten_spans, layer_texts

PREVIEW_SIZE = "lg"


class OptionsMismatchError(BackendError):
    """The backend ran the analysis with different options than requested."""


def expected_options(case: GeneratedCase) -> JsonObject:
    options = case.options
    categories = list(options.categories) if options.categories is not None else list(CATEGORIES)
    return {
        "anonymization_enabled": options.anonymize,
        "redaction_categories": categories if options.anonymize else [],
        "ai_analysis_enabled": options.ai_analysis,
    }


def check_options(case: GeneratedCase, applied: Any) -> JsonObject:
    """Options echoed by the backend; raises when they are missing or differ.

    Scoring a document against categories it was not processed with would turn
    correct behaviour into leaks. Categories are compared as sets: their order
    carries no meaning.
    """

    if not isinstance(applied, dict):
        raise OptionsMismatchError("Backend did not report the analysis options it applied.")

    expected = expected_options(case)
    actual = {key: applied.get(key) for key in expected}
    categories = actual["redaction_categories"]

    if (
        actual["anonymization_enabled"] != expected["anonymization_enabled"]
        or actual["ai_analysis_enabled"] != expected["ai_analysis_enabled"]
        or not isinstance(categories, list)
        or set(categories) != set(expected["redaction_categories"])
    ):
        raise OptionsMismatchError(f"Requested options {expected}, backend applied {actual}.")

    return dict(applied)


def classification_confidence(payload: JsonObject) -> float | None:
    """Classifier confidence from the analysis payload; None when it is not reported.

    The backend returns the document type sent on upload, with confidence 0.0, when it
    cannot classify the document itself, so that type must not count as a detection.
    """

    value = payload.get("classification_confidence")

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None

    return float(value)


def image_extension(media_type: str) -> str:
    """File extension for a preview's content type, e.g. image/webp -> .webp."""

    known = {"image/webp": ".webp", "image/png": ".png", "image/jpeg": ".jpg"}
    return known.get(media_type) or mimetypes.guess_extension(media_type) or ".img"


class AnonymizationClient(BackendClient):
    def download_redacted_pages(
        self,
        analysis_id: str,
        directory: Path,
        *,
        case_id: str,
    ) -> list[Path]:
        manifest = self._json_object(
            self._request("GET", f"/api/v1/redactions/{analysis_id}/pages", case_id=case_id)
        )

        if "redacted" not in (manifest.get("variants") or []):
            raise BackendError("Redacted page previews are unavailable.")

        directory.mkdir(parents=True, exist_ok=True)
        saved: list[Path] = []

        for page in manifest.get("pages") or []:
            number = page.get("page") if isinstance(page, dict) else None

            if not isinstance(number, int) or number < 1:
                raise BackendError("Page manifest contains an invalid page number.")

            response = self._request(
                "GET",
                f"/api/v1/redactions/{analysis_id}/pages/{number}/image",
                case_id=case_id,
                quiet=True,
                params={"variant": "redacted", "size": PREVIEW_SIZE},
            )
            media_type = response.headers.get("content-type", "").split(";", 1)[0].strip()

            if not media_type.startswith("image/"):
                raise BackendError(f"Page preview has unexpected type {media_type!r}.")

            destination = directory / f"{case_id}_page{number}{image_extension(media_type)}"

            if destination.exists():
                raise FileExistsError(f"Refusing to overwrite: {destination}")

            temporary = destination.with_name(destination.name + ".tmp")

            try:
                temporary.write_bytes(response.content)
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)

            saved.append(destination)

        return saved

    def process_anonymization(
        self,
        case: GeneratedCase,
        paths: RunPaths,
        *,
        download_images: bool = True,
    ) -> CaseExecution:
        """Run one document through the pipeline; failures are returned, not raised.

        KeyboardInterrupt is deliberately allowed to propagate.
        """

        started = time.monotonic()
        execution = CaseExecution(case_id=case.case_id, document_type=case.document_type)

        self._emit(
            "document",
            "Document processing started.",
            case_id=case.case_id,
            details={
                "document_type": case.document_type,
                "variant": case.variant.value,
                "options": case.options.query_params(),
            },
        )

        try:
            execution.stage = "authentication"
            self.authenticate()

            execution.stage = "upload"
            execution.document_id = self.upload_document(case, paths.documents)

            execution.stage = "trigger"
            execution.analysis_id = self.trigger_analysis(
                execution.document_id,
                case_id=case.case_id,
                options=case.options.query_params(),
            )

            execution.stage = "processing"
            payload = self.poll_analysis(execution.analysis_id, case_id=case.case_id)
            execution.processed = True

            execution.stage = "options"
            execution.options_applied = check_options(case, payload.get("options"))
            check_ai_analysis(payload, case.options.ai_analysis)
            detected = payload.get("detected_document_type")
            execution.detected_document_type = detected if isinstance(detected, str) else None
            execution.classification_confidence = classification_confidence(payload)
            execution.layer_texts = {
                str(layer): text for layer, text in layer_texts(payload).items()
            }
            execution.handwritten_spans = handwritten_spans(payload)

            if download_images:
                execution.stage = "images"
                try:
                    execution.page_images = self.download_redacted_pages(
                        execution.analysis_id, paths.redacted, case_id=case.case_id
                    )
                except Exception as exc:
                    execution.image_error = f"{type(exc).__name__}: {exc}"
                    self._emit(
                        "images",
                        "Redacted page download failed.",
                        case_id=case.case_id,
                        level="ERROR",
                        details={"error": execution.image_error},
                    )

            execution.stage = "finished"

        except Exception as exc:
            execution.error = f"{execution.stage}: {type(exc).__name__}: {exc}"
            execution.analysis_failed = isinstance(exc, AnalysisFailedError)
            self._emit(
                execution.stage,
                "Document processing failed.",
                case_id=case.case_id,
                level="ERROR",
                details={"error": execution.error, "stop_submissions": must_stop(execution)},
            )

        finally:
            execution.finished_at = utc_now()
            execution.elapsed_seconds = round(time.monotonic() - started, 3)

        return execution


def must_stop(execution: CaseExecution) -> bool:
    """Avoid further submissions after failures that would repeat for every document.

    An analysis the backend finished as failed does not stop the run on its own:
    its processing slot is free, and the next document may well succeed.
    Repeated failures are handled by run_anonymization.
    """

    if execution.error is None or execution.analysis_failed:
        return False

    return execution.stage in {"authentication", "trigger", "options"} or (
        execution.stage == "processing" and not execution.processed
    )
