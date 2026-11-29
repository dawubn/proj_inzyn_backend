"""Evaluate text rules without treating redaction captions as document values."""

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from app.schemas.custom_validation_profile import DocumentCheck, DocumentClause
from app.services.custom_regex import CompiledPattern, compile_custom_pattern
from app.services.formal_redactions import RedactionSpan, redaction_spans

MAX_DOCUMENT_RULE_LENGTH = 2_000_000
_UNCERTAIN_OCR = {"LOW_OCR_CONFIDENCE", "UNREADABLE_PAGE", "INSUFFICIENT_TEXT"}


def _normalize_phrase(text: str) -> str:
    return " ".join(text.casefold().split())


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    prefix = r"(?<!\w)" if re.match(r"\w", phrase[0]) else ""
    suffix = r"(?!\w)" if re.match(r"\w", phrase[-1]) else ""
    return re.compile(prefix + re.escape(phrase) + suffix)


def _replace_masks(text: str, masks: list[RedactionSpan]) -> str:
    parts: list[str] = []
    start = 0
    for mask in masks:
        parts.extend((text[start : mask.start], "\N{OBJECT REPLACEMENT CHARACTER}"))
        start = mask.end
    parts.append(text[start:])
    return "".join(parts)


@dataclass(frozen=True)
class _SearchText:
    text: str
    masks: list[RedactionSpan]
    normalized: str

    @classmethod
    def from_text(cls, text: str, masks: list[RedactionSpan] | None = None) -> "_SearchText":
        if masks is None:
            masks = redaction_spans(text)
        return cls(text, masks, _normalize_phrase(_replace_masks(text, masks)))

    def matches_pattern(self, pattern: CompiledPattern) -> bool | None:
        if not self.masks:
            return pattern.search(self.text) is not None
        remaining = iter(self.masks)
        mask = next(remaining, None)
        overlaps_visible_text = False
        for match in pattern.finditer(self.text):
            start, end = match.span()
            while mask and mask.end <= start:
                mask = next(remaining, None)
            if mask is None or (start < mask.start and end <= mask.start):
                return True
            if start < mask.start or end > mask.end:
                overlaps_visible_text = True
        return None if overlaps_visible_text else False

    def could_hide(self, check: DocumentCheck, phrase: str | None) -> bool:
        # A typed mismatch can rule a mask out, but an unrecognized marker stays uncertain.
        data_type = check.redacted_data_type
        if not any(data_type is None or mask.data_type in {None, data_type} for mask in self.masks):
            return False
        # Even with OCR spacing around punctuation, one e-mail value cannot contain a
        # space-separated phrase of alphabetic words unless a part is visible beside it.
        if (
            phrase
            and data_type is None
            and len(self.masks) == 1
            and self.masks[0].data_type == "email"
        ):
            mask = self.masks[0]
            words = phrase.split()
            if len(words) > 1 and all(word.isalpha() for word in words):
                left = _normalize_phrase(self.text[: mask.start])[-len(phrase) :]
                right = _normalize_phrase(self.text[mask.end :])[: len(phrase)]
                return words[0] in left or words[-1] in right
        return True


class DocumentChecks:
    def __init__(self, raw_text: str, fields: dict[str, Any]) -> None:
        self._whole = _SearchText.from_text(unicodedata.normalize("NFKC", raw_text))
        limitations = _UNCERTAIN_OCR.intersection(fields.get("ocr_limitations") or [])
        if fields.get("only_masks_have_low_ocr_confidence") is True:
            limitations.discard("LOW_OCR_CONFIDENCE")
        self._incomplete = bool(limitations) or bool(
            set(fields.get("redaction_labels") or []) - {mask.label for mask in self._whole.masks}
        )

    def evaluate(self, clause: DocumentClause) -> bool | None:
        outcomes = [self.check(check) for check in clause.checks]
        decisive = clause.mode == "any"
        if decisive in outcomes:
            return decisive
        return None if None in outcomes else not decisive

    def _scoped_lines(self, label: str) -> list[_SearchText]:
        label_pattern = _phrase_pattern(_normalize_phrase(unicodedata.normalize("NFKC", label)))
        candidates = []
        masks = self._whole.masks
        first_mask = 0
        for match in re.finditer(r"[^\r\n\f]+", self._whole.text):
            line = match.group()
            if not label_pattern.match(_normalize_phrase(line)):
                continue
            start, end = match.span()
            while first_mask < len(masks) and masks[first_mask].end <= start:
                first_mask += 1
            line_masks = []
            for index in range(first_mask, len(masks)):
                mask = masks[index]
                if mask.start >= end:
                    break
                line_masks.append(
                    replace(
                        mask, start=max(mask.start, start) - start, end=min(mask.end, end) - start
                    )
                )
            row = _SearchText.from_text(line, line_masks)
            if label_pattern.match(row.normalized):
                candidates.append(row)
        return candidates

    def check(self, check: DocumentCheck) -> bool | None:
        candidates = self._scoped_lines(check.line_label) if check.line_label else [self._whole]
        phrase = None
        masked_match = False
        if check.kind == "phrase":
            phrase = _normalize_phrase(unicodedata.normalize("NFKC", check.value))
            pattern = _phrase_pattern(phrase)
            found = any(pattern.search(candidate.normalized) for candidate in candidates)
        else:
            regex = compile_custom_pattern(check.value)
            matches = {candidate.matches_pattern(regex) for candidate in candidates}
            found = True in matches
            masked_match = None in matches
        if found:
            return check.present
        if masked_match or self._incomplete:
            return None
        if any(candidate.could_hide(check, phrase) for candidate in candidates):
            return None
        return not check.present
