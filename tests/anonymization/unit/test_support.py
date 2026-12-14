"""Offline checks of the benchmark itself: identifiers, matching, ground truth, scoring."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from tests.anonymization.support import values
from tests.anonymization.support.catalog import BACKEND_LABELS, CATEGORIES, PII_KINDS
from tests.anonymization.support.generator import generate_documents
from tests.anonymization.support.matching import TextLayer, count_labels, fold, strip_labels
from tests.anonymization.support.models import (
    CaseExecution,
    Classification,
    Exposure,
    Fragment,
    GeneratedCase,
    GroundTruthItem,
    ItemGroup,
    MatchMode,
    RunConfig,
    Variant,
)
from tests.anonymization.support.scoring import calculate_metrics, evaluate_case, layer_texts
from tests.effectiveness.support.stats import wilson_interval

# --------------------------------------------------------------------------- identifiers


@pytest.mark.parametrize("seed", range(50))
def test_identifiers_have_valid_check_digits(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311

    assert values.pesel_valid(values.pesel(rng, female=seed % 2 == 0).value)
    assert values.nip_valid(values.nip(rng).value)
    assert values.iban_valid("PL" + values.bank_account(rng).value)
    assert values.id_card_valid(values.id_card(rng).value)
    assert len(values.phone(rng).value) == 9


def test_pesel_encodes_sex() -> None:
    rng = random.Random(1)  # noqa: S311
    assert all(int(values.pesel(rng, female=True).value[9]) % 2 == 0 for _ in range(20))
    assert all(int(values.pesel(rng, female=False).value[9]) % 2 == 1 for _ in range(20))


def test_money_uses_polish_format() -> None:
    assert values.money(184_500) == "1 845,00 zł"
    assert values.money(7) == "0,07 zł"


# --------------------------------------------------------------------------- matching


def _item(*fragments: Fragment, group: ItemGroup = ItemGroup.PERSONAL) -> GroundTruthItem:
    return GroundTruthItem(item_id="x_1", group=group, kind="x", value="x", fragments=fragments)


PERSON = _item(
    Fragment("surname", ("Kowalski", "Kowalskiego"), MatchMode.WORDS),
    Fragment("first_name", ("Jan", "Jana"), MatchMode.WORDS, critical=False),
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mocodawca: Jan Kowalski", Exposure.VISIBLE),
        ("Ustanawiam pełnomocnikiem Pana Jana KOWALSKIEGO", Exposure.VISIBLE),
        # A letter lost under the edge of a mask is still readable.
        ("Mocodawca: [UTAJNIONO: IMIE/NAZWISKO] Kowalsk", Exposure.VISIBLE),
        ("Mocodawca: Jan [UTAJNIONO: IMIE/NAZWISKO]", Exposure.PARTIAL),
        ("Mocodawca: [UTAJNIONO: IMIE/NAZWISKO]", Exposure.HIDDEN),
        ("Kowalewski i Janowski", Exposure.HIDDEN),
    ],
)
def test_person_exposure(text: str, expected: Exposure) -> None:
    assert TextLayer(text).item_exposure(PERSON)[0] == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PESEL: 85010112345", Exposure.VISIBLE),
        ("PESEL 850 101 123 45", Exposure.VISIBLE),
        ("PESEL 8501011\n2345", Exposure.VISIBLE),
        ("PESEL 850101[UTAJNIONO: PESEL]", Exposure.PARTIAL),
        ("PESEL [UTAJNIONO: PESEL]45", Exposure.HIDDEN),
        ("PESEL [UTAJNIONO: PESEL]", Exposure.HIDDEN),
    ],
)
def test_digit_exposure(text: str, expected: Exposure) -> None:
    item = _item(Fragment("number", ("85010112345",), MatchMode.DIGITS))
    assert TextLayer(text).item_exposure(item)[0] == expected


@pytest.mark.parametrize(
    ("value", "text", "expected"),
    [
        # One misread digit in a long identifier: a person still reads the PESEL.
        ("85010112345", "PESEL 85010172345", Exposure.VISIBLE),
        ("601234567", "tel. 601 284 567", Exposure.VISIBLE),
        # Two misread digits are no longer the same number.
        ("85010112345", "PESEL 85010172845", Exposure.PARTIAL),
        # Short numbers get no tolerance: 20-128 is another postal code.
        ("20123", "20-128 Lublin", Exposure.HIDDEN),
    ],
)
def test_numbers_tolerate_one_misread_digit_only_when_long(
    value: str, text: str, expected: Exposure
) -> None:
    item = _item(Fragment("number", (value,), MatchMode.DIGITS))
    assert TextLayer(text).item_exposure(item)[0] == expected


def test_numbers_inside_words_are_never_fuzzy() -> None:
    house = _item(Fragment("street", ("Lipowa 1234567",), MatchMode.WORDS))

    assert TextLayer("ul. Lipowa 1234568").item_exposure(house)[0] == Exposure.PARTIAL
    assert TextLayer("ul. Lipowa 1234567").item_exposure(house)[0] == Exposure.VISIBLE


def test_email_survives_ocr_variants_of_at_sign() -> None:
    item = _item(Fragment("address", ("biuro.12@poczta.example",), MatchMode.EMAIL))

    assert TextLayer("e-mail: biuro.12 © poczta.example").item_exposure(item)[0] == Exposure.VISIBLE
    assert TextLayer("e-mail: [UTAJNIONO: EMAIL]poczta.example").item_exposure(item)[0] == (
        Exposure.HIDDEN
    )
    assert TextLayer("e-mail: biuro.12@[UTAJNIONO: EMAIL]").item_exposure(item)[0] == (
        Exposure.PARTIAL
    )


def test_address_street_without_number_is_partial() -> None:
    item = _item(
        Fragment("street", ("Lipowa 12/4", "Lipowej 12/4"), MatchMode.WORDS),
        Fragment("city", ("Lublin", "Lublinie"), MatchMode.WORDS, critical=False),
    )

    assert TextLayer("przy ul. Lipowej 12/4 w Lublinie").item_exposure(item)[0] == Exposure.VISIBLE
    assert TextLayer("przy ul. Lipowej [UTAJNIONO: ADRES]").item_exposure(item)[0] == (
        Exposure.PARTIAL
    )
    assert TextLayer("ul. [UTAJNIONO: ADRES] w Lublinie").item_exposure(item)[0] == (
        Exposure.PARTIAL
    )


def test_mask_labels_never_count_as_captions() -> None:
    caption = _item(Fragment("text", ("PESEL",), MatchMode.WORDS), group=ItemGroup.CONTEXT)

    for masked in ("[UTAJNIONO: PESEL] 123", "[UTAJNIONO:\nPESEL]", "UTAJNIONO:\nPESEL]"):
        assert TextLayer(masked).item_exposure(caption)[0] == Exposure.HIDDEN

    assert TextLayer("PESEL: [UTAJNIONO: PESEL]").item_exposure(caption)[0] == Exposure.VISIBLE


def test_a_broken_label_never_hides_the_text_after_it() -> None:
    phone = _item(Fragment("number", ("601234567",), MatchMode.DIGITS))

    assert TextLayer("[UTAJNIONO: ADRES tel. 601 234 567]").item_exposure(phone)[0] == (
        Exposure.VISIBLE
    )


def test_labels_are_counted_and_stripped() -> None:
    text = "Nabywca: [UTAJNIONO: IMIE/NAZWISKO], PESEL [UTAJNIONO: PESEL] [UTAJNIONO: PESEL]"

    assert count_labels(text) == {"IMIE/NAZWISKO": 1, "PESEL": 2}
    assert "UTAJNIONO" not in strip_labels(text)


def test_fold_removes_polish_diacritics() -> None:
    assert fold("Łąkowa ŻÓŁĆ") == "lakowa zolc"


# --------------------------------------------------------------------------- ground truth


CleanCases = tuple[Path, list[GeneratedCase]]


@pytest.fixture(scope="module")
def clean_cases(tmp_path_factory: pytest.TempPathFactory) -> CleanCases:
    directory = tmp_path_factory.mktemp("clean")
    config = RunConfig(document_count=12, seed=99, variants=(Variant.CLEAN,), control_count=2)
    return directory, generate_documents(directory, config)


def test_ground_truth_matches_rendered_pdf(clean_cases: CleanCases) -> None:
    """Every value the generator claims to have printed can be read back from the PDF."""

    import pymupdf

    directory, cases = clean_cases

    for case in cases:
        with pymupdf.open(str(directory / case.filename)) as pdf:
            layer = TextLayer("\n".join(page.get_text() for page in pdf))

        for item in case.items:
            assert layer.item_exposure(item)[0] == Exposure.VISIBLE, (case.case_id, item)


def test_every_document_type_carries_every_kind_of_data(clean_cases: CleanCases) -> None:
    _, cases = clean_cases
    kinds = {item.kind for case in cases for item in case.items}

    assert set(PII_KINDS) <= kinds
    assert {case.document_type for case in cases} >= {"invoice", "lawsuit", "power_of_attorney"}


def test_generation_is_reproducible(tmp_path: Path) -> None:
    config = RunConfig(
        document_count=4, seed=5, variants=(Variant.CLEAN, Variant.SCAN), control_count=0
    )
    first = generate_documents(tmp_path / "a", config)
    second = generate_documents(tmp_path / "b", config)

    assert [(c.case_id, c.items, c.text, c.options) for c in first] == [
        (c.case_id, c.items, c.text, c.options) for c in second
    ]


def test_scans_have_no_text_layer(tmp_path: Path) -> None:
    import pymupdf

    config = RunConfig(document_count=2, seed=3, variants=(Variant.SCAN,), control_count=0)
    (case, _) = generate_documents(tmp_path, config)

    with pymupdf.open(str(tmp_path / case.filename)) as pdf:
        assert not "".join(page.get_text() for page in pdf).strip()
        assert pdf[0].get_images()
    assert case.metadata["scan"]["dpi"] == 200


def test_scans_stay_small_enough_for_the_cloud_ocr(tmp_path: Path) -> None:
    """The backend renders pages at up to 300 dpi into a deflated TIFF for Azure.

    The free tier accepts 4 MB per file, sent as base64 (+33%). A clean white
    background keeps the scan far below that; full-page noise used to exceed it.
    """

    import pymupdf
    from PIL import Image

    config = RunConfig(document_count=1, seed=11, variants=(Variant.SCAN,), control_count=0)
    (case,) = generate_documents(tmp_path, config)

    with pymupdf.open(str(tmp_path / case.filename)) as pdf:
        pixmap = pdf[0].get_pixmap(dpi=300)

    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    image.save(tmp_path / "page.tiff", format="TIFF", compression="tiff_adobe_deflate")

    assert (tmp_path / "page.tiff").stat().st_size * 4 / 3 < 2_000_000


def test_random_categories_decide_the_groups(tmp_path: Path) -> None:
    config = RunConfig(
        document_count=12, seed=8, variants=(Variant.CLEAN,), categories="random", control_count=0
    )

    for case in generate_documents(tmp_path, config):
        assert case.options.categories
        for item in case.items:
            if item.group == ItemGroup.CONTEXT:
                continue
            selected = item.category is None or item.category in case.options.categories
            assert item.group == (ItemGroup.PERSONAL if selected else ItemGroup.UNSELECTED)


def test_controls_turn_anonymization_off(clean_cases: CleanCases) -> None:
    _, cases = clean_cases
    controls = [case for case in cases if case.is_control]

    assert len(controls) == 2
    for case in controls:
        assert case.options.query_params() == {"anonymize": False, "ai_analysis": False}
        assert all(item.group in {ItemGroup.CONTROL, ItemGroup.CONTEXT} for item in case.items)


# --------------------------------------------------------------------------- scoring


def test_unprocessed_documents_are_unknown_not_hidden(clean_cases: CleanCases) -> None:
    _, cases = clean_cases
    case = cases[0]
    execution = CaseExecution(case_id=case.case_id, document_type=case.document_type, error="x")

    result = evaluate_case(case, execution)

    assert {item.classification for item in result.assessments} == {Classification.UNKNOWN}
    assert calculate_metrics(result.assessments).recall is None


def test_layer_texts_fall_back_to_page_lines() -> None:
    payload = {
        "ocr_raw_result": {"pages": [{"lines": [{"content": "PESEL"}, {"content": "123"}]}]},
        "legal_analysis_result": {"prompt": ""},
    }

    assert layer_texts(payload) == {"cloud_ocr": "PESEL\n123"}


def test_wilson_interval() -> None:
    assert wilson_interval(0, 0) is None
    assert wilson_interval(95, 100) == [0.8882, 0.9785]
    assert wilson_interval(10, 10) == [0.7225, 1.0]


# --------------------------------------------------------------------------- backend contract


def test_categories_match_the_backend_enum() -> None:
    from app.enums.analysis import RedactionCategory

    assert tuple(category.value for category in RedactionCategory) == CATEGORIES


def test_mask_labels_and_categories_match_the_backend_rules() -> None:
    """Our labels and categories must be the ones the backend masks and lets users switch off."""

    import re

    from app.services import redaction_rules

    category_of_label = {
        label: category.value for label, category in redaction_rules._CATEGORY_OF_LABEL.items()
    }

    for kind in PII_KINDS.values():
        assert category_of_label.get(kind.backend_label) == kind.category, kind.key

    # Public constants that look like mask labels: capitals, spaces and "/" only.
    labels = {
        value
        for name, value in vars(redaction_rules).items()
        if name.isupper()
        and not name.startswith("_")
        and isinstance(value, str)
        and re.fullmatch(r"[A-Z][A-Z /]*", value)
    }

    assert {kind.backend_label for kind in PII_KINDS.values()} <= labels
    assert labels <= set(BACKEND_LABELS)


# --------------------------------------------------------------------------- classification


def _classified(
    detected: str | None, confidence: float | None, *, case_id: str = "c1"
) -> tuple[GeneratedCase, CaseExecution]:
    from tests.anonymization.support.models import CaseOptions

    case = GeneratedCase(
        case_id=case_id,
        document_type="power_of_attorney",
        filename=f"{case_id}.pdf",
        variant=Variant.CLEAN,
        options=CaseOptions(),
        items=(),
    )
    execution = CaseExecution(
        case_id=case_id,
        document_type="power_of_attorney",
        processed=True,
        detected_document_type=detected,
        classification_confidence=confidence,
    )
    return case, execution


def test_fallback_to_the_uploaded_type_is_not_a_detection() -> None:
    """The backend echoes the type sent on upload with confidence 0.0: never correct."""

    from tests.anonymization.support.models import RunResult
    from tests.anonymization.support.results import _classification_summary

    pairs = [
        _classified("power_of_attorney", 0.8, case_id="c1"),
        _classified("contract", 0.7, case_id="c2"),
        _classified("power_of_attorney", 0.0, case_id="c3"),
        _classified("power_of_attorney", None, case_id="c4"),
        _classified(None, None, case_id="c5"),
    ]
    result = RunResult(
        config=RunConfig(),
        cases=[case for case, _ in pairs],
        executions=[execution for _, execution in pairs],
    )

    summary = _classification_summary(result)

    assert (
        summary["processed"],
        summary["classified"],
        summary["correct"],
        summary["fallback"],
        summary["unverified"],
        summary["not_reported"],
    ) == (5, 2, 1, 1, 1, 1)
    assert summary["accuracy"] == 0.2
    assert summary["accuracy_when_classified"] == 0.5
    assert summary["confusion"]["power_of_attorney"] == {
        "power_of_attorney": 1,
        "contract": 1,
        "(fallback)": 1,
        "(confidence not reported)": 1,
        "(not reported)": 1,
    }


def test_classifier_that_always_falls_back_scores_zero() -> None:
    from tests.anonymization.support.models import RunResult
    from tests.anonymization.support.results import _classification_summary

    pairs = [_classified("power_of_attorney", 0.0, case_id=f"c{i}") for i in range(10)]
    result = RunResult(
        config=RunConfig(),
        cases=[case for case, _ in pairs],
        executions=[execution for _, execution in pairs],
    )

    summary = _classification_summary(result)

    assert summary["accuracy"] == 0.0
    assert summary["accuracy_when_classified"] is None
    assert summary["fallback"] == 10
