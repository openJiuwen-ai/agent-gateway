# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JSON 文件后端：一行一条记录，按天分文件，只在文件末尾追加。"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import portalocker

from agent_gateway.archive.types import (
    ArchiveFilter,
    ArchiveProblem,
    ArchiveRecord,
    ArchiveStats,
    ArchiveVerifyReport,
    canonical_json,
    content_hash,
)

logger = logging.getLogger(__name__)

DEFAULT_FILE_MAX_BYTES = 64 * 1024 * 1024
# 一条记录最长只有几百 KB，读文件末尾这么多字节足够找到上一个换行符。
_TAIL_WINDOW_BYTES = 8 * 1024 * 1024
_FILE_NAME = re.compile(r"^(\d{8})(?:-\d+)?\.jsonl$")
_PURGE_LOCK = ".purge.lock"


def utc_day(timestamp: float) -> str:
    """时间戳所在的 UTC 日期，用作文件名，如 ``20261214``。"""
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y%m%d")


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _fsync_dir(directory: Path) -> None:
    """让新建文件的目录项落盘。Windows 不能按这种方式打开目录。"""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _parse_line(line: bytes) -> ArchiveRecord | None:
    try:
        return ArchiveRecord.from_dict(json.loads(line))
    except ValueError:
        return None


def _is_record_line(line: bytes) -> bool:
    return _parse_line(line) is not None


def _iter_lines(raw: bytes) -> Iterator[tuple[int, bytes, bool]]:
    """逐行给出（行号, 行内容, 这一行是否完整）。写入途中崩溃会留下不完整的最后一行。"""
    offset = 0
    number = 0
    while offset < len(raw):
        cut = raw.find(b"\n", offset)
        number += 1
        if cut < 0:
            yield number, raw[offset:], False
            return
        yield number, raw[offset:cut], True
        offset = cut + 1


def _file_day(name: str) -> str | None:
    matched = _FILE_NAME.match(name)
    return matched.group(1) if matched else None


def _truncate(path: Path, size: int) -> None:
    with path.open("r+b") as stream:
        stream.truncate(size)
        stream.flush()
        os.fsync(stream.fileno())


def _replace(path: Path, data: bytes) -> None:
    """整体改写一个文件：先写临时文件再替换，做法与定时任务定义的存储相同。"""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass
class _AppendTarget:
    """写入方当前追加的文件。"""

    path: Path
    fd: int
    day: str
    offset: int
    created: bool


class JsonFileArchiveStore:
    """把归档记录写成 JSON Lines 文件的存储后端。

    文件放在 ``<目录>/<命名空间>/<实例编号>/<UTC 日期>.jsonl``。写入方只往自己实例
    的目录里追加；读取、校验和清理会覆盖所有实例的目录。不传 ``writer_instance_id``
    表示这个进程只读（例如运维命令），调用 ``append`` 会报错。
    """

    def __init__(
        self,
        directory: Path,
        *,
        writer_instance_id: str | Callable[[], str] | None = None,
        file_max_bytes: int = DEFAULT_FILE_MAX_BYTES,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory)
        self._writer_instance_id = writer_instance_id
        self.file_max_bytes = max(1, int(file_max_bytes))
        self._now_fn = now_fn
        self._targets: dict[str, _AppendTarget] = {}
        self._write_lock = threading.Lock()
        self._resolved_instance_id: str | None = None

    # ---- 写入

    def append(self, records: Sequence[ArchiveRecord]) -> None:
        if self._writer_instance_id is None:
            raise RuntimeError("archive store was opened without a writer instance")
        lines: dict[str, list[bytes]] = {}
        for record in records:
            line = canonical_json(record.to_dict()).encode("utf-8") + b"\n"
            lines.setdefault(record.namespace, []).append(line)
        with self._write_lock:
            for namespace, chunks in lines.items():
                self._append(namespace, b"".join(chunks))

    def _append(self, namespace: str, data: bytes) -> None:
        day = utc_day(self._now_fn())
        target = self._targets.get(namespace)
        if target is not None and (
            target.day != day or target.offset + len(data) > self.file_max_bytes
        ):
            self._close_target(namespace)
            target = None
        if target is None:
            target = self._open_target(namespace, day)
        start = target.offset
        try:
            _write_all(target.fd, data)
            os.fsync(target.fd)
        except BaseException:
            # 这一批没有写成功：退回到写入之前的位置，整批重试时不会留下重复的行。
            self._rollback(namespace, target, start)
            raise
        target.offset = start + len(data)
        if target.created:
            _fsync_dir(target.path.parent)
            target.created = False

    def _rollback(self, namespace: str, target: _AppendTarget, start: int) -> None:
        try:
            os.ftruncate(target.fd, start)
            target.offset = start
        except OSError:
            # 截不回去：关掉文件，下次打开时按不完整的尾行处理。
            logger.exception(
                "[Archive] failed to roll back an unfinished batch in %s", target.path
            )
            self._close_target(namespace)

    def _open_target(self, namespace: str, day: str) -> _AppendTarget:
        directory = self.directory / _namespace_dir_name(namespace) / self._instance_id()
        directory.mkdir(parents=True, exist_ok=True)
        path = self._next_path(directory, day)
        created = not path.exists()
        if created:
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
            )
        else:
            removed = self._repair_tail(path)
            if removed:
                logger.warning(
                    "[Archive] dropped %d incomplete record(s) at the end of %s",
                    removed,
                    path,
                )
            fd = os.open(path, os.O_WRONLY | os.O_APPEND)
        return _AppendTarget(
            path=path, fd=fd, day=day, offset=os.lseek(fd, 0, os.SEEK_END), created=created
        )

    def _next_path(self, directory: Path, day: str) -> Path:
        """当天的文件写满之后，换用带序号的下一个文件。"""
        path = directory / f"{day}.jsonl"
        index = 1
        while path.exists() and path.stat().st_size >= self.file_max_bytes:
            index += 1
            path = directory / f"{day}-{index}.jsonl"
        return path

    def _repair_tail(self, path: Path) -> int:
        """去掉文件末尾不完整或不合法的记录，返回去掉的行数。

        这些行对应的记录当时没有被释放（释放只发生在写入成功之后），所以去掉它们不丢数据。
        """
        size = path.stat().st_size
        if size == 0:
            return 0
        window = min(size, _TAIL_WINDOW_BYTES)
        with path.open("rb") as stream:
            stream.seek(size - window)
            data = stream.read()
        base = size - window
        keep = size
        removed = 0
        if not data.endswith(b"\n"):
            # 最后一行没有写完。
            cut = data.rfind(b"\n")
            keep = base + cut + 1
            removed = 1
        while keep > base:
            end = keep - base
            cut = data.rfind(b"\n", 0, max(end - 1, 0))
            if cut < 0:
                if base > 0:
                    # 这一行从窗口之前开始，没法完整校验，保留它。
                    break
                start = 0
            else:
                start = cut + 1
            if _is_record_line(data[start:end]):
                break
            keep = base + start
            removed += 1
        if keep < size:
            _truncate(path, keep)
        return removed

    def _close_target(self, namespace: str) -> None:
        target = self._targets.pop(namespace, None)
        if target is not None:
            os.close(target.fd)

    def _instance_id(self) -> str:
        if self._resolved_instance_id is None:
            resolver = self._writer_instance_id
            if callable(resolver):
                self._resolved_instance_id = str(resolver())
            else:
                self._resolved_instance_id = str(resolver)
            logger.info("[Archive] writing archive files for instance %s", self._resolved_instance_id)
        return self._resolved_instance_id

    # ---- 读取

    def query(self, flt: ArchiveFilter | None = None) -> Iterator[ArchiveRecord]:
        flt = flt or ArchiveFilter()
        latest: dict[tuple[str, str], ArchiveRecord] = {}
        for path in self._files(flt.namespace, flt.written_before):
            for record in self._read_records(path):
                if flt.matches(record):
                    latest[(record.namespace, record.record_id)] = record
        return iter(list(latest.values()))

    def _read_records(self, path: Path) -> Iterator[ArchiveRecord]:
        for _, line, complete in _iter_lines(path.read_bytes()):
            if not complete:
                continue
            record = _parse_line(line)
            if record is not None:
                yield record

    def _files(
        self, namespace: str | None = None, written_before=None
    ) -> list[Path]:
        """按文件名顺序列出归档文件，包括所有实例的目录。"""
        limit = written_before.strftime("%Y%m%d") if written_before is not None else None
        files: list[Path] = []
        for namespace_dir in self._namespace_dirs(namespace):
            for instance_dir in self._instance_dirs(namespace_dir):
                for path in sorted(instance_dir.iterdir()):
                    day = _file_day(path.name)
                    if day is None or (limit is not None and day >= limit):
                        continue
                    files.append(path)
        return files

    def _namespace_dirs(self, namespace: str | None) -> list[Path]:
        if namespace is not None:
            return [self.directory / _namespace_dir_name(namespace)]
        if not self.directory.is_dir():
            return []
        return sorted(path for path in self.directory.iterdir() if path.is_dir())

    @staticmethod
    def _instance_dirs(namespace_dir: Path) -> list[Path]:
        if not namespace_dir.is_dir():
            return []
        return sorted(path for path in namespace_dir.iterdir() if path.is_dir())

    # ---- 清理、校验、统计

    def purge(self, flt: ArchiveFilter | None = None) -> int:
        """删除符合条件的记录，返回删除的条数。

        当天的文件正在被写入，不清理也不改写。
        """
        flt = flt or ArchiveFilter()
        if not self.directory.is_dir():
            return 0
        today = utc_day(self._now_fn())
        removed = 0
        with portalocker.Lock(str(self.directory / _PURGE_LOCK), timeout=10):
            for path in self._files(flt.namespace, flt.written_before):
                if _file_day(path.name) >= today:
                    continue
                kept: list[bytes] = []
                total = matched = 0
                for _, line, complete in _iter_lines(path.read_bytes()):
                    if not complete:
                        continue
                    total += 1
                    record = _parse_line(line)
                    if record is not None and flt.matches(record):
                        matched += 1
                    else:
                        # 读不懂的行不动它，只删除明确符合条件的记录。
                        kept.append(line + b"\n")
                if matched == total or not kept:
                    path.unlink()
                elif matched:
                    _replace(path, b"".join(kept))
                removed += matched
            self._remove_empty_dirs(flt.namespace)
        return removed

    def _remove_empty_dirs(self, namespace: str | None) -> None:
        """文件删光之后，把空出来的实例目录和命名空间目录一并去掉。"""
        for namespace_dir in self._namespace_dirs(namespace):
            for instance_dir in self._instance_dirs(namespace_dir):
                try:
                    instance_dir.rmdir()
                except OSError:
                    continue
            try:
                namespace_dir.rmdir()
            except OSError:
                pass

    def verify(self, *, repair: bool = False) -> ArchiveVerifyReport:
        problems: list[ArchiveProblem] = []
        repaired = 0
        unrepaired: list[str] = []
        records = 0
        today = utc_day(self._now_fn())
        files = self._files()
        for path in files:
            raw = path.read_bytes()
            for number, line, complete in _iter_lines(raw):
                if not complete:
                    if repair and _file_day(path.name) != today:
                        _truncate(path, len(raw) - len(line))
                        repaired += 1
                    else:
                        unrepaired.append(str(path))
                    continue
                record = _parse_line(line)
                if record is None:
                    problems.append(ArchiveProblem(str(path), number, "不是一条合法的归档记录"))
                    continue
                if record.content_hash != content_hash(record):
                    problems.append(ArchiveProblem(str(path), number, "内容哈希与记录内容不一致"))
                    continue
                records += 1
        return ArchiveVerifyReport(
            files=len(files),
            records=records,
            problems=tuple(problems),
            repaired_tails=repaired,
            unrepaired_tails=tuple(unrepaired),
        )

    def stats(self, *, with_records: bool = False) -> ArchiveStats:
        files = self._files()
        counts: dict[str, int] = {}
        oldest: float | None = None
        newest: float | None = None
        if with_records:
            for path in files:
                for record in self._read_records(path):
                    counts[record.namespace] = counts.get(record.namespace, 0) + 1
                    oldest = record.occurred_at if oldest is None else min(oldest, record.occurred_at)
                    newest = record.occurred_at if newest is None else max(newest, record.occurred_at)
        return ArchiveStats(
            location=str(self.directory),
            files=len(files),
            bytes=sum(path.stat().st_size for path in files),
            records_by_namespace=counts,
            oldest=oldest,
            newest=newest,
        )

    def close(self) -> None:
        with self._write_lock:
            for namespace in list(self._targets):
                self._close_target(namespace)


def _namespace_dir_name(namespace: str) -> str:
    """命名空间里的点换成下划线，作为目录名，如 ``cron.run`` → ``cron_run``。"""
    return namespace.replace(".", "_")
