import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.logging import DailyJsonLinesWriter
from app.services.log_reader import LogQuery, LogReader, mask_text


def _write(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


def _record(seconds_ago: int, event: str, **fields: object) -> dict[str, Any]:
    stamp = datetime.now(UTC) - timedelta(seconds=seconds_ago)
    return {"timestamp": stamp.isoformat(), "level": "info", "event": event, **fields}


def test_emails_and_document_names_are_masked() -> None:
    assert mask_text("user=anna.nowak@kancelaria.pl") == "user=a***@kancelaria.pl"
    assert mask_text("file umowa_najmu_2026.pdf ok") == "file umo….pdf ok"


def test_files_of_several_services_are_merged_newest_first(tmp_path: Path) -> None:
    today = datetime.now(UTC).date().isoformat()
    _write(tmp_path / f"api-{today}.log", [_record(30, "a"), _record(10, "c")])
    _write(tmp_path / f"worker-{today}.log", [_record(20, "b", source="tasks.analysis")])
    (tmp_path / f"worker-{today}.log").open("a").write("not json\n")

    records, cursor = LogReader(tmp_path).read(LogQuery(), limit=10)

    assert [record.message for record in records] == ["c", "b", "a"]
    assert [record.service for record in records] == ["api", "worker", "api"]
    assert cursor is None
    assert LogReader(tmp_path).lines_today() == 4


def test_filters_and_cursor(tmp_path: Path) -> None:
    today = datetime.now(UTC).date().isoformat()
    _write(
        tmp_path / f"api-{today}.log",
        [
            _record(40, "old", source="tasks.legal_analysis"),
            {**_record(30, "failed", source="tasks.legal_analysis"), "level": "error"},
            _record(20, "signed in", source="api.v1.auth"),
        ],
    )
    reader = LogReader(tmp_path)

    assert [r.message for r in reader.iter_records(LogQuery(sources={"tasks"}))] == [
        "failed",
        "old",
    ]
    assert [r.message for r in reader.iter_records(LogQuery(levels={"error"}))] == ["failed"]
    assert [r.message for r in reader.iter_records(LogQuery(search="SIGNED"))] == ["signed in"]
    first, cursor = reader.read(LogQuery(), limit=1)
    assert cursor == first[0].timestamp
    older, _ = reader.read(LogQuery(before=cursor), limit=5)
    assert [r.message for r in older] == ["failed", "old"]


def test_writer_removes_files_past_the_retention(tmp_path: Path) -> None:
    old_day = (datetime.now(UTC).date() - timedelta(days=10)).isoformat()
    kept_day = (datetime.now(UTC).date() - timedelta(days=2)).isoformat()
    (tmp_path / f"api-{old_day}.log").write_text("{}\n")
    (tmp_path / f"api-{kept_day}.log").write_text("{}\n")

    writer = DailyJsonLinesWriter(tmp_path, "api", retention_days=7)
    writer.write({"timestamp": datetime.now(UTC).isoformat(), "event": "hello"})

    today = datetime.now(UTC).date().isoformat()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        f"api-{kept_day}.log",
        f"api-{today}.log",
    ]
