# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from typing import Any

import pytest

from agent_gateway.storage import async_bridge


def _ignore_abandoned_task_log(_loop: asyncio.AbstractEventLoop, _context: dict[str, Any]) -> None:
    """丢弃遗留任务销毁时的日志，保持测试输出干净。"""


@pytest.mark.asyncio
async def test_scheduled_awaitable_is_owned_until_complete() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def work() -> None:
        started.set()
        await release.wait()
        finished.set()

    before = set(async_bridge._scheduled_tasks)  # noqa: SLF001
    async_bridge.schedule_awaitable(work())
    await started.wait()
    owned = async_bridge._scheduled_tasks - before  # noqa: SLF001
    assert len(owned) == 1
    task = owned.pop()

    assert not task.done()
    assert not finished.is_set()

    release.set()
    await task
    await asyncio.sleep(0)
    assert finished.is_set()
    assert task not in async_bridge._scheduled_tasks  # noqa: SLF001


def test_scheduled_awaitable_releases_tasks_of_closed_loop() -> None:
    before = set(async_bridge._scheduled_tasks)  # noqa: SLF001

    async def schedule_pending() -> None:
        async_bridge.schedule_awaitable(asyncio.Event().wait())

    stale_loop = asyncio.new_event_loop()
    stale_loop.set_exception_handler(_ignore_abandoned_task_log)
    try:
        stale_loop.run_until_complete(schedule_pending())
    finally:
        stale_loop.close()

    stale = async_bridge._scheduled_tasks - before  # noqa: SLF001
    assert len(stale) == 1

    async def schedule_on_fresh_loop() -> None:
        finished = asyncio.Event()

        async def work() -> None:
            finished.set()

        async_bridge.schedule_awaitable(work())
        assert not async_bridge._scheduled_tasks & stale  # noqa: SLF001
        await finished.wait()
        await asyncio.sleep(0)

    asyncio.run(schedule_on_fresh_loop())
