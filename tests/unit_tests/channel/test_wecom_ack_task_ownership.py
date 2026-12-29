# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio

import pytest

from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import WecomChannel


def _channel() -> WecomChannel:
    channel = object.__new__(WecomChannel)
    channel._ack_tasks = set()
    channel._stopping = False
    return channel


@pytest.mark.asyncio
async def test_wecom_ack_task_remains_owned_until_complete() -> None:
    channel = _channel()
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def work() -> None:
        started.set()
        await release.wait()
        finished.set()

    task = channel._spawn_ack_task(work(), name="wecom-ack-test")
    await started.wait()

    assert task in channel._ack_tasks
    assert not task.done()

    release.set()
    await task
    await asyncio.sleep(0)
    assert finished.is_set()
    assert not channel._ack_tasks


@pytest.mark.asyncio
async def test_wecom_drain_cancels_and_waits_for_ack_tasks() -> None:
    channel = _channel()
    started = asyncio.Event()

    async def work() -> None:
        started.set()
        await asyncio.Event().wait()

    task = channel._spawn_ack_task(work(), name="wecom-ack-test")
    await started.wait()

    await channel._drain_ack_tasks()

    assert task.cancelled()
    assert not channel._ack_tasks


@pytest.mark.asyncio
async def test_wecom_rejects_new_ack_tasks_while_stopping() -> None:
    channel = _channel()
    channel._stopping = True
    started = asyncio.Event()

    async def work() -> None:
        started.set()

    task = channel._spawn_ack_task(work(), name="wecom-ack-test")
    await asyncio.sleep(0)

    assert task is None
    assert not started.is_set()
    assert not channel._ack_tasks
