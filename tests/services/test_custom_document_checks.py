import pytest

from app.schemas.custom_validation_profile import DocumentCheck
from app.services.custom_document_checks import DocumentChecks
from app.services.formal_validation import FormalDocumentExtractor
from tests.services.test_formal_validation_v2 import azure


@pytest.mark.parametrize(
    "phrase,text,present,expected",
    [
        ("Odbiór końcowy", "Stopka: [UTAJNIONO: EMAIL]", True, False),
        ("Odbiór końcowy", "Stopka: [UTAJNIONO: EMAIL]", False, True),
        ("Odbiór końcowy", "Odbiór [UTAJNIONO: EMAIL]", True, None),
        ("Odbiór końcowy", "[UTAJNIONO: DANE MEDYCZNE]", True, None),
        ("Odbiór końcowy", "ODBIÓR\nKOŃCOWY\nStopka: [UTAJNIONO: EMAIL]", True, True),
        ("Firma Testowa", "[UTAJNIONO: IMIĘ/NAZWISKO]", True, None),
    ],
)
def test_unscoped_phrase_considers_only_plausible_masks(phrase, text, present, expected):
    check = DocumentCheck(kind="phrase", value=phrase, present=present)
    assert DocumentChecks(text, {}).check(check) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Nr umowy: PROT-0042\nStopka: [UTAJNIONO: EMAIL]", True),
        ("Nr umowy: ........\nInny numer: PROT-0042\nStopka: [UTAJNIONO: EMAIL]", False),
        ("Nr umowy: ........\nInny numer: [UTAJNIONO: NUMER DOKUMENTU]", False),
        ("Nr umowy: [UTAJNIONO: EMAIL]", False),
        ("Nr umowy: [UTAJNIONO: NUMER DOKUMENTU]", None),
        ("Nr umowy: [UTAJNIONO:\nNUMER DOKUMENTU]", None),
        ("Nr umowy: [UTAJNIONO: INNE DANE]", None),
        ("Nr umowy: [UKRYTO]", None),
    ],
)
def test_scoped_regex_checks_the_line_and_mask_type(text, expected):
    check = DocumentCheck(
        kind="regex",
        value=r"\bPROT-[0-9]{4}\b",
        present=True,
        line_label="NR UMOWY",
        redacted_data_type="identifier",
    )
    assert DocumentChecks(text, {}).check(check) is expected


def test_words_from_a_mask_caption_are_not_a_regex_match():
    check = DocumentCheck(kind="regex", value=r"EMAIL", present=True)
    assert DocumentChecks("Kontakt: [UTAJNIONO: EMAIL]", {}).check(check) is None
    assert DocumentChecks("Kontakt: [UTAJNIONO: EMAIL]\nPole: EMAIL", {}).check(check) is True


def test_regex_crossing_mask_and_visible_text_requires_review():
    check = DocumentCheck(
        kind="regex", value=r"Kontakt: .*numer 42", present=True, redacted_data_type="identifier"
    )
    assert DocumentChecks("Kontakt: [UTAJNIONO: EMAIL], numer 42", {}).check(check) is None


def test_low_confidence_outside_masks_keeps_result_uncertain():
    text = "Stopka: [UTAJNIONO: EMAIL]\nProtokół zapisano w rejestrze wewnętrznym."
    check = DocumentCheck(kind="phrase", value="Odbiór końcowy", present=True)
    raw = azure(text)
    words = raw["pages"][0]["words"]
    for word in words:
        if "UTAJNIONO" in word["content"]:
            word["confidence"] = 0.3
    extractor = FormalDocumentExtractor()
    fields = extractor.extract(raw).fields
    assert fields["only_masks_have_low_ocr_confidence"] is True
    assert DocumentChecks(text, fields).check(check) is False

    words[-1]["confidence"] = 0.3
    fields = extractor.extract(raw).fields
    assert fields["only_masks_have_low_ocr_confidence"] is False
    assert DocumentChecks(text, fields).check(check) is None
