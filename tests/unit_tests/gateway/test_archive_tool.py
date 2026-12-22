"""归档运维命令：查看、校验、查询、导出和清理归档记录。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from agent_gateway.archive.tool import main
from agent_gateway.archive.types import ArchiveFilter, ArchiveRecord, finalize

# 记录写在一个早已过去的日期上，这样清理命令不会把它们所在的文件当成当天的文件。
DAY = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc).timestamp()


def _config(tmp_path) -> dict:
    return {"gateway": {"archive": {"dir": str(tmp_path)}}}


def _record(record_id: str, *, status: str = "succeeded", owner: str = "u1", occurred_at=DAY):
    return finalize(
        ArchiveRecord(
            namespace="cron.run",
            record_id=record_id,
            status=status,
            occurred_at=occurred_at,
            payload={"job_id": "job-1"},
            owner_user_id=owner,
            body_text="日报已生成",
        ),
        body_max_bytes=64 * 1024,
    )


@pytest.fixture
def filled(tmp_path):
    from agent_gateway.archive.json_store import JsonFileArchiveStore

    store = JsonFileArchiveStore(tmp_path, writer_instance_id="gw-1", now_fn=lambda: DAY)
    store.append(
        [
            _record("job-1:1"),
            _record("job-1:2", status="failed", owner="u2"),
            _record("job-1:3", status="failed"),
        ]
    )
    store.close()
    return tmp_path


def test_stats_lists_location_size_and_record_counts(filled, capsys) -> None:
    assert main(["stats"], config=_config(filled)) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["location"] == str(filled)
    assert report["files"] == 1
    assert report["bytes"] > 0
    assert report["records_by_namespace"] == {"cron.run": 3}


def test_verify_passes_on_intact_records(filled, capsys) -> None:
    assert main(["verify"], config=_config(filled)) == 0

    report = json.loads(capsys.readouterr().out)
    assert report == {
        "files": 1,
        "records": 3,
        "problems": [],
        "repaired_tails": 0,
        "unrepaired_tails": [],
    }


def test_verify_fails_when_a_record_was_tampered_with(filled, capsys) -> None:
    day_file = filled / "cron_run" / "gw-1" / "20260101.jsonl"
    lines = day_file.read_text(encoding="utf-8").splitlines(keepends=True)
    tampered = json.loads(lines[0])
    tampered["status"] = "succeeded-by-someone-else"
    day_file.write_text(json.dumps(tampered) + "\n" + lines[1] + lines[2], encoding="utf-8")

    assert main(["verify"], config=_config(filled)) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["records"] == 2
    assert [problem["line"] for problem in report["problems"]] == [1]


def test_query_prints_one_json_record_per_line_and_applies_filters(filled, capsys) -> None:
    assert main(["query", "--namespace", "cron.run", "--status", "failed"], config=_config(filled)) == 0

    lines = capsys.readouterr().out.splitlines()
    records = [json.loads(line) for line in lines]
    assert sorted(record["record_id"] for record in records) == ["job-1:2", "job-1:3"]

    assert main(["query", "--owner-user", "u2"], config=_config(filled)) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [record["record_id"] for record in records] == ["job-1:2"]


def test_query_honours_the_record_limit(filled, capsys) -> None:
    assert main(["query", "--limit", "2"], config=_config(filled)) == 0

    assert len(capsys.readouterr().out.splitlines()) == 2


def test_since_accepts_a_duration(filled, capsys) -> None:
    assert main(["query", "--since", "7d"], config=_config(filled)) == 0

    # 记录的业务时间在过去，落在最近 7 天之外。
    assert capsys.readouterr().out == ""


def test_export_writes_a_json_lines_file(filled, tmp_path) -> None:
    out = tmp_path / "export.jsonl"

    assert main(["export", "--out", str(out)], config=_config(filled)) == 0

    exported = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert sorted(record["record_id"] for record in exported) == ["job-1:1", "job-1:2", "job-1:3"]


def test_purge_refuses_to_run_without_confirmation(filled) -> None:
    assert main(["purge", "--before", "2026-12-15"], config=_config(filled)) == 2
    assert (filled / "cron_run" / "gw-1" / "20260101.jsonl").exists()


def test_purge_deletes_whole_days_before_the_given_date(filled, capsys) -> None:
    from agent_gateway.archive.json_store import JsonFileArchiveStore

    assert main(["purge", "--before", "2026-01-02", "--confirm"], config=_config(filled)) == 0

    assert json.loads(capsys.readouterr().out) == {"purged": 3}
    assert JsonFileArchiveStore(filled).stats().files == 0


def test_an_unimplemented_backend_is_reported(tmp_path, capsys) -> None:
    config = {"gateway": {"archive": {"dir": str(tmp_path), "store_backend": "redis"}}}

    assert main(["stats"], config=config) == 2

    assert "store_backend='redis'" in capsys.readouterr().err


def test_archive_filter_is_empty_by_default() -> None:
    assert ArchiveFilter().selects_records is False
    assert ArchiveFilter(status="failed").selects_records is True
