# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""归档组件：定时收集各接入方可沉淀的记录，成批写入存储，写入成功后通知接入方释放内存。"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from agent_gateway.archive.settings import ArchiveSettings
from agent_gateway.archive.source import ArchiveSource
from agent_gateway.archive.store_base import ArchiveStoreBackend
from agent_gateway.archive.types import (
    ArchiveFilter,
    ArchiveRecord,
    ArchiveStats,
    canonical_json,
    finalize,
)

logger = logging.getLogger(__name__)

_STOP_FLUSH_TIMEOUT_SECONDS = 5.0
_MAX_BACKOFF_SECONDS = 60.0
_USAGE_CHECK_INTERVAL_SECONDS = 3600.0
_FAILURE_WARN_INTERVAL_SECONDS = 60.0
# 同一条记录写了几次都没有被释放，就不再写它，避免内容反复变化的记录把存储写满。
_MAX_RELEASE_MISSES = 3


@dataclass
class _PendingItem:
    """一条等待写盘确认的记录。"""

    record: ArchiveRecord
    size: int
    queued_at: float
    inflight: bool = False


class RetentionArchive:
    """内存数据沉淀的归档组件。

    扫描、入队和释放都在事件循环上执行，所以接入方读写自己的内存不需要加锁。
    写盘在单独的线程里进行，不占用事件循环；回执通过 ``call_soon_threadsafe`` 投回
    事件循环。归档组件不含任何业务语义，业务语义由各接入方提供。
    """

    def __init__(
        self,
        store: ArchiveStoreBackend,
        settings: ArchiveSettings,
        *,
        instance_id: str | Callable[[], str] = "",
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._settings = settings
        self._instance_id = instance_id
        self._instance_id_value: str | None = None
        self._now_fn = now_fn
        self._monotonic_fn = monotonic_fn
        self._sources: dict[str, ArchiveSource] = {}
        self._pending: OrderedDict[tuple[str, str], _PendingItem] = OrderedDict()
        self._pending_bytes = 0
        self._inflight = False
        # 没法写成 JSON、或者写了几次都没有被释放的记录，不再尝试沉淀。
        self._rejected: set[tuple[str, str]] = set()
        self._release_misses: dict[tuple[str, str], int] = {}
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._task: asyncio.Task | None = None
        self._usage_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._retry_at = 0.0
        self._consecutive_failures = 0
        self._next_failure_warn_at = 0.0
        self._backpressured = False
        self._storage_bytes = 0
        self._storage_over_limit = False
        self._expired_removed = 0
        self._collected = 0
        self._written = 0
        self._changed_while_written = 0
        self._write_failures = 0
        self._last_error = ""

    def register(self, source: ArchiveSource) -> None:
        self._sources[source.namespace] = source

    def hash_of(self, record: ArchiveRecord) -> str:
        """接入方在释放之前，用它重新计算内存记录当前内容的哈希。"""
        return finalize(record, body_max_bytes=self._settings.body_max_bytes).content_hash

    def stats(self) -> dict[str, Any]:
        return {
            "sources": sorted(self._sources),
            "pending": len(self._pending),
            "pending_bytes": self._pending_bytes,
            "collected": self._collected,
            "written": self._written,
            "changed_while_written": self._changed_while_written,
            "write_failures": self._write_failures,
            "last_error": self._last_error,
            "backpressured": self._backpressured,
            "storage_bytes": self._storage_bytes,
            "storage_over_soft_limit": self._storage_over_limit,
            "retention_days": self._settings.retention_days,
            "expired_records_removed": self._expired_removed,
        }

    # ---- 生命周期

    def start(self) -> None:
        if self._task is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._thread = threading.Thread(
            target=self._write_loop, name="archive-writer", daemon=True
        )
        self._thread.start()
        self._task = asyncio.create_task(self._scan_loop(), name="archive-scan")
        self._usage_task = asyncio.create_task(self._usage_loop(), name="archive-usage")
        logger.info(
            "[Archive] started scan_interval=%.2fs batch_size=%d retention_days=%d location=%s",
            self._settings.scan_interval,
            self._settings.batch_size,
            self._settings.retention_days,
            getattr(self._store, "directory", type(self._store).__name__),
        )

    async def stop(self, timeout: float = _STOP_FLUSH_TIMEOUT_SECONDS) -> None:
        """停止扫描，把还能沉淀的记录写出去，然后关闭存储。最长等待 ``timeout`` 秒。"""
        if self._task is None:
            return
        self._task.cancel()
        self._usage_task.cancel()
        await asyncio.gather(self._task, self._usage_task, return_exceptions=True)
        self._task = self._usage_task = None
        try:
            # 进程即将退出：平时还要保留一段时间的已结束记录，这时一并写出。
            flushed = await self.flush(timeout, final=True)
            if not flushed:
                logger.warning(
                    "[Archive] %d record(s) could not be archived before shutdown "
                    "and stay only in memory",
                    len(self._pending),
                )
        finally:
            await asyncio.to_thread(self._stop_writer)
            self._loop = None

    async def flush(self, timeout: float = 5.0, *, final: bool = False) -> bool:
        """立刻收集并写出等待写盘的记录。

        返回是否全部处理完。写入失败的记录留在接入方的内存里，这时返回 False。
        """
        if self._thread is None:
            raise RuntimeError("RetentionArchive.flush() was called before start()")
        # 用事件循环的时钟计时：重试的退避时间按注入的时钟计算，等待的期限不能也停住。
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            self._collect(final=final)
            self._dispatch(force=True)
            if not self._pending:
                self._update_backpressure()
                return True
            if (
                asyncio.get_running_loop().time() >= deadline
                or self._retry_at > self._monotonic_fn()
            ):
                self._update_backpressure()
                return False
            await asyncio.sleep(0.01)

    def _stop_writer(self) -> None:
        self._queue.put(None)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None
        self._store.close()

    async def _scan_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._settings.scan_interval)
                self._collect()
                self._dispatch()
                self._update_backpressure()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 一次扫描失败不能让后面的扫描停下来
                logger.warning("[Archive] scan failed", exc_info=True)
                await asyncio.sleep(1.0)

    async def _usage_loop(self) -> None:
        """定时查看存储占用：先删除超过保留天数的归档，占用仍然超过软上限时告警。"""
        while True:
            stats = await self._read_stats()
            if stats is not None:
                removed = await self._purge_expired()
                if removed:
                    files_before = stats.files
                    # 删除之后重新读一次占用，告警和统计都按删除之后的大小算。
                    stats = await self._read_stats() or stats
                    logger.info(
                        "[Archive] removed %d expired archive record(s) in %d file(s); "
                        "retention_days=%d",
                        removed,
                        max(files_before - stats.files, 0),
                        self._settings.retention_days,
                    )
                self._storage_bytes = stats.bytes
                self._storage_over_limit = (
                    stats.bytes >= self._settings.disk_soft_limit_bytes
                )
                if self._storage_over_limit:
                    logger.warning(
                        "[Archive] archive storage uses %d bytes, above the soft limit "
                        "of %d bytes; %s",
                        stats.bytes,
                        self._settings.disk_soft_limit_bytes,
                        self._over_limit_hint(),
                    )
            await asyncio.sleep(_USAGE_CHECK_INTERVAL_SECONDS)

    async def _read_stats(self) -> ArchiveStats | None:
        try:
            return await asyncio.to_thread(self._store.stats)
        except Exception:  # noqa: BLE001 - 查不到占用不影响写入
            logger.warning("[Archive] storage usage check failed", exc_info=True)
            return None

    async def _purge_expired(self) -> int:
        """删除写入日期早于保留天数的归档，返回删除的记录数。

        保留天数为 0 时不删除。清理只针对以往日期的整个文件，当天的文件不动；
        文件后端清理时持有文件锁，和同时运行的运维命令不会互相破坏。
        """
        days = int(self._settings.retention_days)
        if days <= 0:
            return 0
        cutoff = datetime.fromtimestamp(self._now_fn(), tz=timezone.utc).date() - timedelta(
            days=days
        )
        try:
            removed = await asyncio.to_thread(
                self._store.purge, ArchiveFilter(written_before=cutoff)
            )
        except Exception:  # noqa: BLE001 - 清理失败不影响写入，下一个周期再试
            logger.warning(
                "[Archive] removing archive files written before %s failed", cutoff, exc_info=True
            )
            return 0
        self._expired_removed += removed
        return removed

    def _over_limit_hint(self) -> str:
        days = int(self._settings.retention_days)
        if days > 0:
            return f"archive files written more than {days} day(s) ago are removed automatically"
        return "nothing is deleted automatically"

    # ---- 收集、写入、释放

    def _collect(self, *, final: bool = False) -> None:
        now = self._now_fn()
        queued_at = self._monotonic_fn()
        for namespace, source in list(self._sources.items()):
            offered: set[str] = set()
            try:
                for record_id, record in source.collect(now, final=final):
                    offered.add(record_id)
                    key = (namespace, record_id)
                    if key in self._pending or key in self._rejected:
                        continue
                    try:
                        # 记录归在接入方登记的命名空间下，接入方给出的命名空间不作数。
                        record = finalize(
                            replace(record, namespace=namespace),
                            body_max_bytes=self._settings.body_max_bytes,
                            archived_at=now,
                            instance_id=self._instance_value(),
                        )
                        size = len(canonical_json(record.to_dict()).encode("utf-8"))
                    except (TypeError, ValueError) as exc:
                        # 这条记录写不成 JSON：留在接入方的内存里，只提示一次。
                        self._rejected.add(key)
                        logger.warning(
                            "[Archive] record cannot be serialized and stays in memory "
                            "namespace=%s record_id=%s: %s",
                            namespace,
                            record_id,
                            exc,
                        )
                        continue
                    self._pending[key] = _PendingItem(
                        record=record, size=size, queued_at=queued_at
                    )
                    self._pending_bytes += size
                    self._collected += 1
            except Exception:  # noqa: BLE001 - 一个接入方出错不影响其他接入方
                logger.warning(
                    "[Archive] collect failed namespace=%s", namespace, exc_info=True
                )
                continue
            # 这次没有再给出的记录已经不需要沉淀（比如又有了待推送的事件），
            # 把它从队列里拿掉，之后符合条件时再重新收集。
            for key in [
                key
                for key in self._pending
                if key[0] == namespace
                and not self._pending[key].inflight
                and key[1] not in offered
            ]:
                self._drop(key)

    def _dispatch(self, *, force: bool = False) -> None:
        now = self._monotonic_fn()
        if self._inflight or now < self._retry_at:
            return
        limit = int(self._settings.batch_size)
        batch = [
            item for item in self._pending.values() if not item.inflight
        ][:limit]
        if not batch:
            return
        if (
            not force
            and len(batch) < limit
            and batch[0].queued_at + self._settings.flush_interval > now
        ):
            return
        for item in batch:
            item.inflight = True
        self._inflight = True
        archived_at = self._now_fn()
        self._queue.put(
            (batch, [replace(item.record, archived_at=archived_at) for item in batch])
        )

    def _write_loop(self) -> None:
        """写入线程：只有这里调用存储后端的写入方法。"""
        while True:
            item = self._queue.get()
            if item is None:
                return
            batch, records = item
            try:
                self._store.append(records)
            except Exception as exc:  # noqa: BLE001 - 失败原因交给回执带回事件循环
                error: Exception | None = exc
            else:
                error = None
            self._post(self._on_written, batch, error)

    def _on_written(self, batch: list[_PendingItem], error: Exception | None) -> None:
        self._inflight = False
        if error is not None:
            for item in batch:
                item.inflight = False
            self._write_failures += 1
            self._consecutive_failures += 1
            delay = min(_MAX_BACKOFF_SECONDS, 2.0 ** (self._consecutive_failures - 1))
            self._retry_at = self._monotonic_fn() + delay
            self._last_error = f"{type(error).__name__}: {error}"
            now = self._monotonic_fn()
            if now >= self._next_failure_warn_at:
                self._next_failure_warn_at = now + _FAILURE_WARN_INTERVAL_SECONDS
                logger.warning(
                    "[Archive] writing %d record(s) failed; they stay in memory and "
                    "will be retried in %.0fs: %s",
                    len(batch),
                    delay,
                    self._last_error,
                )
            self._update_backpressure()
            return

        self._consecutive_failures = 0
        changed = 0
        for item in batch:
            key = (item.record.namespace, item.record.record_id)
            self._drop(key)
            source = self._sources.get(item.record.namespace)
            released = False
            if source is not None:
                try:
                    released = bool(
                        source.release(item.record.record_id, item.record.content_hash)
                    )
                except Exception:  # noqa: BLE001 - 释放失败时记录留在内存里
                    logger.warning(
                        "[Archive] release failed namespace=%s record_id=%s",
                        key[0],
                        key[1],
                        exc_info=True,
                    )
            if released:
                self._written += 1
                self._release_misses.pop(key, None)
                continue
            # 写盘期间内容变了，或者这条记录又会被用到：下一次扫描按新的内容重新沉淀。
            changed += 1
            misses = self._release_misses.get(key, 0) + 1
            self._release_misses[key] = misses
            if misses >= _MAX_RELEASE_MISSES:
                self._rejected.add(key)
                self._release_misses.pop(key, None)
                logger.warning(
                    "[Archive] record %s/%s changed every time it was written; "
                    "it stays in memory and is not archived again",
                    key[0],
                    key[1],
                )
        self._changed_while_written += changed
        self._update_backpressure()

    def _update_backpressure(self) -> None:
        over = (
            len(self._pending) >= self._settings.max_pending_records
            or self._pending_bytes >= self._settings.max_pending_bytes
        )
        if over and not self._backpressured:
            self._backpressured = True
            logger.warning(
                "[Archive] %d record(s) (%d bytes) are waiting to be written, reaching "
                "the pending budget; sources are asked to slow down",
                len(self._pending),
                self._pending_bytes,
            )
            self._notify("on_backpressure")
        elif self._backpressured and not over:
            recovered = (
                len(self._pending) <= self._settings.max_pending_records / 2
                and self._pending_bytes <= self._settings.max_pending_bytes / 2
            )
            if recovered:
                self._backpressured = False
                logger.info("[Archive] pending records fell below half the budget")
                self._notify("on_backpressure_released")

    def _notify(self, name: str) -> None:
        for source in self._sources.values():
            handler = getattr(source, name, None)
            if not callable(handler):
                continue
            try:
                handler()
            except Exception:  # noqa: BLE001 - 通知失败不影响归档组件
                logger.warning("[Archive] %s failed namespace=%s", name, source.namespace, exc_info=True)

    def _drop(self, key: tuple[str, str]) -> None:
        item = self._pending.pop(key, None)
        if item is not None:
            self._pending_bytes -= item.size

    def _instance_value(self) -> str:
        if self._instance_id_value is None:
            value = self._instance_id() if callable(self._instance_id) else self._instance_id
            self._instance_id_value = str(value)
        return self._instance_id_value

    def _post(self, callback: Callable[..., None], *args: Any) -> None:
        """写入线程把结果投回事件循环。事件循环已经关闭时没有人接收，直接放弃。"""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            pass
