# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise WebPortManager teardown without relying on TCP timing."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen as proxy


def _session():
    return SimpleNamespace(closed=False, close=AsyncMock())


def _manager():
    channel = SimpleNamespace(web_proxy_session=_session(), web_proxy_http_session=_session())
    channel.web_port_manager = proxy.WebPortManager(channel)
    return channel, channel.web_port_manager


async def _bind(monkeypatch, manager, *stops):
    async def start(channel, agent_type, port, host):
        listener = SimpleNamespace(stop=stops[port - 9000], bound_addresses=())
        return proxy._PortBinding(agent_type, port, listener)

    monkeypatch.setattr(proxy, "_start_listener", start)
    await manager.reconcile({f"agent-{i}": 9000 + i for i in range(len(stops))})


@pytest.mark.parametrize("shutdown, cancellations", [(False, 2), (True, 1), (True, 2)])
async def test_cancel_after_detach_waits_for_all_listeners(monkeypatch, shutdown, cancellations):
    channel, manager = _manager()
    ws, http = channel.web_proxy_session, channel.web_proxy_http_session
    release = asyncio.Event()
    entered = [asyncio.Event(), asyncio.Event()]
    stopped = []

    async def stop(i):
        entered[i].set()
        await release.wait()
        stopped.append(i)

    await _bind(monkeypatch, manager, lambda: stop(0), lambda: stop(1))
    task = asyncio.create_task(manager.close_all() if shutdown else manager.reconcile({"new": 9000}))
    try:
        async with asyncio.timeout(2):
            await asyncio.gather(*(event.wait() for event in entered))
        assert manager.port_for("agent-0") is manager.port_for("agent-1") is None
        for _ in range(cancellations):
            task.cancel()
            await asyncio.sleep(0)
        ws.close.assert_not_awaited()
        http.close.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert sorted(stopped) == [0, 1]
    assert manager.port_for("new") is None
    assert ws.close.await_count == http.close.await_count == int(shutdown)
    if shutdown:
        assert channel.web_proxy_session is channel.web_proxy_http_session is None


@pytest.mark.parametrize("cancel", [False, True])
async def test_close_reports_listener_error_only_after_sibling_and_sessions(monkeypatch, cancel):
    channel, manager = _manager()
    ws, http = channel.web_proxy_session, channel.web_proxy_http_session
    failed, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    error = OSError("listener")

    async def fail():
        failed.set()
        raise error

    async def slow():
        await release.wait()
        finished.set()

    await _bind(monkeypatch, manager, fail, slow)
    task = asyncio.create_task(manager.close_all())
    try:
        await asyncio.wait_for(failed.wait(), 2)
        if cancel:
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        ws.close.assert_not_awaited()
        http.close.assert_not_awaited()
        release.set()
        with pytest.raises(asyncio.CancelledError if cancel else OSError) as caught:
            await task
        if not cancel:
            assert caught.value is error
        assert finished.is_set()
        ws.close.assert_awaited_once()
        http.close.assert_awaited_once()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.wait_for(finished.wait(), 2)


async def test_reconcile_waits_for_old_address_before_reuse(monkeypatch):
    _, manager = _manager()
    started, release = asyncio.Event(), asyncio.Event()
    order = []

    async def slow():
        started.set()
        await release.wait()
        order.append("released")

    await _bind(monkeypatch, manager, slow)
    start = proxy._start_listener

    async def restart(*args):
        order.append("rebound")
        return await start(*args)

    monkeypatch.setattr(proxy, "_start_listener", restart)
    removal = asyncio.create_task(manager.reconcile({}))
    await asyncio.wait_for(started.wait(), 2)
    replacement = asyncio.create_task(manager.reconcile({"other": 9000}))
    try:
        await asyncio.sleep(0)
    finally:
        release.set()
        await asyncio.gather(removal, replacement)
    assert manager.port_for("other") == 9000
    assert order == ["released", "rebound"]


async def test_session_failure_still_closes_other_session_and_can_retry():
    channel, manager = _manager()
    ws, http = channel.web_proxy_session, channel.web_proxy_http_session
    ws.close.side_effect = [OSError("ws session"), None]
    with pytest.raises(OSError, match="ws session"):
        await manager.close_all()
    http.close.assert_awaited_once()
    assert channel.web_proxy_http_session is None
    assert channel.web_proxy_session is ws
    await manager.close_all()
    assert ws.close.await_count == 2
    assert channel.web_proxy_session is None
    http.close.assert_awaited_once()


async def test_concurrent_close_does_not_cancel_or_repeat_session_cleanup():
    channel, manager = _manager()
    started, release = asyncio.Event(), asyncio.Event()
    ws, http = channel.web_proxy_session, channel.web_proxy_http_session

    async def slow():
        started.set()
        await release.wait()

    ws.close.side_effect = slow
    first = asyncio.create_task(manager.close_all())
    await asyncio.wait_for(started.wait(), 2)
    second = asyncio.create_task(manager.close_all())
    try:
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.sleep(0)
        assert not first.done() and not second.done()
    finally:
        release.set()
        await asyncio.gather(first, second, return_exceptions=True)
    assert first.cancelled()
    second.result()
    ws.close.assert_awaited_once()
    http.close.assert_awaited_once()


async def test_old_close_does_not_clear_replacement_session():
    channel, manager = _manager()
    replacement = _session()

    async def replace():
        channel.web_proxy_session = replacement

    channel.web_proxy_session.close.side_effect = replace
    await manager.close_all()
    assert channel.web_proxy_session is replacement
    channel.web_port_manager = proxy.WebPortManager(channel)
    await manager.close_all()
    replacement.close.assert_not_awaited()


async def test_cancelling_while_joining_keeper_is_not_its_expected_cancellation():
    channel, manager = _manager()
    ws, http = channel.web_proxy_session, channel.web_proxy_http_session
    started, stopping, release, stopped = (asyncio.Event() for _ in range(4))

    async def keeper():
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopping.set()
            await release.wait()
            stopped.set()

    manager._keeper = asyncio.create_task(keeper())
    await started.wait()
    task = asyncio.create_task(manager.close_all())
    try:
        await asyncio.wait_for(stopping.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert stopped.is_set()
    ws.close.assert_awaited_once()
    http.close.assert_awaited_once()
