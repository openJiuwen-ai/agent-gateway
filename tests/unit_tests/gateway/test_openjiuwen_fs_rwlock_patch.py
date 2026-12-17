# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_gateway.common.openjiuwen_fs_rwlock_patch import (
    install_fs_rwlock_task_affinity_patch,
    reset_fs_rwlock_patch,
)


@pytest.fixture(autouse=True)
def _reset_patch():
    reset_fs_rwlock_patch()
    yield
    reset_fs_rwlock_patch()
    # Gateway installs this shim during process startup. Restore that state so
    # later tests in the same pytest process exercise the production behavior.
    install_fs_rwlock_task_affinity_patch()


@pytest.mark.asyncio
async def test_concurrent_readers_release_without_task_mismatch(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    assert install_fs_rwlock_task_affinity_patch() is True
    assert getattr(
        HybridAsyncReadWriteLock.read,
        "agent_gateway_fs_rwlock_patched",
        False,
    )

    lock = HybridAsyncReadWriteLock(tmp_path / "shared.db", is_singleton=False)
    barrier = asyncio.Barrier(2)
    errors: list[BaseException] = []

    async def reader() -> None:
        try:
            async with lock.read(timeout=5.0):
                await barrier.wait()
                await asyncio.sleep(0.05)
        except BaseException as exc:  # noqa: BLE001 - collect for assertion
            errors.append(exc)

    await asyncio.gather(reader(), reader())
    assert errors == []
    await lock.close()


@pytest.mark.asyncio
async def test_write_then_read_after_patch(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    lock = HybridAsyncReadWriteLock(tmp_path / "rw.db", is_singleton=False)

    async with lock.write(timeout=5.0):
        pass
    async with lock.read(timeout=5.0):
        pass

    await lock.close()


def test_install_is_idempotent() -> None:
    assert install_fs_rwlock_task_affinity_patch() is True
    assert install_fs_rwlock_task_affinity_patch() is True


def test_filelock_3_uses_openjiuwen_native_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    monkeypatch.setattr(openjiuwen_fs_rwlock_patch, "filelock_version", "3.25.0")
    assert install_fs_rwlock_task_affinity_patch() is True


def test_filelock_pre_4_3_sqlite_compatibility_for_limited_python(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    class LegacyConnection:
        pass

    sqlite_module = SimpleNamespace(Connection=LegacyConnection)
    legacy_backend = SimpleNamespace(
        sqlite3=sqlite_module,
        _ForkSafeConnection=LegacyConnection,
    )

    def import_legacy_backend(module_name: str):
        assert module_name == "filelock._read_write"
        return legacy_backend

    monkeypatch.setattr(openjiuwen_fs_rwlock_patch, "filelock_version", "4.2.1")
    monkeypatch.setattr(
        openjiuwen_fs_rwlock_patch.importlib,
        "import_module",
        import_legacy_backend,
    )

    assert openjiuwen_fs_rwlock_patch._install_filelock_sqlite_compat()
    assert sqlite_module.SQLITE_LIMIT_LENGTH == 0
    assert LegacyConnection().setlimit(1, 2) is None


def test_filelock_4_3_does_not_import_removed_private_sqlite_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    pytest.importorskip(
        "filelock._sqlite._connection",
        reason="filelock 4.3 sqlite backend is unavailable on this platform",
    )

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    monkeypatch.setattr(openjiuwen_fs_rwlock_patch, "filelock_version", "4.3.0")
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "filelock" and fromlist and "_read_write" in fromlist:
            pytest.fail("filelock 4.3+ must not import the removed _read_write backend")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)

    assert openjiuwen_fs_rwlock_patch._install_filelock_sqlite_compat() is True


def test_filelock_4_3_adds_setlimit_compat_for_limited_python(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    filelock_sqlite_connection = pytest.importorskip(
        "filelock._sqlite._connection",
        reason="filelock 4.3 sqlite backend is unavailable on this platform",
    )

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    class LegacyConnection:
        pass

    class LegacyForkSafeConnection(LegacyConnection):
        pass

    monkeypatch.setattr(openjiuwen_fs_rwlock_patch, "filelock_version", "4.3.0")
    monkeypatch.setattr(
        filelock_sqlite_connection,
        "sqlite3",
        SimpleNamespace(Connection=LegacyConnection),
    )
    monkeypatch.setattr(
        filelock_sqlite_connection,
        "ForkSafeConnection",
        LegacyForkSafeConnection,
    )

    assert openjiuwen_fs_rwlock_patch._install_filelock_sqlite_compat() is True
    assert filelock_sqlite_connection.sqlite3.SQLITE_LIMIT_LENGTH == 0
    assert LegacyForkSafeConnection().setlimit(1, 2) is None


def test_filelock_4_3_adds_limit_constant_when_connection_has_setlimit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    filelock_sqlite_connection = pytest.importorskip(
        "filelock._sqlite._connection",
        reason="filelock 4.3 sqlite backend is unavailable on this platform",
    )

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    class LimitedConnection:
        def setlimit(self, limit: int, value: int) -> int:
            return limit + value

    class LimitedForkSafeConnection(LimitedConnection):
        pass

    sqlite_module = SimpleNamespace(Connection=LimitedConnection)
    monkeypatch.setattr(openjiuwen_fs_rwlock_patch, "filelock_version", "4.3.0")
    monkeypatch.setattr(filelock_sqlite_connection, "sqlite3", sqlite_module)
    monkeypatch.setattr(
        filelock_sqlite_connection,
        "ForkSafeConnection",
        LimitedForkSafeConnection,
    )

    assert openjiuwen_fs_rwlock_patch._install_filelock_sqlite_compat() is True
    assert sqlite_module.SQLITE_LIMIT_LENGTH == 0
    assert LimitedForkSafeConnection().setlimit(1, 2) == 3


def test_configure_hook_adapts_openjiuwen_override_to_filelock_4_3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    import filelock
    from openjiuwen.core.sys_operation.local import (
        _async_read_write_lock as core_lock,
    )

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    calls: list[tuple] = []
    failure: list[BaseException] = []

    class Filelock43Base:
        def _configure_and_begin(self, connection, mode, timeout, *, blocking, operation):
            calls.append((connection, mode, timeout, blocking, operation))
            if failure:
                raise failure[0]

    class Managed42(Filelock43Base):
        def _configure_and_begin(self, mode, timeout, **kwargs):
            raise AssertionError("4.2-shaped override must be replaced")

    class WarmingConnection:
        def __init__(self) -> None:
            self.queries: list[str] = []
            self.in_transaction = False

        def execute(self, sql: str) -> "WarmingConnection":
            self.queries.append(sql)
            return self

        def close(self) -> None:
            return None

    monkeypatch.setattr(filelock, "ReadWriteLock", Filelock43Base)
    monkeypatch.setattr(core_lock, "_ManagedReadWriteLock", Managed42)
    assert openjiuwen_fs_rwlock_patch._install_openjiuwen_configure_hook_compat() is True

    connection = WarmingConnection()
    managed = Managed42()
    managed._configure_and_begin(connection, "read", 1.0, blocking=True, operation="read")
    assert calls == [(connection, "read", 1.0, True, "read")]

    failure.append(sqlite3.OperationalError("no such table: sqlite_schema"))
    connection.in_transaction = True
    managed._configure_and_begin(connection, "read", 1.0, blocking=True, operation="read")
    assert connection.queries == ["SELECT name FROM sqlite_master LIMIT 1;"]

    connection.queries.clear()
    connection.in_transaction = False
    managed._configure_and_begin(connection, "read", 1.0, blocking=True, operation="read")
    assert connection.queries == [
        "BEGIN TRANSACTION;",
        "SELECT name FROM sqlite_master LIMIT 1;",
    ]

    connection.queries.clear()
    with pytest.raises(sqlite3.OperationalError):
        managed._configure_and_begin(
            connection,
            "write",
            1.0,
            blocking=True,
            operation="write",
        )


def test_configure_hook_untouched_when_signatures_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import filelock
    from openjiuwen.core.sys_operation.local import (
        _async_read_write_lock as core_lock,
    )

    from agent_gateway.common import openjiuwen_fs_rwlock_patch

    class Filelock42Base:
        def _configure_and_begin(self, mode, timeout, *, blocking, operation):
            return None

    class Managed42(Filelock42Base):
        def _configure_and_begin(self, mode, timeout, **kwargs):
            return None

    monkeypatch.setattr(filelock, "ReadWriteLock", Filelock42Base)
    monkeypatch.setattr(core_lock, "_ManagedReadWriteLock", Managed42)

    assert openjiuwen_fs_rwlock_patch._install_openjiuwen_configure_hook_compat() is False
    assert not hasattr(
        Managed42.__dict__["_configure_and_begin"],
        "agent_gateway_filelock_4_3_hook",
    )


def test_managed_read_write_lock_roundtrip(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        _ManagedReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    lock = _ManagedReadWriteLock(tmp_path / "managed.db", is_singleton=False)
    lock.acquire_read()
    lock.release()
    lock.acquire_write()
    lock.release()
    lock.close()


@pytest.mark.asyncio
async def test_cancelled_reader_keeps_other_readers_hold(tmp_path: Path) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    lock = HybridAsyncReadWriteLock(tmp_path / "cancelled-reader.db", is_singleton=False)
    reader_ready = asyncio.Event()
    writer_entered = asyncio.Event()

    async def reader() -> None:
        async with lock.read(timeout=2):
            reader_ready.set()
            await asyncio.Event().wait()

    async def writer() -> None:
        async with lock.write(timeout=2):
            writer_entered.set()

    async with lock.read(timeout=2):
        task = asyncio.create_task(reader())
        await asyncio.wait_for(reader_ready.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pending_writer = asyncio.create_task(writer())
        await asyncio.sleep(0.02)
        assert not writer_entered.is_set()
    await asyncio.wait_for(pending_writer, 2)
    assert writer_entered.is_set()
    await lock.close()


@pytest.mark.asyncio
async def test_cancelled_acquire_does_not_release_shared_file_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    lock = HybridAsyncReadWriteLock(tmp_path / "cancelled-acquire.db", is_singleton=False)
    acquire_started = asyncio.Event()

    async def blocked_acquire(*args, **kwargs) -> None:
        acquire_started.set()
        await asyncio.Event().wait()

    async def release(*args, **kwargs) -> None:
        pytest.fail("Cancelling an acquire must not release the shared file lock")

    monkeypatch.setattr(lock.file_lock, "acquire_read", blocked_acquire)
    monkeypatch.setattr(lock.file_lock, "release", release)

    async def read() -> None:
        async with lock.read(timeout=2):
            pytest.fail("Cancelled acquire entered the lock")

    task = asyncio.create_task(read())
    await asyncio.wait_for(acquire_started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await lock.close()


@pytest.mark.asyncio
async def test_active_context_prevents_close_and_closed_lock_rejects_acquire(
    tmp_path: Path,
) -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    lock = HybridAsyncReadWriteLock(tmp_path / "active-close.db", is_singleton=False)
    async with lock.read(timeout=2):
        with pytest.raises(RuntimeError, match="active file lock"):
            await lock.close()
    async with lock.write(timeout=2):
        with pytest.raises(RuntimeError, match="active file lock"):
            await lock.close()
    await lock.close()
    await lock.close()
    with pytest.raises(RuntimeError, match="closed file lock"):
        async with lock.read(timeout=2):
            pytest.fail("Closed lock admitted a reader")


@pytest.mark.asyncio
async def test_file_contention_timeout_preserves_owner_and_allows_retry(
    tmp_path: Path,
) -> None:
    from filelock import Timeout
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    install_fs_rwlock_task_affinity_patch()
    path = tmp_path / "contended.db"
    owner = HybridAsyncReadWriteLock(path, is_singleton=False)
    contender = HybridAsyncReadWriteLock(path, is_singleton=False)
    async with owner.write(timeout=2):
        with pytest.raises(Timeout):
            async with contender.read(timeout=0.05):
                pytest.fail("Contending reader acquired a write-locked file")
        with pytest.raises(Timeout):
            async with contender.write(timeout=0.05):
                pytest.fail("Contending writer acquired a write-locked file")
    async with contender.write(timeout=2):
        pass
    await owner.close()
    await contender.close()


def test_reset_restores_all_public_contexts() -> None:
    from openjiuwen.core.sys_operation.local._async_read_write_lock import (
        HybridAsyncReadWriteLock,
    )

    original = (
        HybridAsyncReadWriteLock.read,
        HybridAsyncReadWriteLock.write,
        HybridAsyncReadWriteLock.close,
    )
    install_fs_rwlock_task_affinity_patch()
    reset_fs_rwlock_patch()
    assert (
        HybridAsyncReadWriteLock.read,
        HybridAsyncReadWriteLock.write,
        HybridAsyncReadWriteLock.close,
    ) == original


@pytest.mark.parametrize("missing", ["read", "write", "close", "file_lock"])
def test_incompatible_sdk_interface_is_skipped_without_partial_install(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    from openjiuwen.core.sys_operation.local import (
        _async_read_write_lock as core_lock,
    )

    class IncompatibleLock:
        file_lock = property(lambda self: None)

        def read(self):
            pass

        def write(self):
            pass

        async def close(self):
            pass

    delattr(IncompatibleLock, missing)
    originals = dict(vars(IncompatibleLock))
    monkeypatch.setattr(core_lock, "HybridAsyncReadWriteLock", IncompatibleLock)
    assert install_fs_rwlock_task_affinity_patch() is True
    assert dict(vars(IncompatibleLock)) == originals
    monkeypatch.undo()
    assert install_fs_rwlock_task_affinity_patch() is True
