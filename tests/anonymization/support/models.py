"""Data structures of the anonymization benchmark."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from tests.effectiveness.support.models import JsonObject, LogEvent, RunStatus, utc_now

__all__ = [
    "Assessment",
    "CaseExecution",
    "CaseOptions",
    "CaseResult",
    "Classification",
    "Exposure",
    "Fragment",
    "GeneratedCase",
    "GroundTruthItem",
    "ItemGroup",
    "JsonObject",
    "Layer",
    "LogEvent",
    "MaskingMetrics",
    "MatchMode",
    "RunConfig",
    "RunPaths",
    "RunResult",
    "RunStatus",
    "Variant",
    "utc_now",
]


class ItemGroup(StrEnum):
    # Personal data that the selected categories require to be hidden.
    PERSONAL = "personal"
    # Personal data of a category the user left out: it must stay readable.
    UNSELECTED = "unselected"
    # Text the analysis needs: titles, captions, dates, amounts, clauses.
    CONTEXT = "context"
    # Personal data of a document sent with anonymization off (negative control).
    CONTROL = "control"


class MatchMode(StrEnum):
    # Words compared after folding case and diacritics, tolerant to small OCR errors.
    WORDS = "words"
    # Only the digits are compared: separators and spacing do not matter.
    DIGITS = "digits"
    # Letters and digits compared, other characters ignored, e.g. ABC 123456.
    ALNUM = "alnum"
    # An e-mail address with OCR variants of "@" and spacing removed.
    EMAIL = "email"


class Exposure(StrEnum):
    HIDDEN = "hidden"
    PARTIAL = "partial"
    VISIBLE = "visible"
    UNKNOWN = "unknown"


class Layer(StrEnum):
    # Text the cloud OCR read from the masked pages (what left the local machine).
    CLOUD_OCR = "cloud_ocr"
    # Text sent to the language model after the text-level safety net.
    LLM_PROMPT = "llm_prompt"


class Classification(StrEnum):
    TP = "TP"  # data to hide is hidden
    FN = "FN"  # data to hide is readable (fully or partially)
    TN = "TN"  # text to keep is readable
    FP = "FP"  # text to keep was hidden (over-masking)
    UNKNOWN = "UNKNOWN"  # the layer is unavailable


class Variant(StrEnum):
    CLEAN = "clean"
    SCAN = "scan"


@dataclass(frozen=True, slots=True)
class RunConfig:
    backend_url: str = "http://localhost:8000"
    document_count: int = 60
    seed: int = 12345
    document_types: tuple[str, ...] = ()

    # "all" sends no category list (the backend default); "random" draws a subset per document.
    categories: str = "all"
    variants: tuple[Variant, ...] = (Variant.CLEAN, Variant.SCAN)
    # Documents with anonymization off: they prove that a leak would be seen in the output.
    control_count: int = 2
    ai_analysis: bool = False
    download_images: bool = True
    # Personal data filled in by hand on image-only pages, scored on its own.
    handwriting: bool = False

    timeout_seconds: float = 900.0
    poll_interval_seconds: float = 3.0
    generate_only: bool = False
    preview_chart: bool = True

    max_full_leaks: int = 0
    min_preservation: float = 0.95
    # A fragment of an identifier (e.g. six digits of a PESEL) is still personal data.
    fail_on_partial: bool = True

    def __post_init__(self) -> None:
        if not self.backend_url.strip():
            raise ValueError("backend_url cannot be empty.")
        if self.document_count <= 0:
            raise ValueError("document_count must be positive.")
        if self.control_count < 0:
            raise ValueError("control_count cannot be negative.")
        if not self.variants:
            raise ValueError("At least one document variant is required.")
        if self.timeout_seconds <= 0 or self.poll_interval_seconds <= 0:
            raise ValueError("Timeout and poll interval must be positive.")
        if self.max_full_leaks < 0:
            raise ValueError("max_full_leaks cannot be negative.")
        if not 0 <= self.min_preservation <= 1:
            raise ValueError("min_preservation must be between 0 and 1.")


@dataclass(frozen=True, slots=True)
class RunPaths:
    root: Path

    @property
    def documents(self) -> Path:
        return self.root / "documents"

    @property
    def redacted(self) -> Path:
        return self.root / "redacted"

    @property
    def log(self) -> Path:
        return self.root / "log.json"

    @property
    def result(self) -> Path:
        return self.root / "anonymization_result.json"

    @property
    def chart(self) -> Path:
        return self.root / "chart.png"


@dataclass(frozen=True, slots=True)
class Fragment:
    """A piece of an item that is checked in the output text.

    Any of `alternatives` counts, e.g. "Kowalski" or "Kowalskiego".
    A value is fully exposed when every critical fragment is readable.
    """

    name: str
    alternatives: tuple[str, ...]
    mode: MatchMode
    critical: bool = True


@dataclass(frozen=True, slots=True)
class GroundTruthItem:
    item_id: str
    group: ItemGroup
    kind: str
    value: str
    fragments: tuple[Fragment, ...]
    category: str | None = None
    surface_forms: tuple[str, ...] = ()
    occurrences: int = 0
    styles: tuple[str, ...] = ()
    reason: str | None = None
    # Written by hand (picture only) rather than printed.
    handwritten: bool = False

    @property
    def must_hide(self) -> bool:
        return self.group == ItemGroup.PERSONAL


@dataclass(frozen=True, slots=True)
class CaseOptions:
    anonymize: bool = True
    # None means the backend default: every category.
    categories: tuple[str, ...] | None = None
    ai_analysis: bool = False

    def query_params(self) -> dict[str, Any]:
        params: dict[str, Any] = {
            "anonymize": self.anonymize,
            "ai_analysis": self.ai_analysis,
        }
        if self.anonymize and self.categories is not None:
            params["redaction_categories"] = list(self.categories)
        return params


@dataclass(frozen=True, slots=True)
class GeneratedCase:
    case_id: str
    document_type: str
    filename: str
    variant: Variant
    options: CaseOptions
    items: tuple[GroundTruthItem, ...]
    text: str = ""
    metadata: JsonObject = field(default_factory=dict)

    @property
    def is_control(self) -> bool:
        return not self.options.anonymize


@dataclass(slots=True)
class CaseExecution:
    case_id: str
    document_type: str

    document_id: str | None = None
    analysis_id: str | None = None
    processed: bool = False
    stage: str = "not_submitted"
    error: str | None = None
    image_error: str | None = None
    # The backend itself reported the analysis as failed (e.g. a cloud OCR error).
    analysis_failed: bool = False

    options_applied: JsonObject | None = None
    detected_document_type: str | None = None
    # Confidence of the backend's classifier; 0.0 means it fell back to the type sent on
    # upload, None means the backend did not report it.
    classification_confidence: float | None = None
    layer_texts: dict[str, str] = field(default_factory=dict)
    # Spans the cloud OCR marked as handwritten; None when it reported no styles.
    handwritten_spans: list[str] | None = None
    page_images: list[Path] = field(default_factory=list)

    started_at: str = field(default_factory=utc_now)
    finished_at: str | None = None
    elapsed_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Assessment:
    case_id: str
    document_type: str
    variant: str
    item_id: str
    group: ItemGroup
    kind: str
    layer: Layer
    exposure: Exposure
    classification: Classification
    readable_fragments: tuple[str, ...] = ()
    # The document was sent with anonymization off (negative control).
    control: bool = False
    handwritten: bool = False
    # Handwriting font of the document, e.g. "caveat"; None for printed values.
    hand: str | None = None


@dataclass(frozen=True, slots=True)
class MaskingMetrics:
    tp: int = 0
    fn_full: int = 0
    fn_partial: int = 0
    tn: int = 0
    fp: int = 0
    unknown: int = 0

    @property
    def fn(self) -> int:
        return self.fn_full + self.fn_partial

    @property
    def to_hide(self) -> int:
        return self.tp + self.fn

    @property
    def to_keep(self) -> int:
        return self.tn + self.fp

    @property
    def recall(self) -> float | None:
        """Share of personal data fully hidden; partial exposure counts as a leak."""
        return self.tp / self.to_hide if self.to_hide else None

    @property
    def full_leak_rate(self) -> float | None:
        return self.fn_full / self.to_hide if self.to_hide else None

    @property
    def preservation(self) -> float | None:
        """Share of text that had to stay readable and did."""
        return self.tn / self.to_keep if self.to_keep else None

    def to_dict(self) -> JsonObject:
        return {
            "tp": self.tp,
            "fn": self.fn,
            "fn_full": self.fn_full,
            "fn_partial": self.fn_partial,
            "tn": self.tn,
            "fp": self.fp,
            "unknown": self.unknown,
            "to_hide": self.to_hide,
            "to_keep": self.to_keep,
            "recall": self.recall,
            "full_leak_rate": self.full_leak_rate,
            "preservation": self.preservation,
        }


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    assessments: tuple[Assessment, ...]
    labels_found: dict[str, dict[str, int]] = field(default_factory=dict)


@dataclass(slots=True)
class RunResult:
    config: RunConfig
    status: RunStatus = RunStatus.RUNNING

    started_at: str = field(default_factory=utc_now)
    finished_at: str | None = None
    elapsed_seconds: float = 0.0
    stop_reason: str | None = None

    cases: list[GeneratedCase] = field(default_factory=list)
    executions: list[CaseExecution] = field(default_factory=list)
    case_results: list[CaseResult] = field(default_factory=list)

    events: list[LogEvent] = field(default_factory=list)
