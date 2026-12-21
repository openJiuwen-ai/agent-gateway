"""Cron 认领集合必须按「这一趟还能不能推」回收，否则每个任务每次到点各留一条。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.runtime.cron.store import CronJobStore

DAY = 24 * 3600


def _scheduler(tmp_path, now: list[float]) -> CronSchedulerService:
    return CronSchedulerService(
        store=CronJobStore(path=tmp_path / "cron_jobs.json"),
        agent_client=SimpleNamespace(),
        message_handler=SimpleNamespace(),
        now_fn=lambda: now[0],
    )


def test_same_run_stays_pushable_and_other_runs_are_not(tmp_path, monkeypatch) -> None:
    """认领只放行本机抢到的那一趟，行为与改前一致。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)

    scheduler._claim_run_id("job-1:1700000000")

    assert scheduler._push_allowed("job-1:1700000000") is True
    assert scheduler._push_allowed("job-1:1700000001") is False


def test_claims_past_the_push_window_are_reclaimed(tmp_path, monkeypatch) -> None:
    """push 事件与补发窗口都过去之后再认领，旧 run_id 必须被丢掉。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    scheduler._claim_run_id("job-1:1700000000")

    now[0] = 1700000000.0 + scheduler._CLAIM_PUSH_GRACE_SECONDS + 1
    scheduler._claim_run_id("job-1:%d" % int(now[0]))

    assert list(scheduler._claimed_run_ids) == ["job-1:%d" % int(now[0])]
    assert scheduler._push_allowed("job-1:1700000000") is False


def test_claims_inside_the_push_window_are_kept(tmp_path, monkeypatch) -> None:
    """补发窗口内的一趟仍要能推，晚一点推也不丢。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    scheduler._claim_run_id("job-1:1700000000")

    now[0] = 1700000000.0 + scheduler._CLAIM_PUSH_GRACE_SECONDS - 1
    scheduler._claim_run_id("job-1:%d" % int(now[0]))

    assert scheduler._push_allowed("job-1:1700000000") is True


def test_claims_expire_by_push_time_not_wake_order(tmp_path, monkeypatch) -> None:
    """先唤醒的远期任务不能挡住同一时刻到期的两条记录，截止时刻仍可补发。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    later = f"monthly:{int(now[0]) + 30 * DAY}"
    due = ("first:1700000000", "second:1700000000")
    for run_id in (later, *due):
        scheduler._claim_run_id(run_id)

    now[0] += scheduler._CLAIM_PUSH_GRACE_SECONDS
    scheduler._claim_run_id(later)
    assert all(scheduler._push_allowed(run_id) for run_id in due)

    now[0] += 1
    scheduler._claim_run_id(later)
    assert not any(scheduler._push_allowed(run_id) for run_id in due)
    assert scheduler._push_allowed(later)


def test_run_claimed_at_wake_survives_until_push_after_long_wake_offset(
    tmp_path, monkeypatch
) -> None:
    """月度任务提前近 30 天唤醒：认领到 push 的间隔超过任何固定保留期，仍要能推。

    job 的 ``wake_offset_seconds`` 可以接近 30 天，认领发生在 wake、推送发生在
    push_dt，所以判活不能用「认领后固定保留 N 天」，只能看 run_id 里自带的 push 时间。
    """
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    wake_at = 1700000000.0
    now = [wake_at]
    scheduler = _scheduler(tmp_path, now)
    push_at = wake_at + 30 * DAY
    run_id = "job-1:%d" % int(push_at)

    scheduler._claim_run_id(run_id)

    # 等待期间别的任务不断到点认领，都会顺带清扫一次集合
    for day in range(1, 30):
        now[0] = wake_at + day * DAY
        scheduler._claim_run_id("job-9:%d" % int(now[0]))

    now[0] = push_at
    assert scheduler._push_allowed(run_id) is True


def test_unparsable_run_id_falls_back_to_a_fixed_retention(tmp_path, monkeypatch) -> None:
    """形状不是 ``<job_id>:<push_ts>`` 的 run_id 退回固定保留期，不会立刻被清。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)

    scheduler._claim_run_id("manual-run-xyz")

    assert scheduler._push_allowed("manual-run-xyz") is True
    now[0] = 1700000000.0 + scheduler._CLAIM_FALLBACK_RETENTION_SECONDS + 1
    scheduler._claim_run_id("job-1:%d" % int(now[0]))
    assert "manual-run-xyz" not in scheduler._claimed_run_ids


def test_reclaimed_fallback_run_expires_only_after_its_latest_deadline(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    scheduler._claim_run_id("manual")
    now[0] += DAY
    scheduler._claim_run_id("manual")

    now[0] += scheduler._CLAIM_FALLBACK_RETENTION_SECONDS
    scheduler._claim_run_id(f"tick:{int(now[0])}")
    assert scheduler._push_allowed("manual")

    now[0] += 1
    scheduler._claim_run_id(f"tick:{int(now[0])}")
    assert not scheduler._push_allowed("manual")


def test_repeated_claims_of_one_run_do_not_grow_the_table(tmp_path) -> None:
    """同一 run_id 重复认领只留一条。"""
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)

    for _ in range(5):
        scheduler._claim_run_id("job-1:1700000000")

    assert list(scheduler._claimed_run_ids) == ["job-1:1700000000"]
    assert len(scheduler._claim_expiries) == 1


def test_frequent_renewals_keep_the_expiry_index_bounded(tmp_path) -> None:
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    scheduler._claim_run_id("scheduled:1700000000")
    for _ in range(100):
        now[0] += 1
        scheduler._claim_run_id("manual")

    assert len(scheduler._claim_expiries) > len(scheduler._claimed_run_ids)
    assert len(scheduler._claim_expiries) <= 2 * len(scheduler._claimed_run_ids) + 1
    now[0] += scheduler._CLAIM_PUSH_GRACE_SECONDS
    scheduler._prune_claimed_run_ids()
    assert set(scheduler._claimed_run_ids) == {"manual"}
    now[0] += scheduler._CLAIM_FALLBACK_RETENTION_SECONDS
    scheduler._prune_claimed_run_ids()
    assert not scheduler._claimed_run_ids
    assert not scheduler._claim_expiries


@pytest.mark.asyncio
async def test_personal_claim_wake_records_the_run(tmp_path, monkeypatch) -> None:
    """个人版不查库也要留下认领记录，行为与改前一致。"""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    now = [1700000000.0]
    scheduler = _scheduler(tmp_path, now)
    job = await scheduler._store.create_job(
        name="home",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="reminder",
        targets="tui",
        user_id="",
    )
    run_id = f"{job.id}:1700000000"

    assert await scheduler._claim_wake(job, run_id) is True
    assert scheduler._push_allowed(run_id) is True
    assert len(scheduler._claimed_run_ids) == 1
