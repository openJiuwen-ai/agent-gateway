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
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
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


@pytest.mark.parametrize("event_name", ["chat.processing_status", "health_check.relay"])
async def test_control_frames_bypass_projection(boundary, event_name):
    channel, bus = boundary
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.event)
        return await next_handler(event)

    bus.register_event_handler("gateway.event_project", handler, {})
    frame = {"type": "event", "event": event_name, "payload": {"status": "ok"}}
    assert await channel._project_web_frames(_message(), (frame,)) == [frame]
    assert seen == []


async def test_context_usage_is_persisted_before_projection(boundary, monkeypatch):
    channel, bus = boundary
    persisted = []
    sources = []

    async def persist(frame):
        persisted.append(frame)

    async def handler(event, ops, next_handler):
        sources.append(event.event_input.payload)
        return Dropped("filtered")

    monkeypatch.setattr(channel, "_persist_frontend_context_usage", persist)
    bus.register_event_handler("gateway.event_project", handler, {})
    usage = {"type": "event", "event": "context.usage", "payload": {"session_id": "s1", "usage": {}}}
    assert await channel._project_web_frames(_message(), (usage,)) == []
    assert persisted == [usage]
    assert sources[0]["event_type"] == "chat.delta"


@pytest.mark.parametrize("mode", ["raise", "invalid_result", "bad_frame"])
async def test_projection_failures_fail_closed(boundary, mode, monkeypatch):
    channel, bus = boundary
    if mode == "raise":
        from agent_gateway.extensions_v2 import business_runtime

        original = business_runtime.invoke_business

        async def boom(name, *args, **kwargs):
            if name == "gateway.event_project":
                raise RuntimeError("boom")
            return await original(name, *args, **kwargs)

        monkeypatch.setattr(business_runtime, "invoke_business", boom)
    else:
        async def handler(event, ops, next_handler):
            if mode == "invalid_result":
                return object()
            return ProjectedFrames((ProtocolFrame("chat.delta", ["bad"]),))

        bus.register_event_handler("gateway.event_project", handler, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == []


async def test_projection_source_payload_is_isolated(boundary):
    channel, bus = boundary
    message = _message()
    frame = _frame()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.payload)
        result = await next_handler(event)
        result.frames[0].payload["payload"]["content"] = "mutated"
        return result

    bus.register_event_handler("gateway.event_project", handler, {})
    projected = await channel._project_web_frames(message, (frame,))
    assert message.payload["content"] == "he"
    assert frame["payload"]["content"] == "he"
    assert seen[0] is not message.payload
    assert seen[0]["payload"] is not message.payload
    assert set(seen[0]) == {"id", "type", "channel_id", "session_id", "event_type", "payload"}
    assert projected[0]["payload"]["content"] == "mutated"


@pytest.mark.parametrize("mode", ["drop", "empty"])
async def test_delivery_decision_suppresses_projection(boundary, mode):
    from agent_gateway.extensions_v2.business_models import DeliveryPlan

    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.phase, event.event_input.event))
        return Dropped() if mode == "drop" else DeliveryPlan(())
    projected_delivery = []

    async def projection(event, ops, next_handler):
        projected_delivery.append(event.event_input.event)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    bus.register_event_handler("gateway.event_project", projection, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == []
    assert seen == [("delivery_decide", "chat.delta")]
    assert not projected_delivery


async def test_delivery_decision_invalid_result_fails_closed(boundary):
    channel, bus = boundary

    async def delivery(event, ops, next_handler):
        return object()

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == []


async def test_delivery_decision_keeps_matching_target(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.phase, event.event_input.targets))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    assert await channel._project_web_frames(_message(), (_frame(),)) == [_frame()]
    phase, targets = seen[0]
    assert phase == "delivery_decide"
    assert [target.protocol for target in targets] == ["web"]
