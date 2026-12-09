import re
from typing import Any, cast

import pytest

from app.enums.document import DocumentType
from app.services.formal_validation import FormalDocumentExtractor
from tests.services.test_formal_validation_v2 import azure


def extract(kind: DocumentType, text: str, *, uncertain_word: str | None = None) -> dict[str, Any]:
    raw = azure(text)
    if uncertain_word:
        page = raw["pages"][0]
        page["words"] = [
            {
                "content": word.group(),
                "span": {"offset": word.start(), "length": len(word.group())},
                "confidence": 0.5 if word.group() == uncertain_word else 0.99,
            }
            for word in re.finditer(r"\S+", text)
        ]
    return cast(dict[str, Any], FormalDocumentExtractor().extract(raw, kind).fields["observations"])


def reposition(raw: dict[str, Any], boxes: list[tuple[int, int, int]]) -> None:
    for line, (x, y, width) in zip(raw["pages"][0]["lines"], boxes, strict=True):
        line["polygon"] = [x, y, x + width, y, x + width, y + 15, x, y + 15]


def test_justification_can_begin_with_parties_in_prose():
    text = "POZEW O ZAPŁATĘ\nUzasadnienie\nStrony uzgodniły przekazanie dokumentacji.\nZałączniki"
    observations = extract(DocumentType.LAWSUIT, text)
    assert observations["has_justification_section"]["state"] == "present"


@pytest.mark.parametrize(
    "principal,state", [("", "empty"), ("[UTAJNIONO: IMIE/NAZWISKO]", "masked")]
)
def test_numbered_identity_boxes_keep_their_own_values(principal, state):
    raw = azure(
        f"A. Mocodawca\nB. Pełnomocnik\nNazwisko: {principal}\nNazwisko: [UTAJNIONO: IMIE/NAZWISKO]"
    )
    reposition(raw, [(20, 20, 120), (320, 20, 120), (55, 42, 150), (355, 42, 150)])
    observations = (
        FormalDocumentExtractor()
        .extract(raw, DocumentType.POWER_OF_ATTORNEY)
        .fields["observations"]
    )
    assert observations["has_principal_section"]["state"] == state
    assert observations["has_attorney_section"]["state"] == "masked"


@pytest.mark.parametrize("value,state", [("", "empty"), ("\n1. Złożenie wniosku.", "present")])
def test_scope_requires_content_below_a_form_caption(value, state):
    observations = extract(
        DocumentType.POWER_OF_ATTORNEY,
        "Zakres umocowania\nSprawa DP-17/26. Czynności objęte upoważnieniem:" + value,
    )
    assert observations["has_authorization_scope_section"]["state"] == state


def test_cv_does_not_borrow_contact_mask_from_the_other_column():
    raw = azure("Dane kontaktowe\nE-mail:\n[UTAJNIONO: EMAIL]\nTelefon:\nUmiejętności")
    reposition(raw, [(20, 20, 120), (20, 45, 60), (320, 45, 140), (20, 70, 80), (20, 95, 100)])
    observations = (
        FormalDocumentExtractor().extract(raw, DocumentType.APPLICATION).fields["observations"]
    )
    assert observations["has_contact"]["state"] == "empty"


def test_weak_company_word_keeps_spelling_uncertain_but_can_confirm_presence():
    observations = extract(
        DocumentType.INVOICE,
        "FAKTURA VAT\nSprzedawca: Pracownia Rytmu Północ sp. z o.o.",
        uncertain_word="Pracownia",
    )
    assert observations["has_seller"]["state"] == "present"
    assert observations["has_seller"]["value"] is None


def test_low_paragraph_symbol_confidence_does_not_hide_readable_subject():
    observations = extract(
        DocumentType.CONTRACT,
        "UMOWA\n§ 1. Przedmiot umowy\nWykonawca dostarczy urządzenia pomiarowe.",
        uncertain_word="§",
    )
    assert observations["has_subject_section"]["state"] == "present"


def test_patent_description_can_start_after_title_and_applicant_fields():
    observations = extract(
        DocumentType.PATENT,
        "OPIS WYNALAZKU\nTytuł wynalazku: Wkładka do pojemnika\n"
        "Zgłaszający: Studio Testowe\nIstota rozwiązania\nRama prowadzi ruchomą płytę.",
    )
    assert observations["has_invention_description"]["state"] == "present"


@pytest.mark.parametrize(
    "title,field",
    [("ZASTRZEŻENIA PATENTOWE", "has_patent_claims"), ("SKRÓT OPISU", "has_patent_abstract")],
)
def test_centered_patent_heading_has_left_aligned_body(title, field):
    raw = azure(f"{title}\nRama zawiera dwa elementy przesuwne.")
    reposition(raw, [(195, 20, 210), (20, 45, 430)])
    observations = (
        FormalDocumentExtractor().extract(raw, DocumentType.PATENT).fields["observations"]
    )
    assert observations[field]["state"] == "present"


def test_demand_reads_the_signature_mask_and_keeps_the_empty_deadline():
    observations = extract(
        DocumentType.DEMAND_LETTER,
        "Wezwanie do zapłaty\nTermin zapłaty:\nRachunek do wpłaty: [UTAJNIONO: NUMER RACHUNKU]\n"
        "Podpis wierzyciela\n[UTAJNIONO: PODPIS]",
    )
    assert observations["has_signature"]["state"] == "masked"
    assert observations["has_payment_deadline"]["state"] == "empty"


def test_invoice_keeps_empty_total_before_payment_terms():
    observations = extract(DocumentType.INVOICE, "Razem brutto:\nWarunki płatności\nPrzelew")
    assert observations["has_invoice_total"]["state"] == "empty"
