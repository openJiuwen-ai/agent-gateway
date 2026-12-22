"""定时任务运行记录接入归档：满足回收条件的记录先写入归档存储，写盘成功后才从内存移除。"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.archive import RetentionArchive, create_archive_store, load_archive_settings
from agent_gateway.archive.json_store import JsonFileArchiveStore
from agent_gateway.cron.scheduler import (
    _RUN_ARCHIVE_FIELDS,
    CronSchedulerService,
    _Event,
    _ARCHIVE_BACKPRESSURE_ERROR,
)
from agent_gateway.runtime.cron.models import CronJob, CronRunState
from agent_gateway.runtime.cron.store import CronJobStore

BASE = 1_800_000_000.0
RETENTION = CronSchedulerService._FINISHED_RUN_RETENTION_SECONDS
AWAITING_RETENTION = CronSchedulerService._AWAITING_APPROVAL_RETENTION_SECONDS


def _job(job_id: str = "job-1", **overrides) -> CronJob:
    defaults = {
        "id": job_id,
        "name": "每日日报",
        "enabled": True,
        "expired": False,
        "cron_expr": "0 9 * * *",
        "timezone": "Asia/Shanghai",
        "wake_offset_seconds": 300,
        "description": "每天早上生成日报",
        "targets": "web",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    defaults.update(overrides)
    return CronJob(**defaults)


def _scheduler(tmp_path, now: list[float]) -> CronSchedulerService:
    return CronSchedulerService(
        store=CronJobStore(path=tmp_path / "cron_jobs.json"),
        agent_client=SimpleNamespace(
            send_request=AsyncMock(return_value=SimpleNamespace(ok=True, payload={}))
        ),
        message_handler=SimpleNamespace(),
        now_fn=lambda: now[0],
    )


def _run(
    run_id: str,
    *,
    status: str = "succeeded",
    started_at=None,
    finished_at=None,
    job_id: str = "job-1",
) -> CronRunState:
    return CronRunState(
        run_id=run_id,
        job_id=job_id,
        wake_at_iso="",
        push_at_iso="",
        status=status,
        result_text="日报已生成",
        started_at=started_at,
        finished_at=finished_at,
    )


def _run_id(push_ts: float) -> str:
    return f"job-1:{int(push_ts)}"


def _archive_settings(directory, **overrides):
    values = {
        "dir": str(directory),
        # 扫描交给测试里的 flush 触发，避免后台扫描抢在断言之前写入。
        "scan_interval": 3600,
        "flush_interval": 0.0,
    }
    values.update(overrides)
    return load_archive_settings({"gateway": {"archive": values}})


def _archive(tmp_path, now: list[float], directory=None, **overrides) -> RetentionArchive:
    settings = _archive_settings(
        tmp_path / "archive" if directory is None else directory, **overrides
    )
    return RetentionArchive(
        create_archive_store(settings, writer_instance_id="gw-1"),
        settings,
        instance_id="gw-1",
        # 和调度器共用时钟：沉淀条件按调度器的时间判断。
        now_fn=lambda: now[0],
    )


async def _flush(archive: RetentionArchive) -> bool:
    """启动归档组件并立即写出一次。

    关停时不做最后一次沉淀，那一步由专门的测试覆盖；否则保留期内的记录也会被写出去。
    """
    archive.start()
    try:
        return await archive.flush()
    finally:
        archive._sources.clear()
        await archive.stop()


def _archived(tmp_path, name: str = "archive") -> dict[str, object]:
    return {item.record_id: item for item in JsonFileArchiveStore(tmp_path / name).query()}


# ---- 沉淀条件


async def test_a_finished_run_is_archived_and_only_then_removed_from_memory(tmp_path) -> None:
    """过了保留期的运行记录先写盘，归档里有它之后，内存里才删掉它。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - RETENTION - 60)
    state = _run(run_id, status="failed", finished_at=BASE - RETENTION - 30)
    state.result_text = None
    state.error = "agent unavailable"
    state.exec_user_id = "u1"
    state.exec_session_id = "session-1"
    scheduler._runs[run_id] = state
    scheduler._run_tasks[run_id] = asyncio.create_task(asyncio.sleep(0))
    await scheduler._run_tasks[run_id]
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    assert run_id not in scheduler._runs
    assert run_id not in scheduler._run_tasks
    (record,) = _archived(tmp_path).values()
    assert record.record_id == run_id
    assert record.status == "failed"
    assert record.body_text == "agent unavailable"
    assert record.owner_user_id == "u1"
    assert record.session_id == "session-1"
    assert record.occurred_at == BASE - RETENTION - 30
    assert record.payload["archive_reason"] == "finished"
    assert record.payload["delivery_state"] == "unconfirmed"
    assert record.payload["cron_expr"] == "0 9 * * *"


async def test_the_snapshot_holds_only_fields_that_help_reading_the_history(tmp_path) -> None:
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - RETENTION - 60)
    state = _run(run_id, finished_at=BASE - RETENTION)
    state.result_text = None
    scheduler._runs[run_id] = state
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    (record,) = _archived(tmp_path).values()
    assert set(record.payload) == {
        *_RUN_ARCHIVE_FIELDS,
        "cron_expr",
        "archive_reason",
        "delivery_state",
    }
    # 没有需要推送的结果，所以是「无需送达」。
    assert record.payload["delivery_state"] == "not_needed"
    assert "exec_project_dir" not in record.payload


async def test_a_run_inside_its_retention_is_left_alone(tmp_path) -> None:
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - 60)
    scheduler._runs[run_id] = _run(run_id, finished_at=BASE - 30)
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    assert run_id in scheduler._runs
    assert _archived(tmp_path) == {}


@pytest.mark.parametrize("case", ["still_running", "has_a_queued_event", "awaiting_approval"])
async def test_a_run_that_may_still_be_needed_is_not_archived(tmp_path, case) -> None:
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - RETENTION - 600)
    status = "awaiting_approval" if case == "awaiting_approval" else "succeeded"
    scheduler._runs[run_id] = _run(run_id, status=status, finished_at=BASE - RETENTION - 300)
    if case == "still_running":
        scheduler._run_tasks[run_id] = asyncio.create_task(asyncio.sleep(3600))
    elif case == "has_a_queued_event":
        scheduler._events.append((BASE + 10, 1, _Event(BASE + 10, 1, "push_update", "job-1", run_id)))
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    try:
        assert await _flush(archive) is True
    finally:
        task = scheduler._run_tasks.get(run_id)
        if task is not None:
            task.cancel()

    assert run_id in scheduler._runs
    assert _archived(tmp_path) == {}


async def test_an_awaiting_run_is_archived_once_its_approval_wait_has_certainly_ended(tmp_path) -> None:
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - AWAITING_RETENTION - 10)
    scheduler._runs[run_id] = _run(
        run_id, status="awaiting_approval", started_at=BASE - AWAITING_RETENTION - 5
    )
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    (record,) = _archived(tmp_path).values()
    assert record.status == "awaiting_approval"
    assert record.payload["archive_reason"] == "awaiting_timeout"
    # 这一轮没有结束时间，业务时间取开跑的时间。
    assert record.occurred_at == BASE - AWAITING_RETENTION - 5
    assert run_id not in scheduler._runs


async def test_without_an_archive_finished_runs_are_still_released_directly(tmp_path) -> None:
    """不接入归档组件时保持原来的直接回收。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler.attach_archive(None)
    stale = _run_id(BASE - RETENTION - 60)
    scheduler._runs[stale] = _run(stale, finished_at=BASE - RETENTION)

    scheduler._remember_run(_run(_run_id(BASE), status="pending"))

    assert stale not in scheduler._runs


# ---- 写不进去的时候


async def test_a_run_is_kept_in_memory_while_the_archive_cannot_be_written(tmp_path) -> None:
    """归档目录被别的东西占着，写不进去：记录留在内存里，等存储恢复后再写。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - RETENTION - 60)
    scheduler._runs[run_id] = _run(run_id, finished_at=BASE - RETENTION)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    archive = _archive(tmp_path, now, directory=blocked)
    scheduler.attach_archive(archive)
    archive.start()
    try:
        assert await archive.flush() is False
        assert run_id in scheduler._runs
        assert archive.stats()["write_failures"] == 1

        blocked.unlink()
        # 写入失败之后先等 1 秒再重试。
        await asyncio.sleep(1.05)
        assert await archive.flush() is True
    finally:
        await archive.stop()

    assert run_id not in scheduler._runs
    assert run_id in _archived(tmp_path, "blocked")


async def test_a_run_that_changed_while_being_written_is_archived_with_its_final_content(
    tmp_path,
) -> None:
    """写盘期间记录变了：这一份不用来释放记录，按新的内容再写一次才释放。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - RETENTION - 60)
    state = _run(run_id, finished_at=BASE - RETENTION)
    scheduler._runs[run_id] = state

    class ChangingStore(JsonFileArchiveStore):
        """第一次写入时，内存里的记录恰好变了。"""

        changed = False

        def append(self, records) -> None:
            if not self.changed:
                self.changed = True
                state.result_text = "补发之后的最终结果"
            super().append(records)

    settings = _archive_settings(tmp_path / "archive")
    archive = RetentionArchive(
        ChangingStore(tmp_path / "archive", writer_instance_id="gw-1"),
        settings,
        instance_id="gw-1",
        now_fn=lambda: now[0],
    )
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    lines = [
        line
        for path in (tmp_path / "archive" / "cron_run" / "gw-1").glob("*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(lines) == 2
    (record,) = _archived(tmp_path).values()
    assert record.body_text == "补发之后的最终结果"
    assert run_id not in scheduler._runs


# ---- 任务被删除


async def test_removing_a_job_keeps_its_run_records_until_they_are_archived(tmp_path) -> None:
    """任务删除后，它的运行记录不再直接丢弃：等被取消的运行收尾，再写进归档。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    job = await scheduler._store.create_job(
        name="每日日报",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        description="每天早上生成日报",
        targets="web",
    )
    scheduler._jobs[job.id] = job
    run_id = f"{job.id}:{int(BASE)}"
    state = _run(run_id, status="running", job_id=job.id)
    scheduler._runs[run_id] = state

    async def running() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            state.status = "failed"
            state.error = "cancelled"
            raise

    scheduler._run_tasks[run_id] = asyncio.create_task(running())
    await asyncio.sleep(0)
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    await scheduler._store.delete_job(job.id)
    await scheduler.reload()
    assert run_id in scheduler._runs

    assert await _flush(archive) is True

    assert run_id not in scheduler._runs
    (record,) = _archived(tmp_path).values()
    assert record.status == "failed"
    assert record.payload["archive_reason"] == "job_removed"
    assert "cron_expr" not in record.payload


# ---- 背压


async def test_new_runs_are_paused_while_the_archive_is_backlogged(tmp_path) -> None:
    """等待写盘的记录积压到预算上限后，到点的运行和手动触发的运行都不启动；存储恢复后恢复。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job(cron_expr="*/1 * * * *", mode="proactive.tick")
    scheduler._workspace_owner_allowed = AsyncMock(return_value=True)
    scheduler._permission_hold_session_async = AsyncMock(return_value=(None, None))
    scheduler.project_execution_allowed = AsyncMock(return_value=True)
    stale = _run_id(BASE - RETENTION - 60)
    scheduler._runs[stale] = _run(stale, finished_at=BASE - RETENTION)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    archive = _archive(tmp_path, now, directory=blocked, max_pending_records=1)
    scheduler.attach_archive(archive)
    archive.start()
    try:
        assert await archive.flush() is False
        assert scheduler._archive_backpressured is True

        due = _run_id(BASE)
        await scheduler._on_wake(scheduler._jobs["job-1"], due)
        assert scheduler._runs[due].status == "skipped"
        assert scheduler._runs[due].error == _ARCHIVE_BACKPRESSURE_ERROR

        tick = f"job-1:{int(BASE) + 60}"
        scheduler._events.clear()
        await scheduler._handle_event(_Event(BASE, 1, "wake", "job-1", tick))
        assert scheduler._runs[tick].status == "skipped"
        assert scheduler._runs[tick].error == _ARCHIVE_BACKPRESSURE_ERROR

        with pytest.raises(ValueError, match="归档存储写入受阻"):
            await scheduler.trigger_run_now_info("job-1")
        scheduler._agent_client.send_request.assert_not_awaited()

        blocked.unlink()
        await asyncio.sleep(1.05)
        assert await archive.flush() is True
        assert scheduler._archive_backpressured is False
    finally:
        await archive.stop()


# ---- 关停


async def test_shutdown_archives_finished_runs_without_waiting_for_the_retention(tmp_path) -> None:
    """进程即将退出：已结束的记录不再等保留期，连同被取消的运行一起写进归档。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    finished = _run_id(BASE - 60)
    scheduler._runs[finished] = _run(finished, status="failed", finished_at=BASE - 30)
    running_id = _run_id(BASE - 120)
    running_state = _run(running_id, status="running")
    # 还在运行的一趟没有结果正文。
    running_state.result_text = None
    scheduler._runs[running_id] = running_state

    async def running() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            running_state.status = "failed"
            running_state.error = "cancelled"
            raise

    scheduler._run_tasks[running_id] = asyncio.create_task(running())
    await asyncio.sleep(0)
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)
    archive.start()

    await scheduler.stop()

    assert scheduler._runs == {}
    records = _archived(tmp_path)
    assert sorted(records) == sorted([finished, running_id])
    assert {record.payload["archive_reason"] for record in records.values()} == {"gateway_stopping"}
    assert records[running_id].body_text == "cancelled"


async def test_a_run_still_waiting_for_approval_is_not_archived_at_shutdown(tmp_path) -> None:
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    run_id = _run_id(BASE - 60)
    scheduler._runs[run_id] = _run(run_id, status="awaiting_approval", started_at=BASE - 30)
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)
    archive.start()

    await scheduler.stop()

    assert run_id in scheduler._runs
    assert _archived(tmp_path) == {}


async def test_a_run_whose_id_has_no_push_time_is_left_alone_and_does_not_block_others(
    tmp_path,
) -> None:
    """运行编号里读不出到点时间的记录不沉淀，也不影响其他记录沉淀。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._jobs["job-1"] = _job()
    scheduler._runs["manual-run-xyz"] = _run("manual-run-xyz", finished_at=BASE - RETENTION - 30)
    run_id = _run_id(BASE - RETENTION - 60)
    scheduler._runs[run_id] = _run(run_id, finished_at=BASE - RETENTION - 30)
    archive = _archive(tmp_path, now)
    scheduler.attach_archive(archive)

    assert await _flush(archive) is True

    assert list(scheduler._runs) == ["manual-run-xyz"]
    assert list(_archived(tmp_path)) == [run_id]
