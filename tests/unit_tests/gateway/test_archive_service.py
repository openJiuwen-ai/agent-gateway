"""归档组件：记录写盘成功之后才通知接入方释放；写不进去时记录留在内存，积压到预算上限后要求接入方减速。

存储这里用一个内存实现代替，用来确认归档组件只依赖存储接口。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agent_gateway.archive import (
    ArchiveRecord,
    ArchiveStats,
    ArchiveVerifyReport,
    RetentionArchive,
    create_archive_service,
    create_archive_store,
    load_archive_settings,
)
from agent_gateway.archive import settings as archive_settings
from agent_gateway.archive.json_store import JsonFileArchiveStore
from agent_gateway.archive.types import canonical_json, finalize

DAY = 1_800_000_000.0


class MemoryStore:
    """只用于测试的存储后端，验证归档组件不依赖某一种存储。"""

    location = "memory"

    def __init__(self, failures_left: int = 0) -> None:
        self.batches: list[list[str]] = []
        self.failures_left = failures_left
        self.on_append = None
        self.closed = False

    def append(self, records) -> None:
        if self.failures_left > 0:
            self.failures_left -= 1
            raise OSError(28, "No space left on device")
        if self.on_append is not None:
            self.on_append(records)
        self.batches.append([record.record_id for record in records])

    def query(self, flt=None):
        return iter(())

    def purge(self, flt=None) -> int:
        return 0

    def stats(self, *, with_records: bool = False) -> ArchiveStats:
        return ArchiveStats(location=self.location, files=0, bytes=0)

    def verify(self, *, repair: bool = False) -> ArchiveVerifyReport:
        return ArchiveVerifyReport(files=0, records=0)

    def close(self) -> None:
        self.closed = True


class Source:
    """只用于测试的接入方。"""

    namespace = "test.item"

    def __init__(self, *record_ids: str) -> None:
        self.items = {record_id: _record(record_id, namespace=self.namespace) for record_id in record_ids}
        # 释放之前用它重新计算内存记录的哈希，由测试指向归档组件的 hash_of。
        self.hasher = staticmethod(_untruncated_hash)
        # 接入方又开始使用、暂时不能沉淀的记录。
        self.hidden: set[str] = set()
        # 只在进程即将退出时才给出的记录。
        self.shutdown_only: dict[str, ArchiveRecord] = {}
        self.released: list[str] = []
        self.pressure: list[bool] = []

    def collect(self, now: float, *, final: bool = False):
        items = dict(self.items)
        if final:
            items.update(self.shutdown_only)
        return [
            (record_id, record)
            for record_id, record in items.items()
            if record_id not in self.hidden
        ]

    def release(self, record_id: str, content_hash: str) -> bool:
        """和真实接入方一样：内存里的记录内容与快照一致时才移除。"""
        current = self.items.get(record_id) or self.shutdown_only.get(record_id)
        if current is None:
            return False
        if self.hasher(current) != content_hash:
            return False
        self.released.append(record_id)
        self.items.pop(record_id, None)
        self.shutdown_only.pop(record_id, None)
        return True

    def on_backpressure(self) -> None:
        self.pressure.append(True)

    def on_backpressure_released(self) -> None:
        self.pressure.append(False)


def _untruncated_hash(record: ArchiveRecord) -> str:
    return finalize(record, body_max_bytes=64 * 1024).content_hash


def _record(
    record_id: str, *, namespace: str = "test.item", body: str = "done", **payload
) -> ArchiveRecord:
    return ArchiveRecord(
        namespace=namespace,
        record_id=record_id,
        status="succeeded",
        occurred_at=DAY,
        payload=payload,
        body_text=body,
    )


def _settings(**overrides):
    # 手动调用 flush 的测试把扫描间隔设得很长，否则后台扫描会抢在断言之前把记录写出去。
    values = {"dir": "/unused-in-these-tests", "scan_interval": 3600, "flush_interval": 0.0}
    values.update(overrides)
    return load_archive_settings({"gateway": {"archive": values}})


def _archive(store=None, *, clock: list[float] | None = None, **overrides) -> RetentionArchive:
    clock = clock if clock is not None else [1000.0]
    return RetentionArchive(
        store if store is not None else MemoryStore(),
        _settings(**overrides),
        instance_id="gw-1",
        now_fn=lambda: DAY,
        monotonic_fn=lambda: clock[0],
    )


@asynccontextmanager
async def _started(archive: RetentionArchive):
    """启动归档组件，用完之后关停。时钟 ``clock`` 停在原地时，重试的退避时间不会自己过去。"""
    archive.start()
    try:
        yield archive
    finally:
        await archive.stop()


async def _wait_for(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition was not met in time"
        await asyncio.sleep(0.01)


# ---- 写入与释放


async def test_records_are_written_in_batches_and_released_afterwards() -> None:
    """成批写入，写盘成功的记录才被释放。"""
    store = MemoryStore()
    source = Source("a", "b", "c")
    archive = _archive(store, batch_size=2)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is True

        assert store.batches == [["a", "b"], ["c"]]
        assert sorted(source.released) == ["a", "b", "c"]
        assert source.items == {}
        assert archive.stats()["written"] == 3
        assert archive.stats()["pending"] == 0


async def test_the_scan_loop_archives_new_records_without_a_manual_flush() -> None:
    store = MemoryStore()
    source = Source()
    archive = _archive(store, scan_interval=0.01)
    archive.register(source)

    async with _started(archive):
        source.items["a"] = _record("a")
        await _wait_for(lambda: source.released == ["a"])


async def test_a_record_that_changes_while_being_written_is_not_released() -> None:
    """写盘期间内容变了：这一份不算数，记录留在内存里，按新的内容再写一次才释放。"""
    store = MemoryStore()
    source = Source("a")

    def change_a_once(records) -> None:
        source.items["a"] = _record("a", body="changed while being written")
        store.on_append = None

    store.on_append = change_a_once
    archive = _archive(store)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is True

        # 第一份写出时内容已经变了，没有拿它释放记录；第二份才和内存里的内容一致。
        assert store.batches == [["a"], ["a"]]
        assert source.released == ["a"]
        assert source.items == {}


async def test_a_record_that_is_no_longer_offered_leaves_the_queue() -> None:
    """收集之后接入方又开始用它（比如又有了待推送的事件）：它不再沉淀，也不会一直占着队列。"""
    store = MemoryStore(failures_left=1)
    source = Source("a")
    clock = [1000.0]
    archive = _archive(store, clock=clock)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is False
        assert archive.stats()["pending"] == 1

        source.hidden.add("a")
        clock[0] += 120.0
        assert await archive.flush() is True

        assert archive.stats()["pending"] == 0
        assert "a" in source.items
        assert store.batches == []


# ---- 写入失败与背压


async def test_write_failures_keep_records_in_memory_and_retry_later() -> None:
    """失败之后按 1、2、4 秒……退避重试，记录在这期间一直留在内存里。"""
    store = MemoryStore(failures_left=2)
    source = Source("a")
    clock = [1000.0]
    archive = _archive(store, clock=clock)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is False
        assert "a" in source.items
        assert await archive.flush() is False, "still inside the back-off window"
        assert archive.stats()["write_failures"] == 1

        clock[0] += 1.0
        assert await archive.flush() is False
        assert archive.stats()["write_failures"] == 2

        clock[0] += 2.0
        assert await archive.flush() is True
        assert source.released == ["a"]


async def test_backpressure_pauses_sources_and_resumes_below_half_the_budget() -> None:
    store = MemoryStore(failures_left=1)
    source = Source("a", "b", "c")
    clock = [1000.0]
    archive = _archive(store, clock=clock, max_pending_records=3)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is False
        assert source.pressure == [True]
        assert archive.stats()["backpressured"] is True

        clock[0] += 1.0
        assert await archive.flush() is True
        assert source.pressure == [True, False]
        assert archive.stats()["backpressured"] is False


async def test_backpressure_also_counts_bytes() -> None:
    store = MemoryStore(failures_left=1)
    source = Source("a")
    archive = _archive(store, max_pending_records=1000, max_pending_bytes=10)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is False

        assert source.pressure == [True]


# ---- 内容处理


async def test_body_is_cut_to_the_limit_before_it_is_written() -> None:
    store = MemoryStore()
    source = Source("a")
    source.items["a"] = _record("a", body="x" * 500)
    archive = _archive(store, body_max_bytes=100)
    archive.register(source)
    source.hasher = archive.hash_of

    async with _started(archive):
        assert await archive.flush() is True

        assert store.batches == [["a"]]
        assert source.released == ["a"]


async def test_records_that_cannot_be_serialized_stay_in_memory_and_are_reported_once(
    caplog,
) -> None:
    source = Source("a")
    source.items["a"] = _record("a", unsupported={1, 2})
    archive = _archive()
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is True
        assert await archive.flush() is True

        assert "a" in source.items
        assert archive.stats()["pending"] == 0
        assert caplog.text.count("record cannot be serialized") == 1


async def test_a_record_that_changes_every_time_is_given_up_after_three_writes() -> None:
    """内容反复变化的记录不能一直重写，否则会把存储写满。"""
    store = MemoryStore()
    source = Source("a")

    def change_a(records) -> None:
        source.items["a"] = _record("a", body=f"changed {len(store.batches)}")

    store.on_append = change_a
    archive = _archive(store)
    archive.register(source)

    async with _started(archive):
        for _ in range(5):
            assert await archive.flush() is True

        assert store.batches == [["a"]] * 3
        assert "a" in source.items
        assert archive.stats()["pending"] == 0


def test_hash_ignores_when_and_where_a_record_is_written() -> None:
    record = _record("a")
    stamped = ArchiveRecord(**{**record.to_dict(), "archived_at": 123.0, "instance_id": "gw-9"})

    assert _archive().hash_of(stamped) == _archive().hash_of(record)


# ---- 关停


async def test_shutdown_also_archives_records_that_are_only_offered_then() -> None:
    """进程即将退出时，接入方把平时还要保留一段时间的记录一并给出。"""
    store = MemoryStore()
    source = Source("a")
    source.shutdown_only["z"] = _record("z")
    archive = _archive(store)
    archive.register(source)
    archive.start()

    await archive.stop()

    assert sorted(source.released) == ["a", "z"]
    assert store.closed is True


async def test_shutdown_stops_waiting_when_writes_keep_failing() -> None:
    store = MemoryStore()
    store.failures_left = 10**9
    source = Source("a")
    archive = _archive(store)
    archive.register(source)
    archive.start()

    await archive.stop(timeout=0.05)

    assert "a" in source.items
    assert store.closed is True


async def test_stopping_an_archive_that_never_started_does_nothing() -> None:
    store = MemoryStore()

    await _archive(store).stop()

    assert store.closed is False


async def test_flushing_an_archive_that_never_started_is_a_mistake() -> None:
    with pytest.raises(RuntimeError, match="before start"):
        await _archive().flush()


# ---- 通用性


async def test_a_second_source_needs_no_change_to_the_archive() -> None:
    class OtherSource(Source):
        namespace = "other.kind"

    store = MemoryStore()
    first = Source("a")
    second = OtherSource("b")
    archive = _archive(store)
    archive.register(first)
    archive.register(second)

    async with _started(archive):
        assert await archive.flush() is True

        assert first.released == ["a"]
        assert second.released == ["b"]
        assert archive.stats()["sources"] == ["other.kind", "test.item"]


async def test_sources_may_omit_the_optional_notifications() -> None:
    class MinimalSource:
        namespace = "minimal"

        def __init__(self) -> None:
            self.items = {"a": _record("a")}

        def collect(self, now: float, *, final: bool = False):
            return list(self.items.items())

        def release(self, record_id: str, content_hash: str) -> bool:
            return bool(self.items.pop(record_id, None))

    source = MinimalSource()
    store = MemoryStore(failures_left=1)
    clock = [1000.0]
    archive = _archive(store, clock=clock, max_pending_records=1)
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is False

        clock[0] += 1.0
        assert await archive.flush() is True
        assert source.items == {}


# ---- 配置与创建


def test_settings_default_to_enabled_with_the_file_backend() -> None:
    settings = load_archive_settings({})

    assert settings.enabled is True
    assert settings.store_backend == "file"
    assert settings.directory == archive_settings.get_archive_directory()
    assert settings.scan_interval == 1.0
    assert settings.flush_interval == 0.5
    assert settings.batch_size == 64
    assert settings.body_max_bytes == 65536
    assert settings.file_max_bytes == 64 * 1024 * 1024
    assert settings.max_pending_records == 20000
    assert settings.max_pending_bytes == 128 * 1024 * 1024
    assert settings.disk_soft_limit_bytes == 1024 * 1024 * 1024
    assert settings.retention_days == 90


def test_settings_are_read_from_gateway_archive_with_environment_style_values() -> None:
    """配置值来自 ``${环境变量:-默认值}`` 展开之后的字符串。"""
    settings = load_archive_settings(
        {
            "gateway": {
                "archive": {
                    "enabled": "false",
                    "store_backend": "FILE",
                    "dir": "/tmp/archive-root",
                    "scan_interval": "2",
                    "batch_size": "128",
                    "body_max_bytes": "1024",
                    "retention_days": "30",
                }
            }
        }
    )

    assert settings.enabled is False
    assert settings.store_backend == "file"
    assert str(settings.directory) == "/tmp/archive-root"
    assert settings.scan_interval == 2.0
    assert settings.batch_size == 128
    assert settings.body_max_bytes == 1024
    assert settings.retention_days == 30


def test_invalid_settings_fall_back_to_their_defaults() -> None:
    settings = load_archive_settings(
        {"gateway": {"archive": {"batch_size": "many", "flush_interval": -1, "enabled": "maybe", "retention_days": -1}}}
    )

    assert settings.batch_size == 64
    assert settings.flush_interval == 0.5
    assert settings.enabled is True
    assert settings.retention_days == 90


def test_an_unimplemented_backend_is_rejected_instead_of_falling_back_to_files() -> None:
    settings = load_archive_settings({"gateway": {"archive": {"store_backend": "redis"}}})

    with pytest.raises(ValueError, match="store_backend='redis'; available: file"):
        create_archive_store(settings)


def test_the_service_is_not_created_when_archiving_is_disabled() -> None:
    assert create_archive_service({"gateway": {"archive": {"enabled": "false"}}}) is None


def test_the_service_uses_the_file_backend_by_default(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(archive_settings, "get_archive_directory", lambda: tmp_path / "archive")

    archive = create_archive_service({})

    assert isinstance(archive, RetentionArchive)
    assert archive._store.directory == tmp_path / "archive"


def test_instance_id_is_local_for_a_single_gateway_and_cleaned_up_for_a_directory(
    monkeypatch,
) -> None:
    from agent_gateway.extensions.redis import redis_runtime

    monkeypatch.setattr(redis_runtime, "_gateway_instance_id", None)
    assert archive_settings.resolve_archive_instance_id() == "local"

    monkeypatch.setattr(redis_runtime, "_gateway_instance_id", "gw/7 east")
    assert archive_settings.resolve_archive_instance_id() == "gw_7_east"


def test_multi_replica_deployments_without_an_instance_id_get_a_warning() -> None:
    warning = archive_settings.missing_instance_id_warning(
        {"gateway": {"deployment_mode": "distributed", "instance_id": ""}}
    )

    assert warning is not None and "gateway.instance_id" in warning
    assert (
        archive_settings.missing_instance_id_warning({"gateway": {"deployment_mode": "standalone"}})
        is None
    )
    assert (
        archive_settings.missing_instance_id_warning(
            {"gateway": {"deployment_mode": "distributed", "instance_id": "gw-1"}}
        )
        is None
    )


async def test_written_records_can_be_read_by_another_process(tmp_path) -> None:
    """换成真实的文件后端走一遍：写出的文件能被只读的另一个进程按行读回来。"""
    settings = load_archive_settings(
        {"gateway": {"archive": {"dir": str(tmp_path), "flush_interval": 0.0}}}
    )
    archive = RetentionArchive(
        create_archive_store(settings, writer_instance_id="gw-1"), settings, instance_id="gw-1"
    )
    source = Source("a")
    source.items["a"] = _record("a", body="结果")
    archive.register(source)

    async with _started(archive):
        assert await archive.flush() is True

        (record,) = JsonFileArchiveStore(tmp_path).query()
        assert record.record_id == "a"
        assert record.body_text == "结果"
        assert record.instance_id == "gw-1"
        assert record.content_hash
        assert record.archived_at > 0


# ---- 自动清理


def _day(offset: float) -> str:
    """相对 ``DAY`` 的一个 UTC 日期，用作归档文件名。"""
    moment = datetime.fromtimestamp(DAY, tz=timezone.utc) + timedelta(days=offset)
    return moment.strftime("%Y%m%d")


def _write_day_files(directory: Path, *days: str) -> Path:
    """在归档目录里造出指定日期的文件，每个文件一条记录。"""
    target = directory / "cron_run" / "retired-instance"
    target.mkdir(parents=True)
    for day in days:
        record = finalize(_record(f"run-{day}", namespace="cron.run"), body_max_bytes=64 * 1024)
        (target / f"{day}.jsonl").write_text(
            canonical_json(record.to_dict()) + "\n", encoding="utf-8"
        )
    return target


def _file_archive(directory: Path, now: list[float], **overrides) -> RetentionArchive:
    """接真实文件后端的归档组件，时钟和文件后端共用。"""
    store = JsonFileArchiveStore(directory, writer_instance_id="gw-1", now_fn=lambda: now[0])
    return RetentionArchive(
        store,
        _settings(dir=str(directory), **overrides),
        instance_id="gw-1",
        now_fn=lambda: now[0],
    )


async def test_archive_files_older_than_the_retention_are_deleted_automatically(
    tmp_path,
) -> None:
    """默认保留 90 天：写入日期更早的文件在占用检查时被删除，其余文件保留。"""
    now = [DAY]
    target = _write_day_files(tmp_path, _day(-91), _day(-90), _day(-1), _day(0))
    archive = _file_archive(tmp_path, now)

    async with _started(archive):
        await _wait_for(lambda: archive.stats()["expired_records_removed"] == 1)

    # 目录返回文件的顺序因文件系统而异，按名称排序之后再比较。
    assert sorted(path.name for path in target.iterdir()) == [
        f"{_day(-90)}.jsonl",
        f"{_day(-1)}.jsonl",
        f"{_day(0)}.jsonl",
    ]


async def test_the_retention_can_be_set_in_days(tmp_path) -> None:
    """保留天数可以配置：保留 30 天时，写入日期在 30 天之前的文件被删除。"""
    now = [DAY]
    target = _write_day_files(tmp_path, _day(-31), _day(-30))
    archive = _file_archive(tmp_path, now, retention_days=30)

    async with _started(archive):
        await _wait_for(lambda: archive.stats()["expired_records_removed"] == 1)

    assert [path.name for path in target.iterdir()] == [f"{_day(-30)}.jsonl"]


async def test_automatic_cleanup_is_off_when_the_retention_is_zero(tmp_path) -> None:
    """保留天数设为 0 时不自动删除。"""
    now = [DAY]
    target = _write_day_files(tmp_path, _day(-400))
    archive = _file_archive(tmp_path, now, retention_days=0)

    async with _started(archive):
        await _wait_for(lambda: archive.stats()["storage_bytes"] > 0)

    assert [path.name for path in target.iterdir()] == [f"{_day(-400)}.jsonl"]
    assert archive.stats()["expired_records_removed"] == 0


async def test_a_failed_cleanup_does_not_stop_the_usage_check(caplog) -> None:
    """清理失败只告警，占用检查照常进行。"""

    class FailingPurgeStore(MemoryStore):
        def purge(self, flt=None) -> int:
            raise OSError(13, "Permission denied")

    archive = RetentionArchive(
        FailingPurgeStore(), _settings(), instance_id="gw-1", now_fn=lambda: DAY
    )

    with caplog.at_level(logging.WARNING, logger="agent_gateway.archive.service"):
        async with _started(archive):
            await _wait_for(lambda: "removing archive files written before" in caplog.text)

            assert archive._usage_task is not None and not archive._usage_task.done()


async def test_the_soft_limit_warning_says_whether_old_files_are_removed(caplog) -> None:
    """超过软上限时的告警说明归档会不会自动删除。"""

    class LargeStore(MemoryStore):
        def stats(self, *, with_records: bool = False) -> ArchiveStats:
            return ArchiveStats(location="memory", files=9, bytes=2 * 1024 * 1024 * 1024)

    with caplog.at_level(logging.WARNING, logger="agent_gateway.archive.service"):
        for retention_days, hint in (
            (90, "are removed automatically"),
            (0, "nothing is deleted automatically"),
        ):
            archive = RetentionArchive(
                LargeStore(),
                _settings(retention_days=retention_days),
                instance_id="gw-1",
                now_fn=lambda: DAY,
            )
            async with _started(archive):
                await _wait_for(lambda: archive.stats()["storage_over_soft_limit"])

            assert hint in caplog.text
