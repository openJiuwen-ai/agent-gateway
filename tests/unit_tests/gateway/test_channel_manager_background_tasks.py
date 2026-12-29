from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager import channel_manager as channel_manager_module
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.routing.keys import ChannelKey


class _BlockingMessageHandler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.calls = 0

    @staticmethod
    def resolve_app_id(_msg) -> str:
        return "default"

    async def handle_message(self, _msg) -> None:
        self.calls += 1
        self.started.set()
        await asyncio.Event().wait()


class _StubbornEventCallback:
    """连接事件回调：被取消后继续运行，直到测试显式放行。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancellations = 0
        self.ignore_cancellation = True

    async def __call__(self, _event) -> None:
        self.started.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancellations += 1
                if not self.ignore_cancellation:
                    raise


class _PlainAwaitable:
    """非协程 awaitable，事件订阅契约允许这种返回值。"""

    def __await__(self):
        return asyncio.sleep(0).__await__()


def _registered_manager(handler: _BlockingMessageHandler) -> ChannelManager:
    manager = ChannelManager(handler)
    manager.register_channel_by_key(
        ChannelKey("telegram", "default"),
        SimpleNamespace(channel_id="telegram", app_id="default", on_message=lambda _cb: None),
    )
    return manager


@pytest.mark.asyncio
async def test_stop_dispatch_cancels_and_waits_for_inbound_and_event_tasks() -> None:
    handler = _BlockingMessageHandler()
    manager = ChannelManager(handler)
    manager.register_channel_by_key(
        ChannelKey("telegram", "default"),
        SimpleNamespace(channel_id="telegram", app_id="default", on_message=lambda _cb: None),
    )

    event_started = asyncio.Event()

    async def on_event(_event) -> None:
        event_started.set()
        await asyncio.Event().wait()

    manager.subscribe_channel_events(on_event)
    manager._on_channel_message(
        SimpleNamespace(id="msg-1", channel_id="telegram", metadata={}),
    )
    manager.report_channel_event("connected", "telegram", "user-1")
    await asyncio.gather(handler.started.wait(), event_started.wait())
    tasks = tuple(manager._background_tasks)
    assert len(tasks) == 2

    await manager.stop_dispatch()

    assert all(task.cancelled() for task in tasks)
    assert manager._background_tasks == set()


@pytest.mark.asyncio
async def test_stopped_manager_drops_callbacks_until_dispatch_restarts() -> None:
    handler = _BlockingMessageHandler()
    manager = ChannelManager(handler)
    manager.register_channel_by_key(
        ChannelKey("telegram", "default"),
        SimpleNamespace(channel_id="telegram", app_id="default", on_message=lambda _cb: None),
    )
    events: list[object] = []

    def on_event(event):
        events.append(event)
        return asyncio.sleep(0)

    manager.subscribe_channel_events(on_event)
    await manager.stop_dispatch()

    manager._on_channel_message(
        SimpleNamespace(id="msg-dropped", channel_id="telegram", metadata={}),
    )
    manager.report_channel_event("connected", "telegram", "user-1")
    await asyncio.sleep(0)

    assert handler.calls == 0
    assert events == []
    assert manager._background_tasks == set()

    await manager.start_dispatch()
    try:
        manager.report_channel_event("connected", "telegram", "user-2")
        await asyncio.sleep(0)
        assert len(events) == 1
    finally:
        await manager.stop_dispatch()


@pytest.mark.asyncio
async def test_stop_dispatch_returns_when_callback_ignores_cancellation(
    monkeypatch, caplog,
) -> None:
    handler = _BlockingMessageHandler()
    manager = _registered_manager(handler)
    callback = _StubbornEventCallback()
    manager.subscribe_channel_events(callback)
    manager.report_channel_event("connected", "telegram", "user-1")
    stop_task: asyncio.Task | None = None
    try:
        await callback.started.wait()
        (task,) = tuple(manager._background_tasks)
        monkeypatch.setattr(
            channel_manager_module, "_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS", 0.05,
            raising=False,
        )
        stop_task = asyncio.create_task(manager.stop_dispatch())
        stopped, _ = await asyncio.wait({stop_task}, timeout=5)
        returned_in_time = stop_task in stopped
        still_running = not task.done()
        still_registered = manager._background_tasks == {task}
    finally:
        # 放行回调并恢复取消语义，失败路径也能干净收束，不会挂住 teardown。
        callback.ignore_cancellation = False
        callback.release.set()
        unfinished = {t for t in (stop_task, *manager._background_tasks) if t is not None}
        if unfinished:
            await asyncio.wait(unfinished, timeout=5)
        await asyncio.sleep(0)

    assert returned_in_time
    assert callback.cancellations >= 1
    assert still_running
    assert still_registered
    assert "回调任务未在" in caplog.text
    assert manager._background_tasks == set()


@pytest.mark.asyncio
async def test_stop_dispatch_drains_when_dispatch_task_failed(monkeypatch) -> None:
    handler = _BlockingMessageHandler()
    manager = _registered_manager(handler)
    released: list[object] = []
    monkeypatch.setattr(
        channel_manager_module, "release_queued_message_traces", released.append,
    )

    async def _failed_dispatch() -> None:
        raise RuntimeError("dispatch failed")

    manager._dispatch_task = asyncio.create_task(_failed_dispatch())
    await asyncio.sleep(0)
    manager._on_channel_message(
        SimpleNamespace(id="msg-1", channel_id="telegram", metadata={}),
    )
    await handler.started.wait()
    (task,) = tuple(manager._background_tasks)

    with pytest.raises(RuntimeError):
        await manager.stop_dispatch()

    assert task.cancelled()
    assert manager._background_tasks == set()
    assert manager._dispatch_task is None
    assert released == [None]


@pytest.mark.asyncio
async def test_spawn_background_task_rejects_awaitables_after_stop() -> None:
    handler = _BlockingMessageHandler()
    manager = ChannelManager(handler)
    await manager.stop_dispatch()

    assert manager._spawn_background_task(_PlainAwaitable(), name="plain-awaitable") is None
    assert manager._spawn_background_task(asyncio.sleep(0), name="coroutine") is None
    assert manager._background_tasks == set()


@pytest.mark.asyncio
async def test_stopped_manager_logs_dropped_inbound_message(caplog) -> None:
    handler = _BlockingMessageHandler()
    manager = _registered_manager(handler)
    await manager.stop_dispatch()

    with caplog.at_level(logging.INFO, logger=channel_manager_module.__name__):
        manager._on_channel_message(
            SimpleNamespace(id="msg-dropped", channel_id="telegram", metadata={}),
        )

    assert "msg-dropped" in caplog.text
    assert handler.calls == 0
