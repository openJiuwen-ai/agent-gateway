# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A team-store connection belongs to the startup attempt until it is ready."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.enterprise.db import team_store_actor as store


@pytest.fixture
def workers(monkeypatch):
    monkeypatch.setattr(store, "use_shared_team_store", lambda: True)
    monkeypatch.setattr(store, "_actor", None)
    attempts = []
    original = store.TeamStoreActor._run_loop

    def run(actor, loop):
        attempts.append((threading.current_thread(), loop))
        original(actor, loop)

    monkeypatch.setattr(store.TeamStoreActor, "_run_loop", run)
    yield attempts
    for thread, loop in attempts:
        if thread.is_alive() and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        assert not thread.is_alive()
        if not loop.is_closed():
            loop.close()


def _assert_retired(attempt):
    thread, loop = attempt
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert loop.is_closed()


def test_thread_start_failure_closes_the_unused_loop(monkeypatch, workers):
    loop = asyncio.new_event_loop()
    monkeypatch.setattr(asyncio, "new_event_loop", lambda: loop)

    def fail(thread):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(threading.Thread, "start", fail)
    with pytest.raises(RuntimeError, match="thread unavailable"):
        store.get_team_store_actor()
    assert store._actor is None
    assert not workers
    assert loop.is_closed()


def test_failed_factory_retries_retire_every_worker(monkeypatch, workers):
    error = OSError("database unavailable")

    async def fail(self):
        raise error

    monkeypatch.setattr(store.TeamStoreActor, "_init", fail)
    for _ in range(3):
        with pytest.raises(OSError) as failure:
            store.get_team_store_actor()
        assert failure.value is error
        assert store._actor is None
    assert len(workers) == 3
    for attempt in workers:
        _assert_retired(attempt)


@pytest.fixture
def database(monkeypatch):
    pytest.importorskip("openjiuwen_runtime.foundation.db")
    from agent_gateway.enterprise.db import settings

    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace(
        gateway_db_host="example", gateway_db_port=1234, gateway_db_name="teams",
        gateway_pg_schema="public", gateway_db_user="test", gateway_db_password="",
    ))
    handler = SimpleNamespace(
        init_database=AsyncMock(), connect=AsyncMock(), init_table=AsyncMock(),
        disconnect=AsyncMock(), engine=SimpleNamespace(dispose=AsyncMock()),
    )

    def install(kind):
        monkeypatch.setattr(store, "team_store_db_type", lambda: kind)
        target = "mysql_handler.MySQLHandler" if kind == "mysql" else "postgresql_handler.PostgreSQLHandler"
        monkeypatch.setattr(f"openjiuwen_runtime.foundation.db.{target}", lambda **kwargs: handler)
        return handler

    return install


@pytest.mark.parametrize("kind", ["mysql", "postgres"])
def test_table_failure_rolls_back_handler_on_its_loop(workers, database, kind):
    handler = database(kind)
    error = OSError("table creation failed")
    closed = []

    async def disconnect():
        closed.append(asyncio.get_running_loop())
        if kind == "postgres":
            raise OSError("disconnect failed")

    handler.init_table.side_effect = error
    handler.disconnect.side_effect = disconnect

    with pytest.raises(OSError) as failure:
        store.get_team_store_actor()

    assert failure.value is error
    handler.connect.assert_awaited_once()
    assert closed == [workers[0][1]]
    assert handler.engine.dispose.await_count == int(kind == "postgres")
    _assert_retired(workers[0])


def _timeout_when(monkeypatch, started):
    submit = asyncio.run_coroutine_threadsafe

    def submit_and_wait(coro, loop):
        future = submit(coro, loop)
        assert started.wait(timeout=2)
        return future

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", submit_and_wait)
    monkeypatch.setattr(store, "_START_TIMEOUT_SEC", 0)


def test_timeout_during_connect_releases_the_candidate(monkeypatch, workers, database):
    handler = database("postgres")
    connecting = threading.Event()

    async def connect():
        connecting.set()
        await asyncio.Event().wait()

    handler.connect.side_effect = connect
    _timeout_when(monkeypatch, connecting)
    with pytest.raises(TimeoutError):
        store.get_team_store_actor()
    _assert_retired(workers[0])
    assert store._actor is None
    handler.disconnect.assert_awaited_once()
    handler.init_table.assert_not_awaited()


def test_timeout_does_not_interrupt_a_disconnect_in_progress(monkeypatch, workers, database):
    handler = database("mysql")
    handler.init_table.side_effect = OSError("table creation failed")
    closing = threading.Event()
    finish = asyncio.Event()
    released = threading.Event()

    async def disconnect():
        closing.set()
        await finish.wait()
        released.set()

    handler.disconnect.side_effect = disconnect
    _timeout_when(monkeypatch, closing)
    with pytest.raises(TimeoutError):
        store.get_team_store_actor()
    workers[0][1].call_soon_threadsafe(finish.set)
    _assert_retired(workers[0])
    assert released.is_set()
    handler.disconnect.assert_awaited_once()


def test_reconnect_keeps_using_the_published_worker(monkeypatch, workers):
    first = SimpleNamespace(disconnect=AsyncMock())
    second = SimpleNamespace(disconnect=AsyncMock())
    initialize = AsyncMock(side_effect=[(first, 15.0), (second, 25.0)])
    monkeypatch.setattr(store.TeamStoreActor, "_init", initialize)
    actor = store.get_team_store_actor()
    assert actor.handler is first
    assert store.get_team_store_actor() is actor
    actor._reconnect()
    assert len(workers) == 1
    first.disconnect.assert_awaited_once()
    assert actor.handler is second
    assert actor._call_timeout == 25.0


def test_late_success_cannot_replace_a_retried_connection(monkeypatch, workers):
    cancelled = threading.Event()
    finish = asyncio.Event()
    late = SimpleNamespace(disconnect=AsyncMock())
    current = SimpleNamespace(disconnect=AsyncMock())
    actor = store.TeamStoreActor()

    async def delayed():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            await finish.wait()
            return late, 99.0

    monkeypatch.setattr(actor, "_init", delayed)
    with monkeypatch.context() as patch:
        patch.setattr(store, "_START_TIMEOUT_SEC", 0)
        with pytest.raises(TimeoutError):
            actor.start()
    assert cancelled.wait(timeout=2)
    try:
        assert not actor._ready
        monkeypatch.setattr(actor, "_init", AsyncMock(return_value=(current, 42.0)))
        actor.start()
        actor.start()
    finally:
        workers[0][1].call_soon_threadsafe(finish.set)
    _assert_retired(workers[0])
    assert len(workers) == 2
    late.disconnect.assert_awaited_once()
    current.disconnect.assert_not_awaited()
    assert actor.handler is current
    assert actor._call_timeout == 42.0

    async def identify():
        return threading.current_thread(), asyncio.get_running_loop()

    assert actor.call(identify) == workers[1]
