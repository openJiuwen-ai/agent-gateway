# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio

import pytest

from agent_gateway.enterprise.config.manager_config.routers import runtime_notify


@pytest.mark.asyncio
async def test_runtime_refresh_task_is_owned_until_complete(monkeypatch) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def refresh() -> None:
        started.set()
        await release.wait()
        finished.set()

    monkeypatch.setattr(runtime_notify, "_refresh_tasks", set())
    monkeypatch.setattr(runtime_notify, "_request_agentserver_refresh", refresh)

    runtime_notify._schedule_agentserver_refresh()
    await started.wait()
    task = next(iter(runtime_notify._refresh_tasks))

    assert not task.done()
    assert not finished.is_set()

    release.set()
    await task
    await asyncio.sleep(0)
    assert finished.is_set()
    assert not runtime_notify._refresh_tasks
