"""JSON 文件后端：只在文件末尾追加、按天分文件；写不成功的一批不留痕迹，崩溃留下的残行会被截掉。"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timezone

import pytest

from agent_gateway.archive.json_store import JsonFileArchiveStore
from agent_gateway.archive.types import ArchiveFilter, ArchiveRecord, finalize

DAY = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc).timestamp()
NEXT_DAY = DAY + 24 * 3600
BODY_LIMIT = 64 * 1024


def _record(
    record_id: str,
    *,
    status: str = "succeeded",
    body: str | None = "done",
    occurred_at: float = DAY,
    owner: str = "u1",
) -> ArchiveRecord:
    return finalize(
        ArchiveRecord(
            namespace="cron.run",
            record_id=record_id,
            status=status,
            occurred_at=occurred_at,
            payload={"job_id": "job-1"},
            owner_user_id=owner,
            body_text=body,
        ),
        body_max_bytes=BODY_LIMIT,
    )


def _store(tmp_path, clock: list[float] | None = None, **kwargs) -> JsonFileArchiveStore:
    clock = clock if clock is not None else [DAY]
    return JsonFileArchiveStore(
        tmp_path, writer_instance_id="gw-1", now_fn=lambda: clock[0], **kwargs
    )


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_records_are_appended_one_per_line_under_the_instance_directory(tmp_path) -> None:
    """文件放在 <命名空间>/<实例编号>/<UTC 日期>.jsonl 下，一行一条记录，只有属主可读写。"""
    store = _store(tmp_path)

    store.append([_record("job-1:1"), _record("job-1:2", status="failed")])
    store.append([_record("job-1:3")])

    path = tmp_path / "cron_run" / "gw-1" / "20261214.jsonl"
    assert [item["record_id"] for item in _lines(path)] == ["job-1:1", "job-1:2", "job-1:3"]
    assert _lines(path)[1]["status"] == "failed"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_record_can_be_read_back_exactly_as_written(tmp_path) -> None:
    store = _store(tmp_path)
    record = _record("job-1:1", body="中文正文\n第二行")

    store.append([record])

    (read_back,) = store.query()
    assert read_back == record


def test_store_without_a_writer_instance_refuses_to_append(tmp_path) -> None:
    """运维命令只读取和清理，不写入新记录。"""
    with pytest.raises(RuntimeError):
        JsonFileArchiveStore(tmp_path).append([_record("job-1:1")])


def test_the_last_record_of_a_record_id_wins(tmp_path) -> None:
    """同一编号写出过内容不同的多条时，查询以最后一条为准。"""
    store = _store(tmp_path)
    store.append([_record("job-1:1")])
    store.append([_record("job-1:1", status="failed", body="late failure")])

    (record,) = store.query()
    assert record.status == "failed"
    assert record.body_text == "late failure"


def test_query_filters_by_time_status_owner_and_namespace(tmp_path) -> None:
    store = _store(tmp_path)
    store.append(
        [
            _record("old", occurred_at=DAY - 7200, owner="u1"),
            _record("new-ok", occurred_at=DAY, owner="u1"),
            _record("new-failed", status="failed", occurred_at=DAY, owner="u2"),
        ]
    )

    def ids(flt: ArchiveFilter) -> list[str]:
        return sorted(item.record_id for item in store.query(flt))

    assert ids(ArchiveFilter(occurred_after=DAY - 3600)) == ["new-failed", "new-ok"]
    assert ids(ArchiveFilter(occurred_before=DAY)) == ["old"]
    assert ids(ArchiveFilter(status="failed")) == ["new-failed"]
    assert ids(ArchiveFilter(owner_user_id="u1")) == ["new-ok", "old"]
    assert ids(ArchiveFilter(namespace="other")) == []


def test_each_day_goes_to_its_own_file(tmp_path) -> None:
    clock = [DAY]
    store = _store(tmp_path, clock)

    store.append([_record("job-1:1")])
    clock[0] = NEXT_DAY + 5
    store.append([_record("job-1:2")])

    assert sorted(path.name for path in (tmp_path / "cron_run" / "gw-1").iterdir()) == [
        "20261214.jsonl",
        "20261215.jsonl",
    ]


def test_a_full_day_file_is_split(tmp_path) -> None:
    """单个文件超过上限后，后面的记录写进带序号的新文件。"""
    store = _store(tmp_path, file_max_bytes=300)

    store.append([_record("job-1:1")])
    store.append([_record("job-1:2")])

    assert sorted(path.name for path in (tmp_path / "cron_run" / "gw-1").iterdir()) == [
        "20261214-2.jsonl",
        "20261214.jsonl",
    ]
    assert len(list(store.query())) == 2


def test_a_failed_batch_leaves_nothing_behind_and_can_be_retried(tmp_path, monkeypatch) -> None:
    """整批写入失败后，文件退回到这一批之前的位置；重试不会写出重复的记录。"""
    store = _store(tmp_path)
    store.append([_record("job-1:1")])
    path = tmp_path / "cron_run" / "gw-1" / "20261214.jsonl"
    before = path.read_bytes()

    def fail_fsync(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", fail_fsync)
    with pytest.raises(OSError):
        store.append([_record("job-1:2"), _record("job-1:3")])
    assert path.read_bytes() == before

    monkeypatch.undo()
    store.append([_record("job-1:2"), _record("job-1:3")])
    assert [item["record_id"] for item in _lines(path)] == ["job-1:1", "job-1:2", "job-1:3"]


def test_a_partly_written_batch_is_rolled_back(tmp_path, monkeypatch) -> None:
    store = _store(tmp_path)
    real_write = os.write

    def write_half_then_fail(fd: int, data) -> int:
        real_write(fd, bytes(data)[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "write", write_half_then_fail)
    with pytest.raises(OSError):
        store.append([_record("job-1:1"), _record("job-1:2")])

    path = tmp_path / "cron_run" / "gw-1" / "20261214.jsonl"
    assert path.read_bytes() == b""

    monkeypatch.undo()
    store.append([_record("job-1:1"), _record("job-1:2")])
    assert len(_lines(path)) == 2


def test_an_incomplete_last_line_is_dropped_when_the_file_is_reopened(tmp_path) -> None:
    """写入途中崩溃会留下不完整的最后一行。它对应的记录没有被释放，截掉它不丢数据。"""
    path = tmp_path / "cron_run" / "gw-1"
    path.mkdir(parents=True)
    day_file = path / "20261214.jsonl"
    complete = json.dumps(_record("job-1:1").to_dict(), ensure_ascii=False) + "\n"
    day_file.write_text(complete + '{"record_id": "job-1:2", "stat', encoding="utf-8")
    store = _store(tmp_path)

    store.append([_record("job-1:3")])

    assert [item["record_id"] for item in _lines(day_file)] == ["job-1:1", "job-1:3"]


def test_an_unreadable_last_line_is_dropped_too(tmp_path) -> None:
    path = tmp_path / "cron_run" / "gw-1"
    path.mkdir(parents=True)
    day_file = path / "20261214.jsonl"
    complete = json.dumps(_record("job-1:1").to_dict()) + "\n"
    day_file.write_text(complete + "not a record at all\n", encoding="utf-8")

    _store(tmp_path).append([_record("job-1:2")])

    assert [item["record_id"] for item in _lines(day_file)] == ["job-1:1", "job-1:2"]


def test_reading_covers_every_instance_directory(tmp_path) -> None:
    """写入方只写自己的目录；读取和清理覆盖所有实例的目录。"""
    _store(tmp_path).append([_record("job-1:1")])
    other = tmp_path / "cron_run" / "gw-2"
    other.mkdir(parents=True)
    (other / "20261214.jsonl").write_text(
        json.dumps(_record("job-1:9", owner="u9").to_dict()) + "\n", encoding="utf-8"
    )

    assert sorted(item.record_id for item in JsonFileArchiveStore(tmp_path).query()) == [
        "job-1:1",
        "job-1:9",
    ]


def test_purge_deletes_whole_days_but_never_todays_file(tmp_path) -> None:
    clock = [DAY]
    store = _store(tmp_path, clock)
    store.append([_record("job-1:1")])
    clock[0] = NEXT_DAY + 3600
    store.append([_record("job-1:2")])

    removed = JsonFileArchiveStore(tmp_path, now_fn=lambda: clock[0]).purge(
        ArchiveFilter(written_before=datetime(2026, 12, 15, tzinfo=timezone.utc).date())
    )

    assert removed == 1
    assert [path.name for path in (tmp_path / "cron_run" / "gw-1").iterdir()] == ["20261215.jsonl"]


def test_purge_by_owner_rewrites_past_day_files_only(tmp_path) -> None:
    clock = [DAY]
    store = _store(tmp_path, clock)
    store.append([_record("job-1:1", owner="u1"), _record("job-1:2", owner="u2")])
    clock[0] = NEXT_DAY + 3600
    store.append([_record("job-1:3", owner="u1")])

    removed = JsonFileArchiveStore(tmp_path, now_fn=lambda: clock[0]).purge(
        ArchiveFilter(owner_user_id="u1")
    )

    assert removed == 1
    day_file = tmp_path / "cron_run" / "gw-1" / "20261214.jsonl"
    assert [item["record_id"] for item in _lines(day_file)] == ["job-1:2"]
    today_file = tmp_path / "cron_run" / "gw-1" / "20261215.jsonl"
    assert [item["record_id"] for item in _lines(today_file)] == ["job-1:3"]


def test_purge_keeps_lines_it_cannot_read(tmp_path) -> None:
    clock = [NEXT_DAY]
    instance_dir = tmp_path / "cron_run" / "gw-1"
    instance_dir.mkdir(parents=True)
    (instance_dir / "20261214.jsonl").write_text(
        json.dumps(_record("job-1:1").to_dict()) + "\n" + "not a record\n", encoding="utf-8"
    )
    store = JsonFileArchiveStore(tmp_path, now_fn=lambda: clock[0])

    assert store.purge(ArchiveFilter(namespace="cron.run")) == 1
    assert (instance_dir / "20261214.jsonl").read_text(encoding="utf-8") == "not a record\n"


def test_verify_reports_tampered_records_and_incomplete_tails(tmp_path) -> None:
    clock = [DAY]
    store = _store(tmp_path, clock)
    store.append([_record("job-1:1"), _record("job-1:2")])
    day_file = tmp_path / "cron_run" / "gw-1" / "20261214.jsonl"
    lines = day_file.read_text(encoding="utf-8").splitlines(keepends=True)
    tampered = json.loads(lines[0])
    tampered["status"] = "succeeded-by-someone-else"
    day_file.write_text(
        json.dumps(tampered) + "\n" + lines[1] + '{"record_id": "job-1:3"',
        encoding="utf-8",
    )

    report = store.verify()

    assert report.files == 1
    assert report.records == 1
    assert [(problem.line, problem.message) for problem in report.problems] == [
        (1, "内容哈希与记录内容不一致")
    ]
    assert report.unrepaired_tails == (str(day_file),)


def test_verify_can_repair_the_tail_of_a_past_day_file(tmp_path) -> None:
    clock = [NEXT_DAY]
    instance_dir = tmp_path / "cron_run" / "gw-1"
    instance_dir.mkdir(parents=True)
    day_file = instance_dir / "20261214.jsonl"
    day_file.write_text(
        json.dumps(_record("job-1:1").to_dict()) + "\n" + '{"record_id": "job-1:2"', encoding="utf-8"
    )
    store = JsonFileArchiveStore(tmp_path, now_fn=lambda: clock[0])

    report = store.verify(repair=True)

    assert report.repaired_tails == 1
    assert report.records == 1
    assert [item["record_id"] for item in _lines(day_file)] == ["job-1:1"]


def test_stats_reports_size_and_record_counts(tmp_path) -> None:
    store = _store(tmp_path)
    store.append([_record("job-1:1"), _record("job-1:2")])

    stats = store.stats(with_records=True)

    assert stats.files == 1
    assert stats.bytes == (tmp_path / "cron_run" / "gw-1" / "20261214.jsonl").stat().st_size
    assert dict(stats.records_by_namespace) == {"cron.run": 2}
    assert stats.oldest == stats.newest == DAY


def test_body_is_cut_at_a_character_boundary_when_it_exceeds_the_limit() -> None:
    record = finalize(
        ArchiveRecord(
            namespace="cron.run", record_id="r", status="succeeded", occurred_at=DAY, body_text="中文正文"
        ),
        body_max_bytes=7,
    )

    assert record.body_text == "中文"
    assert record.body_truncated is True
    assert record.body_original_bytes == 12
