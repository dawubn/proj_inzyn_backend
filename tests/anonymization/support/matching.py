"""Decide whether a value can still be read in an output text.

The same functions judge the generated document (self-check) and the backend
output, so a value is only scored if the matcher can find it before masking.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from difflib import SequenceMatcher
from functools import cached_property
from itertools import pairwise

from .catalog import BACKEND_LABELS
from .models import Exposure, Fragment, GroundTruthItem, MatchMode

# Words of this length or longer tolerate one misread or lost letter. Numbers never do:
# a different digit is a different number.
FUZZY_MIN_LENGTH = 5
FUZZY_RATIO = 0.85
# Identifiers this long (phone, NIP, PESEL, ID card, account) still count as readable
# with one misread character; shorter numbers (postal codes, dates) must match exactly.
NEAR_MIN_LENGTH = 9
# Shortest run of characters that counts as a partially readable identifier.
PARTIAL_MIN_RUN = 5
PARTIAL_MIN_SHARE = 0.5
# Words shorter than this do not make a value partially readable ("ul", "12", "w").
SIGNIFICANT_WORD = 4

_EXTRA_FOLD = str.maketrans({"ł": "l", "Ł": "l", "đ": "d", "ø": "o"})
_TOKEN = re.compile(r"[a-z0-9]+")
_LABEL_NAMES = "|".join(re.escape(label) for label in sorted(BACKEND_LABELS, key=len, reverse=True))
# Only capitals, "/" and spaces may sit inside a label, so a misread bracket can never
# swallow real text such as digits that follow it.
_FULL_LABEL = re.compile(r"(?i:\[?\s*UTAJNIONO\s*:?)\s*[A-ZĄĆĘŁŃÓŚŹŻ/ ]{0,30}\]")
_LABEL_TAIL = re.compile(rf"(?<![\w/])(?:{_LABEL_NAMES})\s*\]", re.IGNORECASE)
_LABEL_HEAD = re.compile(r"\[?\s*UTAJNIONO\b\s*:?", re.IGNORECASE)
_AT_VARIANTS = re.compile(r"\(at\)|\[at\]|[©®]", re.IGNORECASE)


def fold(text: str) -> str:
    """Lowercase text without diacritics; "Łąkowa" becomes "lakowa"."""

    decomposed = unicodedata.normalize("NFKD", text.translate(_EXTRA_FOLD))
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return stripped.casefold()


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(fold(text))


def digits(text: str) -> str:
    return "".join(char for char in text if char.isdigit())


def alnum(text: str) -> str:
    return "".join(_TOKEN.findall(fold(text)))


def email_form(text: str) -> str:
    return re.sub(r"\s+", "", _AT_VARIANTS.sub("@", fold(text)))


def count_labels(text: str) -> dict[str, int]:
    """Mask labels read back from the output, e.g. {"PESEL": 2}."""

    counts: Counter[str] = Counter()

    for match in _FULL_LABEL.finditer(text):
        inner = re.sub(r"(?i)^\[?\s*utajniono\s*:?\s*", "", match.group(0)).rstrip("] ").upper()
        counts[inner or "?"] += 1

    return dict(sorted(counts.items()))


def strip_labels(text: str) -> str:
    """Remove the backend's mask labels so that "[UTAJNIONO: PESEL]" never reads as a caption."""

    text = _FULL_LABEL.sub(" ", text)
    text = _LABEL_TAIL.sub(" ", text)
    return _LABEL_HEAD.sub(" ", text)


def _similar(left: str, right: str) -> bool:
    if left == right:
        return True

    if not (left.isalpha() and right.isalpha()):
        return False

    # One misread or lost letter is tolerated; a different name of similar spelling is not.
    if min(len(left), len(right)) < FUZZY_MIN_LENGTH or abs(len(left) - len(right)) > 1:
        return False

    matcher = SequenceMatcher(None, left, right, autojunk=False)
    return matcher.real_quick_ratio() >= FUZZY_RATIO and matcher.ratio() >= FUZZY_RATIO


def _longest_common_run(left: str, right: str) -> int:
    if not left or not right:
        return 0
    match = SequenceMatcher(None, left, right, autojunk=False).find_longest_match(
        0, len(left), 0, len(right)
    )
    return match.size


def _near_in(value: str, haystack: str) -> bool:
    """`value` appears in `haystack` with at most one character misread.

    With a single substitution one half of the value is intact, so only places
    where a half matches exactly are compared.
    """

    size = len(value)

    if size < NEAR_MIN_LENGTH or len(haystack) < size:
        return False

    half = size // 2
    starts: set[int] = set()

    for piece, offset in ((value[:half], 0), (value[half:], half)):
        position = haystack.find(piece)
        while position != -1:
            start = position - offset
            if 0 <= start <= len(haystack) - size:
                starts.add(start)
            position = haystack.find(piece, position + 1)

    return any(
        sum(a != b for a, b in zip(value, haystack[start : start + size], strict=True)) <= 1
        for start in starts
    )


def _partial_run(value: str) -> int:
    return max(PARTIAL_MIN_RUN, math.ceil(PARTIAL_MIN_SHARE * len(value)))


class TextLayer:
    """An output text split into lines; values may be wrapped onto the next line."""

    def __init__(self, text: str) -> None:
        self.raw = text
        self.lines = [line for line in strip_labels(text).splitlines() if line.strip()]

    @cached_property
    def windows(self) -> list[str]:
        """Single lines and pairs of consecutive lines."""

        return self.lines + [f"{first}\n{second}" for first, second in pairwise(self.lines)]

    @cached_property
    def _tokens(self) -> list[list[str]]:
        return [tokens(window) for window in self.windows]

    @cached_property
    def _digits(self) -> list[str]:
        return [digits(window) for window in self.windows]

    @cached_property
    def _alnum(self) -> list[str]:
        return [alnum(window) for window in self.windows]

    @cached_property
    def _email(self) -> list[str]:
        return [email_form(window) for window in self.windows]

    def _match_words(self, value: str) -> Exposure:
        wanted = tokens(value)

        if not wanted:
            return Exposure.HIDDEN

        significant = [word for word in wanted if len(word) >= SIGNIFICANT_WORD and word.isalpha()]
        partial = False

        for found in self._tokens:
            for start in range(len(found) - len(wanted) + 1):
                if all(_similar(word, found[start + offset]) for offset, word in enumerate(wanted)):
                    return Exposure.VISIBLE

            if len(wanted) > 1 and any(
                _similar(word, candidate) for word in significant for candidate in found
            ):
                partial = True

        return Exposure.PARTIAL if partial else Exposure.HIDDEN

    @staticmethod
    def _match_run(value: str, haystacks: Sequence[str]) -> Exposure:
        if not value:
            return Exposure.HIDDEN

        if any(value in haystack or _near_in(value, haystack) for haystack in haystacks):
            return Exposure.VISIBLE

        needed = _partial_run(value)

        if len(value) > needed and any(
            _longest_common_run(value, haystack) >= needed for haystack in haystacks
        ):
            return Exposure.PARTIAL

        return Exposure.HIDDEN

    def _match_email(self, value: str) -> Exposure:
        wanted = email_form(value)

        if any(wanted in window for window in self._email):
            return Exposure.VISIBLE

        local, _, domain = wanted.partition("@")
        pieces = (f"{local}@", f"@{domain}")

        if any(piece in window for piece in pieces for window in self._email):
            return Exposure.PARTIAL

        return Exposure.HIDDEN

    def match(self, value: str, mode: MatchMode) -> Exposure:
        if mode == MatchMode.WORDS:
            return self._match_words(value)
        if mode == MatchMode.DIGITS:
            return self._match_run(digits(value), self._digits)
        if mode == MatchMode.ALNUM:
            return self._match_run(alnum(value), self._alnum)
        if mode == MatchMode.EMAIL:
            return self._match_email(value)
        raise ValueError(f"Unsupported match mode: {mode!r}.")

    def fragment_exposure(self, fragment: Fragment) -> Exposure:
        best = Exposure.HIDDEN

        for alternative in fragment.alternatives:
            exposure = self.match(alternative, fragment.mode)

            if exposure == Exposure.VISIBLE:
                return exposure

            if exposure == Exposure.PARTIAL:
                best = exposure

        return best

    def item_exposure(self, item: GroundTruthItem) -> tuple[Exposure, tuple[str, ...]]:
        """Visible when every critical fragment is readable, partial when anything is."""

        results = {fragment.name: self.fragment_exposure(fragment) for fragment in item.fragments}
        readable = tuple(name for name, exposure in results.items() if exposure != Exposure.HIDDEN)
        critical = [fragment.name for fragment in item.fragments if fragment.critical]

        if critical and all(results[name] == Exposure.VISIBLE for name in critical):
            return Exposure.VISIBLE, readable

        if readable:
            return Exposure.PARTIAL, readable

        return Exposure.HIDDEN, readable


def layer_from_lines(lines: Iterable[str]) -> TextLayer:
    return TextLayer("\n".join(lines))
