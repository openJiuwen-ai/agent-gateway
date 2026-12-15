# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web output frames are projected through the event_project boundary."""

import time
from types import SimpleNamespace

import pytest
from e2a.message import EventType, Message
from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE

from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import Dropped, ProjectedFrames, ProtocolFrame, Rejected
from agent_gateway.extensions_v2.business_runtime import register_business_events
from tests.unit_tests.channel._web_channel_factory import make_web_channel


@pytest.fixture
async def boundary(monkeypatch):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return make_web_channel(), bus


def _message() -> Message:
    return Message(
        id="m1",
        type="event",
        channel_id="web",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"content": "he"},
        event_type=EventType.CHAT_DELTA,
    )


def _frame() -> dict:
    return {"type": "event", "event": "chat.delta", "payload": {"session_id": "s1", "content": "he"}}


async def test_projection_passthrough_reaches_project_event(boundary):
    channel, bus = boundary
    seen = []

    async def handler(event, ops, next_handler):
        seen.append((event.event_input.context.protocol, event.event_input.event,
                     event.event_input.recipient.protocol))
        return await next_handler(event)

    bus.register_event_handler("gateway.event_project", handler, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == [_frame()]
    assert seen == [("web", "chat.delta", "web")]


@pytest.mark.parametrize("result_factory", [lambda: Dropped("filtered"), lambda: Rejected("FORBIDDEN", "blocked")])
async def test_projection_drop_and_reject_suppress_output(boundary, result_factory):
    channel, bus = boundary

    async def handler(event, ops, next_handler):
        return result_factory()

    bus.register_event_handler("gateway.event_project", handler, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == []


async def test_projection_can_replace_frames(boundary):
    channel, bus = boundary

    async def handler(event, ops, next_handler):
        return ProjectedFrames((
            ProtocolFrame("chat.delta", {"type": "event", "event": "chat.delta",
                                         "payload": {"session_id": "s1", "content": "rewritten"}}),
        ))

    bus.register_event_handler("gateway.event_project", handler, {})
    projected = await channel._project_web_frames(_message(), (_frame(),))
    assert [frame["payload"]["content"] for frame in projected] == ["rewritten"]
