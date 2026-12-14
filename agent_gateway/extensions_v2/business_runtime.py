# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Private, task-local invocation scope for message normalization."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

from agent_gateway.extensions_v2.business_models import (
    BOUNDARIES, DirectResponse, NormalizeInput, NormalizedMessages, Rejected,
)


@dataclass(eq=False)
class Invocation:
    event_type: str
    native: Callable[[Any], Awaitable[Any]]
    value: Any = None
    trusted_context: Any = None
    active: bool = True
    task: asyncio.Task[Any] | None = None
    bindings: dict[Any, Any] = field(default_factory=dict)

    async def execute(self, value: Any) -> Any:
        """Run the native conversion once, sharing the result with repeat next calls."""
        if not self.active:
            raise RuntimeError("message normalization invocation has ended")
        if self.task is None:
            self.task = asyncio.create_task(self.native(value))
        return await self.task


_CURRENT: ContextVar[Invocation | None] = ContextVar("gateway_normalize_invocation", default=None)
_HANDLER_OWNER: ContextVar[tuple[Any, Any] | None] = ContextVar("gateway_normalize_owner", default=None)


def validate_input(event_type: str, value: Any) -> bool:
    from agent_gateway.extensions_v2.business_models import BusinessContext, BusinessMessage

    return (
        event_type in BOUNDARIES and isinstance(value, NormalizeInput)
        and isinstance(value.context, BusinessContext) and isinstance(value.message, BusinessMessage)
        and isinstance(value.message.text, str) and isinstance(value.message.parts, tuple)
    )


def validate_result(event_type: str, value: Any) -> bool:
    from agent_gateway.extensions_v2.business_models import BusinessMessage

    if not isinstance(value, BOUNDARIES[event_type][1]):
        return False
    if isinstance(value, DirectResponse):
        return isinstance(value.value, str) and (value.reason is None or isinstance(value.reason, str))
    return not isinstance(value, NormalizedMessages) or (
        isinstance(value.messages, tuple) and all(
            isinstance(message, BusinessMessage) and isinstance(message.text, str)
            and isinstance(message.parts, tuple) for message in value.messages
        )
    )


def register_business_events(bus: Any) -> None:
    from agent_gateway.extensions_v2.event_types.matching import match_pattern_subset

    async def core(event: Any, ops: Any, next_handler: Any) -> Any:
        del next_handler
        invocation = ops.trigger_context
        if not isinstance(invocation, Invocation) or not invocation.active:
            return Rejected("FORBIDDEN", "missing normalization scope")
        if invocation.event_type != event.event_type or not validate_input(event.event_type, event.event_input):
            return Rejected("INVALID_ARGUMENT", "invalid normalization input")
        if event.event_input.context != invocation.trusted_context:
            return Rejected("FORBIDDEN", "trusted context cannot be replaced")
        result = await invocation.execute(event.event_input)
        if not validate_result(event.event_type, result):
            raise TypeError("invalid native normalization result")
        return result

    for event_type in BOUNDARIES:
        bus.register_event_type(event_type, match_pattern_subset, core)


async def invoke_business(event_type: str, value: Any, native: Callable, *, runtime: Any = None) -> Any:
    if not validate_input(event_type, value):
        return Rejected("INVALID_ARGUMENT", "invalid normalization input")
    if runtime is None:
        from agent_gateway.extensions_v2.assembly import get_gateway_runtime

        runtime = get_gateway_runtime()
    value = deepcopy(value)
    invocation = Invocation(event_type, native, value=value, trusted_context=deepcopy(value.context))
    token = _CURRENT.set(invocation)
    try:
        if runtime is None or not runtime.config.enabled or not runtime._started:
            result = await invocation.execute(value)
        else:
            from openjiuwen.core.events import Event, SessionContext

            result = await runtime.bus.trigger(
                Event(event_type, value), SessionContext(value.context.session_id or "gateway:normalize", None, {}),
                trigger_context=invocation,
            )
        if value.context != invocation.trusted_context:
            result = Rejected("FORBIDDEN", "trusted context cannot be modified")
        if not validate_result(event_type, result):
            result = Rejected("INTERNAL_ERROR", "invalid normalization result")
        return result
    finally:
        invocation.active = False
        invocation.bindings.clear()
        _CURRENT.reset(token)


async def execute_operation(ops: Any, event_type: str, changes: dict[str, Any]) -> Any:
    invocation = _CURRENT.get()
    if invocation is None or not invocation.active:
        return Rejected("FORBIDDEN", "normalization scope has ended")
    binding = invocation.bindings.get(ops)
    if binding is None:
        return Rejected("FORBIDDEN", "handler scope has ended")
    activation, current_value = binding
    if activation.released or _HANDLER_OWNER.get() != (activation, ops):
        return Rejected("INACTIVE_PACKAGE", "handler activation is no longer active")
    if event_type != invocation.event_type or "context" in changes or current_value.context != invocation.trusted_context:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    try:
        value = replace(deepcopy(current_value), **changes)
        if not validate_input(event_type, value):
            return Rejected("INVALID_ARGUMENT", "invalid normalization input")
        result = await invocation.native(value)
        if value.context != invocation.trusted_context:
            return Rejected("FORBIDDEN", "trusted context cannot be modified")
        return result if validate_result(event_type, result) else Rejected("INTERNAL_ERROR", "invalid normalization result")
    except Exception:
        return Rejected("INTERNAL_ERROR", "normalization operation failed")


async def run_business_handler(handler: Any, activation: Any, event: Any, ops: Any, event_next: Any) -> Any:
    invocation = _CURRENT.get()
    if invocation is None or not invocation.active:
        return Rejected("FORBIDDEN", "missing normalization scope")
    if not validate_input(event.event_type, event.event_input):
        return Rejected("INVALID_ARGUMENT", "invalid normalization input")
    if event.event_input.context != invocation.trusted_context:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    previous = invocation.bindings.get(ops)
    invocation.bindings[ops] = (activation, event.event_input)
    token = _HANDLER_OWNER.set((activation, ops))
    next_failed = False

    async def guarded_next(*args: Any, **kwargs: Any) -> Any:
        nonlocal next_failed
        try:
            result = event_next(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except BaseException:
            next_failed = True
            raise

    try:
        result = handler(event, ops, guarded_next)
        if inspect.isawaitable(result):
            result = await result
        return result if validate_result(event.event_type, result) else Rejected("INTERNAL_ERROR", "invalid extension result")
    except Exception:
        # Errors raised by the core/native path are domain errors (for example
        # AG-UI request validation) and must keep propagating so transports can
        # map them to their own status codes.
        if next_failed:
            raise
        return Rejected("INTERNAL_ERROR", "normalization handler failed")
    finally:
        _HANDLER_OWNER.reset(token)
        if previous is None:
            invocation.bindings.pop(ops, None)
        else:
            invocation.bindings[ops] = previous
