# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.southbound.data import managed_websocket
from agent_gateway.southbound.data.managed_websocket import ManagedWebSocketPool


async def test_connection_pool_coalesces_waiters_and_releases_retired_instance():
    pool = ManagedWebSocketPool()
    started, finish = asyncio.Event(), asyncio.Event()
    socket = Mock(disconnect=AsyncMock())
    validate = AsyncMock()

    async def connect(check):
        started.set()
        await finish.wait()
        await check()
        return socket

    async def get():
        return await pool.get('instance', validate=validate, connect=connect,
                              retired_error=lambda: RuntimeError('retired'), on_failure=Mock())

    leader = asyncio.create_task(get())
    await started.wait()
    follower = asyncio.create_task(get())
    await asyncio.sleep(0)
    follower.cancel()
    with pytest.raises(asyncio.CancelledError):
        await follower
    finish.set()
    assert await leader is socket
    assert await get() is socket
    await pool.close('instance')
    socket.disconnect.assert_awaited_once()
    assert not pool.clients and not pool.connecting


async def test_retired_instance_cannot_publish_connection():
    pool = ManagedWebSocketPool()
    started, finish = asyncio.Event(), asyncio.Event()
    socket = Mock(disconnect=AsyncMock())
    on_failure = Mock()

    async def connect(check):
        started.set()
        await finish.wait()
        return socket

    leader = asyncio.create_task(pool.get(
        'instance', validate=AsyncMock(), connect=connect,
        retired_error=lambda: RuntimeError('retired'), on_failure=on_failure,
    ))
    await started.wait()
    await pool.close('instance')
    finish.set()
    with pytest.raises(RuntimeError, match='retired'):
        await leader
    socket.disconnect.assert_awaited_once()
    on_failure.assert_called_once()
    assert not pool.clients and not pool.connecting


async def test_replacement_during_async_validation_prevents_stale_dial():
    pool = ManagedWebSocketPool()
    checking, release = asyncio.Event(), asyncio.Event()
    dial = AsyncMock(return_value=Mock(disconnect=AsyncMock()))
    replacement = Mock(disconnect=AsyncMock())

    async def validate():
        if pool.is_connecting("instance"):
            checking.set()
            await release.wait()

    async def connect(check):
        await check()
        return await dial()

    old = asyncio.create_task(pool.get(
        "instance", validate=validate, connect=connect,
        retired_error=lambda: RuntimeError("retired"), on_failure=Mock(),
    ))
    try:
        await asyncio.wait_for(checking.wait(), 3)
        await pool.close("instance")
        assert await pool.get(
            "instance", validate=AsyncMock(), connect=AsyncMock(return_value=replacement),
            retired_error=lambda: RuntimeError("retired"), on_failure=Mock(),
        ) is replacement
        release.set()
        with pytest.raises(RuntimeError, match="retired"):
            await asyncio.wait_for(old, 3)
        dial.assert_not_awaited()
        assert pool.clients["instance"] is replacement
        replacement.disconnect.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        await pool.close_all()


@pytest.mark.parametrize('close_all', [False, True])
async def test_late_connection_cannot_retire_replacement_or_its_trace(monkeypatch, close_all):
    pool = ManagedWebSocketPool()
    old_owner, new_owner = object(), object()
    old_socket, new_socket = Mock(disconnect=AsyncMock()), Mock(disconnect=AsyncMock())
    old_started, new_started = asyncio.Event(), asyncio.Event()
    release_old, release_new = asyncio.Event(), asyncio.Event()
    waiting = asyncio.Event()
    links_seen = []

    @contextmanager
    def trace(name, **kwargs):
        if name == 'gw.agent.ws.wait':
            links_seen.append(kwargs['links'])
            waiting.set()
        yield None

    monkeypatch.setattr(managed_websocket, 'trace_operation', trace)
    monkeypatch.setattr(managed_websocket, 'current_request_trace', Mock(side_effect=[old_owner, new_owner]))

    async def get(started, release, socket):
        async def connect(check):
            started.set()
            await release.wait()
            return socket

        return await pool.get('instance', validate=AsyncMock(), connect=connect,
                              retired_error=lambda: RuntimeError('retired'), on_failure=Mock())

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        async def retired_leader():
            with pytest.raises(RuntimeError, match='retired'):
                await get(old_started, release_old, old_socket)

        old = tasks.create_task(retired_leader())
        await old_started.wait()
        waiter = tasks.create_task(get(old_started, release_old, old_socket))
        await waiting.wait()
        if close_all:
            await pool.close_all()
        else:
            await pool.close('instance')
        with pytest.raises(asyncio.CancelledError):
            await waiter

        waiting.clear()
        new = tasks.create_task(get(new_started, release_new, new_socket))
        await new_started.wait()
        release_old.set()
        await old
        old_socket.disconnect.assert_awaited_once()
        assert pool.is_connecting('instance')
        follower = tasks.create_task(get(new_started, release_new, new_socket))
        await waiting.wait()
        release_new.set()
        assert await new is new_socket
        assert await follower is new_socket

    assert links_seen == [[old_owner], [new_owner]]
    assert not pool.is_connecting('instance')
    await pool.close_all()
    new_socket.disconnect.assert_awaited_once()
