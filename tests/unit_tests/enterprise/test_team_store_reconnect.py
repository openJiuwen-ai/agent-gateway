# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Concurrent abandoned calls may replace their original connection only once."""

import asyncio
import logging
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.enterprise.db import team_store_actor as store


@pytest.fixture
def database(monkeypatch):
    from agent_gateway.enterprise.db import settings

    monkeypatch.setattr(store, "team_store_db_type", lambda: "mysql")
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace(
        gateway_db_host="example", gateway_db_port=1234, gateway_db_name="teams",
        gateway_db_user="test", gateway_db_password="",
    ))
    factory = Mock()
    monkeypatch.setattr("openjiuwen_runtime.foundation.db.mysql_handler.MySQLHandler", factory)
    return factory


@pytest.mark.parametrize("scenario", ["overlap", "late", "failure"])
async def test_abandoned_queries_share_their_connection_replacement(monkeypatch, scenario, database, caplog):
    # Keep log capture independent of the application's handler configuration.
    logger = logging.Logger(store.__name__)
    logger.addHandler(caplog.handler)
    monkeypatch.setattr(store, "logger", logger)
    actor = store.TeamStoreActor()
    actor._loop = asyncio.get_running_loop()
    actor._thread = threading.current_thread()
    actor._ready = True
    actor._call_timeout = 0
    monkeypatch.setattr(store, "_CANCEL_GRACE_SEC", 0)

    started = threading.Event()
    replaced = threading.Event()
    both_reconnecting = asyncio.Event()
    allow_disconnect = asyncio.Event()
    release_queries = asyncio.Event()
    queries = []
    reconnects = []
    connections = []

    async def disconnect():
        if scenario != "late":
            await allow_disconnect.wait()

    first = SimpleNamespace(disconnect=AsyncMock(side_effect=disconnect))
    actor._handler = first

    def new_handler(**kwargs):
        handler = SimpleNamespace(
            init_database=AsyncMock(), connect=AsyncMock(),
            init_table=AsyncMock(), disconnect=AsyncMock(),
        )
        if scenario == "failure":
            handler.connect.side_effect = OSError("database unavailable")
        connections.append(handler)
        return handler

    database.side_effect = new_handler

    async def query():
        queries.append(asyncio.current_task())
        assert actor.handler is first
        if len(queries) == 2:
            started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release_queries.wait()

    # Both queries start on the same connection before either wait expires.
    # In the late case, hold one caller until the replacement has been published.
    caller = threading.local()
    deadlines = threading.Barrier(2, timeout=2)
    abandon = actor._abandon_timed_out_call

    def after_deadline(*args):
        deadlines.wait()
        if scenario == "late" and caller.delay:
            assert replaced.wait(timeout=2)
        abandon(*args)

    monkeypatch.setattr(actor, "_abandon_timed_out_call", after_deadline)

    def submit(coro, loop):
        if not started.is_set():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            assert started.wait(timeout=2)
            return future

        async def track_reconnect():
            reconnects.append(asyncio.current_task())
            if len(reconnects) == 2:
                both_reconnecting.set()
            await coro
            replaced.set()

        return asyncio.run_coroutine_threadsafe(track_reconnect(), loop)

    monkeypatch.setattr(store, "asyncio", SimpleNamespace(
        run_coroutine_threadsafe=submit, current_task=asyncio.current_task,
        create_task=asyncio.create_task,
        CancelledError=asyncio.CancelledError, shield=asyncio.shield,
    ))

    def run(delay):
        caller.delay = delay
        with pytest.raises(TimeoutError, match="TeamStoreActor.call timed out"):
            actor.call(query)

    calls = [asyncio.create_task(asyncio.to_thread(run, delay)) for delay in (False, True)]
    try:
        await asyncio.wait_for(both_reconnecting.wait(), timeout=3)
        if scenario != "late":
            database.assert_not_called()
            assert not any(task.done() for task in reconnects)
    finally:
        allow_disconnect.set()
        try:
            await asyncio.gather(*calls)
        finally:
            release_queries.set()
            await asyncio.gather(*queries)

    first.disconnect.assert_awaited_once()
    database.assert_called_once()
    assert actor._reconnecting is None
    if scenario == "failure":
        connections[0].disconnect.assert_awaited_once()
        # Source masking can render the traceback and clear exc_info before any handler runs.
        assert len(reconnects) == 2
        assert all(task.exception() is connections[0].connect.side_effect for task in reconnects)
        assert any(
            record.levelno == logging.ERROR and "OSError: database unavailable" in logging.Formatter().format(record)
            for record in caplog.records if record.name == store.__name__
        )
        with pytest.raises(RuntimeError, match="not connected"):
            _ = actor.handler
        return

    assert actor.handler is connections[0]
    actor.handler.connect.assert_awaited_once()
    actor.handler.disconnect.assert_not_awaited()
    assert len(connections) == 1

    monkeypatch.setattr(store, "asyncio", asyncio)
    actor._call_timeout = 2

    async def identify():
        return actor.handler

    assert await asyncio.to_thread(actor.call, identify) is connections[0]
    database.assert_called_once()
    await asyncio.to_thread(actor._reconnect, connections[0])
    connections[0].disconnect.assert_awaited_once()
    assert actor.handler is connections[1]
    assert not [record for record in caplog.records if record.name == store.__name__ and record.levelname == "ERROR"]


async def test_cancelling_a_joiner_does_not_cancel_the_replacement(monkeypatch):
    actor = store.TeamStoreActor()
    original = object()
    actor._handler = original
    replacing = asyncio.Event()
    joining = asyncio.Event()
    finish = asyncio.Event()
    replacement = object()

    async def replace():
        actor._handler = None
        replacing.set()
        await finish.wait()
        actor._handler = replacement

    async def join():
        joining.set()
        await actor._replace_if_current(original)

    monkeypatch.setattr(actor, "_replace_handler", replace)
    owner = asyncio.create_task(actor._replace_if_current(original))
    try:
        await asyncio.wait_for(replacing.wait(), timeout=2)
        waiter = asyncio.create_task(join())
        await asyncio.wait_for(joining.wait(), timeout=2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not owner.done()
    finally:
        finish.set()
        await asyncio.wait_for(owner, timeout=2)
    assert actor.handler is replacement
    assert actor._reconnecting is None
