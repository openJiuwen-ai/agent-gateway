# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared cron controller test doubles used by multiple gateway unit tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from agent_gateway.cron.controller import CronController
from agent_gateway.runtime.cron.store import CronJobStore


def make_cron_controller(tmp_path) -> tuple[CronController, CronJobStore]:
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    scheduler = SimpleNamespace(
        reload=AsyncMock(),
        project_execution_allowed=AsyncMock(return_value=True),
    )
    return CronController(store=store, scheduler=scheduler), store


def cron_job_params(**overrides) -> dict:
    params: dict = {
        "name": "job",
        "cron_expr": "0 0 9 * * ? *",
        "timezone": "Asia/Shanghai",
        "description": "reminder",
        "targets": "web",
    }
    params.update(overrides)
    return params
