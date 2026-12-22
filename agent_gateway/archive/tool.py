# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""归档运维命令。

用法::

    python -m agent_gateway.archive.tool stats
    python -m agent_gateway.archive.tool verify [--repair]
    python -m agent_gateway.archive.tool query [--namespace cron.run] [--status failed] [--since 7d]
    python -m agent_gateway.archive.tool export --out runs.jsonl [--before 2026-01-01]
    python -m agent_gateway.archive.tool purge --before 2026-01-01 --confirm

命令通过同一个创建函数得到存储后端，所以更换存储后这些命令不需要修改。

网关运行时会自动删除写入日期超过 ``gateway.archive.retention_days`` 的归档文件，
这里的 ``purge`` 用于在此之前手动清理。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

from agent_gateway.archive.settings import ArchiveSettings, load_archive_settings
from agent_gateway.archive.store_base import ArchiveStoreBackend
from agent_gateway.archive.types import ArchiveFilter, ArchiveRecord

_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _parse_since(value: str) -> float:
    """把 ``7d``、``12h``、``30m`` 这样的时长，或者一个日期，换算成时间戳。"""
    text = value.strip().lower()
    matched = re.fullmatch(r"(\d+)\s*([smhdw])", text)
    if matched:
        return time.time() - int(matched.group(1)) * _DURATION_UNITS[matched.group(2)]
    return datetime.fromisoformat(value).timestamp()


def _add_record_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--namespace", help="只看这个命名空间，如 cron.run")
    parser.add_argument("--status", help="只看这个状态，如 failed")
    parser.add_argument("--owner-user", help="只看这个用户的记录")
    parser.add_argument("--since", type=_parse_since, help="业务时间不早于此时，如 7d 或 2026-01-01")
    parser.add_argument("--until", type=_parse_since, help="业务时间早于此时")


def _record_filter(args: argparse.Namespace, **extra: Any) -> ArchiveFilter:
    return ArchiveFilter(
        namespace=args.namespace,
        status=args.status,
        owner_user_id=args.owner_user,
        occurred_after=args.since,
        occurred_before=args.until,
        **extra,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m agent_gateway.archive.tool", description="查看、校验、导出和清理归档记录")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("stats", help="查看归档存储的位置、占用和各命名空间的记录数")

    verify = commands.add_parser("verify", help="逐条校验归档记录")
    verify.add_argument("--repair", action="store_true", help="截掉以往日期的文件里不完整的尾行")

    for name, help_text in (
        ("query", "按条件查询归档记录，每行输出一条 JSON"),
        ("export", "按条件把归档记录导出成一个 JSON Lines 文件"),
    ):
        command = commands.add_parser(name, help=help_text)
        _add_record_filters(command)
        command.add_argument("--before", type=date.fromisoformat, help="只看在这个日期（UTC）之前写入的文件")
        if name == "query":
            command.add_argument("--limit", type=int, default=100, help="最多输出多少条，默认 100")
        else:
            command.add_argument("--out", required=True, help="输出文件")

    purge = commands.add_parser("purge", help="删除符合条件的归档记录；当天的文件不会被清理")
    _add_record_filters(purge)
    purge.add_argument("--before", type=date.fromisoformat, required=True, help="删除在这个日期（UTC）之前写入的文件")
    purge.add_argument("--confirm", action="store_true", help="确认删除。删除前请先导出并校验")
    return parser


def _open_store(config: dict[str, Any] | None) -> tuple[ArchiveSettings, ArchiveStoreBackend]:
    from agent_gateway.archive.factory import create_archive_store

    settings = load_archive_settings(config)
    # 运维命令不写入新记录，只读取、校验和清理。
    return settings, create_archive_store(settings)


def _run(args: argparse.Namespace, config: dict[str, Any] | None) -> int:
    _, store = _open_store(config)
    if args.command == "stats":
        stats = store.stats(with_records=True)
        _emit(
            {
                "location": stats.location,
                "files": stats.files,
                "bytes": stats.bytes,
                "records_by_namespace": dict(stats.records_by_namespace),
                "oldest": stats.oldest,
                "newest": stats.newest,
            }
        )
        return 0

    if args.command == "verify":
        report = store.verify(repair=args.repair)
        problems = [
            {"path": problem.path, "line": problem.line, "message": problem.message}
            for problem in report.problems
        ]
        _emit(
            {
                "files": report.files,
                "records": report.records,
                "problems": problems,
                "repaired_tails": report.repaired_tails,
                "unrepaired_tails": list(report.unrepaired_tails),
            }
        )
        return 1 if problems or report.unrepaired_tails else 0

    written_before = getattr(args, "before", None)
    flt = _record_filter(args, written_before=written_before)

    if args.command == "query":
        records = store.query(flt)
        for index, record in enumerate(records):
            if index >= max(1, args.limit):
                break
            _emit(record.to_dict())
        return 0

    if args.command == "export":
        count = _write_lines(args.out, store.query(flt))
        _emit({"exported": count, "out": args.out})
        return 0

    if not args.confirm:
        print("refusing to purge without --confirm; export and verify first", file=sys.stderr)
        return 2
    removed = store.purge(flt)
    _emit({"purged": removed})
    return 0


def _write_lines(path: str, records: Iterator[ArchiveRecord]) -> int:
    count = 0
    with open(path, "w", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
            count += 1
    return count


def _emit(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None, *, config: dict[str, Any] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return _run(args, config)
    except (ValueError, OSError) as exc:
        print(f"archive tool failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
