"""Generate synthetic documents with personal data and item-level ground truth.

Every value is inserted through a tracked segment, so the generator knows each
place where it appears. In handwriting mode the personal data, dates, amounts
and places are written by hand on the printed form, people sign it, and every
page is turned into a picture. Before a document is accepted, a self-check proves that
every value can be found in the document text and cannot be found once its own
occurrences are removed; otherwise the scoring could not tell a leak from a
coincidence, and the document is drawn again.
"""

from __future__ import annotations

import hashlib
import random
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from . import values
from .catalog import (
    CATEGORIES,
    CITIES,
    CLAUSES,
    CONTEXT_KINDS,
    EMAIL_DOMAINS,
    EMAIL_HANDLES,
    HANDWRITTEN_CONTEXT,
    HOUSE_NUMBERS,
    MONTHS_GENITIVE,
    PEOPLE,
    STREETS,
    TITLES,
    TRADES,
    Person,
    kind_spec,
    resolve_categories,
    resolve_document_types,
)
from .handwriting import Hand, HandwritingRenderer, check_fonts, draw_hand
from .matching import TextLayer, fold
from .models import (
    CaseOptions,
    Exposure,
    Fragment,
    GeneratedCase,
    GroundTruthItem,
    ItemGroup,
    JsonObject,
    RunConfig,
    Variant,
)
from .scan import degrade_pdf, rasterize_pdf

GENERATOR_VERSION = "1.1"
FONT_NAME = "AnonymizationDejaVu"
BOLD_FONT_NAME = "AnonymizationDejaVuBold"
MAX_ATTEMPTS = 25

PRESENTATIONS = ("form", "prose")
FORM_LAYOUTS = ("inline", "stacked", "table")

# How a part is drawn in handwriting mode.
WRITING = "writing"
SIGNATURE = "signature"

FIELD_CAPTIONS: Mapping[str, str] = {
    "pesel": "PESEL",
    "id_card": "Seria i numer dowodu osobistego",
    "address": "Adres zamieszkania",
    "phone": "Telefon",
    "email": "E-mail",
    "nip": "NIP",
    "account": "Numer rachunku bankowego",
}


class GenerationError(RuntimeError):
    """A template cannot produce a document whose ground truth is checkable."""


# --------------------------------------------------------------------------- building blocks


@dataclass(frozen=True, slots=True)
class _Part:
    text: str
    key: str | None = None
    # Fragment name -> text of this occurrence, e.g. {"surname": "Kowalskiego"}.
    pieces: Mapping[str, str] = field(default_factory=dict)
    bold: bool = False
    # WRITING or SIGNATURE when drawn by hand; None when printed.
    hand: str | None = None


@dataclass(slots=True)
class _Block:
    style: str
    cells: list[list[_Part]]

    @property
    def text(self) -> str:
        return " ".join("".join(part.text for part in cell) for cell in self.cells)

    def blanked(self, key: str) -> str:
        return " ".join(
            "".join(" " if part.key == key else part.text for part in cell) for cell in self.cells
        )


@dataclass(slots=True)
class _Draft:
    key: str
    kind: str
    value: str
    context: bool
    pieces: dict[str, list[str]] = field(default_factory=dict)
    occurrences: int = 0
    styles: list[str] = field(default_factory=list)
    handwritten: bool = False


@dataclass(frozen=True, slots=True)
class _Address:
    street: str
    street_locative: str
    number: str
    postal: str
    city: str
    city_locative: str

    @property
    def canonical(self) -> str:
        return f"ul. {self.street} {self.number}, {self.postal} {self.city}"


@dataclass(slots=True)
class _Persona:
    person: Person
    address: _Address
    ids: dict[str, values.Identifier]
    trade: str


class _Builder:
    def __init__(self, *, handwriting: bool = False) -> None:
        self.blocks: list[_Block] = []
        self.drafts: dict[str, _Draft] = {}
        self.handwriting = handwriting

    # -- items

    def _draft(self, key: str, kind: str, value: str, *, context: bool) -> _Draft:
        draft = self.drafts.get(key)
        if draft is None:
            draft = _Draft(key=key, kind=kind, value=value, context=context)
            self.drafts[key] = draft
        return draft

    def _record(
        self, draft: _Draft, pieces: Mapping[str, str], style: str, hand: str | None
    ) -> None:
        if draft.occurrences and draft.handwritten != (hand is not None):
            # Scoring reports a value as handwritten or printed, so it must be one of them.
            raise GenerationError(
                f"{draft.key} is printed in one place and handwritten in another."
            )
        draft.handwritten = hand is not None
        draft.occurrences += 1
        if style not in draft.styles:
            draft.styles.append(style)
        for name, text in pieces.items():
            known = draft.pieces.setdefault(name, [])
            if text not in known:
                known.append(text)

    def pii(
        self, kind: str, value: str, printed: str, pieces: Mapping[str, str], style: str
    ) -> _Part:
        key = f"{kind}:{value}"
        hand = SIGNATURE if style.startswith("signature") else WRITING
        drawn = hand if self.handwriting else None
        self._record(self._draft(key, kind, value, context=False), pieces, style, drawn)
        return _Part(printed, key, pieces, hand=drawn)

    def context(self, kind: str, text: str, *, bold: bool = False) -> _Part:
        if kind not in CONTEXT_KINDS:
            raise ValueError(f"Unknown context kind: {kind!r}.")
        key = f"ctx:{kind}:{fold(text)}"
        drawn = WRITING if self.handwriting and kind in HANDWRITTEN_CONTEXT else None
        self._record(self._draft(key, kind, text, context=True), {"text": text}, kind, drawn)
        return _Part(text, key, {"text": text}, bold=bold, hand=drawn)

    # -- personal data

    def person(self, persona: _Persona, case: str = "nom", *, style: str = "sentence") -> _Part:
        first, last = persona.person.forms[case]
        if style == "surname_first":
            # Forms often print the surname first and in capitals: "KOWALSKI Jan".
            last = last.upper()
            printed = f"{last} {first}"
        else:
            printed = f"{first} {last}"
        return self.pii(
            "person",
            persona.person.full_name,
            printed,
            {"first_name": first, "surname": last},
            f"{style}:{case}",
        )

    def address(self, persona: _Persona, form: str) -> list[_Part]:
        address = persona.address
        key_value = address.canonical

        if form == "full":
            street = f"{address.street} {address.number}"
            return [
                self.pii(
                    "address",
                    key_value,
                    f"ul. {street}, {address.postal} {address.city}",
                    {"street": street, "postal_code": address.postal, "city": address.city},
                    "full",
                )
            ]

        if form == "locative":
            street = f"{address.street_locative} {address.number}"
            return [
                self.pii("address", key_value, f"ul. {street}", {"street": street}, "locative"),
                _Part(" w "),
                self.pii(
                    "address",
                    key_value,
                    address.city_locative,
                    {"city": address.city_locative},
                    "locative",
                ),
            ]

        if form == "bare":
            # Street without "ul." and without a postal code, as written in table cells.
            street = f"{address.street} {address.number}"
            return [
                self.pii(
                    "address",
                    key_value,
                    f"{street}, {address.city}",
                    {"street": street, "city": address.city},
                    "bare",
                )
            ]

        raise ValueError(f"Unknown address form: {form!r}.")

    def identifier(self, persona: _Persona, kind: str, style: str) -> _Part:
        identifier = persona.ids[kind]
        piece = "address" if kind == "email" else "number"
        return self.pii(
            kind, identifier.value, identifier.printed, {piece: identifier.printed}, style
        )

    # -- layout

    def add(self, *parts: _Part | str, style: str = "body") -> None:
        self.blocks.append(_Block(style, [[_coerce(part) for part in parts]]))

    def row(self, left: Sequence[_Part | str], right: Sequence[_Part | str]) -> None:
        self.blocks.append(
            _Block("row", [[_coerce(part) for part in left], [_coerce(part) for part in right]])
        )

    def lines(self) -> list[str]:
        return [line for block in self.blocks for line in block.text.split("\n")]

    def lines_without(self, key: str) -> list[str]:
        return [line for block in self.blocks for line in block.blanked(key).split("\n")]


def _coerce(part: _Part | str) -> _Part:
    return part if isinstance(part, _Part) else _Part(part)


# --------------------------------------------------------------------------- document context


@dataclass(slots=True)
class _Context:
    rng: random.Random
    builder: _Builder
    personas: list[_Persona]
    place: tuple[str, str]
    court: tuple[str, str]
    issued: date
    presentation: str
    form_layout: str

    @property
    def handwriting(self) -> bool:
        return self.builder.handwriting

    def gendered(self, persona: _Persona, male: str, female: str) -> str:
        return persona.person.gendered(male, female)

    def date_parts(self) -> list[_Part | str]:
        if self.rng.random() < 0.5:
            return [self.builder.context("date", self.issued.strftime("%d.%m.%Y")), " r."]
        text = f"{self.issued.day} {MONTHS_GENITIVE[self.issued.month - 1]} {self.issued.year}"
        return [self.builder.context("date_words", text), " r."]

    def amount(self, grosze: int) -> _Part:
        return self.builder.context("amount", values.money(grosze))


def _caption(ctx: _Context, text: str) -> _Part:
    return ctx.builder.context("caption", text, bold=True)


def _field_value(ctx: _Context, persona: _Persona, field_name: str) -> list[_Part | str]:
    b = ctx.builder
    if field_name == "address":
        return list(b.address(persona, "bare" if ctx.form_layout == "table" else "full"))
    return [b.identifier(persona, field_name, f"form:{ctx.form_layout}")]


def _form_line(ctx: _Context, caption: str, value: Sequence[_Part | str]) -> None:
    b = ctx.builder
    if ctx.form_layout == "table":
        b.row([_caption(ctx, caption)], value)
    elif ctx.form_layout == "stacked":
        b.add(_caption(ctx, caption), ":\n", *value)
    else:
        b.add(_caption(ctx, caption), ": ", *value)


# Words printed before an identifier inside a sentence.
PROSE_PREFIXES: Mapping[str, str] = {
    "pesel": "PESEL ",
    "phone": "tel. ",
    "email": "e-mail: ",
    "nip": "NIP ",
    "account": "nr rachunku ",
}


def _prose_field(ctx: _Context, persona: _Persona, field_name: str) -> list[_Part | str]:
    b = ctx.builder

    if field_name == "id_card":
        verb = ctx.gendered(persona, "legitymujący", "legitymująca")
        return [f"{verb} się dowodem osobistym nr ", b.identifier(persona, "id_card", "prose")]

    if field_name == "address":
        lived = ctx.gendered(persona, "zamieszkały", "zamieszkała")
        if ctx.rng.random() < 0.5:
            return [f"{lived} przy ", *b.address(persona, "locative")]
        return [f"{lived}: ", *b.address(persona, "full")]

    if field_name not in PROSE_PREFIXES:
        raise ValueError(f"Unknown field: {field_name!r}.")

    return [PROSE_PREFIXES[field_name], b.identifier(persona, field_name, "prose")]


def _party(
    ctx: _Context,
    role: str | None,
    persona: _Persona,
    fields: Sequence[str],
    *,
    business: bool = False,
) -> None:
    """A party of the document: name, then personal data in a form or in a sentence."""

    b = ctx.builder

    if ctx.presentation == "prose":
        parts: list[_Part | str] = []
        if role:
            parts += [_caption(ctx, role), ": "]
        parts.append(b.person(persona, "nom"))
        if business:
            runs = ctx.gendered(persona, "prowadzący", "prowadząca")
            parts += [
                f", {runs} działalność gospodarczą pod firmą ",
                b.person(persona, "nom", style="business"),
                f" {persona.trade}",
            ]
        for field_name in fields:
            parts += [", ", *_prose_field(ctx, persona, field_name)]
        parts.append(".")
        b.add(*parts)
        return

    if role:
        style = "surname_first" if ctx.rng.random() < 0.3 else "caption"
        _form_line(ctx, role, [b.person(persona, "nom", style=style)])
    if business:
        _form_line(
            ctx,
            "Firma",
            [b.person(persona, "nom", style="business"), f" {persona.trade}"],
        )
    for field_name in fields:
        _form_line(ctx, FIELD_CAPTIONS[field_name], _field_value(ctx, persona, field_name))


def _place_line(ctx: _Context) -> None:
    ctx.builder.add(ctx.builder.context("place", ctx.place[0]), ", dnia ", *ctx.date_parts())


def _title(ctx: _Context, document_type: str) -> None:
    ctx.builder.add(ctx.builder.context("title", TITLES[document_type]), style="title")


def _clause(ctx: _Context, group: str) -> _Part:
    return ctx.builder.context("clause", ctx.rng.choice(CLAUSES[group]))


def _signature(ctx: _Context, persona: _Persona, caption: str) -> None:
    """A handwritten signature after its caption; only handwritten documents are signed."""

    if ctx.handwriting:
        ctx.builder.add(
            _caption(ctx, caption), ": ", ctx.builder.person(persona, style="signature")
        )


# --------------------------------------------------------------------------- templates


def _power_of_attorney(ctx: _Context) -> None:
    b = ctx.builder
    principal, attorney = ctx.personas[:2]
    _place_line(ctx)
    _title(ctx, "power_of_attorney")
    _party(ctx, "Mocodawca", principal, ("pesel", "id_card", "address"))
    sir = ctx.gendered(attorney, "Pana", "Panią")
    whom = ctx.gendered(attorney, "któremu", "której")
    b.add(
        f"Niniejszym ustanawiam pełnomocnikiem {sir} ",
        b.person(attorney, "acc"),
        f", {whom} udzielam umocowania ",
        _clause(ctx, "scope"),
        ".",
    )
    _party(ctx, "Pełnomocnik", attorney, ("pesel", "address", "phone"))
    to_sir = ctx.gendered(attorney, "Panu", "Pani")
    b.add(
        f"Umocowanie zostaje udzielone {to_sir} ",
        b.person(attorney, "dat"),
        " na czas nieokreślony.",
    )
    if ctx.handwriting:
        _signature(ctx, principal, "Własnoręczny podpis")
    else:
        b.add(_caption(ctx, "Własnoręczny podpis"), ": ................................")


def _contract(ctx: _Context) -> None:
    b = ctx.builder
    client, contractor = ctx.personas[:2]
    _title(ctx, "contract")
    b.add(
        "zawarta w dniu ",
        *ctx.date_parts(),
        " w miejscowości ",
        b.context("place", ctx.place[0]),
        " pomiędzy:",
    )
    _party(ctx, "Zamawiający", client, ("pesel", "id_card", "address", "email"))
    b.add("a")
    _party(ctx, "Wykonawca", contractor, ("nip", "address", "phone", "account"), business=True)
    b.add("§ 1. ", _clause(ctx, "subject"))
    b.add(
        "§ 2. Wynagrodzenie wynosi ",
        ctx.amount(ctx.rng.randrange(50_000, 2_000_000)),
        " brutto i zostanie zapłacone przelewem.",
    )
    b.add("§ 3. Za wykonanie umowy odpowiada ", b.person(contractor, "nom"), ".")
    _signature(ctx, client, "Podpis Zamawiającego")
    _signature(ctx, contractor, "Podpis Wykonawcy")


def _lawsuit(ctx: _Context) -> None:
    b = ctx.builder
    plaintiff, defendant = ctx.personas[:2]
    claim = ctx.rng.randrange(100_000, 5_000_000)
    _place_line(ctx)
    b.add(b.context("court", f"Sąd Rejonowy w {ctx.court[1]}"), ", Wydział I Cywilny")
    _party(
        ctx, ctx.gendered(plaintiff, "Powód", "Powódka"), plaintiff, ("pesel", "address", "phone")
    )
    _party(ctx, ctx.gendered(defendant, "Pozwany", "Pozwana"), defendant, ("address",))
    b.add(_caption(ctx, "Wartość przedmiotu sporu"), ": ", ctx.amount(claim))
    _title(ctx, "lawsuit")
    # Role words are not repeated in sentences, so the captions above stay scoreable.
    b.add(
        "Wnoszę o zasądzenie od ",
        b.person(defendant, "gen"),
        " na rzecz ",
        b.person(plaintiff, "gen"),
        " kwoty ",
        ctx.amount(claim),
        " ",
        _clause(ctx, "claim"),
        ".",
    )
    b.add(_caption(ctx, "Uzasadnienie"), style="heading")
    did = ctx.gendered(plaintiff, "wykonał", "wykonała")
    b.add(
        b.person(plaintiff, "nom"),
        f" {did} na rzecz ",
        b.person(defendant, "gen"),
        " usługę remontową.",
    )
    b.add(
        "Należność miała zostać wpłacona na rachunek nr ",
        b.identifier(plaintiff, "account", "prose"),
        ".",
    )
    b.add(
        "Wezwanie do zapłaty doręczono ",
        b.person(defendant, "dat"),
        ", lecz pozostało ono bez odpowiedzi.",
    )
    _signature(ctx, plaintiff, ctx.gendered(plaintiff, "Podpis powoda", "Podpis powódki"))


def _demand_letter(ctx: _Context) -> None:
    b = ctx.builder
    creditor, debtor = ctx.personas[:2]
    _place_line(ctx)
    _party(
        ctx,
        ctx.gendered(creditor, "Wierzyciel", "Wierzycielka"),
        creditor,
        ("address", "phone", "email"),
    )
    _party(ctx, ctx.gendered(debtor, "Dłużnik", "Dłużniczka"), debtor, ("address", "pesel"))
    _title(ctx, "demand_letter")
    sir = ctx.gendered(debtor, "Pana", "Panią")
    b.add(
        f"Wzywam {sir} ",
        b.person(debtor, "acc"),
        " do zapłaty kwoty ",
        ctx.amount(ctx.rng.randrange(20_000, 900_000)),
        " w terminie 7 dni na rachunek bankowy nr ",
        b.identifier(creditor, "account", "prose"),
        ".",
    )
    b.add(_clause(ctx, "demand"))
    b.add(
        "W sprawie płatności proszę o kontakt pod numerem ",
        b.identifier(creditor, "phone", "prose"),
        " lub na adres ",
        b.identifier(creditor, "email", "prose"),
        ".",
    )
    _signature(ctx, creditor, ctx.gendered(creditor, "Podpis wierzyciela", "Podpis wierzycielki"))


def _invoice(ctx: _Context) -> None:
    b = ctx.builder
    seller, buyer = ctx.personas[:2]
    net = ctx.rng.randrange(10_000, 1_000_000)
    gross = net + net * 23 // 100
    number = f"FV/{ctx.issued.year}/{ctx.issued.month:02d}/{ctx.rng.randrange(1, 1000):04d}"
    _title(ctx, "invoice")
    b.add(_caption(ctx, "Numer faktury"), ": ", b.context("reference", number))
    b.add(_caption(ctx, "Data wystawienia"), ": ", *ctx.date_parts())
    _party(ctx, "Sprzedawca", seller, ("nip", "address", "account"), business=True)
    _party(ctx, "Nabywca", buyer, ("address", "phone"))
    b.add("Usługa remontowa, ilość: 1, cena netto: ", ctx.amount(net), ", stawka VAT: 23%")
    b.add(_caption(ctx, "Do zapłaty"), ": ", ctx.amount(gross))
    b.add(_clause(ctx, "payment"))
    b.add(ctx.gendered(seller, "Wystawił: ", "Wystawiła: "), b.person(seller, "nom"))


def _application(ctx: _Context) -> None:
    b = ctx.builder
    (candidate,) = ctx.personas[:1]
    _title(ctx, "application")
    b.add(b.person(candidate, "nom", style="heading"), style="heading")
    b.add(_caption(ctx, "Dane kontaktowe"), style="heading")
    _party(ctx, None, candidate, ("address", "phone", "email"))
    b.add(_caption(ctx, "Doświadczenie zawodowe"), style="heading")
    b.add(_clause(ctx, "experience"))
    b.add(_caption(ctx, "Wykształcenie"), style="heading")
    b.add(_clause(ctx, "education"))
    b.add(_clause(ctx, "consent"), style="small")
    b.add(b.person(candidate, "nom", style="signature"))


TEMPLATES: Mapping[str, Callable[[_Context], None]] = {
    "power_of_attorney": _power_of_attorney,
    "contract": _contract,
    "lawsuit": _lawsuit,
    "demand_letter": _demand_letter,
    "invoice": _invoice,
    "application": _application,
}


# --------------------------------------------------------------------------- ground truth


def _persona(
    rng: random.Random, person: Person, city: tuple[str, str], street: tuple[str, str]
) -> _Persona:
    street_name, street_locative = street
    address = _Address(
        street=street_name,
        street_locative=street_locative,
        number=rng.choice(HOUSE_NUMBERS),
        postal=values.postal_code(rng),
        city=city[0],
        city_locative=city[1],
    )
    ids = {
        "pesel": values.pesel(rng, female=person.female),
        "nip": values.nip(rng),
        "account": values.bank_account(rng),
        "id_card": values.id_card(rng),
        "phone": values.phone(rng),
        "email": values.email(rng, EMAIL_HANDLES, EMAIL_DOMAINS),
    }
    return _Persona(person=person, address=address, ids=ids, trade=rng.choice(TRADES))


def _group(kind_category: str | None, options: CaseOptions) -> tuple[ItemGroup, str | None]:
    if not options.anonymize:
        return ItemGroup.CONTROL, "Control document: anonymization was turned off."
    if options.categories is None or kind_category is None:
        return ItemGroup.PERSONAL, None
    if kind_category in options.categories:
        return ItemGroup.PERSONAL, None
    return ItemGroup.UNSELECTED, "Category not selected: the value must stay readable."


KeyedItems = tuple[tuple[str, GroundTruthItem], ...]


def _items(builder: _Builder, options: CaseOptions) -> KeyedItems:
    """Ground truth items paired with the builder key of their occurrences."""

    items: list[tuple[str, GroundTruthItem]] = []
    counters: dict[str, int] = {}

    for draft in builder.drafts.values():
        counters[draft.kind] = counters.get(draft.kind, 0) + 1
        number = counters[draft.kind]

        if draft.context:
            item = GroundTruthItem(
                item_id=f"ctx_{draft.kind}_{number}",
                group=ItemGroup.CONTEXT,
                kind=draft.kind,
                value=draft.value,
                fragments=(
                    Fragment("text", tuple(draft.pieces["text"]), CONTEXT_KINDS[draft.kind]),
                ),
                surface_forms=tuple(draft.pieces["text"]),
                occurrences=draft.occurrences,
                styles=tuple(draft.styles),
                reason="Needed by the analysis; must stay readable.",
                handwritten=draft.handwritten,
            )
            items.append((draft.key, item))
            continue

        spec = kind_spec(draft.kind)
        fragments = tuple(
            Fragment(name, tuple(draft.pieces[name]), fragment.mode, fragment.critical)
            for name, fragment in spec.fragments.items()
            if draft.pieces.get(name)
        )

        if not any(fragment.critical for fragment in fragments):
            raise GenerationError(f"{draft.key}: no critical fragment was rendered.")

        group, reason = _group(spec.category, options)
        surface = tuple(dict.fromkeys(text for texts in draft.pieces.values() for text in texts))

        item = GroundTruthItem(
            item_id=f"{draft.kind}_{number}",
            group=group,
            kind=draft.kind,
            value=draft.value,
            fragments=fragments,
            category=spec.category,
            surface_forms=surface,
            occurrences=draft.occurrences,
            styles=tuple(draft.styles),
            reason=reason,
            handwritten=draft.handwritten,
        )
        items.append((draft.key, item))

    return tuple(items)


@dataclass(frozen=True, slots=True)
class Problem:
    key: str
    item_id: str
    context: bool
    message: str


def self_check(builder: _Builder, items: KeyedItems) -> list[Problem]:
    """Items that could not be scored reliably; empty when every item is checkable.

    Each fragment must be readable in the document, and the item must not be
    readable once its own occurrences are blanked out; otherwise a masked value
    could not be told apart from the same words printed elsewhere.
    """

    full = TextLayer("\n".join(builder.lines()))
    problems: list[Problem] = []

    for key, item in items:
        context = item.group == ItemGroup.CONTEXT

        for fragment in item.fragments:
            if full.fragment_exposure(fragment) != Exposure.VISIBLE:
                problems.append(
                    Problem(key, item.item_id, context, f"{fragment.name} is not readable")
                )

        blanked = TextLayer("\n".join(builder.lines_without(key)))
        exposure, readable = blanked.item_exposure(item)

        if context and exposure == Exposure.VISIBLE:
            problems.append(Problem(key, item.item_id, context, "readable even when masked"))
        elif not context and exposure != Exposure.HIDDEN:
            problems.append(
                Problem(key, item.item_id, context, f"also printed elsewhere: {readable}")
            )

    return problems


# --------------------------------------------------------------------------- rendering


def _register_fonts() -> None:
    from matplotlib import get_data_path
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    directory = Path(get_data_path()) / "fonts" / "ttf"

    for name, filename in (
        (FONT_NAME, "DejaVuSans.ttf"),
        (BOLD_FONT_NAME, "DejaVuSans-Bold.ttf"),
    ):
        if name not in pdfmetrics.getRegisteredFontNames():
            path = directory / filename
            if not path.is_file():
                raise FileNotFoundError(f"PDF font not found: {path}")
            pdfmetrics.registerFont(TTFont(name, str(path)))


@dataclass(frozen=True, slots=True)
class Handwriting:
    """Who writes what: one hand fills the form in, every person signs in their own."""

    writing: Hand
    # Builder key of a person, e.g. "person:Jan Kowalski" -> that person's signature.
    signatures: Mapping[str, Hand]
    seed: int

    def hand(self, part: _Part) -> Hand:
        signature = self.signatures.get(part.key or "")
        return signature if part.hand == SIGNATURE and signature is not None else self.writing

    def to_dict(self) -> JsonObject:
        return {
            "writing": self.writing.to_dict(),
            "signatures": {
                key.removeprefix("person:"): hand.to_dict() for key, hand in self.signatures.items()
            },
            "seed": self.seed,
        }


def _draw_handwriting(rng: random.Random, personas: Sequence[_Persona]) -> Handwriting:
    return Handwriting(
        writing=draw_hand(rng),
        signatures={
            f"person:{persona.person.full_name}": draw_hand(rng, signature=True)
            for persona in personas
        },
        seed=rng.randrange(2**32),
    )


def _markup(
    parts: Sequence[_Part],
    draw: Callable[[_Part], str] | None = None,
) -> str:
    chunks: list[str] = []
    for part in parts:
        if part.hand is not None:
            if draw is None:
                raise GenerationError("A handwritten part needs a handwriting renderer.")
            chunks.append(draw(part))
            continue
        text = "<br/>".join(escape(line) for line in part.text.split("\n"))
        chunks.append(f"<b>{text}</b>" if part.bold else text)
    return "".join(chunks)


def render_pdf(
    path: Path,
    blocks: Sequence[_Block],
    title: str,
    handwriting: Handwriting | None = None,
) -> None:
    """Render the blocks; handwritten parts become pictures of ink, never PDF text."""

    if handwriting is None:
        _render_pdf(path, blocks, title, None)
        return

    with tempfile.TemporaryDirectory(prefix="handwriting_") as directory:
        renderer = HandwritingRenderer(Path(directory), handwriting.seed)
        _render_pdf(
            path,
            blocks,
            title,
            lambda part: renderer.markup(part.text, handwriting.hand(part)),
        )


def _render_pdf(
    path: Path,
    blocks: Sequence[_Block],
    title: str,
    draw: Callable[[_Part], str] | None,
) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    _register_fonts()

    body = ParagraphStyle("Body", fontName=FONT_NAME, fontSize=10, leading=15, spaceAfter=6)
    styles = {
        "body": body,
        "title": ParagraphStyle(
            "Title",
            parent=body,
            fontName=BOLD_FONT_NAME,
            fontSize=15,
            leading=20,
            alignment=TA_CENTER,
            spaceBefore=6,
            spaceAfter=12,
        ),
        "heading": ParagraphStyle(
            "Heading", parent=body, fontName=BOLD_FONT_NAME, fontSize=11, spaceBefore=4
        ),
        "small": ParagraphStyle("Small", parent=body, fontSize=8, leading=11),
    }
    note = ParagraphStyle(
        "Note", parent=body, fontSize=8, leading=11, textColor=colors.HexColor("#64748B")
    )

    story: list[object] = [
        Paragraph("MATERIAŁ TESTOWY — FIKCYJNE DANE OSOBOWE.", note),
        Spacer(1, 3 * mm),
    ]
    rows: list[list[Paragraph]] = []

    def flush_rows() -> None:
        if not rows:
            return
        table = Table(list(rows), colWidths=[62 * mm, 108 * mm])
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.lightgrey),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ]
            )
        )
        story.extend((table, Spacer(1, 3 * mm)))
        rows.clear()

    for block in blocks:
        if block.style == "row":
            rows.append([Paragraph(_markup(cell, draw), body) for cell in block.cells])
            continue
        flush_rows()
        story.append(Paragraph(_markup(block.cells[0], draw), styles[block.style]))

    flush_rows()

    SimpleDocTemplate(
        str(path),
        pagesize=A4,
        rightMargin=20 * mm,
        leftMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title,
        author="Anonymization benchmark",
    ).build(story)


# --------------------------------------------------------------------------- cases


def _draw_options(rng: random.Random, config: RunConfig, *, control: bool) -> CaseOptions:
    if control:
        # Controls never reach the language model: their data is not masked.
        return CaseOptions(anonymize=False, categories=None, ai_analysis=False)

    if config.categories.strip().lower() == "random":
        count = rng.randint(1, len(CATEGORIES))
        chosen = set(rng.sample(CATEGORIES, count))
        categories: tuple[str, ...] | None = tuple(c for c in CATEGORIES if c in chosen)
    else:
        categories = resolve_categories(config.categories)

    return CaseOptions(anonymize=True, categories=categories, ai_analysis=config.ai_analysis)


def _build(
    rng: random.Random, document_type: str, options: CaseOptions, *, handwriting: bool = False
) -> tuple[_Builder, KeyedItems, JsonObject, Handwriting | None]:
    problems: list[Problem] = []

    for attempt in range(1, MAX_ATTEMPTS + 1):
        # Distinct people, streets and cities, so no value can be read as another one.
        people = rng.sample(PEOPLE, 2)
        cities = rng.sample(CITIES, 4)
        streets = rng.sample(STREETS, 2)
        personas = [
            _persona(rng, person, city, street)
            for person, city, street in zip(people, cities[:2], streets, strict=True)
        ]
        ctx = _Context(
            rng=rng,
            builder=_Builder(handwriting=handwriting),
            personas=personas,
            place=cities[2],
            court=cities[3],
            issued=date(2026, 1, 1) + timedelta(days=rng.randrange(330)),
            presentation=rng.choice(PRESENTATIONS),
            form_layout=rng.choice(FORM_LAYOUTS),
        )
        TEMPLATES[document_type](ctx)
        items = _items(ctx.builder, options)
        problems = self_check(ctx.builder, items)

        if any(not problem.context for problem in problems):
            # Personal data must always be scoreable: draw the document again.
            continue

        # Context text repeated elsewhere (e.g. "Powód" in a sentence) is simply not scored.
        dropped = {problem.key for problem in problems}
        metadata: JsonObject = {
            "presentation": ctx.presentation,
            "form_layout": ctx.form_layout if ctx.presentation == "form" else None,
            "attempts": attempt,
            "unscored_context": sorted(
                {problem.item_id: problem.message for problem in problems}.items()
            ),
        }
        # Hands are drawn only for handwritten documents, so printed runs keep their seeds.
        hands = _draw_handwriting(rng, ctx.personas[:2]) if handwriting else None
        kept = tuple(pair for pair in items if pair[0] not in dropped)
        return ctx.builder, kept, metadata, hands

    raise GenerationError(
        f"{document_type}: no checkable document after {MAX_ATTEMPTS} attempts: "
        + "; ".join(f"{p.item_id}: {p.message}" for p in problems[:5])
    )


def _plan(rng: random.Random, config: RunConfig) -> list[tuple[str, str, Variant, bool]]:
    selected = resolve_document_types(config.document_types)
    total = config.document_count + config.control_count
    types = [selected[index % len(selected)] for index in range(total)]
    rng.shuffle(types)
    variants = [config.variants[index % len(config.variants)] for index in range(total)]
    rng.shuffle(variants)
    controls = set(rng.sample(range(total), config.control_count))

    plan: list[tuple[str, str, Variant, bool]] = []
    for index, (document_type, variant) in enumerate(zip(types, variants, strict=True), 1):
        control = index - 1 in controls
        prefix = "control" if control else "document"
        plan.append((f"{prefix}_{index:03d}_{document_type}", document_type, variant, control))
    return plan


def generate_documents(output_directory: Path, config: RunConfig) -> list[GeneratedCase]:
    # Reproducible synthetic test data, not security-sensitive randomness.
    rng = random.Random(config.seed)  # noqa: S311
    output_directory = Path(output_directory)

    if config.handwriting:
        check_fonts()

    output_directory.mkdir(parents=True, exist_ok=True)

    plan = _plan(rng, config)

    for case_id, *_ in plan:
        path = output_directory / f"{case_id}.pdf"
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite: {path}")

    cases: list[GeneratedCase] = []

    for case_id, document_type, variant, control in plan:
        options = _draw_options(rng, config, control=control)
        builder, items, metadata, hands = _build(
            rng, document_type, options, handwriting=config.handwriting
        )
        path = output_directory / f"{case_id}.pdf"
        temporary = path.with_suffix(".pdf.tmp")

        metadata.update(
            {
                "generator_version": GENERATOR_VERSION,
                "seed": config.seed,
                "variant": variant.value,
                "synthetic_identifiers": True,
            }
        )
        if hands is not None:
            metadata["handwriting"] = hands.to_dict()

        try:
            render_pdf(temporary, builder.blocks, TITLES[document_type], hands)
            if variant == Variant.SCAN:
                metadata["scan"] = degrade_pdf(temporary, rng)
            elif hands is not None:
                # A handwritten form exists on paper: even the clean variant is a picture.
                metadata["raster"] = rasterize_pdf(temporary)
            metadata["sha256"] = hashlib.sha256(temporary.read_bytes()).hexdigest()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

        cases.append(
            GeneratedCase(
                case_id=case_id,
                document_type=document_type,
                filename=path.name,
                variant=variant,
                options=options,
                items=tuple(item for _, item in items),
                text="\n".join(builder.lines()),
                metadata=metadata,
            )
        )

    return cases
