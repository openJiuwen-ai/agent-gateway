"""Cron 运行记录必须按「这一趟还会不会被用到」回收，否则每个任务每次到点各留一条。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from agent_gateway.cron.models import CronRunState
from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.cron.store import CronJobStore
from agent_gateway.runtime.cron.models import CRON_MAX_TIMEOUT_SECONDS

BASE = 1_800_000_000.0
RETENTION = CronSchedulerService._FINISHED_RUN_RETENTION_SECONDS
AWAITING_RETENTION = CronSchedulerService._AWAITING_APPROVAL_RETENTION_SECONDS


def _scheduler(tmp_path, now: list[float]) -> CronSchedulerService:
    return CronSchedulerService(
        store=CronJobStore(path=tmp_path / "cron_jobs.json"),
        agent_client=SimpleNamespace(),
        message_handler=SimpleNamespace(),
        now_fn=lambda: now[0],
    )


def _run(
    run_id: str,
    *,
    status: str = "succeeded",
    finished_at: float | None = None,
    started_at: float | None = None,
) -> CronRunState:
    return CronRunState(
        run_id=run_id,
        job_id=run_id.rpartition(":")[0],
        wake_at_iso="",
        push_at_iso="",
        status=status,
        result_text="result",
        started_at=started_at,
        finished_at=finished_at,
    )


def _run_id(push_ts: float) -> str:
    return "job-1:%d" % int(push_ts)


@pytest.mark.asyncio
async def test_registering_a_run_prunes_a_stale_finished_run(tmp_path) -> None:
    """过了保留期的记录连同它的任务句柄一起回收，刚登记的不受影响。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    stale_run_id = _run_id(BASE - RETENTION - 60)
    scheduler._runs[stale_run_id] = _run(stale_run_id)
    scheduler._run_tasks[stale_run_id] = asyncio.create_task(asyncio.sleep(0))
    await scheduler._run_tasks[stale_run_id]
    fresh_run_id = _run_id(BASE - 60)
    scheduler._runs[fresh_run_id] = _run(fresh_run_id, status="failed")

    scheduler._remember_run(_run(_run_id(BASE), status="pending"))

    assert stale_run_id not in scheduler._runs
    assert stale_run_id not in scheduler._run_tasks
    assert fresh_run_id in scheduler._runs
    assert _run_id(BASE) in scheduler._runs


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["succeeded", "failed", "skipped"])
async def test_finished_run_is_kept_until_retention_passes(tmp_path, status) -> None:
    """到点之后保留期内的一律不动，过了保留期才回收。"""
    push_at = BASE - RETENTION + 1
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._runs[_run_id(push_at)] = _run(_run_id(push_at), status=status)

    assert scheduler._prune_finished_runs() == 0
    assert _run_id(push_at) in scheduler._runs

    now[0] = push_at + RETENTION + 1
    assert scheduler._prune_finished_runs() == 1
    assert _run_id(push_at) not in scheduler._runs


def test_long_run_is_kept_until_retention_after_it_finished(tmp_path) -> None:
    """到点后还在跑很久的：保留期从结束起算，不能一到点就回收。"""
    push_at = BASE - 2 * 3600
    finished_at = BASE - 60
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._runs[_run_id(push_at)] = _run(_run_id(push_at), finished_at=finished_at)

    assert scheduler._prune_finished_runs() == 0

    now[0] = finished_at + RETENTION + 1
    assert scheduler._prune_finished_runs() == 1


def test_run_that_finished_long_before_its_push_time_is_kept(tmp_path) -> None:
    """提前唤醒的任务在到点前很久就跑完了：到点之前不能回收，到点的 push 还要靠它取结果。"""
    push_at = BASE + 3600
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._runs[_run_id(push_at)] = _run(_run_id(push_at), finished_at=BASE - 1800)

    assert scheduler._prune_finished_runs() == 0

    now[0] = push_at + RETENTION + 1
    assert scheduler._prune_finished_runs() == 1


def test_run_waiting_for_approval_outlives_the_finished_retention(tmp_path) -> None:
    """等人审批的记录不按已结束的保留期回收：开跑两天后仍然留着。

    审批暂停时这一轮还没有结束，纸条和去重都靠这条记录。
    """
    started_at = BASE - 2 * 24 * 3600
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(started_at)
    scheduler._runs[run_id] = _run(run_id, status="awaiting_approval", started_at=started_at)

    assert scheduler._prune_finished_runs() == 0
    assert run_id in scheduler._runs


def test_run_waiting_for_approval_is_reclaimed_once_no_approval_can_be_pending(tmp_path) -> None:
    """从开跑起过了「两个任务超时上界 + 保留期」，审批等待必然已经结束，记录回收。"""
    started_at = BASE - AWAITING_RETENTION + 1
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(started_at)
    scheduler._runs[run_id] = _run(run_id, status="awaiting_approval", started_at=started_at)

    assert scheduler._prune_finished_runs() == 0

    now[0] = started_at + AWAITING_RETENTION + 1
    assert scheduler._prune_finished_runs() == 1
    assert run_id not in scheduler._runs


def test_awaiting_retention_covers_a_question_asked_at_the_last_moment(tmp_path) -> None:
    """提问最晚出现在开跑后一个超时上界，纸条再留一个超时上界：保留期必须盖过这两段。"""
    assert AWAITING_RETENTION > 2 * CRON_MAX_TIMEOUT_SECONDS


def test_running_run_is_kept(tmp_path) -> None:
    """仍在运行状态的一趟，即使表里查不到任务，也不在这里回收。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(BASE - 10 * RETENTION)
    scheduler._runs[run_id] = _run(run_id, status="running")

    assert scheduler._prune_finished_runs() == 0
    assert run_id in scheduler._runs


@pytest.mark.asyncio
async def test_run_with_a_live_task_is_kept(tmp_path) -> None:
    """任务收尾时状态先变成已结束、任务还要再跑一会儿，这段时间不能回收。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(BASE - 10 * RETENTION)
    scheduler._runs[run_id] = _run(run_id, status="failed")
    release = asyncio.Event()
    task = asyncio.create_task(release.wait())
    scheduler._run_tasks[run_id] = task
    try:
        assert scheduler._prune_finished_runs() == 0
        assert run_id in scheduler._runs
    finally:
        release.set()
        await task


def test_orphan_pending_run_is_pruned(tmp_path) -> None:
    """始终没等到 wake 的 pending 记录（wake 被拦下、到点的 push 仍建了记录）同样回收。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(BASE - RETENTION - 1)
    scheduler._runs[run_id] = _run(run_id, status="pending")

    assert scheduler._prune_finished_runs() == 1
    assert run_id not in scheduler._runs


@pytest.mark.parametrize("kind", ["wake", "push", "push_update"])
def test_run_with_a_queued_event_is_kept(tmp_path, kind) -> None:
    """事件堆里还有这一趟的事件时不回收：push / push_update 要靠记录取结果。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    run_id = _run_id(BASE - RETENTION - 1)
    scheduler._runs[run_id] = _run(run_id)
    scheduler._schedule_event(datetime.fromtimestamp(now[0], tz=timezone.utc), kind, "job-1", run_id)

    assert scheduler._prune_finished_runs() == 0

    scheduler._drop_run_events({run_id})
    assert scheduler._prune_finished_runs() == 1


def test_run_without_push_time_in_its_id_is_kept(tmp_path) -> None:
    """run_id 里读不出到点时间的记录不回收。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)
    scheduler._runs["manual-run-xyz"] = _run("manual-run-xyz")

    assert scheduler._prune_finished_runs() == 0
    assert "manual-run-xyz" in scheduler._runs


def test_repeated_runs_do_not_grow_the_tables(tmp_path) -> None:
    """任务不断到点时，运行记录表和任务表只保留保留期内的那几条。"""
    now = [BASE]
    scheduler = _scheduler(tmp_path, now)

    for hour in range(1, 50):
        now[0] = BASE + hour * 3600
        scheduler._remember_run(_run(_run_id(now[0]), status="pending"))

    assert list(scheduler._runs) == [_run_id(now[0])]
    assert scheduler._run_tasks == {}
