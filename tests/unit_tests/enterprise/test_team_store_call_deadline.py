# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Distinguish a completed database error from a team-store wait deadline."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.enterprise.db import team_store_actor as store
from agent_gateway.enterprise.team import route_binding_shared as routes


@pytest.fixture
async def actor(monkeypatch):
    # Use the test loop as the store thread; sync consumers run in a worker.
    actor = store.TeamStoreActor()
    actor._loop = asyncio.get_running_loop()
    actor._thread = threading.current_thread()
    actor._handler = SimpleNamespace(disconnect=AsyncMock())
    actor._ready = True

    async def replace():
        await actor.handler.disconnect()
        actor._handler = SimpleNamespace(disconnect=AsyncMock())

    monkeypatch.setattr(actor, "_replace_handler", replace)
    monkeypatch.setattr(store, "_actor", actor)
    return actor


async def test_route_query_timeout_keeps_connection_and_original_error(actor, monkeypatch):
    original = actor.handler
    error = TimeoutError("database command deadline")
    fetch = AsyncMock(side_effect=[error, None])
    monkeypatch.setattr(routes, "fetch_one", fetch)
    bindings = routes.SharedTeamRouteBindingStore()

    with pytest.raises(TimeoutError) as raised:
        await asyncio.to_thread(bindings.get_by_session, "session")
    assert raised.value.args == error.args
    original.disconnect.assert_not_awaited()
    assert fetch.await_count == 1
    assert await asyncio.to_thread(bindings.get_by_session, "session") is None
    assert fetch.await_count == 2
    assert all(call.args[0] is original for call in fetch.await_args_list)


async def test_completed_calls_preserve_outcomes(actor):
    handler = actor.handler
    error = ValueError("bad row")
    call = AsyncMock(side_effect=[handler, error, asyncio.CancelledError()])
    assert await asyncio.to_thread(actor.call, call) is handler
    with pytest.raises(ValueError) as raised:
        await asyncio.to_thread(actor.call, call)
    assert raised.value is error
    with pytest.raises(asyncio.CancelledError):
        await asyncio.to_thread(actor.call, call)
    handler.disconnect.assert_not_awaited()


@pytest.mark.parametrize("exit_mode", ["cancel", "timeout", "return", "blocked"])
async def test_call_deadline_only_reconnects_if_cancellation_stalls(actor, monkeypatch, exit_mode):
    started = threading.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    original = actor.handler

    def submit(coro, loop):
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        assert started.wait(timeout=2)
        return future

    # Start the operation before the zero-duration wait, without a real deadline race.
    monkeypatch.setattr(store, "asyncio", SimpleNamespace(
        run_coroutine_threadsafe=submit, current_task=asyncio.current_task,
        CancelledError=asyncio.CancelledError,
    ))
    actor._call_timeout = 0
    if exit_mode == "blocked":
        monkeypatch.setattr(store, "_CANCEL_GRACE_SEC", 0)

    async def query():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if exit_mode == "cancel":
                raise
            if exit_mode == "timeout":
                raise TimeoutError("driver ended while cancelling")
            if exit_mode == "blocked":
                await release.wait()
            return "late"
        finally:
            finished.set()

    try:
        with pytest.raises(TimeoutError, match="TeamStoreActor.call timed out"):
            await asyncio.to_thread(actor.call, query)
        assert original.disconnect.await_count == int(exit_mode == "blocked")
        assert (actor.handler is original) == (exit_mode != "blocked")
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=2)

    actor._call_timeout = 2
    assert await asyncio.to_thread(actor.call, AsyncMock(return_value="ok")) == "ok"
