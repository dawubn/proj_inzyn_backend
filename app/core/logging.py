"""Logging setup: structlog to stdout and, for the admin panel, JSON lines to daily files.

Each process writes to `<LOG_DIR>/<service>-<YYYY-MM-DD>.log`. Lines are appended with a
single write, so several processes of the same service can share a file. Files older than
LOG_RETENTION_DAYS are removed when a new day starts.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from collections.abc import Mapping, MutableMapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

import structlog
from structlog.typing import EventDict, WrappedLogger

from app.core.config import settings

LOG_FILE_SUFFIX = ".log"


def detect_service_name() -> str:
    """Name of this process in log files: api, worker or beat."""
    if settings.LOG_SERVICE_NAME:
        return settings.LOG_SERVICE_NAME
    argv = " ".join(sys.argv).lower()
    if "celery" in argv:
        return "beat" if " beat" in argv else "worker"
    return "api"


def short_source(name: str | None) -> str:
    """Logger name as shown in the log viewer: app.tasks.legal_analysis -> tasks.legal_analysis."""
    if not name:
        return "app"
    return name.removeprefix("app.") or "app"


class DailyJsonLinesWriter:
    """Appends JSON lines to one file per day and removes files past the retention."""

    def __init__(self, directory: Path, service: str, retention_days: int) -> None:
        self._directory = directory
        self._service = service
        self._retention_days = max(retention_days, 1)
        self._lock = threading.Lock()
        self._day: date | None = None
        self._file: TextIO | None = None
        self.enabled = True

    def _path_for(self, day: date) -> Path:
        return self._directory / f"{self._service}-{day.isoformat()}{LOG_FILE_SUFFIX}"

    def _rotate(self, today: date) -> None:
        if self._file is not None:
            self._file.close()
        self._directory.mkdir(parents=True, exist_ok=True)
        self._file = self._path_for(today).open("a", encoding="utf-8")
        self._day = today
        self._purge(today)

    def _purge(self, today: date) -> None:
        oldest_kept = today - timedelta(days=self._retention_days - 1)
        for path in self._directory.glob(f"*{LOG_FILE_SUFFIX}"):
            day = log_file_day(path)
            if day is not None and day < oldest_kept:
                path.unlink(missing_ok=True)

    def write(self, record: Mapping[str, Any]) -> None:
        if not self.enabled:
            return
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            try:
                today = datetime.now(UTC).date()
                if self._file is None or self._day != today:
                    self._rotate(today)
                assert self._file is not None  # noqa: S101 - set by _rotate
                self._file.write(line + "\n")
                self._file.flush()
            except OSError as exc:
                # A read-only or missing volume must not stop the application
                self.enabled = False
                print(f"Log file disabled: {exc}", file=sys.stderr)  # noqa: T201


def log_file_day(path: Path) -> date | None:
    """Day encoded in a log file name, None for files that are not log files."""
    stem = path.name.removesuffix(LOG_FILE_SUFFIX)
    try:
        return date.fromisoformat(stem[-10:])
    except ValueError:
        return None


_writer: DailyJsonLinesWriter | None = None


class _NamedPrintLogger(structlog.PrintLogger):
    """PrintLogger that remembers the name passed to structlog.get_logger(__name__)."""

    def __init__(self, file: TextIO | None = None, name: str | None = None) -> None:
        super().__init__(file)
        self.name = name


class _NamedPrintLoggerFactory:
    def __init__(self, file: TextIO) -> None:
        self._file = file

    def __call__(self, *args: object) -> _NamedPrintLogger:
        name = args[0] if args and isinstance(args[0], str) else None
        return _NamedPrintLogger(self._file, name)


def _add_source(logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    event_dict.setdefault("source", short_source(getattr(logger, "name", None)))
    return event_dict


def _write_to_file(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """Copy the record to the daily file; the record itself continues to the renderer."""
    if _writer is None:
        return event_dict
    record: MutableMapping[str, Any] = dict(event_dict)
    if record.get("exc_info"):
        record = structlog.processors.format_exc_info(None, "", record)
    record.setdefault("timestamp", datetime.now(UTC).isoformat())
    record["service"] = _writer_service
    _writer.write(record)
    return event_dict


_writer_service = "api"


class _StdlibFileHandler(logging.Handler):
    """Sends warnings and errors of libraries (uvicorn, celery, sqlalchemy) to the file."""

    def emit(self, record: logging.LogRecord) -> None:
        if _writer is None:
            return
        try:
            entry: dict[str, Any] = {
                "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
                "level": record.levelname.lower(),
                "source": record.name,
                "event": record.getMessage(),
                "service": _writer_service,
            }
            if record.exc_info:
                entry["exception"] = logging.Formatter().formatException(record.exc_info)
            _writer.write(entry)
        except Exception:  # logging must never raise
            self.handleError(record)


def configure_logging() -> None:
    global _writer, _writer_service  # noqa: PLW0603 - one writer per process

    log_level = getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO)

    if settings.LOG_FILE_ENABLED and _writer is None:
        _writer_service = detect_service_name()
        _writer = DailyJsonLinesWriter(
            Path(settings.log_dir), _writer_service, settings.LOG_RETENTION_DAYS
        )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_source,
            _write_to_file,
            (
                structlog.dev.ConsoleRenderer()
                if settings.APP_DEBUG
                else structlog.processors.JSONRenderer()
            ),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=_NamedPrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    logging.basicConfig(stream=sys.stdout, level=log_level)
    if _writer is not None and not any(
        isinstance(handler, _StdlibFileHandler) for handler in logging.getLogger().handlers
    ):
        handler = _StdlibFileHandler(level=logging.WARNING)
        logging.getLogger().addHandler(handler)
