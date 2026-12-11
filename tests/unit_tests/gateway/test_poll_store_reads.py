# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise poll reads across storage wiring, initialization and recovery."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.config_poll import db
from agent_gateway.storage import access


@pytest.fixture
def wired(monkeypatch):
    store = SimpleNamespace(ensure_ready=AsyncMock(), list=AsyncMock())
    monkeypatch.setattr(access, "get_persistent_store", lambda: store)
    monkeypatch.setattr(db, "_skipped_uninitialized", set())
    monkeypatch.setattr(db, "_warned_no_store", False)
    return store


async def test_disconnected_store_is_not_an_empty_table(wired, monkeypatch):
    with monkeypatch.context() as offline:
        offline.setattr(access, "get_persistent_store", lambda: None)
        with pytest.raises(db.ConfigPollReadError):
            await db.list_table_records("channel_config")

    wired.list.return_value = []
    assert await db.list_table_records("channel_config") == []
    wired.list.assert_awaited_once_with("channel_config")


async def test_readiness_failure_prevents_read_then_recovers(wired):
    wired.ensure_ready.side_effect = [RuntimeError("unavailable"), None]
    wired.list.return_value = [{"channel_id": "support", "revision": 2}]
    with pytest.raises(RuntimeError, match="unavailable"):
        await db.list_table_records("channel_config")
    wired.list.assert_not_awaited()
    assert await db.list_table_records("channel_config") == [{"channel_id": "support", "revision": 2}]


async def test_uninitialized_table_can_rejoin_after_another_table_succeeds(wired):
    missing = ValueError("Table channel_config not initialized")
    wired.list.side_effect = [missing, [{"id": 1}], [{"channel_id": "support"}]]
    with pytest.raises(db.ConfigPollReadError) as failure:
        await db.list_table_records("channel_config")
    assert failure.value.__cause__ is missing
    assert await db.list_table_records("logging_config") == [{"id": 1}]
    assert await db.list_table_records("channel_config") == [{"channel_id": "support"}]


async def test_unknown_table_never_triggers_storage_initialization(wired):
    with pytest.raises(db.ConfigPollReadError, match="unsupported"):
        await db.list_table_records("user_preference")
    wired.ensure_ready.assert_not_awaited()
    wired.list.assert_not_awaited()
