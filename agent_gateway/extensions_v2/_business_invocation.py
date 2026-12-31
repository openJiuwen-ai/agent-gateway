# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Task-local ownership shared by business dispatch and stream creation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any


@dataclass(eq=False)
class Invocation:
    event_type: str
    native: Callable[[Any], Awaitable[Any]]
    value: Any = None
    trusted_context: Any = None
    active: bool = True
    task: asyncio.Task[Any] | None = None
    task_value: Any = None
    bindings: dict[Any, Any] = field(default_factory=dict)
    streams: list[Any] = field(default_factory=list)
    operations: dict[str, tuple[Any, Callable[[Any], Awaitable[Any]]]] = field(default_factory=dict)
    services: dict[str, Callable[[Any], Awaitable[Any]]] = field(default_factory=dict)

    def bind(self) -> Token[Invocation | None]:
        return _CURRENT.set(self)

    @staticmethod
    def reset(token: Token[Invocation | None]) -> None:
        """Restore the outer invocation only after stream cleanup finishes."""
        _CURRENT.reset(token)

    async def execute(self, value: Any) -> Any:
        """Run the native conversion once, sharing the result with repeat next calls."""
        if not self.active:
            raise RuntimeError("business invocation has ended")
        if self.task is None:
            self.task = asyncio.create_task(self.native(value))
            self.task_value = value
        return await self.task

    def deactivate(self) -> None:
        """Revoke access, including in child tasks that inherited this scope."""
        self.active = False
        self.bindings.clear()
        self.operations.clear()
        self.services.clear()


_CURRENT: ContextVar[Invocation | None] = ContextVar("gateway_business_invocation", default=None)


def current_invocation() -> Invocation | None:
    return _CURRENT.get()


def register_stream(stream: Any) -> None:
    invocation = current_invocation()
    if invocation is not None and invocation.active:
        invocation.streams.append(stream)
