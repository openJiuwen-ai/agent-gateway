from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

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
