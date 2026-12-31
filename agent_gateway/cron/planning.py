# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cron 排期纯时间转换与队列保留判定。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from agent_gateway.cron.domain.cron_expr import cron_wake_datetime

if TYPE_CHECKING:
    from agent_gateway.cron.domain.models import CronJob


def scheduled_times(job: CronJob, push: datetime) -> tuple[datetime, datetime, str]:
    """由推送时刻计算 (push, wake, run_id)；主动推荐模式不提前唤醒。"""
    offset = (
        0
        if getattr(job, "mode", "") == "proactive.tick"
        else job.wake_offset_seconds
    )
    return push, cron_wake_datetime(push, offset), f"{job.id}:{int(push.timestamp())}"


def keep_due(
    kind: str,
    job_id: str,
    at_ts: float,
    global_ids: set[str],
    now_ts: float,
) -> bool:
    """判断到点未消费的 wake/push 是否仍属于全局快照中的任务。"""
    return kind in ("wake", "push") and at_ts <= now_ts and job_id in global_ids
