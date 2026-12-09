"""Evaluate user-authored patterns with a bounded regex engine."""

from collections.abc import Iterator
from typing import Protocol, cast

import re2

MAX_PATTERN_LENGTH = 256
MAX_VALUE_LENGTH = 4096


class InvalidCustomPatternError(ValueError):
    pass


class PatternMatch(Protocol):
    def span(self) -> tuple[int, int]: ...


class CompiledPattern(Protocol):
    def fullmatch(self, value: str) -> object | None: ...
    def search(self, value: str) -> object | None: ...
    def finditer(self, value: str) -> Iterator[PatternMatch]: ...


def compile_custom_pattern(pattern: str) -> CompiledPattern:
    if not pattern.strip() or len(pattern) > MAX_PATTERN_LENGTH:
        raise InvalidCustomPatternError("Enter a pattern of at most 256 characters.")
    options = re2.Options()
    options.log_errors = False
    options.max_mem = 2 * 1024 * 1024
    try:
        compiled = re2.compile(pattern, options=options)
    except re2.error as exc:
        raise InvalidCustomPatternError(
            "The pattern uses invalid or unsupported regex syntax."
        ) from exc
    if compiled.fullmatch(""):
        raise InvalidCustomPatternError("A format rule must require a non-empty value.")
    return cast(CompiledPattern, compiled)
