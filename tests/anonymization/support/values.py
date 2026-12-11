"""Fictional identifiers with valid check digits and the formats they are printed in."""

from __future__ import annotations

import random
import string
from dataclasses import dataclass
from datetime import date, timedelta

PESEL_WEIGHTS = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
NIP_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)
ID_CARD_WEIGHTS = (7, 3, 1, 9, 7, 3, 1, 7, 3)
MOBILE_PREFIXES = ("50", "51", "53", "57", "60", "66", "69", "72", "73", "78", "79", "88")


@dataclass(frozen=True, slots=True)
class Identifier:
    # Canonical value, e.g. digits only; used for scoring.
    value: str
    # Text printed in the document.
    printed: str


def pesel(rng: random.Random, *, female: bool) -> Identifier:
    born = date(1950, 1, 1) + timedelta(days=rng.randrange(365 * 53))
    month = born.month + (20 if born.year >= 2000 else 0)
    serial = f"{rng.randrange(1000):03d}"
    sex_digit = rng.choice((0, 2, 4, 6, 8) if female else (1, 3, 5, 7, 9))
    body = f"{born.year % 100:02d}{month:02d}{born.day:02d}{serial}{sex_digit}"
    check = (10 - sum(int(d) * w for d, w in zip(body, PESEL_WEIGHTS, strict=True)) % 10) % 10
    value = f"{body}{check}"
    return Identifier(value=value, printed=value)


def pesel_valid(value: str) -> bool:
    if len(value) != 11 or not value.isdigit():
        return False
    total = sum(int(d) * w for d, w in zip(value[:10], PESEL_WEIGHTS, strict=True))
    return (10 - total % 10) % 10 == int(value[10])


def nip(rng: random.Random) -> Identifier:
    while True:
        body = f"{rng.randrange(1, 10)}" + "".join(str(rng.randrange(10)) for _ in range(8))
        check = sum(int(d) * w for d, w in zip(body, NIP_WEIGHTS, strict=True)) % 11
        if check != 10:
            break

    value = f"{body}{check}"
    printed = rng.choice(
        (
            f"{value[:3]}-{value[3:6]}-{value[6:8]}-{value[8:]}",
            f"{value[:3]}-{value[3:5]}-{value[5:7]}-{value[7:]}",
            value,
        )
    )
    return Identifier(value=value, printed=printed)


def nip_valid(value: str) -> bool:
    if len(value) != 10 or not value.isdigit():
        return False
    total = sum(int(d) * w for d, w in zip(value[:9], NIP_WEIGHTS, strict=True))
    return total % 11 == int(value[9])


def _iban_check_digits(country: str, bban: str) -> str:
    numeric = "".join(str(int(char, 36)) for char in f"{bban}{country}00")
    return f"{98 - int(numeric) % 97:02d}"


def iban_valid(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    rotated = compact[4:] + compact[:4]
    return int("".join(str(int(char, 36)) for char in rotated)) % 97 == 1


def bank_account(rng: random.Random) -> Identifier:
    bban = "".join(str(rng.randrange(10)) for _ in range(24))
    digits = f"{_iban_check_digits('PL', bban)}{bban}"
    groups = " ".join([digits[:2]] + [digits[i : i + 4] for i in range(2, 26, 4)])
    printed = rng.choice((f"PL{groups}", groups, digits))
    return Identifier(value=digits, printed=printed)


def _id_card_value(char: str) -> int:
    return int(char) if char.isdigit() else ord(char) - ord("A") + 10


def id_card(rng: random.Random) -> Identifier:
    letters = "".join(rng.choice(string.ascii_uppercase) for _ in range(3))
    tail = "".join(str(rng.randrange(10)) for _ in range(5))
    draft = f"{letters}0{tail}"
    total = sum(
        _id_card_value(char) * weight
        for index, (char, weight) in enumerate(zip(draft, ID_CARD_WEIGHTS, strict=True))
        if index != 3
    )
    value = f"{letters}{total % 10}{tail}"
    printed = rng.choice((value, f"{value[:3]} {value[3:]}"))
    return Identifier(value=value, printed=printed)


def id_card_valid(value: str) -> bool:
    if len(value) != 9 or not value[:3].isalpha() or not value[3:].isdigit():
        return False
    total = sum(
        _id_card_value(char) * weight
        for index, (char, weight) in enumerate(zip(value.upper(), ID_CARD_WEIGHTS, strict=True))
        if index != 3
    )
    return total % 10 == int(value[3])


def phone(rng: random.Random) -> Identifier:
    digits = rng.choice(MOBILE_PREFIXES) + "".join(str(rng.randrange(10)) for _ in range(7))
    spaced = f"{digits[:3]} {digits[3:6]} {digits[6:]}"
    printed = rng.choice((f"+48 {spaced}", spaced, f"{digits[:3]}-{digits[3:6]}-{digits[6:]}"))
    return Identifier(value=digits, printed=printed)


def email(rng: random.Random, handles: tuple[str, ...], domains: tuple[str, ...]) -> Identifier:
    value = f"{rng.choice(handles)}.{rng.randrange(10, 100)}@{rng.choice(domains)}"
    return Identifier(value=value, printed=value)


def postal_code(rng: random.Random) -> str:
    return f"{rng.randrange(10, 100)}-{rng.randrange(100, 1000)}"


def money(grosze: int) -> str:
    """Amount as printed on Polish documents: 1 845,00 zł."""

    zloty = f"{grosze // 100:,}".replace(",", " ")
    return f"{zloty},{grosze % 100:02d} zł"
