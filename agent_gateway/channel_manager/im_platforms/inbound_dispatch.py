# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared inbound message dispatch for IM platform channels."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter


async def dispatch_inbound_message(
    message: Message,
    *,
    router: RobotMessageRouter,
    callback: Callable[[Message], Any] | None,
) -> None:
    """Dispatch a message through the channel callback, falling back to the bus.

    A registered callback owns the message: any awaitable result (coroutine,
    generator-coroutine, future) is awaited and its return value is ignored.
    Without a registered callback the message is routed to the bus.
    """
    if callback is not None:
        result = callback(message)
        if inspect.isawaitable(result):
            result = await result
        return

    await router.route_user_message(message)


__all__ = ["dispatch_inbound_message"]
