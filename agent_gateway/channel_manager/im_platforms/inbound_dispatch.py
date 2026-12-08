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
    fallback_on_false: bool = False,
) -> bool:
    """Dispatch a message, optionally falling back when a callback declines it.

    Any awaitable callback result (coroutine, generator-coroutine, future)
    is awaited; other results are used as-is for the fallback check.
    """
    if callback is not None:
        result = callback(message)
        if inspect.isawaitable(result):
            result = await result
        if not fallback_on_false or bool(result):
            return True

    await router.route_user_message(message)
    return False


__all__ = ["dispatch_inbound_message"]
