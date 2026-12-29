# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway DB adapter reuses a ready connection and can recover after failure."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.enterprise.db import database
from agent_gateway.enterprise.db.database import Database
from agent_gateway.storage.errors import StorageUnavailableError
from agent_gateway.storage_assembly.db_connection import GatewayDbConnection

pytestmark = pytest.mark.asyncio


async def test_concurrent_open_shares_handler_and_reopen_binds_current_database(monkeypatch):
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    entered = asyncio.Event()
    resume = asyncio.Event()
    first_handler, next_handler = object(), object()

    async def open_first(owner, **kwargs):
        entered.set()
        await resume.wait()
        return first_handler

    first = SimpleNamespace(acquire_storage=AsyncMock(side_effect=open_first), publish_storage=Mock(),
                            release_storage=AsyncMock())
    next_db = SimpleNamespace(acquire_storage=AsyncMock(return_value=next_handler), publish_storage=Mock(),
                              release_storage=AsyncMock())
    current = Mock(side_effect=[first, next_db])
    monkeypatch.setattr(Database, "current", current)
    connection = GatewayDbConnection()
    opening = asyncio.create_task(connection.ensure_ready())
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(connection.ensure_ready())
    await asyncio.sleep(0)
    resume.set()

    assert await asyncio.gather(opening, second) == [first_handler, first_handler]
    first.acquire_storage.assert_awaited_once()
    owner = first.acquire_storage.await_args.args[0]
    first.publish_storage.assert_called_once_with(owner)
    await connection.close()
    await connection.close()
    first.release_storage.assert_awaited_once_with(owner)
    assert await connection.ensure_ready() is next_handler
    assert current.call_count == 2
    await connection.close()
    next_db.release_storage.assert_awaited_once()
    assert next_db.release_storage.await_args.args[0] is not owner


async def test_failed_open_does_not_publish_or_cache_a_handler(monkeypatch):
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    handler = object()
    db = SimpleNamespace(
        acquire_storage=AsyncMock(side_effect=[ConnectionError("temporary outage"), handler]),
        publish_storage=Mock(), release_storage=AsyncMock(),
    )
    monkeypatch.setattr(Database, "current", lambda: db)
    connection = GatewayDbConnection()

    with pytest.raises(ConnectionError, match="temporary outage"):
        await connection.ensure_ready()
    assert await connection.ensure_ready() is handler
    assert await connection.ensure_ready() is handler
    assert db.acquire_storage.await_count == 2
    await connection.close()
    db.release_storage.assert_awaited_once()


@pytest.fixture
def controlled_database(monkeypatch):
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    db = Database(SimpleNamespace(gateway_db_type="sqlite", gateway_sqlite_path="unused.db"))
    handler = SimpleNamespace(init_database=AsyncMock(), connect=AsyncMock(), disconnect=AsyncMock())
    monkeypatch.setattr(Database, "_current", db)
    monkeypatch.setattr(db, "_create_sqlite_handler", lambda: handler)
    monkeypatch.setattr(database, "init_all_tables", AsyncMock())
    return db, handler


@pytest.mark.parametrize("external", [True, False])
async def test_only_last_user_disconnects_an_adapter_created_handler(controlled_database, external):
    db, handler = controlled_database
    if external:
        assert await db.ensure_ready() is handler
    first, second = GatewayDbConnection(), GatewayDbConnection()
    assert await first.ensure_ready() is await second.ensure_ready() is handler
    await first.close()
    handler.disconnect.assert_not_awaited()
    assert await db.ensure_ready() is handler
    with pytest.raises(StorageUnavailableError):
        await Database.release()
    assert Database.current() is db
    await second.close()
    if external:
        handler.disconnect.assert_not_awaited()
        assert db.handler is handler
        await db.close()
    handler.disconnect.assert_awaited_once()


async def test_unready_external_handler_is_not_acquired_or_destroyed(controlled_database):
    db, handler = controlled_database
    assert db.create_handler() is handler
    with pytest.raises(StorageUnavailableError):
        await GatewayDbConnection().ensure_ready()
    assert db.handler is handler
    handler.disconnect.assert_not_awaited()
    await db.close()


async def test_release_prevents_a_waiter_reopening_the_retired_singleton(controlled_database):
    db, handler = controlled_database
    await db.ensure_ready()
    disconnecting, finish = asyncio.Event(), asyncio.Event()

    async def disconnect():
        disconnecting.set()
        await finish.wait()

    handler.disconnect.side_effect = disconnect
    async with asyncio.timeout(5):
        release = asyncio.create_task(Database.release())
        await disconnecting.wait()
        with pytest.raises(StorageUnavailableError):
            _ = db.handler
        waiter = asyncio.create_task(db.ensure_ready())
        await asyncio.sleep(0)
        assert not waiter.done()
        finish.set()
        await release
        with pytest.raises(StorageUnavailableError):
            await waiter
    assert Database.current() is not db
    handler.disconnect.assert_awaited_once()


async def test_pending_validation_is_private_and_cancellation_drains_disconnect(
    controlled_database, monkeypatch,
):
    db, handler = controlled_database
    entered, disconnecting, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def validate(_handler):
        entered.set()
        await asyncio.Future()

    async def disconnect():
        disconnecting.set()
        await finish.wait()

    adapter = GatewayDbConnection()
    monkeypatch.setattr(adapter, "_validate_binding", validate)
    handler.disconnect.side_effect = disconnect
    async with asyncio.timeout(5):
        task = asyncio.create_task(adapter.ensure_ready())
        await entered.wait()
        for operation in (db.ensure_ready, db.close, GatewayDbConnection().ensure_ready):
            with pytest.raises(StorageUnavailableError):
                await operation()
        with pytest.raises(StorageUnavailableError):
            db.create_handler()
        with pytest.raises(StorageUnavailableError):
            _ = db.handler
        task.cancel("validation")
        await disconnecting.wait()
        task.cancel("again")
        await asyncio.sleep(0)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError, match="validation"):
            await task
    assert not db.tables_registered
    await adapter.close()
    handler.disconnect.assert_awaited_once()
