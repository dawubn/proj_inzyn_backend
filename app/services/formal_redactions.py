import re
from dataclasses import dataclass

from app.services.formal_context import normalize

_MARKER = r"(?:utajni\w*|tajniono|ajniono)"
REDACTION_LABEL_RE = re.compile(
    rf"\[?\s*{_MARKER}\s*[:.;]?\s*"
    r"(?P<label>data|adres|imi[eę](?:\s*/\s*naz\w*)?|im|"
    r"pesel|email|telefon|nip|regon|krs|numer dokumentu|numer rachunku|numer karty|numer kw|"
    r"numer rejestracyjny|numer identyfikacyjny|podpis|zdj[eę]cie|kod|dane medyczne)\s*\]?",
    re.IGNORECASE,
)
_MASK_RE = re.compile(
    rf"\[\s*(?:{_MARKER}|ukryto)(?:\s*[:.;]\s*(?P<bracketed>[^\[\]\r\n]{{0,80}}))?\s*\]"
    rf"|{REDACTION_LABEL_RE.pattern}",
    re.IGNORECASE,
)
_TYPES = {
    "data": "date",
    "person": "person",
    "email": "email",
    "telefon": "phone",
    "adres": "address",
    "podpis": "signature",
    **dict.fromkeys(
        (
            "pesel",
            "nip",
            "regon",
            "krs",
            "numer dokumentu",
            "numer rachunku",
            "numer karty",
            "numer kw",
            "numer rejestracyjny",
            "numer identyfikacyjny",
            "kod",
        ),
        "identifier",
    ),
}


def canonical_redaction_label(label: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", normalize(label)).strip()
    if normalized in {"im", "imie"} or normalized.startswith("imie naz"):
        return "person"
    return normalized


@dataclass(frozen=True)
class RedactionSpan:
    start: int
    end: int
    label: str
    data_type: str | None


def redaction_spans(text: str) -> list[RedactionSpan]:
    spans = []
    for match in _MASK_RE.finditer(text):
        label = canonical_redaction_label(match.group("bracketed") or match.group("label") or "")
        marker = match.group()
        start = match.end() - len(marker.lstrip())
        end = match.start() + len(marker.rstrip())
        spans.append(RedactionSpan(start, end, label, _TYPES.get(label)))
    return spans
