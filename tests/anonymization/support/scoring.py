"""Score backend output against the generated ground truth.

Independent of HTTP and file output: callers pass the texts explicitly.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from tests.effectiveness.support.stats import clustered_interval

from .matching import TextLayer, count_labels
from .models import (
    Assessment,
    CaseExecution,
    CaseResult,
    Classification,
    Exposure,
    GeneratedCase,
    GroundTruthItem,
    ItemGroup,
    JsonObject,
    Layer,
    MaskingMetrics,
)


def layer_texts(payload: Mapping[str, Any] | None) -> dict[str, str]:
    """Texts that left the local machine, read from GET /api/v1/redactions/{id}.

    A layer is absent when the backend did not produce it (e.g. no AI analysis).
    """

    if not isinstance(payload, Mapping):
        return {}

    texts: dict[str, str] = {}
    ocr = payload.get("ocr_raw_result")

    if isinstance(ocr, Mapping):
        content = ocr.get("content")

        if isinstance(content, str) and content.strip():
            texts[Layer.CLOUD_OCR] = content
        else:
            lines = [
                str(line.get("content", ""))
                for page in ocr.get("pages") or []
                if isinstance(page, Mapping)
                for line in page.get("lines") or []
                if isinstance(line, Mapping)
            ]
            if any(line.strip() for line in lines):
                texts[Layer.CLOUD_OCR] = "\n".join(lines)

    legal = payload.get("legal_analysis_result")

    if isinstance(legal, Mapping):
        prompt = legal.get("prompt")

        if isinstance(prompt, str) and prompt.strip():
            texts[Layer.LLM_PROMPT] = prompt

    return texts


def scored_layers(case: GeneratedCase) -> tuple[Layer, ...]:
    if case.options.ai_analysis:
        return (Layer.CLOUD_OCR, Layer.LLM_PROMPT)
    return (Layer.CLOUD_OCR,)


def classify(item: GroundTruthItem, exposure: Exposure) -> Classification:
    if exposure == Exposure.UNKNOWN:
        return Classification.UNKNOWN

    if item.must_hide:
        return Classification.TP if exposure == Exposure.HIDDEN else Classification.FN

    return Classification.TN if exposure == Exposure.VISIBLE else Classification.FP


def evaluate_case(case: GeneratedCase, execution: CaseExecution) -> CaseResult:
    """Compare one document's ground truth with the texts the backend produced."""

    if execution.case_id != case.case_id:
        raise ValueError(f"Case ID mismatch: {case.case_id!r} != {execution.case_id!r}.")

    assessments: list[Assessment] = []
    labels: dict[str, dict[str, int]] = {}

    for layer in scored_layers(case):
        text = execution.layer_texts.get(layer) if execution.processed else None
        output = TextLayer(text) if text is not None else None

        if text is not None:
            labels[layer.value] = count_labels(text)

        for item in case.items:
            readable: tuple[str, ...] = ()

            if output is None:
                exposure = Exposure.UNKNOWN
            else:
                exposure, readable = output.item_exposure(item)

            assessments.append(
                Assessment(
                    case_id=case.case_id,
                    document_type=case.document_type,
                    variant=case.variant.value,
                    item_id=item.item_id,
                    group=item.group,
                    kind=item.kind,
                    layer=layer,
                    exposure=exposure,
                    classification=classify(item, exposure),
                    readable_fragments=readable,
                    control=case.is_control,
                )
            )

    return CaseResult(case_id=case.case_id, assessments=tuple(assessments), labels_found=labels)


def calculate_metrics(assessments: Iterable[Assessment]) -> MaskingMetrics:
    counts: Counter[str] = Counter()

    for assessment in assessments:
        if assessment.classification == Classification.FN:
            key = "fn_full" if assessment.exposure == Exposure.VISIBLE else "fn_partial"
        else:
            key = assessment.classification.value.lower()
        counts[key] += 1

    return MaskingMetrics(
        tp=counts["tp"],
        fn_full=counts["fn_full"],
        fn_partial=counts["fn_partial"],
        tn=counts["tn"],
        fp=counts["fp"],
        unknown=counts["unknown"],
    )


def metrics_summary(assessments: Iterable[Assessment]) -> JsonObject:
    """Counts and rates, with intervals that treat each document as one sample.

    Values of one document share its layout, scan and OCR, so they are correlated.
    """

    selected = list(assessments)
    per_case: dict[str, list[Classification]] = defaultdict(list)

    for assessment in selected:
        per_case[assessment.case_id].append(assessment.classification)

    hide = [
        (
            items.count(Classification.TP),
            items.count(Classification.TP) + items.count(Classification.FN),
        )
        for items in per_case.values()
    ]
    keep = [
        (
            items.count(Classification.TN),
            items.count(Classification.TN) + items.count(Classification.FP),
        )
        for items in per_case.values()
    ]

    return {
        **calculate_metrics(selected).to_dict(),
        "documents": len(per_case),
        "recall_ci95": clustered_interval(hide),
        "preservation_ci95": clustered_interval(keep),
    }


def _breakdown(
    assessments: Iterable[Assessment], key: Callable[[Assessment], str]
) -> dict[str, JsonObject]:
    grouped: dict[str, list[Assessment]] = defaultdict(list)

    for assessment in assessments:
        grouped[key(assessment)].append(assessment)

    return {name: metrics_summary(items) for name, items in sorted(grouped.items())}


def _documents(assessments: list[Assessment]) -> JsonObject:
    """Document-level view: a single readable value is enough to expose a person."""

    by_case: dict[str, list[Assessment]] = defaultdict(list)

    for assessment in assessments:
        by_case[assessment.case_id].append(assessment)

    assessed = [
        items
        for items in by_case.values()
        if all(item.classification != Classification.UNKNOWN for item in items)
    ]
    without_full = sum(
        not any(
            item.classification == Classification.FN and item.exposure == Exposure.VISIBLE
            for item in items
        )
        for items in assessed
    )
    without_any = sum(
        not any(item.classification == Classification.FN for item in items) for items in assessed
    )

    return {
        "documents": len(by_case),
        "assessed": len(assessed),
        "without_full_leak": without_full,
        "without_any_leak": without_any,
        "without_full_leak_rate": without_full / len(assessed) if assessed else None,
        "without_any_leak_rate": without_any / len(assessed) if assessed else None,
    }


def summarize_layer(assessments: Iterable[Assessment], layer: Layer) -> JsonObject:
    selected = [item for item in assessments if item.layer == layer]
    # Control documents only show that leaks would be seen; they stay out of every rate.
    scored = [item for item in selected if not item.control]
    personal = [item for item in scored if item.group == ItemGroup.PERSONAL]
    controls = [item for item in selected if item.control and item.group == ItemGroup.CONTROL]

    return {
        "overall": metrics_summary(scored),
        "documents": _documents(scored),
        "by_group": _breakdown(scored, lambda item: item.group.value),
        "personal_by_kind": _breakdown(personal, lambda item: item.kind),
        "context_by_kind": _breakdown(
            (item for item in scored if item.group == ItemGroup.CONTEXT),
            lambda item: item.kind,
        ),
        "by_variant": _breakdown(scored, lambda item: item.variant),
        "by_document_type": _breakdown(scored, lambda item: item.document_type),
        # Anonymization off: every value should be readable. A low rate means the
        # output or the matcher cannot see data, and leak counts are not trustworthy.
        "control_visibility": metrics_summary(controls) if controls else None,
    }


def all_assessments(results: Iterable[CaseResult]) -> list[Assessment]:
    return [assessment for result in results for assessment in result.assessments]
