# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway DB adapter reuses a ready connection and can recover after failure."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.enterprise.db.database import Database
from agent_gateway.storage_assembly.db_connection import GatewayDbConnection

pytestmark = pytest.mark.asyncio


async def test_concurrent_open_shares_handler_and_reopen_binds_current_database(monkeypatch):
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    entered = asyncio.Event()
    resume = asyncio.Event()
    first_handler, next_handler = object(), object()

    async def open_first(**kwargs):
        entered.set()
        await resume.wait()
        return first_handler

    first = SimpleNamespace(ensure_ready=AsyncMock(side_effect=open_first), close=AsyncMock())
    next_db = SimpleNamespace(ensure_ready=AsyncMock(return_value=next_handler), close=AsyncMock())
    current = Mock(side_effect=[first, next_db])
    monkeypatch.setattr(Database, "current", current)
    connection = GatewayDbConnection()
    opening = asyncio.create_task(connection.ensure_ready())
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(connection.ensure_ready())
    await asyncio.sleep(0)
    resume.set()

    assert await asyncio.gather(opening, second) == [first_handler, first_handler]
    first.ensure_ready.assert_awaited_once()
    await connection.close()
    await connection.close()
    first.close.assert_awaited_once()
    assert await connection.ensure_ready() is next_handler
    assert current.call_count == 2
    await connection.close()
    next_db.close.assert_awaited_once()


async def test_failed_open_does_not_publish_or_cache_a_handler(monkeypatch):
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    handler = object()
    db = SimpleNamespace(
        ensure_ready=AsyncMock(side_effect=[ConnectionError("temporary outage"), handler]),
        close=AsyncMock(),
    )
    monkeypatch.setattr(Database, "current", lambda: db)
    connection = GatewayDbConnection()

    with pytest.raises(ConnectionError, match="temporary outage"):
        await connection.ensure_ready()
    assert await connection.ensure_ready() is handler
    assert await connection.ensure_ready() is handler
    assert db.ensure_ready.await_count == 2
    await connection.close()
    db.close.assert_awaited_once()
