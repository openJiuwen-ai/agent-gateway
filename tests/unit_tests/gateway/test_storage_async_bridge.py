# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio

import pytest

from agent_gateway.storage import async_bridge


@pytest.mark.asyncio
async def test_scheduled_awaitable_is_owned_until_complete() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def work() -> None:
        started.set()
        await release.wait()
        finished.set()

    async_bridge.schedule_awaitable(work())
    await started.wait()
    task = next(iter(async_bridge._scheduled_tasks))

    assert not task.done()
    assert not finished.is_set()

    release.set()
    await task
    await asyncio.sleep(0)
    assert finished.is_set()
    assert not async_bridge._scheduled_tasks
