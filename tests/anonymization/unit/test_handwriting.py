"""Handwriting mode: personal data filled in by hand on image-only pages, scored on its own."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from tests.anonymization.run import AnonymizationRunner, benchmark_failures, main
from tests.anonymization.support.backend import AnonymizationClient
from tests.anonymization.support.catalog import HANDWRITTEN_CONTEXT, SUPPORTED_DOCUMENT_TYPES
from tests.anonymization.support.generator import generate_documents
from tests.anonymization.support.handwriting import (
    INKS,
    SIGNATURE_FONTS,
    WRITING_FONTS,
    Hand,
    draw_hand,
    font_path,
    word_image,
)
from tests.anonymization.support.models import (
    GeneratedCase,
    GroundTruthItem,
    ItemGroup,
    Layer,
    RunConfig,
    RunPaths,
    RunResult,
    RunStatus,
    Variant,
)
from tests.anonymization.support.results import build_result_payload, summarize
from tests.anonymization.support.scoring import handwriting_summary, handwritten_spans
from tests.anonymization.test_anonymization import run_anonymization

from .fake_backend import FakeBackend, correct_plan

FAKE_TOKEN = "fake-token"
POLISH = "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"
PRINTED_CONTEXT = ("title", "caption", "clause", "court", "reference")


def _config(**overrides: object) -> RunConfig:
    values: dict[str, object] = {
        "backend_url": "http://backend.test",
        "document_count": 6,
        "seed": 2026,
        "variants": (Variant.CLEAN,),
        "control_count": 0,
        "poll_interval_seconds": 0.001,
        "timeout_seconds": 5.0,
        "preview_chart": False,
        "handwriting": True,
    }
    values.update(overrides)
    return RunConfig(**values)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def handwritten(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[GeneratedCase]]:
    directory = tmp_path_factory.mktemp("handwritten")
    config = _config(
        document_count=12, seed=31, variants=(Variant.CLEAN, Variant.SCAN), control_count=2
    )
    return directory, generate_documents(directory, config)


# --------------------------------------------------------------------------- fonts and ink


@pytest.mark.parametrize("font", [*WRITING_FONTS, *SIGNATURE_FONTS])
def test_every_hand_writes_polish_letters(font: str) -> None:
    from fontTools.ttLib import TTFont

    with TTFont(font_path(font)) as face:
        cmap = face.getBestCmap()

    missing = [char for char in POLISH + "@0123456789/-.,:+" if ord(char) not in cmap]
    assert missing == []


def test_fonts_ship_with_their_licenses() -> None:
    licenses = font_path("caveat").parent / "licenses"
    assert len(list(licenses.glob("*-OFL.txt"))) == len(WRITING_FONTS) + len(SIGNATURE_FONTS)


def test_a_word_is_ink_on_a_transparent_background() -> None:
    hand = Hand(font="kalam", ink="blue", slant=8.0, height=8.0, jitter=1.0)
    image, baseline = word_image("Łąkowa", hand, random.Random(1))  # noqa: S311

    assert image.mode == "RGBA"
    assert image.width > image.height > 0
    # The baseline sits in the lower part: "Ł" rises above it, nothing hangs far below.
    assert 0.5 * image.height < baseline <= image.height
    import numpy as np

    pixels = np.asarray(image)
    ink = pixels[pixels[..., 3] > 200]
    assert len(ink)
    assert (np.abs(ink[:, 2].astype(int) - INKS["blue"][2]) < 40).all()


def test_hands_differ_but_are_reproducible() -> None:
    first = [draw_hand(random.Random(seed)) for seed in range(30)]  # noqa: S311
    again = [draw_hand(random.Random(seed)) for seed in range(30)]  # noqa: S311

    assert first == again
    assert len({hand.font for hand in first}) > 3
    assert all(hand.font in WRITING_FONTS for hand in first)
    assert draw_hand(random.Random(1), signature=True).font in SIGNATURE_FONTS  # noqa: S311


# --------------------------------------------------------------------------- generation


def test_pages_are_pictures_without_a_text_layer(
    handwritten: tuple[Path, list[GeneratedCase]],
) -> None:
    import pymupdf

    directory, cases = handwritten

    for case in cases:
        with pymupdf.open(str(directory / case.filename)) as pdf:
            assert not "".join(page.get_text() for page in pdf).strip(), case.case_id
            assert all(page.get_images() for page in pdf)

        if case.variant == Variant.CLEAN:
            assert case.metadata["raster"]["color"] is True
        else:
            assert case.metadata["scan"]["dpi"] == 200


def test_personal_data_is_handwritten_and_the_form_is_printed(
    handwritten: tuple[Path, list[GeneratedCase]],
) -> None:
    _, cases = handwritten

    for case in cases:
        for item in case.items:
            if item.group != ItemGroup.CONTEXT or item.kind in HANDWRITTEN_CONTEXT:
                assert item.handwritten, (case.case_id, item.item_id)
            else:
                assert item.kind in PRINTED_CONTEXT
                assert not item.handwritten, (case.case_id, item.item_id)

    assert {case.document_type for case in cases} == set(SUPPORTED_DOCUMENT_TYPES)


def test_documents_are_signed_by_hand(handwritten: tuple[Path, list[GeneratedCase]]) -> None:
    _, cases = handwritten

    for case in cases:
        signatures = [
            style
            for item in case.items
            if item.kind == "person"
            for style in item.styles
            if style.startswith("signature")
        ]
        if case.document_type == "invoice":
            # The issuer writes the name by hand in "Wystawił:", without a separate signature.
            continue
        assert signatures, case.case_id
        writers = case.metadata["handwriting"]
        assert writers["writing"]["font"] in WRITING_FONTS
        assert all(hand["font"] in SIGNATURE_FONTS for hand in writers["signatures"].values())


def test_printed_mode_has_no_handwriting(tmp_path: Path) -> None:
    config = _config(handwriting=False, document_count=6, seed=31)
    cases = generate_documents(tmp_path, config)

    assert not any(item.handwritten for case in cases for item in case.items)
    assert not any("handwriting" in case.metadata or "raster" in case.metadata for case in cases)
    # The printed power of attorney still leaves the signature line empty.
    attorney = [case for case in cases if case.document_type == "power_of_attorney"]
    assert all("Własnoręczny podpis: ....." in case.text for case in attorney)


def test_handwriting_is_reproducible(tmp_path: Path) -> None:
    import pymupdf

    config = _config(document_count=2, seed=8, variants=(Variant.CLEAN,))
    first = generate_documents(tmp_path / "a", config)
    second = generate_documents(tmp_path / "b", config)

    assert [(c.items, c.text, c.metadata["handwriting"]) for c in first] == [
        (c.items, c.text, c.metadata["handwriting"]) for c in second
    ]

    def page_hash(directory: Path, case: GeneratedCase) -> str:
        with pymupdf.open(str(directory / case.filename)) as pdf:
            return hashlib.sha256(pdf[0].get_pixmap(dpi=72).samples).hexdigest()

    assert [page_hash(tmp_path / "a", c) for c in first] == [
        page_hash(tmp_path / "b", c) for c in second
    ]


@pytest.mark.parametrize("variant", [Variant.CLEAN, Variant.SCAN])
def test_handwritten_pages_stay_small_enough_for_the_cloud_ocr(
    tmp_path: Path, variant: Variant
) -> None:
    """Same budget as printed scans: the backend's deflated 300 dpi TIFF, base64-encoded."""

    import pymupdf
    from PIL import Image

    config = _config(document_count=1, seed=11, variants=(variant,))
    (case,) = generate_documents(tmp_path, config)

    with pymupdf.open(str(tmp_path / case.filename)) as pdf:
        pixmap = pdf[0].get_pixmap(dpi=300)

    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    image.save(tmp_path / "page.tiff", format="TIFF", compression="tiff_adobe_deflate")

    assert (tmp_path / "page.tiff").stat().st_size * 4 / 3 < 2_000_000


# --------------------------------------------------------------------------- scoring


def _run(
    tmp_path: Path, config: RunConfig, backend: FakeBackend | None = None
) -> tuple[RunResult, FakeBackend]:
    paths = RunPaths(root=tmp_path / "run")
    cases = generate_documents(paths.documents, config)
    fake = backend or FakeBackend({})
    fake.cases = {case.case_id: case for case in cases}
    result = RunResult(config=config, cases=cases)

    with AnonymizationClient(config, access_token=FAKE_TOKEN, transport=fake.transport()) as client:
        result.executions, result.case_results = run_anonymization(
            cases, client, paths, download_images=False
        )

    result.status = RunStatus.COMPLETED
    return result, fake


def test_perfect_masking_of_handwriting_passes(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, _config(control_count=2))

    layer = summarize(result)[Layer.CLOUD_OCR]
    handwritten = layer["by_writing"]["handwritten"]
    assert handwritten["recall"] == 1.0
    assert handwritten["preservation"] == 1.0
    assert layer["by_writing"]["printed"]["to_hide"] == 0
    assert layer["by_hand"]
    assert benchmark_failures(result) == []

    summary = handwriting_summary(result.cases, result.executions)
    # Masked: only handwritten dates, amounts and places are left as handwriting.
    assert summary["personal_read_as_handwriting"] == 0
    assert summary["handwritten_spans_left"] > 0
    # Controls: every handwritten value was read as handwriting.
    assert summary["control_rate"] == 1.0

    payload = build_result_payload(result)
    assert payload["handwriting"]["control_items"] == summary["control_items"]
    json.dumps(payload, default=str)


def test_handwritten_leaks_are_counted_per_hand(tmp_path: Path) -> None:
    def leaks_pesel(case: GeneratedCase, item: GroundTruthItem) -> str:
        return "keep" if item.kind == "pesel" else correct_plan(case, item)

    result, _ = _run(tmp_path, _config(), FakeBackend({}, plan=leaks_pesel))

    layer = summarize(result)[Layer.CLOUD_OCR]
    pesel = layer["personal_by_kind"]["pesel"]
    assert pesel["fn_full"] == pesel["to_hide"] > 0
    assert sum(hand["fn_full"] for hand in layer["by_hand"].values()) == pesel["fn_full"]
    assert layer["by_writing"]["handwritten"]["fn_full"] == pesel["fn_full"]

    summary = handwriting_summary(result.cases, result.executions)
    assert summary["personal_read_as_handwriting"] == pesel["fn_full"]
    assert any("fully readable" in failure for failure in benchmark_failures(result))


def test_missing_styles_are_not_reported_as_clean(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, _config(), FakeBackend({}, report_styles=False))

    summary = handwriting_summary(result.cases, result.executions)
    assert summary["documents_processed"] == 6
    assert summary["documents_with_styles"] == 0
    assert all(item.handwritten_spans is None for item in result.executions)


def test_handwritten_spans_follow_azure_styles() -> None:
    content = "PESEL: 72037504567 [UTAJNIONO: PODPIS]"
    payload = {
        "ocr_raw_result": {
            "content": content,
            "styles": [
                {"isHandwritten": True, "spans": [{"offset": 7, "length": 11}]},
                {"isHandwritten": False, "spans": [{"offset": 0, "length": 6}]},
                {"is_handwritten": True, "spans": [{"offset": 19, "length": 19}]},
            ],
        }
    }

    assert handwritten_spans(payload) == ["72037504567", "[UTAJNIONO: PODPIS]"]
    assert handwritten_spans({"ocr_raw_result": {"content": content}}) is None
    assert handwritten_spans(None) is None


def test_cli_runs_handwriting_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeBackend({})
    monkeypatch.setenv("TEST_ACCESS_TOKEN", FAKE_TOKEN)
    paths = RunPaths(root=tmp_path / "run")
    paths.documents.mkdir(parents=True)
    original = generate_documents

    def generate_and_register(directory: Path, run_config: RunConfig) -> list[GeneratedCase]:
        generated = original(directory, run_config)
        fake.cases = {case.case_id: case for case in generated}
        return generated

    monkeypatch.setattr("tests.anonymization.run.generate_documents", generate_and_register)
    runner = AnonymizationRunner(
        _config(control_count=1, download_images=False), paths, transport=fake.transport()
    )

    assert runner.run() == 0
    output = capsys.readouterr().out
    assert "handwriting only" in output
    assert "handwritten personal" in output
    assert "[handwriting] control documents" in output
    assert runner.paths.chart.exists()


def test_cli_accepts_the_handwriting_flag(tmp_path: Path) -> None:
    code = main(
        [
            "--generate-only",
            "--handwriting",
            "--count",
            "2",
            "--controls",
            "0",
            "--seed",
            "4",
            "--output",
            str(tmp_path),
        ]
    )

    assert code == 0
    (run,) = tmp_path.iterdir()
    payload = json.loads((run / "anonymization_result.json").read_text("utf-8"))
    assert payload["configuration"]["handwriting"] is True
    assert all(document["metadata"]["handwriting"] for document in payload["documents"])
