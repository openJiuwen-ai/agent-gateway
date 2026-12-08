# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import types

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.inbound_dispatch import (
    dispatch_inbound_message,
)

pytestmark = pytest.mark.asyncio


def _message() -> Message:
    return Message(
        id="inbound-1",
        type="req",
        channel_id="test",
        session_id="session-1",
        params={"content": "hello"},
        timestamp=0,
        ok=True,
    )


async def test_dispatch_uses_sync_callback_without_bus_fallback() -> None:
    router = RobotMessageRouter()
    message = _message()
    received: list[Message] = []

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=received.append,
    )

    assert handled is True
    assert received == [message]
    assert router.pending_incoming_count == 0


async def test_dispatch_awaits_async_callback_without_bus_fallback() -> None:
    router = RobotMessageRouter()
    message = _message()
    received: list[Message] = []

    async def callback(value: Message) -> None:
        received.append(value)

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=callback,
    )

    assert handled is True
    assert received == [message]
    assert router.pending_incoming_count == 0


async def test_dispatch_routes_to_bus_without_callback() -> None:
    router = RobotMessageRouter()
    message = _message()

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=None,
    )

    assert handled is False
    assert router.pending_incoming_count == 1
    assert await router.wait_for_user_message() is message


async def test_dispatch_can_fall_back_when_callback_declines_message() -> None:
    router = RobotMessageRouter()
    message = _message()

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=lambda _: False,
        fallback_on_false=True,
    )

    assert handled is False
    assert router.pending_incoming_count == 1
    assert await router.wait_for_user_message() is message


async def test_dispatch_can_fall_back_when_async_callback_declines_message() -> None:
    router = RobotMessageRouter()
    message = _message()

    async def callback(_: Message) -> bool:
        return False

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=callback,
        fallback_on_false=True,
    )

    assert handled is False
    assert router.pending_incoming_count == 1
    assert await router.wait_for_user_message() is message


async def test_dispatch_keeps_message_when_callback_accepts_it() -> None:
    router = RobotMessageRouter()
    message = _message()

    handled = await dispatch_inbound_message(
        message,
        router=router,
        callback=lambda _: True,
        fallback_on_false=True,
    )

    assert handled is True
    assert router.pending_incoming_count == 0


async def test_dispatch_awaits_generator_coroutine() -> None:
    router = RobotMessageRouter()
    callback_completed = []

    @types.coroutine
    def callback_result():
        yield from asyncio.sleep(0).__await__()
        callback_completed.append(True)

    result = callback_result()

    await dispatch_inbound_message(
        _message(),
        router=router,
        callback=lambda _: result,
    )

    assert callback_completed == [True]


async def test_dispatch_awaits_future() -> None:
    router = RobotMessageRouter()
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    future.set_result(True)

    handled = await dispatch_inbound_message(
        _message(),
        router=router,
        callback=lambda _: future,
        fallback_on_false=True,
    )

    assert future.done() is True
    assert handled is True
