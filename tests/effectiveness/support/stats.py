"""Small statistics helpers shared by the benchmark reports."""

from __future__ import annotations

import math
from collections.abc import Iterable

# Two-sided 95% normal quantile.
Z_95 = 1.959963984540054


def _wilson(rate: float, size: float, z: float) -> list[float]:
    denominator = 1 + z * z / size
    centre = (rate + z * z / (2 * size)) / denominator
    margin = z * math.sqrt(rate * (1 - rate) / size + z * z / (4 * size * size)) / denominator
    return [round(max(0.0, centre - margin), 4), round(min(1.0, centre + margin), 4)]


def wilson_interval(successes: int, total: int, z: float = Z_95) -> list[float] | None:
    """Wilson score interval of a proportion of independent trials, e.g. one per document."""

    if total <= 0:
        return None

    if not 0 <= successes <= total:
        raise ValueError("successes must be between 0 and total.")

    return _wilson(successes / total, total, z)


def clustered_interval(
    per_document: Iterable[tuple[int, int]], z: float = Z_95
) -> list[float] | None:
    """95% interval of a rate whose items are grouped in documents.

    Items of one document share the generator, the scan and the OCR result, so they
    are not independent. With the few errors a benchmark usually produces, the
    within-document correlation cannot be estimated, so the worst case is assumed:
    every document counts as one trial (Wilson with n = number of documents, or the
    number of items if that is smaller). The interval is conservative and, with n
    fixed, monotonic: an extra error can never raise the lower bound.

    `per_document` holds (successes, total) per document.
    """

    documents = [(successes, total) for successes, total in per_document if total > 0]

    if not documents:
        return None

    if any(not 0 <= successes <= total for successes, total in documents):
        raise ValueError("successes must be between 0 and total.")

    successes = sum(item[0] for item in documents)
    total = sum(item[1] for item in documents)

    return _wilson(successes / total, float(min(total, len(documents))), z)
