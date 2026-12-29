# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Database storage behavior with SQLite and dialect-specific codec checks."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen_runtime.foundation.db import sqlalchemy_handler
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from openjiuwen_runtime.foundation.db.table_def import ColumnDefinition, TableDefinition
from sqlalchemy import Boolean, Column, DateTime, MetaData, Table
from sqlalchemy.orm import DeclarativeBase

from agent_gateway.storage import DbLayout, DbPersistentBackend, StoreLayout, StoreRegistry
from agent_gateway.storage.revision import RevisionConflictError


def db_store(handler, table):
    registry = StoreRegistry()
    registry.register("records", StoreLayout(db=DbLayout(table=table)))
    connection = SimpleNamespace(ensure_ready=AsyncMock(return_value=handler))
    return DbPersistentBackend(connection, registry)


@pytest.fixture
async def revision_store(tmp_path, monkeypatch):
    class TestBase(DeclarativeBase):
        pass

    monkeypatch.setattr(sqlalchemy_handler, "Base", TestBase)
    handler = SQLiteHandler(str(tmp_path / "storage.db"))
    await handler.init_database()
    await handler.connect()
    try:
        await handler.init_table(TableDefinition(
            table_name="logging_config",
            columns=[
                ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
                ColumnDefinition("level", "string", length=16, nullable=False),
                ColumnDefinition("revision", "integer", nullable=False, default=1),
            ],
        ))
        yield db_store(handler, "logging_config")
    finally:
        await handler.disconnect()
        TestBase.registry.dispose()


async def test_stale_writer_can_retry_with_fresh_revision(revision_store):
    store = revision_store
    created = await store.create("records", {"level": "INFO"})
    key = {"id": created["id"]}
    first = await store.get("records", key)
    second = await store.get("records", key)

    winner = await store.update("records", key, {"level": "DEBUG", "revision": first["revision"]})
    with pytest.raises(RevisionConflictError):
        await store.update("records", key, {"level": "WARNING", "revision": second["revision"]})

    fresh = await store.get("records", key)
    assert fresh == winner == {**key, "level": "DEBUG", "revision": 2}
    retried = await store.update("records", key, {"level": "WARNING", "revision": fresh["revision"]})
    assert await store.get("records", key) == retried == {**key, "level": "WARNING", "revision": 3}


async def test_revision_update_after_delete_does_not_recreate_row(revision_store):
    store = revision_store
    record = await store.create("records", {"level": "INFO"})
    key = {"id": record["id"]}
    assert await store.delete("records", key) is True
    assert await store.update("records", key, {"level": "DEBUG", "revision": record["revision"]}) is None
    assert await store.get("records", key) is None


async def test_delete_requires_the_expected_complete_snapshot(revision_store):
    store = revision_store
    created = await store.create("records", {"level": "INFO"})
    key = {"id": created["id"]}
    stale = await store.get("records", key)
    current = await store.update(
        "records",
        key,
        {"level": "DEBUG", "revision": stale["revision"]},
    )

    assert await store.delete("records", key, expected=stale) is False
    assert await store.get("records", key) == current
    assert await store.delete("records", key, expected=current) is True


@pytest.mark.parametrize("dialect, expected_flag, tz", [
    ("mysql", 0, None),
    ("postgresql", False, timezone.utc),
])
async def test_db_encodes_dialect_write_and_read_values(dialect, expected_flag, tz):
    table = Table("event", MetaData(), Column("enabled", Boolean), Column("started_at", DateTime))
    from_db = {"enabled": "false", "started_at": datetime(2026, 1, 2, 4, 30, tzinfo=tz)}
    handler = SimpleNamespace(
        get_table=lambda _: table,
        get_engine=lambda: SimpleNamespace(dialect=SimpleNamespace(name=dialect)),
        create=AsyncMock(return_value=from_db),
    )
    store = db_store(handler, "event")
    supplied = {"enabled": "false", "started_at": "2026-01-02T12:30:00+08:00"}
    returned = await store.create("records", supplied)
    table_name, payload = handler.create.await_args.args

    assert table_name == "event"
    assert type(payload["enabled"]) is type(expected_flag)
    assert payload["enabled"] == expected_flag
    assert payload["started_at"] == datetime(2026, 1, 2, 4, 30, tzinfo=tz)
    assert type(returned["enabled"]) is type(expected_flag)
    assert returned == {"enabled": expected_flag, "started_at": "2026-01-02 04:30:00"}
    assert supplied == {"enabled": "false", "started_at": "2026-01-02T12:30:00+08:00"}


async def test_invalid_datetime_is_rejected_before_db_write():
    table = Table("event", MetaData(), Column("started_at", DateTime))
    handler = SimpleNamespace(
        get_table=lambda _: table,
        get_engine=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        create=AsyncMock(),
    )
    with pytest.raises(ValueError):
        await db_store(handler, "event").create("records", {"started_at": "invalid"})
    handler.create.assert_not_awaited()


async def test_list_converts_each_row_with_the_current_query_metadata():
    table = Table("event", MetaData(), Column("enabled", Boolean), Column("started_at", DateTime))
    rows = [{"enabled": "false", "started_at": "2026-01-02T12:30:00+08:00"}, {"enabled": "yes"}]
    engine = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
    handler = SimpleNamespace(
        get_table=Mock(return_value=table),
        get_engine=Mock(return_value=engine),
        list_records=AsyncMock(side_effect=[[], rows, rows, [{"started_at": "invalid"}]]),
    )
    store = db_store(handler, "event")

    assert await store.list("records") == []
    handler.get_table.assert_not_called()
    mysql = await store.list("records")
    assert handler.get_table.call_count == 2  # One lookup per column type, not per row.
    handler.get_engine.assert_called_once_with()
    assert mysql == [{"enabled": 0, "started_at": "2026-01-02 04:30:00"}, {"enabled": 1}]
    assert all(type(row["enabled"]) is int for row in mysql)
    engine.dialect.name = "postgresql"
    pg = await store.list("records")
    assert pg[0]["enabled"] is False and pg[1]["enabled"] is True
    assert pg[0]["started_at"] == "2026-01-02 04:30:00"
    assert rows == [{"enabled": "false", "started_at": "2026-01-02T12:30:00+08:00"}, {"enabled": "yes"}]
    with pytest.raises(ValueError):
        await store.list("records")
