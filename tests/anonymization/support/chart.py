"""Chart of the cloud OCR layer: hidden personal data and readable required text per kind."""

from __future__ import annotations

import tempfile
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.effectiveness.support.chart import open_chart

from .models import Layer, RunPaths, RunResult
from .results import summarize

if TYPE_CHECKING:
    from matplotlib.axes import Axes

__all__ = ["open_chart", "save_chart"]

BAR_COLOR = "#257de0"
TRACK_COLOR = "#eef2f6"
TEXT_PRIMARY = "#191919"
TEXT_SECONDARY = "#666666"
GRID_COLOR = "#d9d9d9"
# Thin bars leave air between rows; the track shows the remaining share.
BAR_HEIGHT = 0.36

KIND_LABELS = {
    "person": "Name",
    "address": "Address",
    "pesel": "PESEL",
    "nip": "NIP",
    "email": "E-mail",
    "phone": "Phone",
    "account": "Bank account",
    "id_card": "ID card number",
    "title": "Title",
    "caption": "Field captions",
    "date": "Dates (digits)",
    "date_words": "Dates (words)",
    "amount": "Amounts",
    "reference": "Invoice number",
    "clause": "Clauses",
    "court": "Court",
    "place": "Place",
}


def _percentage(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.1f}%"


def _rows(breakdown: dict[str, Any], metric: str, total_key: str) -> list[tuple[str, Any, int]]:
    return [
        (KIND_LABELS.get(kind, kind), metrics[metric], metrics[total_key])
        for kind, metrics in breakdown.items()
    ]


def _draw_panel(
    ax: Axes,
    title: str,
    rows: list[tuple[str, Any, int]],
    reference: tuple[str, float] | None = None,
) -> None:
    from matplotlib.ticker import PercentFormatter

    labels = [label for label, _, _ in rows]
    positions = range(len(rows))

    ax.barh(positions, [100] * len(rows), height=BAR_HEIGHT, color=TRACK_COLOR, zorder=1)
    ax.barh(
        positions,
        [0 if value is None else value * 100 for _, value, _ in rows],
        height=BAR_HEIGHT,
        color=BAR_COLOR,
        zorder=2,
    )

    for position, (_, value, total) in zip(positions, rows, strict=True):
        ax.text(
            102,
            position,
            f"{_percentage(value)}  (n={total})",
            va="center",
            ha="left",
            fontsize=9.5,
            color=TEXT_PRIMARY,
        )

    if reference is not None:
        name, level = reference
        ax.axvline(
            level * 100, color=TEXT_SECONDARY, linewidth=1.5, linestyle=(0, (6, 4)), zorder=3
        )
        ax.text(
            level * 100,
            -0.85,
            f"{name} {level * 100:.0f}%",
            ha="right",
            va="bottom",
            fontsize=8.5,
            color=TEXT_SECONDARY,
        )

    ax.set_title(title, loc="left", fontsize=12, fontweight="bold", color=TEXT_PRIMARY, pad=18)
    ax.set_yticks(list(positions), labels, fontsize=10, color=TEXT_PRIMARY)
    ax.set_ylim(len(rows) - 0.4, -0.9)
    ax.set_xlim(0, 135)
    ax.set_xticks((0, 25, 50, 75, 100))
    ax.xaxis.set_major_formatter(PercentFormatter(xmax=100))
    ax.tick_params(axis="both", length=0, labelsize=9, colors=TEXT_SECONDARY)
    ax.grid(axis="x", color=GRID_COLOR, linewidth=0.8, alpha=0.7)
    ax.set_axisbelow(True)

    for spine in ax.spines.values():
        spine.set_visible(False)


def _summary_lines(layer: dict[str, Any], result: RunResult) -> list[str]:
    overall = layer["overall"]
    documents = layer["documents"]
    lines = [
        f"Recall (personal data hidden): {_percentage(overall['recall'])}"
        f"   |   full leaks: {overall['fn_full']}   partial leaks: {overall['fn_partial']}"
        f"   |   preservation: {_percentage(overall['preservation'])}",
        f"TP {overall['tp']}   FN {overall['fn']}   TN {overall['tn']}   FP {overall['fp']}"
        f"   |   documents without a full leak: {documents['without_full_leak']}"
        f" / {documents['assessed']}",
    ]
    control = layer.get("control_visibility")
    if control:
        lines.append(
            "Control documents (anonymization off): personal data visible in "
            f"{_percentage(control['preservation'])} of values (n={control['to_keep']})"
        )
    handwritten = layer["by_writing"].get("handwritten")
    if result.config.handwriting and handwritten:
        lines.append(
            "Handwritten values: personal data hidden "
            f"{_percentage(handwritten['recall'])}, required text readable "
            f"{_percentage(handwritten['preservation'])}"
        )
    lines.append(
        "Layer: text the cloud OCR read from the masked pages"
        + ("  |  handwriting only" if result.config.handwriting else "")
        + f"  |  status: {result.status.value}  |  seed: {result.config.seed}"
    )
    return lines


def save_chart(paths: RunPaths, result: RunResult) -> Path:
    import matplotlib

    matplotlib.use("Agg")

    import matplotlib.pyplot as plt

    layer = summarize(result).get(Layer.CLOUD_OCR.value)

    if layer is None:
        raise ValueError("No cloud OCR results to chart.")

    personal = _rows(layer["personal_by_kind"], "recall", "to_hide")
    context = _rows(layer["context_by_kind"], "preservation", "to_keep")
    unselected = layer["by_group"].get("unselected")

    if unselected:
        context.append(("Unselected categories", unselected["preservation"], unselected["to_keep"]))

    fig, (left, right) = plt.subplots(1, 2, figsize=(15, 8.5))

    try:
        fig.patch.set_facecolor("white")
        _draw_panel(left, "Personal data hidden", personal or [("none", None, 0)])
        _draw_panel(
            right,
            "Required text still readable",
            context or [("none", None, 0)],
            reference=("threshold", result.config.min_preservation),
        )
        fig.suptitle(
            "Anonymization results" + (" — handwriting" if result.config.handwriting else ""),
            x=0.02,
            y=0.97,
            ha="left",
            fontsize=18,
            fontweight="bold",
            color=TEXT_PRIMARY,
        )

        for index, line in enumerate(_summary_lines(layer, result)):
            fig.text(
                0.02,
                0.19 - 0.04 * index,
                line,
                fontsize=10.5 if index < 2 else 9,
                color=TEXT_PRIMARY if index < 2 else TEXT_SECONDARY,
            )

        fig.subplots_adjust(left=0.12, right=0.98, top=0.86, bottom=0.28, wspace=0.62)

        destination = paths.chart
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(
                prefix=".chart.", suffix=".png", dir=destination.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
            fig.savefig(temporary, format="png", dpi=160, facecolor="white")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)

        return destination
    finally:
        plt.close(fig)
