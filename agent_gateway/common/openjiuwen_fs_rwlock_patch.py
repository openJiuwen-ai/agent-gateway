# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep openjiuwen's async read/write lock compatible with filelock 4.x.

openjiuwen starts file-lock acquisition in a child asyncio task and may release
it from the task that entered the context manager. filelock 4.x tracks async
read/write holds per task, so that release fails with:

    Cannot release a lock on ... that is not held by this task

The compatibility layer performs the public file-lock operations in the task
that enters and exits the context manager while retaining openjiuwen's local
reader/writer coordination. It reads no private filelock implementation state.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal
from weakref import WeakKeyDictionary

from filelock import Timeout as FileLockTimeout
from filelock import __version__ as filelock_version

_logger = logging.getLogger(__name__)
_installed = False
_originals: dict[str, Any] = {}
_hook_original: tuple[type, Any] | None = None


def _filelock_version_tuple() -> tuple[int, int, int]:
    release = filelock_version.split("+", 1)[0]
    numbers = tuple(int(part) for part in re.findall(r"\d+", release)[:3])
    return (numbers + (0, 0, 0))[:3]


def _install_filelock_sqlite_compat() -> bool:
    """Allow filelock 4.x to run on Python builds without sqlite setlimit."""
    # filelock 4.3 moved the sqlite backend out of filelock._read_write and
    # renamed the connection class, so resolve both by version.
    if _filelock_version_tuple() >= (4, 3, 0):
        module_name = "filelock._sqlite._connection"
        connection_name = "ForkSafeConnection"
    else:
        module_name = "filelock._read_write"
        connection_name = "_ForkSafeConnection"
    try:
        filelock_module = importlib.import_module(module_name)
    except ImportError:
        _logger.debug(
            "[fs_rwlock_patch] filelock sqlite module unavailable",
            exc_info=True,
        )
        return False

    sqlite_module = getattr(filelock_module, "sqlite3", None)
    connection_cls = getattr(filelock_module, connection_name, None)
    if sqlite_module is None or connection_cls is None:
        _logger.debug("[fs_rwlock_patch] filelock sqlite internals unavailable")
        return False

    patched = False
    if not hasattr(sqlite_module, "SQLITE_LIMIT_LENGTH"):
        try:
            # SQLite's C enum defines SQLITE_LIMIT_LENGTH as zero.
            sqlite_module.SQLITE_LIMIT_LENGTH = 0
        except (AttributeError, TypeError):
            _logger.warning(
                "[fs_rwlock_patch] cannot add sqlite length-limit constant",
                exc_info=True,
            )
            return False
        patched = True

    if hasattr(connection_cls, "setlimit"):
        if patched:
            _logger.info(
                "[fs_rwlock_patch] added sqlite limit compatibility for this Python build"
            )
        return True

    base_setlimit = getattr(getattr(sqlite_module, "Connection", None), "setlimit", None)
    if base_setlimit is None:
        # The progress handler in filelock still bounds schema loading when the
        # interpreter's sqlite build does not expose SQLITE_LIMIT_LENGTH.
        def setlimit(_connection: Any, _limit: int, _value: int) -> None:
            return None
    else:
        def setlimit(connection: Any, limit: int, value: int) -> int:
            return base_setlimit(connection, limit, value)

    try:
        connection_cls.setlimit = setlimit  # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        _logger.warning(
            "[fs_rwlock_patch] cannot add sqlite setlimit compatibility",
            exc_info=True,
        )
        return False

    _logger.info(
        "[fs_rwlock_patch] added sqlite limit compatibility for this Python build"
    )
    return True


def _positional_parameters(func: Any) -> list[str]:
    try:
        parameters = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return []
    return [
        parameter.name
        for parameter in parameters
        if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
    ][1:]


def _install_openjiuwen_configure_hook_compat() -> bool:
    """Bridge openjiuwen's filelock 4.2 hook to the filelock 4.3 signature.

    openjiuwen's _ManagedReadWriteLock overrides filelock's private
    _configure_and_begin hook. filelock 4.3 passes the SQLite connection as the
    first argument, so the 4.2-shaped override raises TypeError on every
    acquire. The replacement keeps openjiuwen's recovery for the
    "no such table: sqlite_schema" read error.
    """
    global _hook_original
    try:
        from filelock import ReadWriteLock
        from openjiuwen.core.sys_operation.local._async_read_write_lock import (
            _ManagedReadWriteLock,
        )
    except ImportError:
        _logger.debug(
            "[fs_rwlock_patch] openjiuwen lock hook unavailable",
            exc_info=True,
        )
        return False

    base_hook = getattr(ReadWriteLock, "_configure_and_begin", None)
    hook = _ManagedReadWriteLock.__dict__.get("_configure_and_begin")
    if base_hook is None or hook is None:
        return False
    if getattr(hook, "agent_gateway_filelock_4_3_hook", False):
        return True
    if _positional_parameters(base_hook)[:1] != ["connection"]:
        return False
    if _positional_parameters(hook)[:1] == ["connection"]:
        return False

    def _configure_and_begin(
        self: Any, connection: Any, mode: str, timeout: float, **kwargs: Any
    ) -> None:
        try:
            base_hook(self, connection, mode, timeout, **kwargs)
        except sqlite3.OperationalError as exc:
            if mode != "read" or "no such table: sqlite_schema" not in str(exc).lower():
                raise
            if not getattr(connection, "in_transaction", False):
                connection.execute("BEGIN TRANSACTION;").close()
            connection.execute("SELECT name FROM sqlite_master LIMIT 1;").close()

    _configure_and_begin.agent_gateway_filelock_4_3_hook = True  # type: ignore[attr-defined]
    try:
        _ManagedReadWriteLock._configure_and_begin = _configure_and_begin  # type: ignore[method-assign]
    except (AttributeError, TypeError):
        _logger.warning(
            "[fs_rwlock_patch] cannot adapt openjiuwen lock hook",
            exc_info=True,
        )
        return False

    _hook_original = (_ManagedReadWriteLock, hook)
    _logger.info(
        "[fs_rwlock_patch] adapted openjiuwen lock hook to filelock %s",
        filelock_version,
    )
    return True


class _TaskAffineLockState:
    """Own local coordination while delegating locking to a public handle."""

    def __init__(self, file_lock: Any) -> None:
        self.file_lock = file_lock
        self.condition = asyncio.Condition()
        self.readers = 0
        self.writer = False
        self.writers_waiting = 0
        self.closed = False
        self.poll_interval = 0.05

    def timeout(self) -> FileLockTimeout:
        return FileLockTimeout(str(self.file_lock.lock_file))

    def ensure_open(self) -> None:
        if self.closed:
            raise RuntimeError("Cannot acquire a closed file lock")

    async def wait_for(self, predicate: Callable[[], bool], deadline: float) -> None:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise self.timeout()
        try:
            await asyncio.wait_for(self.condition.wait_for(predicate), timeout=remaining)
        except TimeoutError:
            raise self.timeout() from None
        self.ensure_open()

    async def acquire_file(self, mode: Literal["read", "write"], deadline: float) -> None:
        acquire = self.file_lock.acquire_read if mode == "read" else self.file_lock.acquire_write
        while True:
            try:
                await acquire(timeout=0, blocking=False)
                return
            except FileLockTimeout:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise self.timeout() from None
                await asyncio.sleep(min(self.poll_interval, remaining))

    @asynccontextmanager
    async def read(self, timeout: float):
        deadline = asyncio.get_running_loop().time() + timeout
        async with self.condition:
            self.ensure_open()
            await self.wait_for(lambda: not self.writer and self.writers_waiting == 0, deadline)
            await self.acquire_file("read", deadline)
            self.readers += 1
        try:
            yield
        finally:
            async with self.condition:
                self.readers -= 1
                try:
                    await self.file_lock.release()
                finally:
                    self.condition.notify_all()

    @asynccontextmanager
    async def write(self, timeout: float):
        deadline = asyncio.get_running_loop().time() + timeout
        async with self.condition:
            self.ensure_open()
            self.writers_waiting += 1
            try:
                await self.wait_for(lambda: not self.writer and self.readers == 0, deadline)
                await self.acquire_file("write", deadline)
                self.writer = True
            finally:
                self.writers_waiting -= 1
                self.condition.notify_all()
        try:
            yield
        finally:
            async with self.condition:
                try:
                    await self.file_lock.release()
                finally:
                    self.writer = False
                    self.condition.notify_all()

    async def close(self, close_original: Callable[[], Awaitable[None]]) -> None:
        async with self.condition:
            if self.readers or self.writer:
                raise RuntimeError("Cannot close an active file lock")
            if self.closed:
                return
            await close_original()
            self.closed = True
            self.condition.notify_all()


_states: WeakKeyDictionary[Any, _TaskAffineLockState] = WeakKeyDictionary()


def _state_for(lock: Any) -> _TaskAffineLockState:
    state = _states.get(lock)
    if state is None:
        state = _TaskAffineLockState(lock.file_lock)
        _states[lock] = state
    return state


def _needs_patch(cls: type) -> bool:
    if not hasattr(cls, "file_lock"):
        return False
    if getattr(getattr(cls, "read", None), "agent_gateway_fs_rwlock_patched", False):
        return False
    try:
        source = inspect.getsource(cls)
    except (OSError, TypeError):
        return True
    return "create_task" in source


def install_fs_rwlock_task_affinity_patch() -> bool:
    """Idempotently patch HybridAsyncReadWriteLock for filelock task affinity."""
    global _installed
    if _installed:
        return True

    version = _filelock_version_tuple()
    if version < (4, 0, 0):
        _logger.info(
            "[fs_rwlock_patch] filelock %s predates task affinity; shim not required",
            filelock_version,
        )
        _installed = True
        return True
    if version >= (5, 0, 0):
        _logger.warning(
            "[fs_rwlock_patch] filelock %s is outside the tested 4.x range; shim skipped",
            filelock_version,
        )
        _installed = True
        return True

    _install_filelock_sqlite_compat()
    _install_openjiuwen_configure_hook_compat()

    try:
        from openjiuwen.core.sys_operation.local._async_read_write_lock import (
            HybridAsyncReadWriteLock,
        )
    except ImportError as exc:
        _logger.warning(
            "[fs_rwlock_patch] HybridAsyncReadWriteLock unavailable; shim skipped: %s",
            exc,
        )
        _installed = True
        return True

    methods = {
        name: getattr(HybridAsyncReadWriteLock, name, None)
        for name in ("read", "write", "close")
    }
    if not hasattr(HybridAsyncReadWriteLock, "file_lock") or not all(
        callable(method) for method in methods.values()
    ):
        _logger.warning(
            "[fs_rwlock_patch] incompatible public file-lock interface; shim skipped"
        )
        _installed = True
        return True

    if not _needs_patch(HybridAsyncReadWriteLock):
        _logger.info("[fs_rwlock_patch] HybridAsyncReadWriteLock already task-safe; skip")
        _installed = True
        return True

    original_close = methods["close"]

    @asynccontextmanager
    async def read(lock: Any, timeout: float):
        async with _state_for(lock).read(timeout):
            yield

    @asynccontextmanager
    async def write(lock: Any, timeout: float):
        async with _state_for(lock).write(timeout):
            yield

    async def close(lock: Any) -> None:
        await _state_for(lock).close(lambda: original_close(lock))

    read.agent_gateway_fs_rwlock_patched = True  # type: ignore[attr-defined]

    try:
        HybridAsyncReadWriteLock.read = read  # type: ignore[method-assign]
        HybridAsyncReadWriteLock.write = write  # type: ignore[method-assign]
        HybridAsyncReadWriteLock.close = close  # type: ignore[method-assign]
    except (AttributeError, TypeError):
        for name, original in methods.items():
            if getattr(HybridAsyncReadWriteLock, name) is not original:
                setattr(HybridAsyncReadWriteLock, name, original)
        _logger.warning(
            "[fs_rwlock_patch] cannot replace file-lock methods",
            exc_info=True,
        )
        return False
    _originals.update(methods)

    _installed = True
    _logger.info("[fs_rwlock_patch] HybridAsyncReadWriteLock task-affinity patch applied")
    return True


def reset_fs_rwlock_patch() -> None:
    """Restore original HybridAsyncReadWriteLock methods (tests only)."""
    global _installed, _hook_original
    if _hook_original is not None:
        lock_cls, hook = _hook_original
        try:
            lock_cls._configure_and_begin = hook
        except (AttributeError, TypeError):
            _logger.debug(
                "[fs_rwlock_patch] cannot restore openjiuwen lock hook",
                exc_info=True,
            )
        _hook_original = None
    if not _originals:
        _installed = False
        return
    try:
        from openjiuwen.core.sys_operation.local._async_read_write_lock import (
            HybridAsyncReadWriteLock,
        )
    except ImportError:
        _originals.clear()
        _installed = False
        return
    for name, original in _originals.items():
        setattr(HybridAsyncReadWriteLock, name, original)
    _originals.clear()
    _states.clear()
    _installed = False


__all__ = ["install_fs_rwlock_task_affinity_patch", "reset_fs_rwlock_patch"]
