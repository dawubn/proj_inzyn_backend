"""Read the application log files for the admin panel, newest lines first.

The files hold one JSON record per line (see app.core.logging). Several files (one per
service and day) are merged by time. E-mail addresses and document names are masked in
everything returned, so the full values stay only in the related analysis.
"""

from __future__ import annotations

import heapq
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any

from app.core.logging import LOG_FILE_SUFFIX, log_file_day

_BLOCK_SIZE = 64 * 1024
_LEVEL_ALIASES = {"warn": "warning", "fatal": "critical", "exception": "error"}
_RESERVED_KEYS = {"timestamp", "level", "source", "service", "event"}
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_FILE_RE = re.compile(
    r"\b([\w\-]{1,3})[\w\-.]*?(\.(?:pdf|png|jpe?g|tiff?|docx?|webp))\b", re.IGNORECASE
)
_FILE_KEYS = {"filename", "original_filename", "document", "file", "path", "storage_path"}


def mask_text(value: str) -> str:
    """a***@example.com for e-mails, umo…pdf for document names."""
    value = _EMAIL_RE.sub(r"\1***@\2", value)
    return _FILE_RE.sub(r"\1…\2", value)


def _mask_value(key: str, value: object) -> object:
    if isinstance(value, str):
        if key in _FILE_KEYS:
            path = Path(value)
            stem = path.stem
            return f"{stem[:3]}…{path.suffix}" if stem else value
        return mask_text(value)
    if isinstance(value, dict):
        return {k: _mask_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_value(key, item) for item in value]
    return value


def normalize_level(level: str | None) -> str:
    level = (level or "info").lower()
    return _LEVEL_ALIASES.get(level, level)


@dataclass(order=True)
class LogRecord:
    sort_key: float
    timestamp: datetime = field(compare=False)
    level: str = field(compare=False)
    source: str = field(compare=False)
    service: str = field(compare=False)
    message: str = field(compare=False)
    fields: dict[str, Any] = field(compare=False)

    def as_line(self) -> str:
        extras = " ".join(
            f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
            for key, value in self.fields.items()
        )
        stamp = self.timestamp.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        return f"{stamp} {self.level.upper():<8} {self.source} {self.message} {extras}".rstrip()


def parse_line(line: str, default_service: str) -> LogRecord | None:
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    try:
        timestamp = datetime.fromisoformat(str(data.get("timestamp")))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    fields = {
        key: _mask_value(key, value) for key, value in data.items() if key not in _RESERVED_KEYS
    }
    return LogRecord(
        sort_key=-timestamp.timestamp(),
        timestamp=timestamp,
        level=normalize_level(data.get("level")),
        source=str(data.get("source") or "app"),
        service=str(data.get("service") or default_service),
        message=mask_text(str(data.get("event", ""))),
        fields=fields,
    )


def _reverse_lines(path: Path) -> Iterator[str]:
    """Lines of a file from the last one to the first, reading it in blocks."""
    with path.open("rb") as file:
        file.seek(0, 2)
        position = file.tell()
        remainder = b""
        while position > 0:
            size = min(_BLOCK_SIZE, position)
            position -= size
            file.seek(position)
            chunk = file.read(size) + remainder
            lines = chunk.split(b"\n")
            remainder = lines.pop(0)
            for line in reversed(lines):
                if line.strip():
                    yield line.decode("utf-8", errors="replace")
        if remainder.strip():
            yield remainder.decode("utf-8", errors="replace")


def _service_of(path: Path) -> str:
    return path.name.removesuffix(LOG_FILE_SUFFIX)[:-11] or "app"


def _records(path: Path) -> Iterator[LogRecord]:
    service = _service_of(path)
    for line in _reverse_lines(path):
        record = parse_line(line, service)
        if record is not None:
            yield record


@dataclass
class LogQuery:
    levels: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    services: set[str] = field(default_factory=set)
    search: str | None = None
    since: datetime | None = None
    before: datetime | None = None

    def matches(self, record: LogRecord) -> bool:
        if self.before is not None and record.timestamp >= self.before:
            return False
        if self.levels and record.level not in self.levels:
            return False
        if self.services and record.service not in self.services:
            return False
        if self.sources and not any(
            record.source == source or record.source.startswith(f"{source}.")
            for source in self.sources
        ):
            return False
        if self.search:
            haystack = f"{record.message} {record.source} " + json.dumps(
                record.fields, ensure_ascii=False, default=str
            )
            if self.search.lower() not in haystack.lower():
                return False
        return True


class LogReader:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def _files(self, since: datetime | None) -> list[Path]:
        if not self._directory.is_dir():
            return []
        files = [
            path
            for path in self._directory.glob(f"*{LOG_FILE_SUFFIX}")
            if (day := log_file_day(path)) is not None
            and (since is None or day >= since.astimezone(UTC).date())
        ]
        return sorted(files)

    def iter_records(self, query: LogQuery) -> Iterator[LogRecord]:
        """Matching records, newest first, stopping at `query.since`."""
        streams = [_records(path) for path in self._files(query.since)]
        for record in heapq.merge(*streams):
            if query.since is not None and record.timestamp < query.since:
                break
            if query.matches(record):
                yield record

    def read(self, query: LogQuery, limit: int) -> tuple[list[LogRecord], datetime | None]:
        """Up to `limit` records and the cursor for older ones."""
        records = list(islice(self.iter_records(query), limit + 1))
        has_more = len(records) > limit
        records = records[:limit]
        return records, (records[-1].timestamp if has_more and records else None)

    def lines_today(self) -> int:
        today = datetime.now(UTC).date()
        total = 0
        for path in self._files(None):
            if log_file_day(path) == today:
                with path.open("rb") as file:
                    total += sum(
                        chunk.count(b"\n") for chunk in iter(lambda: file.read(_BLOCK_SIZE), b"")
                    )
        return total

    def sources(self, scan_limit: int = 20_000) -> list[str]:
        """Sources of the most recent lines, for the filter of the log viewer."""
        found = {record.source for record in islice(self.iter_records(LogQuery()), scan_limit)}
        return sorted(found)
