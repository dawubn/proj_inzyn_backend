"""
Celery task: full OCR pipeline and legal processing via Azure LLM.

Cancellation is checked between stages. Running external calls are allowed
to return before cancellation is confirmed and the owner's slot is released.
"""

from __future__ import annotations

import re
import shutil
import uuid
from bisect import bisect_right
from collections import defaultdict
from datetime import UTC, datetime
from itertools import groupby, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from celery import Task
from sqlalchemy.orm import Session

from app.enums.admin import AnalysisStage, StageSkipReason
from app.enums.analysis import TERMINAL_STATUSES, AnalysisStatus, ProcessingStage
from app.enums.document import DocumentStatus, DocumentType
from app.models.document import Document
from app.models.document_analysis import DocumentAnalysis
from app.schemas.analysis_options import ALL_REDACTION_CATEGORIES, AnalysisOptions
from app.services.analysis_policy import completed, skipped
from app.services.formal_report import coerce_document_type
from app.services.formal_validation import FormalDocumentExtractor
from app.services.redaction_rules import scrub_text
from app.services.system_settings import is_model_blocked_sync, load_stage_flags_sync
from app.tasks.analysis import _validate_and_save_report
from app.tasks.celery_app import celery_app
from app.tasks.local_ocr import (
    _cancellation_requested,
    _finish_cancellation,
    _lock_analysis,
    _update_document_status,
)

if TYPE_CHECKING:
    from openai import AzureOpenAI
    from structlog.stdlib import BoundLogger

    from app.adapters.azure_ocr import OCRResult
    from app.services.formal_validation import FormalExtractionResult

logger = structlog.get_logger(__name__)

_FUZZY_MATCH_THRESHOLD = 0.7
_TOKEN_RE = re.compile(r"\w+")


class _ProcessingStoppedError(Exception):
    """Internal control flow; must not trigger a Celery retry."""

    def __init__(self, processing_status: str) -> None:
        super().__init__(processing_status)
        self.processing_status = processing_status


_MIN_POLYGON_COORDINATES = 8


def _extract_azure_words(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep the legacy preview-word contract while sourcing every word from Azure.

    The pipeline sends TIFF images, for which Azure returns pixel coordinates.
    Unknown coordinate units are omitted rather than projected incorrectly.
    """
    words: list[dict[str, Any]] = []
    for index, page in enumerate(raw.get("pages") or []):
        if page.get("unit") != "pixel":
            continue
        width, height = page.get("width"), page.get("height")
        lines = page.get("lines") or []
        line_index = _azure_line_index(lines)
        for word_index, word in enumerate(page.get("words") or []):
            polygon = word.get("polygon") or []
            if len(polygon) < _MIN_POLYGON_COORDINATES or not all(
                isinstance(v, int | float) for v in polygon
            ):
                continue
            xs, ys = polygon[::2], polygon[1::2]
            entry = {
                "id": f"az{len(words)}",
                "text": word.get("content", ""),
                "page": page.get("pageNumber", page.get("page_number", index + 1)),
                "source": "azure_ocr",
                "confidence": word.get("confidence"),
                "bbox": {
                    "x": min(xs),
                    "y": min(ys),
                    "width": max(xs) - min(xs),
                    "height": max(ys) - min(ys),
                },
            }
            if (
                isinstance(width, int | float)
                and isinstance(height, int | float)
                and width > 0
                and height > 0
            ):
                entry["nbbox"] = {
                    "x": min(xs) / width,
                    "y": min(ys) / height,
                    "width": (max(xs) - min(xs)) / width,
                    "height": (max(ys) - min(ys)) / height,
                }
            entry["line"] = _azure_word_line(word, lines, word_index, line_index)
            words.append(entry)
    return words


def _azure_line_index(
    lines: list[dict[str, Any]],
) -> tuple[list[int], list[tuple[int, int, int]]] | None:
    spans = sorted(
        (span.get("offset", 0), span.get("offset", 0) + span.get("length", 0), index)
        for index, line in enumerate(lines)
        for span in line.get("spans") or []
        if span.get("length", 0) > 0
    )
    if any(left[1] > right[0] for left, right in pairwise(spans)):
        # Ambiguous spans retain Azure's original line order.
        return None
    return [span[0] for span in spans], spans


def _azure_word_line(
    word: dict[str, Any],
    lines: list[dict[str, Any]],
    word_index: int,
    line_index: tuple[list[int], list[tuple[int, int, int]]] | None,
) -> str:
    offset = (word.get("span") or {}).get("offset")
    if isinstance(offset, int):
        if line_index is not None:
            starts, spans = line_index
            position = bisect_right(starts, offset) - 1
            if position >= 0 and offset < spans[position][1]:
                return f"line-{spans[position][2]}"
        else:
            for index, line in enumerate(lines):
                for span in line.get("spans") or []:
                    start = span.get("offset", 0)
                    if start <= offset < start + span.get("length", 0):
                        return f"line-{index}"
    return f"word-{word_index}"


def _build_paged_text(ocr_result: OCRResult) -> str:
    """Join OCR lines page by page with explicit page markers."""
    if not ocr_result.pages:
        return str(ocr_result.text_content)

    return "\n\n".join(
        f"[Strona {page.page_number}]\n" + "\n".join(page.lines) for page in ocr_result.pages
    )


def _unmasked_handwriting(raw: dict[str, Any]) -> int:
    """Handwritten spans reported by Azure that do not carry a redaction label."""
    content = str(raw.get("content") or "")
    count = 0
    for style in raw.get("styles") or []:
        if not style.get("isHandwritten", style.get("is_handwritten")):
            continue
        for span in style.get("spans") or []:
            start = int(span.get("offset", 0))
            text = content[start : start + int(span.get("length", 0))]
            if text.strip() and "UTAJN" not in text.upper():
                count += 1
    return count


def _normalize_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _best_window_match(
    ref_tokens: list[str],
    words: list[dict[str, Any]],
) -> tuple[float, list[dict[str, Any]]]:
    """Find the run of consecutive words most similar to the reference phrase."""
    from difflib import SequenceMatcher

    window = len(ref_tokens)
    word_texts = [" ".join(_normalize_tokens(word["text"])) for word in words]
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(" ".join(ref_tokens))

    best_ratio = 0.0
    best_words: list[dict[str, Any]] = []

    for start in range(max(len(words) - window + 1, 1)):
        matcher.set_seq1(" ".join(word_texts[start : start + window]))
        floor = max(best_ratio, _FUZZY_MATCH_THRESHOLD)

        if matcher.real_quick_ratio() <= floor or matcher.quick_ratio() <= floor:
            continue

        ratio = matcher.ratio()
        if ratio > floor:
            best_ratio = ratio
            best_words = words[start : start + window]

    return best_ratio, best_words


def _map_error_to_bbox(
    text_reference: str,
    tesseract_words: list[dict[str, Any]],
    page: int | None = None,
) -> dict[str, Any] | None:
    """
    Find the Tesseract bbox covering the error text_reference.

    The page suggested by the LLM is searched first.
    Other pages are searched only if nothing matches there.
    """
    ref_tokens = _normalize_tokens(text_reference)
    if not ref_tokens or ref_tokens == ["brak"]:
        return None

    words_by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for word in tesseract_words:
        if _normalize_tokens(word["text"]):
            words_by_page[word["page"]].append(word)

    matched: list[dict[str, Any]] = []

    if page is not None and page in words_by_page:
        _, matched = _best_window_match(ref_tokens, words_by_page[page])

    if not matched:
        best_ratio = 0.0

        for page_num, page_words in words_by_page.items():
            if page_num == page:
                continue

            ratio, page_match = _best_window_match(ref_tokens, page_words)
            if ratio > best_ratio:
                best_ratio = ratio
                matched = page_match

    if not matched:
        return None

    match: dict[str, Any] = {
        "id": matched[0]["id"],
        "bbox": _union_bbox([word["bbox"] for word in matched], digits=None),
        "page": matched[0]["page"],
    }

    if all("nbbox" in word for word in matched):
        # Keep one normalized rectangle per text line.
        match["rects"] = [
            _union_bbox([word["nbbox"] for word in line_words], digits=5)
            for _, line_words in groupby(
                matched,
                key=lambda word: word.get("line"),
            )
        ]

    return match


def _union_bbox(
    boxes: list[dict[str, Any]],
    digits: int | None,
) -> dict[str, Any]:
    x0 = min(box["x"] for box in boxes)
    y0 = min(box["y"] for box in boxes)
    x1 = max(box["x"] + box["width"] for box in boxes)
    y1 = max(box["y"] + box["height"] for box in boxes)

    union = {
        "x": x0,
        "y": y0,
        "width": x1 - x0,
        "height": y1 - y0,
    }

    if digits is None:
        return union

    return {key: round(value, digits) for key, value in union.items()}


def _map_legal_errors(
    errors: list[dict[str, Any]],
    tesseract_words: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach word coordinates and viewer locations to legal analysis errors."""
    mapped_errors: list[dict[str, Any]] = []

    for error in errors:
        error_copy = error.copy()
        text_ref = error.get("text_reference", "")

        if text_ref:
            bbox_match = _map_error_to_bbox(
                text_ref,
                tesseract_words,
                error.get("page"),
            )
            if bbox_match:
                error_copy["bbox"] = bbox_match["bbox"]
                error_copy["word_id"] = bbox_match["id"]
                error_copy["page"] = bbox_match["page"]

                if bbox_match.get("rects"):
                    error_copy["locations"] = [
                        {
                            "page": bbox_match["page"],
                            "rects": bbox_match["rects"],
                        }
                    ]

        mapped_errors.append(error_copy)

    return mapped_errors


def _warm_page_previews(
    file_path: Path,
    mime_type: str,
    analysis_id: str,
    log: BoundLogger,
) -> None:
    """Pre-render viewer previews; failures are not fatal."""
    from app.services.page_preview import PagePreviewService

    try:
        PagePreviewService(file_path, mime_type, analysis_id).warm()
    except Exception:
        log.exception("Page preview warm-up failed")


def _get_db_session() -> Session:
    """Create a synchronous DB session for Celery workers."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.config import settings

    sync_url = settings.DATABASE_URL.replace("+asyncpg", "+psycopg2")
    engine = create_engine(sync_url)
    return sessionmaker(bind=engine)()


def _checkpoint(
    session: Session,
    analysis_id: uuid.UUID,
    task_id: str,
) -> DocumentAnalysis:
    """
    Refresh and lock processing state.

    The caller must commit or roll back before starting expensive work.
    """
    analysis = _lock_analysis(session, analysis_id)

    if analysis is None:
        session.rollback()
        raise _ProcessingStoppedError("not_found")

    if analysis.status in TERMINAL_STATUSES:
        processing_status = str(analysis.status)
        session.rollback()
        raise _ProcessingStoppedError(processing_status)

    if analysis.task_id and analysis.task_id != task_id:
        session.rollback()
        raise _ProcessingStoppedError("stale_task")

    if _cancellation_requested(analysis):
        _finish_cancellation(session, analysis)
        raise _ProcessingStoppedError("cancelled")

    if analysis.status == AnalysisStatus.QUEUED:
        session.rollback()
        raise _ProcessingStoppedError("not_dispatched")

    return analysis


def _build_legal_analysis_prompt(
    ocr_text: str,
    filename: str,
    page_count: int,
) -> str:
    """Build a structured prompt for Azure LLM legal analysis."""
    return f"""Jesteś prawnikiem specjalizującym się w prawie polskim. Przeanalizuj poniższy dokument:

Dokument: {filename}
Liczba stron: {page_count}
Początek każdej strony oznaczono znacznikiem [Strona N].

---
{ocr_text}
---

Proszę przeanalizować CAŁY dokument (wszystkie strony) z perspektywy prawa polskiego i udzielić:

1. **Podsumowanie**: Krótkie podsumowanie celu i zawartości całego dokumentu
2. **Błędy/Braki**: Co jest złego, brakuje lub jest nieprawidłowe w dokumencie, na każdej ze stron.
DLA KAŻDEGO BŁĘDU podaj dokładny fragment tekstu z dokumentu do którego się odnosi (text_reference)
oraz numer strony, na której występuje (page).
3. **Przepisy prawne**: Jakie przepisy, regulacje lub normy prawne mają zastosowanie do treści
wszystkich stron dokumentu

Odpowiedź sformatuj jako JSON z dokładnie tymi kluczami:
{{
  "summary": "...",
  "errors": [
    {{
      "issue": "opis błędu/braku",
      "text_reference": "dokładny fragment tekstu z dokumentu do którego się odnosi",
      "page": 1,
      "severity": "critical|high|medium"
    }}
  ],
  "applicable_laws": [
    {{
      "law": "nazwa przepisu",
      "description": "opis zastosowania",
      "reference": "artykuł/paragraf"
    }}
  ]
}}

WAŻNE:
- text_reference MUSI być dokładnym fragmentem z dokumentu, bez znaczników [Strona N]
- page to numer strony ze znacznika [Strona N]; dla braków wskaż stronę, na której
  dany element powinien się znaleźć
- Jeśli brakuje czegoś (np. daty), wpisz "brak" lub wskaż gdzie powinna być
- Odpowiadaj TYLKO poprawnym JSON, bez dodatkowego tekstu
- Dokument zawiera elementy utajnione (np. [UTAJNIONO]), które oznaczają usunięte dane wrażliwe. Nie uwzględniaj tego w analizie błędów."""


def _classify_document(
    text_content: str,
    fallback_type: DocumentType,
    fallback_confidence: float,
    log: BoundLogger,
) -> tuple[DocumentType, float]:
    """Run the classifier and retain the extraction fallback on failure."""
    if not text_content:
        return fallback_type, fallback_confidence

    from app.services.classification import ClassificationService

    try:
        document_type, confidence, _ = ClassificationService().classify(text_content)
        log.info(
            "Document classified",
            document_type=document_type,
            confidence=round(confidence, 4),
        )
    except Exception as exc:
        log.warning("Classification fallback used", reason=str(exc))
        return fallback_type, fallback_confidence
    else:
        return document_type, confidence


def _get_document_or_raise(
    session: Session,
    document_id: uuid.UUID,
) -> Document:
    """Return the document or raise if it does not exist."""
    document = session.get(Document, document_id)
    if document is None:
        raise FileNotFoundError(f"Document {document_id} not found")
    return document


def _ai_model_used(options: AnalysisOptions) -> str | None:
    """The deployment the legal analysis runs on, None when it does not run."""
    from app.core.config import settings

    if not options.ai_analysis_enabled or not settings.ai_analysis_available:
        return None
    return options.ai_model or settings.AZURE_OPENAI_DEFAULT_MODEL


def _enforce_anonymization(
    session: Session, options: AnalysisOptions, log: BoundLogger
) -> AnalysisOptions:
    """Mask every kind of data when an administrator made anonymization required after the
    user had turned it off and the analysis was queued."""
    anonymization = load_stage_flags_sync(session)[AnalysisStage.ANONYMIZATION]
    if options.anonymization_enabled or anonymization.user_can_skip:
        return options
    log.info("Anonymization required by an administrator, masking all data")
    return options.model_copy(
        update={
            "anonymization_enabled": True,
            "redaction_categories": list(ALL_REDACTION_CATEGORIES),
        }
    )


def _detect_document_type(
    session: Session,
    text_content: str,
    extraction: FormalExtractionResult,
    fallback_type: DocumentType,
    log: BoundLogger,
) -> tuple[DocumentType, float, bool]:
    """Type and confidence of the document, and whether automatic detection ran.

    When an administrator turned detection off, the type chosen by the user is used as it is.
    """
    if not load_stage_flags_sync(session)[AnalysisStage.TYPE_DETECTION].enabled:
        log.info("Type detection turned off by an administrator, skipping")
        return fallback_type, (0.0 if fallback_type == DocumentType.UNKNOWN else 1.0), False
    document_type, confidence = _classify_document(
        text_content, extraction.document_type, extraction.confidence, log
    )
    return document_type, confidence, True


def _legal_result(
    prompt: str,
    legal_analysis: dict[str, Any],
    errors: list[dict[str, Any]],
    options: AnalysisOptions,
    skip_reason: StageSkipReason | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "prompt": prompt,
        "summary": legal_analysis.get("summary", ""),
        "errors": errors,
        "applicable_laws": legal_analysis.get("applicable_laws", []),
        # True when the AI analysis was turned off (by the user or an administrator)
        "skipped": skip_reason
        in (
            StageSkipReason.DISABLED_BY_USER,
            StageSkipReason.DISABLED_BY_ADMIN,
            StageSkipReason.MODEL_DISABLED,
        ),
        # Deployment that produced the result, None when the analysis did not run
        "model": _ai_model_used(options) if skip_reason is None else None,
    }
    if skip_reason is not None:
        result["skip_reason"] = str(skip_reason)
    return result


def _ai_skip_reason(session: Session, options: AnalysisOptions) -> StageSkipReason | None:
    """Why the AI analysis does not run, checked right before the call; None when it runs."""
    from app.core.config import settings

    if not load_stage_flags_sync(session)[AnalysisStage.AI_ANALYSIS].enabled:
        return StageSkipReason.DISABLED_BY_ADMIN
    if not options.ai_analysis_enabled:
        return StageSkipReason.DISABLED_BY_USER
    if not settings.ai_analysis_available:
        return StageSkipReason.NOT_CONFIGURED
    model = _ai_model_used(options)
    if model is not None and is_model_blocked_sync(session, model):
        return StageSkipReason.MODEL_DISABLED
    return None


def _run_ai_analysis(  # noqa: PLR0913 - analysis inputs and the reason to skip it
    options: AnalysisOptions,
    ocr_text: str,
    page_count: int,
    original_filename: str,
    log: BoundLogger,
    skip_reason: StageSkipReason | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return the prompt and the result of the legal analysis, or empty ones when it is off."""
    model = None if skip_reason is not None else _ai_model_used(options)
    if model is None:
        log.info("AI analysis turned off or not configured, skipping", reason=skip_reason)
        return "", {"summary": "", "errors": [], "applicable_laws": []}

    prompt = _build_legal_analysis_prompt(ocr_text, original_filename, page_count)
    return prompt, _perform_legal_analysis(prompt, log, model)


@celery_app.task(  # type: ignore[misc]
    bind=True,
    name="app.tasks.legal_analysis.run_legal_analysis_task",
    max_retries=3,
    default_retry_delay=30,
)
def run_legal_analysis_task(
    self: Task,
    analysis_id: str,
    document_id: str,
) -> dict[str, Any]:
    """Run OCR, redaction, validation and LLM processing with cancellation."""
    from app.adapters.azure_ocr import AzureOCRAdapter
    from app.services.page_preview import redacted_path
    from app.services.redaction_service import RedactionService

    log = logger.bind(
        analysis_id=analysis_id,
        document_id=document_id,
        task_id=self.request.id,
    )
    log.info("Legal processing started")

    analysis_uuid = uuid.UUID(analysis_id)
    document_uuid = uuid.UUID(document_id)
    task_id = str(self.request.id)
    session = _get_db_session()

    temporary_output: Path | None = None

    try:
        analysis = _checkpoint(session, analysis_uuid, task_id)

        if analysis.document_id != document_uuid:
            raise ValueError("Document does not match the processing request")

        document = _get_document_or_raise(session, document_uuid)

        file_path = Path(document.storage_path)
        original_filename = document.original_filename
        content_type = document.mime_type
        fallback_type = coerce_document_type(document.document_type)

        if not file_path.exists():
            raise FileNotFoundError(f"File not found: {file_path}")

        analysis.task_id = task_id
        analysis.status = AnalysisStatus.IN_PROGRESS
        analysis.processing_stage = ProcessingStage.LOCAL_OCR
        analysis.processing_step = 1
        analysis.started_at = analysis.started_at or datetime.now(UTC)
        analysis.error_message = None
        document.status = DocumentStatus.PROCESSING

        params = dict(analysis.pipeline_params or {})
        options = AnalysisOptions.from_pipeline_params(params)
        pending_task = params.get("pending_task")
        if isinstance(pending_task, dict) and pending_task.get("task_id") == task_id:
            params.pop("pending_task", None)
            analysis.pipeline_params = params

        stages: dict[str, Any] = dict(analysis.stages or {})
        options = _enforce_anonymization(session, options, log)

        session.commit()

        log.info(
            "Analysis options",
            anonymization=options.anonymization_enabled,
            redaction_categories=[category.value for category in options.redaction_categories],
            ai_analysis=options.ai_analysis_enabled,
            ai_model=options.ai_model,
        )

        # Local OCR and redaction run without holding the owner lock.
        # With anonymization off the pages are only converted to the same format.
        redaction_result = RedactionService().anonymize_file(
            input_path=file_path,
            original_filename=original_filename,
            content_type=content_type,
            categories=options.redaction_categories,
        )
        temporary_output = Path(redaction_result.output_path)

        analysis = _checkpoint(session, analysis_uuid, task_id)
        analysis.processing_stage = ProcessingStage.REDACTION
        analysis.processing_step = 2
        stages[AnalysisStage.ANONYMIZATION] = (
            completed()
            if options.anonymization_enabled
            else skipped(StageSkipReason.DISABLED_BY_USER)
        )
        analysis.stages = dict(stages)
        session.commit()

        # Preserve this artifact for on-demand page previews.
        redacted_storage_path = redacted_path(file_path, analysis_id)
        shutil.move(str(temporary_output), str(redacted_storage_path))
        temporary_output = None

        log.info("Redacted file saved", path=str(redacted_storage_path))

        analysis = _checkpoint(session, analysis_uuid, task_id)
        analysis.processing_stage = ProcessingStage.AZURE_OCR
        analysis.processing_step = 3
        session.commit()

        adapter = AzureOCRAdapter()
        ocr_result = adapter.analyze_paged(
            redacted_storage_path.read_bytes(),
            "image/tiff",
        )

        analysis = _checkpoint(session, analysis_uuid, task_id)
        analysis.ocr_raw_result = ocr_result.raw
        tesseract_words = _extract_azure_words(ocr_result.raw)
        analysis.tesseract_words = tesseract_words  # Legacy column; words come from Azure.
        analysis.ocr_provider = ocr_result.provider
        analysis.status = AnalysisStatus.CLASSIFYING
        session.commit()

        log.info("Azure OCR completed", page_count=ocr_result.page_count)

        extraction = FormalDocumentExtractor().extract(
            ocr_result.raw,
            fallback_document_type=fallback_type,
        )
        text_content = str(extraction.fields.get("document_text", "")).strip()
        document_type, classification_confidence, detection_on = _detect_document_type(
            session, text_content, extraction, fallback_type, log
        )

        analysis = _checkpoint(session, analysis_uuid, task_id)
        analysis.detected_document_type = document_type.value
        analysis.classification_confidence = classification_confidence
        analysis.extracted_fields = extraction.fields
        analysis.status = AnalysisStatus.VALIDATING
        stages[AnalysisStage.TYPE_DETECTION] = (
            completed() if detection_on else skipped(StageSkipReason.DISABLED_BY_ADMIN)
        )
        analysis.stages = dict(stages)

        document = _get_document_or_raise(session, document_uuid)
        # A type the user chose is not a suggestion
        document.suggested_document_type = (
            document_type if detection_on else document.suggested_document_type
        )
        session.commit()

        analysis = _checkpoint(session, analysis_uuid, task_id)
        analysis.status = AnalysisStatus.IN_PROGRESS
        analysis.processing_step = 4
        # Checked right before the call: the stage or the model may have been turned off
        # by an administrator while the analysis waited in the queue
        ai_skip_reason = _ai_skip_reason(session, options)
        if ai_skip_reason is None:
            analysis.processing_stage = ProcessingStage.LLM_ANALYSIS
        session.commit()

        ocr_text = _build_paged_text(ocr_result)
        if options.anonymization_enabled:
            # Identifiers and names that the local masking missed are removed from the text
            ocr_text, leaks = scrub_text(
                ocr_text, redaction_result.name_stems, options.redaction_categories
            )
            log.info(
                "Cloud OCR text checked before LLM",
                redaction_leak_count=leaks,
                unmasked_handwriting=_unmasked_handwriting(ocr_result.raw),
            )
        prompt, legal_analysis = _run_ai_analysis(
            options, ocr_text, ocr_result.page_count, original_filename, log, ai_skip_reason
        )
        errors_with_bbox = _map_legal_errors(
            legal_analysis.get("errors", []),
            tesseract_words,
        )

        # A cancellation requested during the LLM call wins over result saving.
        analysis = _checkpoint(session, analysis_uuid, task_id)

        document = _get_document_or_raise(session, document_uuid)
        strict_rules = load_stage_flags_sync(session)[AnalysisStage.STRICT_RULES].enabled
        _validate_and_save_report(
            session,
            analysis,
            document,
            document_type,
            classification_confidence,
            extraction,
            strict_rules=strict_rules,
        )

        analysis.legal_analysis_result = _legal_result(
            prompt, legal_analysis, errors_with_bbox, options, ai_skip_reason
        )
        stages[AnalysisStage.AI_ANALYSIS] = (
            completed() if ai_skip_reason is None else skipped(ai_skip_reason)
        )
        stages[AnalysisStage.STRICT_RULES] = (
            completed() if strict_rules else skipped(StageSkipReason.DISABLED_BY_ADMIN)
        )
        analysis.stages = {str(key): value for key, value in stages.items()}
        analysis.status = AnalysisStatus.COMPLETED
        analysis.processing_stage = ProcessingStage.COMPLETED
        analysis.processing_step = 4
        analysis.finished_at = datetime.now(UTC)
        analysis.error_message = None

        _update_document_status(session, analysis, DocumentStatus.PROCESSED)
        session.commit()

        _warm_page_previews(
            file_path,
            content_type,
            analysis_id,
            log,
        )

        log.info("Legal processing completed")

    except _ProcessingStoppedError as stopped:
        log.info(
            "Legal processing stopped",
            processing_status=stopped.processing_status,
        )
        return {
            "status": stopped.processing_status,
            "analysis_id": analysis_id,
        }

    except Exception as exc:
        session.rollback()
        log.exception("Legal processing failed")

        try:
            analysis = _checkpoint(session, analysis_uuid, task_id)
        except _ProcessingStoppedError as stopped:
            return {
                "status": stopped.processing_status,
                "analysis_id": analysis_id,
            }

        analysis.error_message = str(exc)

        if self.request.retries < self.max_retries:
            # Retain the owner's slot while Celery waits to retry.
            analysis.status = AnalysisStatus.IN_PROGRESS
            session.commit()
            raise self.retry(exc=exc) from exc

        analysis.status = AnalysisStatus.FAILED
        analysis.finished_at = datetime.now(UTC)

        _update_document_status(session, analysis, DocumentStatus.FAILED)
        session.commit()

        raise

    else:
        return {"status": "success", "analysis_id": analysis_id}

    finally:
        session.close()

        if temporary_output is not None:
            temporary_output.unlink(missing_ok=True)


def _coerce_page(value: object) -> int | None:
    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value

    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())

    return None


_TEMPERATURE = 0.5


def _complete_json(client: AzureOpenAI, model: str, prompt: str, log: BoundLogger) -> str:
    """Ask the model for a JSON answer and return its text.

    Reasoning models accept only the default temperature. Known ones are sent none;
    for other deployments a rejected temperature is retried without it.
    """
    from openai import BadRequestError

    from app.core.ai_models import supports_temperature

    request: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
    }
    if supports_temperature(model):
        request["temperature"] = _TEMPERATURE

    try:
        response = client.chat.completions.create(**request)
    except BadRequestError as exc:
        if "temperature" not in request or "temperature" not in str(exc):
            raise
        log.info("Model does not accept the temperature, retrying without it", model=model)
        request.pop("temperature")
        response = client.chat.completions.create(**request)

    return response.choices[0].message.content or ""


def _perform_legal_analysis(
    prompt: str,
    log: BoundLogger,
    model: str | None = None,
) -> dict[str, Any]:
    """Send the legal analysis prompt to Azure LLM.

    `model` is the name of the Azure OpenAI deployment; None uses the default one.
    """
    import json

    from openai import AzureOpenAI

    from app.core.config import settings

    if not settings.AZURE_OPENAI_ENDPOINT or not settings.AZURE_OPENAI_KEY:
        log.warning("Azure LLM not configured, skipping legal analysis")
        return {"summary": "", "errors": [], "applicable_laws": []}

    try:
        with AzureOpenAI(
            api_key=settings.AZURE_OPENAI_KEY,
            api_version="2024-02-15-preview",
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
        ) as client:
            response_text = _complete_json(
                client, model or settings.AZURE_OPENAI_DEFAULT_MODEL, prompt, log
            )

        if not response_text:
            log.warning("LLM response was empty")
            return {"summary": "", "errors": [], "applicable_laws": []}

        log.info("LLM response received", length=len(response_text))

        result = json.loads(response_text)
        if not isinstance(result, dict):
            raise TypeError("LLM response must be a JSON object")

        errors = result.get("errors", [])
        if not isinstance(errors, list):
            raise TypeError("LLM errors must be a list")

        validated_errors = []

        for error in errors:
            if isinstance(error, dict):
                validated_errors.append(
                    {
                        "issue": str(error.get("issue") or ""),
                        "text_reference": str(error.get("text_reference") or ""),
                        "page": _coerce_page(error.get("page")),
                        "severity": str(error.get("severity") or "medium"),
                    }
                )
            else:
                validated_errors.append(
                    {
                        "issue": str(error),
                        "text_reference": "",
                        "page": None,
                        "severity": "medium",
                    }
                )

        applicable_laws = result.get("applicable_laws", [])
        if not isinstance(applicable_laws, list):
            applicable_laws = []

        return {
            "summary": str(result.get("summary") or ""),
            "errors": validated_errors,
            "applicable_laws": applicable_laws,
        }

    except Exception as exc:
        log.exception("LLM analysis failed", error=str(exc))
        raise
