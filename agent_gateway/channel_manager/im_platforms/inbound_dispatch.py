# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared inbound message dispatch for IM platform channels."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from enum import Enum
from typing import Any

from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter

logger = logging.getLogger(__name__)


class CallbackAwaitMode(Enum):
    NONE = "none"
    COROUTINE = "coroutine"
    AWAITABLE = "awaitable"


async def dispatch_inbound_message(
    message: Message,
    *,
    router: RobotMessageRouter,
    callback: Callable[[Message], Any] | None,
    fallback_on_false: bool = False,
    await_mode: CallbackAwaitMode = CallbackAwaitMode.AWAITABLE,
) -> bool:
    """Dispatch a message, optionally falling back when a callback declines it.

    In COROUTINE and AWAITABLE modes any awaitable callback result (coroutine,
    generator-coroutine, future) is awaited, so the two modes behave the same;
    NONE never awaits the result and logs a warning when it is awaitable.
    """
    if callback is not None:
        result = callback(message)
        should_await = (
            await_mode is not CallbackAwaitMode.NONE and inspect.isawaitable(result)
        )
        if should_await:
            result = await result
        elif inspect.isawaitable(result):
            logger.warning(
                "inbound callback %s returned an awaitable in NONE await mode; "
                "result for message %s is not awaited and will be discarded",
                getattr(callback, "__qualname__", repr(callback)),
                message.id,
            )
        if not fallback_on_false or bool(result):
            return True

    await router.route_user_message(message)
    return False


__all__ = ["CallbackAwaitMode", "dispatch_inbound_message"]
