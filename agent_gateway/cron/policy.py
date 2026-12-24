# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""定时任务个数上限的运行时解析。
Web 面板经 ``cron.job.meta`` 读取 ``resolve_max_jobs_per_user``：
有托管行用库表值，否则不限制（不读 config.yaml）。

该上限仅供**企业版** Web CronPanel 软限制使用；个人版不限制。
Gateway create/update/toggle 不强制校验，对话与 TUI 创建按产品设计
不受此配额约束。
"""

from __future__ import annotations

import logging
from typing import Any

from agent_gateway.cron.domain.models import DEFAULT_MAX_JOBS_PER_USER

logger = logging.getLogger(__name__)


def _parse_managed_limit(raw: Any) -> int | None:
    """解析托管行里的上限。合法非负整数原样返回，否则视为不限制。"""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if value < 0:
        return None
    return value


async def resolve_max_jobs_per_user() -> int | None:
    """解析每位用户可启用的定时任务上限。

    返回 ``None`` 表示不限制（个人版，或企业版未托管 / 读取失败）。
    企业版有托管行时用 ``cron_policy.max_jobs_per_user``；仓库未装配或表无行时不限制。
    """
    from agent_gateway.enterprise import is_enterprise

    if not is_enterprise():
        return None

    try:
        from agent_gateway.config.enterprise.access import (
            get_enterprise_record_repository,
        )

        repo = get_enterprise_record_repository("cron_policy")
        if repo is None:
            return None
        row = await repo.get()
        if row is None:
            return None
        return _parse_managed_limit(row.get("max_jobs_per_user"))
    except Exception:
        logger.warning(
            "resolve_max_jobs_per_user fell back to unlimited",
            exc_info=True,
        )
        return None
