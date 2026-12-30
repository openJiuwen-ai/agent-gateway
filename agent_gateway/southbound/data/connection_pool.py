# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Owned connections keyed by complete, resolved target snapshots."""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Generic, TypeVar

from agent_gateway.southbound.contracts import ConnectionTarget

logger = logging.getLogger(__name__)
C = TypeVar("C")
_Retirement = asyncio.Future[list[BaseException | None]]


class ConnectionPool(Generic[C]):
    """Coalesce concurrent connects; different targets connect independently.

    The factory owns partial connection cleanup on failure. Cancelled waiters
    do not cancel shared connection setup. No routing or resource allocation.
    """

    def __init__(self, connect: Callable[[ConnectionTarget], Awaitable[C]],
                 disconnect: Callable[[C], Awaitable[None]]) -> None:
        self._connect = connect
        self._disconnect = disconnect
        self._entries: dict[ConnectionTarget, asyncio.Task[C]] = {}
        self._running = False
        self._closing = asyncio.Lock()
        self._retiring: _Retirement | None = None

    async def _wait_for_retirement(self) -> None:
        # A cancelled owner released the lock, but the static transport reuses
        # the same connection object. Its previous disconnect must finish first.
        if self._retiring is not None:
            await asyncio.shield(self._retiring)

    async def start(self) -> None:
        async with self._closing:
            await self._wait_for_retirement()
            self._running = True

    async def get(self, target: ConnectionTarget) -> C:
        async with self._closing:
            await self._wait_for_retirement()
            if not self._running:
                raise RuntimeError("transport is not started")
            task = self._entries.get(target)
            if task is None:
                task = asyncio.create_task(self._connect(target))
                self._entries[target] = task
                task.add_done_callback(lambda done: self._on_done(target, done))
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            waiter = asyncio.current_task()
            if waiter is not None and waiter.cancelling():
                raise
            if task.cancelled():
                raise RuntimeError("connection setup was retired") from None
            raise
        if self._entries.get(target) is not task:
            raise RuntimeError("connection was retired during setup")
        return result

    def _on_done(self, target: ConnectionTarget, task: asyncio.Task[C]) -> None:
        if task.cancelled() or task.exception() is not None:
            if self._entries.get(target) is task:
                self._entries.pop(target, None)

    def peek(self, target: ConnectionTarget) -> C | None:
        task = self._entries.get(target)
        if task is not None and task.done() and not task.cancelled() and task.exception() is None:
            return task.result()
        return None

    async def _dispose(self, task: asyncio.Task[C]) -> None:
        if not task.done():
            task.cancel()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        if not isinstance(result, BaseException):
            await self._disconnect(result)

    async def disconnect(self, target: ConnectionTarget) -> None:
        async with self._closing:
            await self._wait_for_retirement()
            task = self._entries.pop(target, None)
            if task is not None:
                await self._retire([task])

    async def close(self) -> None:
        async with self._closing:
            await self._wait_for_retirement()
            self._running = False
            tasks = list(self._entries.values())
            self._entries.clear()
            if tasks:
                await self._retire(tasks)

    async def _retire(self, tasks: list[asyncio.Task[C]]) -> None:
        batch = asyncio.gather(*(self._dispose(task) for task in tasks), return_exceptions=True)
        try:
            results = await asyncio.shield(batch)
        except asyncio.CancelledError:
            self._retiring = batch
            batch.add_done_callback(self._retired)
            raise
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def _retired(self, batch: _Retirement) -> None:
        if self._retiring is batch:
            self._retiring = None
        for result in batch.result():
            if isinstance(result, BaseException):
                logger.warning("Connection cleanup failed after waiter cancellation (%s)", type(result).__name__)
