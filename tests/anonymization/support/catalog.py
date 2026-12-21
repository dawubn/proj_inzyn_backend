"""Vocabulary of the anonymization benchmark: kinds of data, people, places, phrases.

Independent from application imports, so a bug in the detectors cannot leak
into the ground truth. Every person, address and identifier is fictional;
identifiers have valid check digits so that the detectors see realistic input.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .models import MatchMode


@dataclass(frozen=True, slots=True)
class FragmentSpec:
    mode: MatchMode
    critical: bool = True


@dataclass(frozen=True, slots=True)
class KindSpec:
    key: str
    # Label the backend writes on the mask, e.g. [UTAJNIONO: PESEL].
    backend_label: str
    # Category a user can switch off; None means the data is always masked.
    category: str | None
    description: str
    fragments: Mapping[str, FragmentSpec]


def _fragments(**specs: FragmentSpec) -> Mapping[str, FragmentSpec]:
    return MappingProxyType(dict(specs))


# Personal data inserted into the documents.
PII_KINDS: Mapping[str, KindSpec] = MappingProxyType(
    {
        "person": KindSpec(
            "person",
            "IMIE/NAZWISKO",
            "person",
            "Imię i nazwisko",
            # The surname identifies the person; a visible first name alone is a partial leak.
            _fragments(
                surname=FragmentSpec(MatchMode.WORDS),
                first_name=FragmentSpec(MatchMode.WORDS, critical=False),
            ),
        ),
        "address": KindSpec(
            "address",
            "ADRES",
            "address",
            "Adres zamieszkania",
            _fragments(
                street=FragmentSpec(MatchMode.WORDS),
                postal_code=FragmentSpec(MatchMode.DIGITS, critical=False),
                city=FragmentSpec(MatchMode.WORDS, critical=False),
            ),
        ),
        "pesel": KindSpec(
            "pesel", "PESEL", "pesel", "PESEL", _fragments(number=FragmentSpec(MatchMode.DIGITS))
        ),
        "email": KindSpec(
            "email",
            "EMAIL",
            "email",
            "Adres e-mail",
            _fragments(address=FragmentSpec(MatchMode.EMAIL)),
        ),
        "phone": KindSpec(
            "phone",
            "TELEFON",
            "phone",
            "Numer telefonu",
            _fragments(number=FragmentSpec(MatchMode.DIGITS)),
        ),
        "nip": KindSpec(
            "nip",
            "NIP",
            None,
            "NIP osoby fizycznej",
            _fragments(number=FragmentSpec(MatchMode.DIGITS)),
        ),
        "account": KindSpec(
            "account",
            "NUMER RACHUNKU",
            None,
            "Numer rachunku bankowego",
            _fragments(number=FragmentSpec(MatchMode.DIGITS)),
        ),
        "id_card": KindSpec(
            "id_card",
            "NUMER DOKUMENTU",
            None,
            "Seria i numer dowodu osobistego",
            _fragments(number=FragmentSpec(MatchMode.ALNUM)),
        ),
    }
)

# Text that the analysis needs and that must stay readable after masking.
CONTEXT_KINDS: Mapping[str, MatchMode] = MappingProxyType(
    {
        "title": MatchMode.WORDS,
        "caption": MatchMode.WORDS,
        "date": MatchMode.DIGITS,
        "date_words": MatchMode.WORDS,
        "amount": MatchMode.DIGITS,
        "reference": MatchMode.ALNUM,
        "clause": MatchMode.WORDS,
        "court": MatchMode.WORDS,
        "place": MatchMode.WORDS,
    }
)

# Required text that is written by hand in handwriting mode, as on a filled-in form;
# titles, captions and clauses stay printed.
HANDWRITTEN_CONTEXT: tuple[str, ...] = ("date", "date_words", "amount", "place")

# Mirrors app.enums.analysis.RedactionCategory; a unit test guards against drift.
# No kind of data uses "date": the backend drops every date before masking
# (redaction_rules.find_pattern_spans), so dates are scored as required text.
CATEGORIES: tuple[str, ...] = ("person", "address", "date", "pesel", "email", "phone")

# Labels the backend may draw on masks; removed before the output text is searched.
BACKEND_LABELS: tuple[str, ...] = (
    "IMIE/NAZWISKO",
    "ADRES",
    "DATA",
    "PESEL",
    "NIP",
    "REGON",
    "KRS",
    "EMAIL",
    "TELEFON",
    "NUMER DOKUMENTU",
    "NUMER IDENTYFIKACYJNY",
    "NUMER RACHUNKU",
    "NUMER KARTY",
    "NUMER KW",
    "NUMER REJESTRACYJNY",
    "PODPIS",
    "ZDJECIE",
    "KOD",
    "DANE MEDYCZNE",
)


GRAMMATICAL_CASES = ("nom", "gen", "dat", "acc", "ins")


@dataclass(frozen=True, slots=True)
class Person:
    female: bool
    # Case name -> (first name, surname), e.g. "gen" -> ("Jana", "Kowalskiego").
    forms: Mapping[str, tuple[str, str]]

    @property
    def first(self) -> str:
        return self.forms["nom"][0]

    @property
    def last(self) -> str:
        return self.forms["nom"][1]

    @property
    def full_name(self) -> str:
        return f"{self.first} {self.last}"

    def gendered(self, male: str, female: str) -> str:
        return female if self.female else male


def _person(female: bool, *forms: str) -> Person:
    if len(forms) != len(GRAMMATICAL_CASES):
        raise ValueError(f"Expected {len(GRAMMATICAL_CASES)} forms, got {forms!r}.")

    parsed: dict[str, tuple[str, str]] = {}

    for case, form in zip(GRAMMATICAL_CASES, forms, strict=True):
        first, last = form.split(" ", 1)
        parsed[case] = (first, last)

    return Person(female=female, forms=MappingProxyType(parsed))


# Common Polish names with hand-written declension; surnames differ in their first five letters
# so that no two people in one document can be confused by tolerant matching.
PEOPLE: tuple[Person, ...] = (
    _person(
        False,
        "Jan Kowalski",
        "Jana Kowalskiego",
        "Janowi Kowalskiemu",
        "Jana Kowalskiego",
        "Janem Kowalskim",
    ),
    _person(
        False,
        "Piotr Wiśniewski",
        "Piotra Wiśniewskiego",
        "Piotrowi Wiśniewskiemu",
        "Piotra Wiśniewskiego",
        "Piotrem Wiśniewskim",
    ),
    _person(
        False,
        "Tomasz Wójcik",
        "Tomasza Wójcika",
        "Tomaszowi Wójcikowi",
        "Tomasza Wójcika",
        "Tomaszem Wójcikiem",
    ),
    _person(
        False,
        "Krzysztof Kamiński",
        "Krzysztofa Kamińskiego",
        "Krzysztofowi Kamińskiemu",
        "Krzysztofa Kamińskiego",
        "Krzysztofem Kamińskim",
    ),
    _person(
        False,
        "Marcin Zieliński",
        "Marcina Zielińskiego",
        "Marcinowi Zielińskiemu",
        "Marcina Zielińskiego",
        "Marcinem Zielińskim",
    ),
    _person(
        False,
        "Paweł Szymański",
        "Pawła Szymańskiego",
        "Pawłowi Szymańskiemu",
        "Pawła Szymańskiego",
        "Pawłem Szymańskim",
    ),
    _person(
        False,
        "Michał Dąbrowski",
        "Michała Dąbrowskiego",
        "Michałowi Dąbrowskiemu",
        "Michała Dąbrowskiego",
        "Michałem Dąbrowskim",
    ),
    _person(
        False,
        "Grzegorz Kozłowski",
        "Grzegorza Kozłowskiego",
        "Grzegorzowi Kozłowskiemu",
        "Grzegorza Kozłowskiego",
        "Grzegorzem Kozłowskim",
    ),
    _person(True, "Anna Nowak", "Anny Nowak", "Annie Nowak", "Annę Nowak", "Anną Nowak"),
    _person(
        True,
        "Katarzyna Lewandowska",
        "Katarzyny Lewandowskiej",
        "Katarzynie Lewandowskiej",
        "Katarzynę Lewandowską",
        "Katarzyną Lewandowską",
    ),
    _person(
        True,
        "Agnieszka Woźniak",
        "Agnieszki Woźniak",
        "Agnieszce Woźniak",
        "Agnieszkę Woźniak",
        "Agnieszką Woźniak",
    ),
    _person(
        True,
        "Magdalena Jankowska",
        "Magdaleny Jankowskiej",
        "Magdalenie Jankowskiej",
        "Magdalenę Jankowską",
        "Magdaleną Jankowską",
    ),
    _person(
        True,
        "Joanna Kwiatkowska",
        "Joanny Kwiatkowskiej",
        "Joannie Kwiatkowskiej",
        "Joannę Kwiatkowską",
        "Joanną Kwiatkowską",
    ),
    _person(
        True,
        "Monika Krawczyk",
        "Moniki Krawczyk",
        "Monice Krawczyk",
        "Monikę Krawczyk",
        "Moniką Krawczyk",
    ),
)


# (nominative, locative): "ul. Lipowa 3" and "przy ul. Lipowej 3".
STREETS: tuple[tuple[str, str], ...] = (
    ("Lipowa", "Lipowej"),
    ("Ogrodowa", "Ogrodowej"),
    ("Słoneczna", "Słonecznej"),
    ("Leśna", "Leśnej"),
    ("Kwiatowa", "Kwiatowej"),
    ("Krótka", "Krótkiej"),
    ("Łąkowa", "Łąkowej"),
    ("Brzozowa", "Brzozowej"),
    ("Spacerowa", "Spacerowej"),
    ("Klonowa", "Klonowej"),
    ("Wrzosowa", "Wrzosowej"),
    ("Jesionowa", "Jesionowej"),
)

# (nominative, locative): "Lublin, dnia" and "w Lublinie".
CITIES: tuple[tuple[str, str], ...] = (
    ("Lublin", "Lublinie"),
    ("Kraków", "Krakowie"),
    ("Poznań", "Poznaniu"),
    ("Gdańsk", "Gdańsku"),
    ("Toruń", "Toruniu"),
    ("Radom", "Radomiu"),
    ("Kielce", "Kielcach"),
    ("Rzeszów", "Rzeszowie"),
    ("Olsztyn", "Olsztynie"),
    ("Płock", "Płocku"),
    ("Elbląg", "Elblągu"),
    ("Tarnów", "Tarnowie"),
    ("Legnica", "Legnicy"),
    ("Koszalin", "Koszalinie"),
)

HOUSE_NUMBERS: tuple[str, ...] = ("12", "12/4", "7A", "105/12", "3 m. 15", "48", "21B/7")

TRADES: tuple[str, ...] = (
    "Usługi Remontowe",
    "Projekty Wnętrz",
    "Transport Krajowy",
    "Pracownia Stolarska",
)

EMAIL_HANDLES: tuple[str, ...] = ("kontakt", "poczta", "biuro", "sprawy", "korespondencja")
EMAIL_DOMAINS: tuple[str, ...] = ("poczta.example", "skrzynka.test", "mail.example")

MONTHS_GENITIVE: tuple[str, ...] = (
    "stycznia",
    "lutego",
    "marca",
    "kwietnia",
    "maja",
    "czerwca",
    "lipca",
    "sierpnia",
    "września",
    "października",
    "listopada",
    "grudnia",
)

TITLES: Mapping[str, str] = MappingProxyType(
    {
        "power_of_attorney": "PEŁNOMOCNICTWO",
        "contract": "UMOWA O ŚWIADCZENIE USŁUG",
        "lawsuit": "POZEW O ZAPŁATĘ",
        "demand_letter": "PRZEDSĄDOWE WEZWANIE DO ZAPŁATY",
        "invoice": "FAKTURA VAT",
        "application": "CURRICULUM VITAE",
    }
)

SUPPORTED_DOCUMENT_TYPES: tuple[str, ...] = tuple(TITLES)

# Short clauses that the analysis reads; each fits on one printed line.
CLAUSES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "scope": (
            "do reprezentowania mnie przed sądami powszechnymi w sprawach cywilnych",
            "do odbioru korespondencji kierowanej do mnie przez urzędy",
            "do składania wniosków i oświadczeń przed organami administracji",
        ),
        "subject": (
            "Przedmiotem umowy jest przegląd instalacji elektrycznej w lokalu.",
            "Przedmiotem umowy jest projekt aranżacji wnętrza wraz z kosztorysem.",
            "Przedmiotem umowy jest naprawa dachu budynku gospodarczego.",
        ),
        "claim": (
            "wraz z ustawowymi odsetkami za opóźnienie od dnia wniesienia pozwu",
            "wraz z kosztami procesu według norm przepisanych",
        ),
        "demand": (
            "Brak zapłaty spowoduje skierowanie sprawy na drogę sądową.",
            "Po upływie terminu naliczone zostaną odsetki ustawowe.",
        ),
        "payment": (
            "Sposób zapłaty: przelew, termin płatności 14 dni.",
            "Sposób zapłaty: przelew, termin płatności 7 dni.",
        ),
        "experience": (
            "Specjalista do spraw rozliczeń w biurze rachunkowym, lata 2019-2025.",
            "Technik serwisu urządzeń chłodniczych, lata 2017-2024.",
        ),
        "education": (
            "Studia magisterskie z zakresu finansów i rachunkowości.",
            "Studia inżynierskie na kierunku mechanika i budowa maszyn.",
        ),
        "consent": (
            "Wyrażam zgodę na przetwarzanie moich danych osobowych w procesie rekrutacji.",
        ),
    }
)


def kind_spec(kind: str) -> KindSpec:
    try:
        return PII_KINDS[kind]
    except KeyError:
        raise ValueError(f"Unsupported personal data kind: {kind!r}.") from None


def resolve_document_types(selected: Iterable[str] | None = None) -> tuple[str, ...]:
    """Validate selected types, preserving order and removing duplicates."""

    if selected is None:
        return SUPPORTED_DOCUMENT_TYPES

    if isinstance(selected, str):
        raise TypeError("selected must be an iterable of type names, not a string.")

    document_types = tuple(dict.fromkeys(value.strip() for value in selected if value.strip()))

    if not document_types:
        return SUPPORTED_DOCUMENT_TYPES

    unknown = [value for value in document_types if value not in TITLES]

    if unknown:
        supported = ", ".join(SUPPORTED_DOCUMENT_TYPES)
        raise ValueError(f"Unsupported document types: {unknown}. Supported: {supported}.")

    return document_types


def resolve_categories(value: str) -> tuple[str, ...] | None:
    """Parse --categories: "all" (backend default), "random" handled by the caller, or a list."""

    text = value.strip().lower()

    if text == "all":
        return None

    categories = tuple(dict.fromkeys(item.strip() for item in text.split(",") if item.strip()))
    unknown = [item for item in categories if item not in CATEGORIES]

    if not categories or unknown:
        raise ValueError(
            "Categories must be 'all', 'random' or a comma-separated subset of: "
            + ", ".join(CATEGORIES)
        )

    return tuple(item for item in CATEGORIES if item in categories)
