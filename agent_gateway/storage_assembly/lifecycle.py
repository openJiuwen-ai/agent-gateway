# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Ownership of the process-wide storage bindings during startup and teardown."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_gateway.storage.cleanup import wait_for_cleanup
from agent_gateway.storage.context import StorageContext
from agent_gateway.storage.errors import StorageUnavailableError

if TYPE_CHECKING:
    from agent_gateway.config_poll import ConfigPollScheduler
    from agent_gateway.storage_assembly.db_connection import GatewayDbConnection

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_active: StorageAssembly | None = None


@dataclass(frozen=True)
class Binding:
    name: str
    read: Callable[[], Any]
    write: Callable[[Any], None]
    create: Callable[[], Any]


class StorageAssembly:
    """One publisher, including any later wiring of the same context."""

    def __init__(self, ctx: StorageContext | None = None) -> None:
        self.ctx = ctx
        self.connection: GatewayDbConnection | None = None
        self._installed: list[tuple[Binding, Any]] = []
        self._scheduler: ConfigPollScheduler | None = None
        self._handed_over = False
        self._updating: asyncio.Future[None] | None = None
        self._cleanup: asyncio.Task[None] | None = None
        self._blocked = False
        self._loop = asyncio.get_running_loop()

    @classmethod
    def reserve(cls) -> StorageAssembly:
        global _active
        with _lock:
            if _active is not None:
                raise _active.conflict()
            _active = cls()
            return _active

    def conflict(self) -> StorageUnavailableError:
        if self._blocked:
            return StorageUnavailableError("Storage cleanup incomplete; restart the process")
        return StorageUnavailableError("Storage assembly is already active")

    def hand_over(self) -> None:
        if self.connection is not None:
            self.connection.publish()
        with _lock:
            self._handed_over = True

    def install(self, bindings: Iterable[Binding], *, borrowed_store: Any = None) -> None:
        previous = {binding.name: value for binding, value in self._installed}
        pending = []
        for binding in bindings:
            current = binding.read()
            if current is None:
                pending.append((binding, binding.create()))
            elif current is previous.get(binding.name):
                continue
            elif binding.name != "store" or current is not borrowed_store:
                raise StorageUnavailableError(f"Storage binding already occupied: {binding.name}")

        # No setter runs until every factory succeeds. A setter can write and then fail.
        for binding, value in pending:
            self._installed.append((binding, value))
            binding.write(value)

    def _undo(self, start: int = 0) -> None:
        while len(self._installed) > start:
            binding, value = self._installed.pop()
            try:
                if binding.read() is value:
                    binding.write(None)
            except (Exception, asyncio.CancelledError):
                logger.warning("Storage binding cleanup failed: %s", binding.name)
            try:
                if binding.read() is value:
                    self._blocked = True
            except (Exception, asyncio.CancelledError):
                self._blocked = True

    @classmethod
    @contextmanager
    def wiring(cls, ctx: StorageContext) -> Iterator[StorageAssembly]:
        """Borrow the caller's context; failure only rolls back this increment."""
        global _active
        loop = asyncio.get_running_loop()
        with _lock:
            if _active is None:
                _active = cls(ctx)
            elif (
                _active.ctx is not ctx or not _active._handed_over or _active._blocked
                or _active._cleanup is not None or _active._updating is not None
            ):
                raise _active.conflict()
            assembly = _active
            update = loop.create_future()
            assembly._updating = update
        start = len(assembly._installed)
        succeeded = False
        try:
            yield assembly
            succeeded = True
        except BaseException:
            assembly._undo(start)
            raise
        finally:
            with _lock:
                if succeeded:
                    assembly._handed_over = True
                assembly._updating = None
                if not assembly._handed_over and not assembly._blocked:
                    _active = None
            update.set_result(None)

    async def start_poll(self) -> None:
        try:
            from agent_gateway.config_poll import get_config_poll_scheduler

            self._scheduler = get_config_poll_scheduler()
            if not await self._scheduler.start_owned(self):
                self._scheduler = None
        except Exception:
            logger.warning("[StorageAssembly] config_poll scheduler start skipped")
            # Poll stop consumes its own task's cancellation, not the caller's.
            if self._scheduler is not None and self._scheduler.owns_task(self):
                await wait_for_cleanup(asyncio.create_task(self._stop_poll()))
            else:
                self._scheduler = None
            if self._blocked:
                raise self.conflict()

    async def _stop_poll(self) -> None:
        scheduler = self._scheduler
        if scheduler is None:
            return
        try:
            await scheduler.stop_owned(self)
        except (Exception, asyncio.CancelledError):
            logger.warning("[StorageAssembly] config_poll scheduler stop failed")
        if scheduler.owns_task(self):
            self._blocked = True
        else:
            self._scheduler = None

    async def _release(self) -> None:
        global _active
        # Leave the reservation lock before any cleanup, including with eager tasks.
        await asyncio.sleep(0)
        if self._updating is not None:
            await self._updating
        await self._stop_poll()
        self._undo()
        try:
            if self.ctx is not None:
                await self.ctx.shutdown()
        finally:
            with _lock:
                if not self._blocked and _active is self:
                    _active = None
        if self._blocked:
            raise self.conflict()

    def _begin_cleanup(self) -> asyncio.Task[None]:
        loop = asyncio.get_running_loop()
        if self._updating is not None and self._updating.get_loop() is not loop:
            raise self.conflict()
        if self._loop is not loop and not self._loop.is_closed():
            raise self.conflict()
        if self._cleanup is None:
            self._cleanup = loop.create_task(self._release(), name="gateway-storage-cleanup")
        elif self._cleanup.get_loop() is not loop:
            raise self.conflict()
        return self._cleanup

    async def rollback(self) -> None:
        try:
            with _lock:
                task = self._begin_cleanup()
            await wait_for_cleanup(task)
        except (Exception, asyncio.CancelledError):
            logger.warning("[StorageAssembly] startup cleanup interrupted or incomplete")

    @staticmethod
    async def teardown(ctx: StorageContext) -> None:
        with _lock:
            if ctx is None or _active is None or _active.ctx is not ctx or not _active._handed_over:
                return
            task = _active._begin_cleanup()
        await wait_for_cleanup(task)
