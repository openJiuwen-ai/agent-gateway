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


def _control_message(event_name: str) -> Message:
    return Message(
        id="m1",
        type="event",
        channel_id="web",
        session_id="s1",
        params={},
        timestamp=time.time(),
        ok=True,
        payload={"event_type": event_name, "status": "ok"},
        event_type=EventType(event_name),
    )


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

        async def boom(*args, **kwargs):
            raise RuntimeError("boom")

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
    # The runtime rejects the foreign result, so the delivery branch owns the drop.
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([], "delivery-dropped")


async def test_delivery_decision_rejected_drops_frame(boundary):
    channel, bus = boundary

    async def delivery(event, ops, next_handler):
        return Rejected("FORBIDDEN", "blocked")

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    # Web rejection is a silent drop: the client is never told about it.
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([], "delivery-dropped")


async def test_delivery_decision_retarget_is_ignored(boundary):
    from agent_gateway.extensions_v2.business_models import DeliveryPlan, RecipientSpec

    channel, bus = boundary

    async def delivery(event, ops, next_handler):
        return DeliveryPlan((RecipientSpec("web", "other", "s1"),))

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([_frame()], "")


async def test_delivery_decision_failure_drops_frame(boundary, monkeypatch):
    from agent_gateway.extensions_v2 import business_runtime

    channel, bus = boundary
    original = business_runtime.invoke_business

    async def boom(name, *args, **kwargs):
        if name == "gateway.delivery_decide":
            raise RuntimeError("boom")
        return await original(name, *args, **kwargs)

    monkeypatch.setattr(business_runtime, "invoke_business", boom)
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([], "delivery-dropped")


async def test_projection_failure_fails_closed(boundary, monkeypatch):
    from agent_gateway.extensions_v2 import business_runtime

    channel, bus = boundary
    original = business_runtime.invoke_business

    async def boom(name, *args, **kwargs):
        if name == "gateway.event_project":
            raise RuntimeError("boom")
        return await original(name, *args, **kwargs)

    monkeypatch.setattr(business_runtime, "invoke_business", boom)
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([], "projection-empty")


@pytest.mark.parametrize("event_name", ["chat.interrupt_result", "chat.processing_status", "health_check.relay"])
@pytest.mark.parametrize("result_factory", [lambda: Dropped("filtered"), lambda: Rejected("FORBIDDEN", "blocked")])
async def test_control_frames_reach_delivery_and_can_be_blocked(boundary, event_name, result_factory):
    channel, bus = boundary
    seen = []
    projected = []

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.event)
        return result_factory()

    async def projection(event, ops, next_handler):
        projected.append(event.event_input.event)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    bus.register_event_handler("gateway.event_project", projection, {})
    frame = {"type": "event", "event": event_name, "payload": {"status": "ok"}}
    assert await channel._resolve_web_frames(
        _control_message(event_name), (frame,),
    ) == ([], "delivery-dropped")
    assert seen == [event_name]
    assert projected == []


@pytest.mark.parametrize("event_name", ["chat.interrupt_result", "chat.processing_status", "health_check.relay"])
async def test_control_frames_skip_projection_only(boundary, event_name):
    channel, bus = boundary
    delivered = []
    projected = []

    async def delivery(event, ops, next_handler):
        delivered.append(event.event_input.event)
        return await next_handler(event)

    async def projection(event, ops, next_handler):
        projected.append(event.event_input.event)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    bus.register_event_handler("gateway.event_project", projection, {})
    frame = {"type": "event", "event": event_name, "payload": {"status": "ok"}}
    assert await channel._project_web_frames(_control_message(event_name), (frame,)) == [frame]
    assert delivered == [event_name]
    assert projected == []


async def test_delivery_plan_with_deduplication_key_is_rejected(boundary):
    from agent_gateway.extensions_v2.business_models import DeliveryPlan

    channel, bus = boundary

    async def delivery(event, ops, next_handler):
        return DeliveryPlan(event.event_input.targets, deduplication_key="dedup-1")

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    # The Web channel cannot deduplicate, so the plan is rejected instead of
    # being sent while the extension believes deduplication happened.
    assert await channel._resolve_web_frames(_message(), (_frame(),)) == ([], "delivery-dropped")


async def test_delivery_context_carries_principal(boundary):
    channel, bus = boundary
    seen = []
    message = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA, metadata={"user_id": "alice"},
    )

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.context.principal_id)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    assert await channel._project_web_frames(message, (_frame(),)) == [_frame()]
    assert seen == ["alice"]


async def test_delivery_decision_keeps_matching_target(boundary):
    channel, bus = boundary
    seen = []
    message = _message()

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.phase, event.event_input.targets))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    assert await channel._project_web_frames(message, (_frame(),)) == [_frame()]
    phase, targets = seen[0]
    assert phase == "delivery_decide"
    # The boundary only sees one synthesized recipient scoped to the message,
    # never a routing plan over individual connections.
    assert [
        (target.protocol, target.recipient_id, target.thread_id) for target in targets
    ] == [("web", message.id, message.session_id)]


async def test_delivery_identity_drift_between_metadata_and_connection_warns_only(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.context.principal_id)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    channel._ws_by_id["ws-1"] = SimpleNamespace(_web_connection_user_id="bob")
    msg = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA,
        metadata={"ws_id": "ws-1", "user_id": "alice"},
    )
    assert await channel._resolve_web_frames(msg, (_frame(),)) == ([_frame()], "")
    assert seen == ["bob"]


async def test_delivery_context_prefers_connection_identity(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.principal_id, event.event_input.context.provenance))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    channel._ws_by_id["ws-1"] = SimpleNamespace(_web_connection_user_id="bob")
    msg = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA,
        metadata={"ws_id": "ws-1", "user_id": "bob"},
    )
    assert await channel._resolve_web_frames(msg, (_frame(),)) == ([_frame()], "")
    assert seen == [("bob", "host")]


async def test_delivery_context_uses_resolved_recipient_identity(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.principal_id, event.event_input.context.provenance))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    recipient = SimpleNamespace(_web_connection_user_id="bob")
    msg = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA, metadata={"user_id": "alice"},
    )
    assert await channel._resolve_web_frames(msg, (_frame(),), recipients=(recipient,)) == ([_frame()], "")
    assert seen == [("bob", "host")]


async def test_delivery_multi_principal_recipients_are_not_dropped(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.context.principal_id)
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    recipients = (
        SimpleNamespace(_web_connection_user_id="alice"),
        SimpleNamespace(_web_connection_user_id="bob"),
    )
    assert await channel._resolve_web_frames(
        _message(), (_frame(),), recipients=recipients,
    ) == ([_frame()], "")
    assert seen == ["alice", "bob"]


async def test_delivery_anonymous_recipient_group_does_not_inherit_host_principal(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.principal_id, event.event_input.context.provenance))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    channel._ws_by_id["ws-1"] = SimpleNamespace(_web_connection_user_id="bob")
    msg = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA,
        metadata={"ws_id": "ws-1", "user_id": "bob"},
    )
    anonymous = (SimpleNamespace(_web_connection_user_id=None),)
    assert await channel._resolve_web_frames(msg, (_frame(),), recipients=anonymous) == ([_frame()], "")
    assert seen == [(None, "anonymous")]


async def test_res_broadcast_decides_per_principal_and_filters_denied_recipients(boundary):
    from agent_gateway.routing.keys import AgentRef, RoutingKey, WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    channel, bus = boundary

    class _Peer(SimpleNamespace):
        __hash__ = object.__hash__

    alice = _Peer(
        _jiuwen_ws_id="ws-a", _web_connection_user_id="alice", closed=False,
    )
    bob = _Peer(
        _jiuwen_ws_id="ws-b", _web_connection_user_id="bob", closed=False,
    )
    channel._ws_by_id.update({"ws-a": alice, "ws-b": bob})
    keys = [
        RoutingKey(
            user_id=user_id, channel_id="web", app_id="default",
            agent_ref=AgentRef(mode="team", id="default"), session_id="s1",
        )
        for user_id in ("alice", "bob")
    ]
    channel._clients_by_key = {keys[0]: [alice], keys[1]: [bob]}
    target = RoutingTarget(
        intent="godview", routing_keys=keys, delivery=WebDeliveryTarget(ws_id=""),
    )
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.principal_id, event.event_input.context.provenance))
        if event.event_input.context.principal_id == "bob":
            return Rejected("FORBIDDEN", "blocked")
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    sent = []
    channel._enqueue_send = lambda peer, frame: sent.append((peer._jiuwen_ws_id, frame["type"]))
    message = Message(
        id="m1", type="res", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={},
    )
    await channel.send(message, routing_target=target)
    assert set(seen) == {("alice", "host"), ("bob", "host")}
    assert sent == [("ws-a", "res")]


async def test_team_fanout_decides_and_sends_per_verified_principal(boundary):
    from agent_gateway.routing.keys import AgentRef, RoutingKey, WebDeliveryTarget
    from agent_gateway.routing.session_sharing import RoutingTarget

    channel, bus = boundary

    class _Peer(SimpleNamespace):
        __hash__ = object.__hash__

    alice = _Peer(
        _jiuwen_ws_id="ws-a", _web_connection_user_id="alice", closed=False,
    )
    bob = _Peer(
        _jiuwen_ws_id="ws-b", _web_connection_user_id="bob", closed=False,
    )
    channel._ws_by_id.update({"ws-a": alice, "ws-b": bob})
    keys = [
        RoutingKey(
            user_id=user_id, channel_id="web", app_id="default",
            agent_ref=AgentRef(mode="team", id="default"), session_id="s1",
        )
        for user_id in ("alice", "bob")
    ]
    channel._clients_by_key = {keys[0]: [alice], keys[1]: [bob]}
    target = RoutingTarget(
        intent="godview", routing_keys=keys, delivery=WebDeliveryTarget(ws_id=""),
    )
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.context.principal_id, event.event_input.context.provenance))
        if event.event_input.context.principal_id == "bob":
            return Rejected("FORBIDDEN", "blocked")
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    sent = []
    channel._enqueue_send = lambda peer, frame: sent.append((peer._jiuwen_ws_id, frame["event"]))
    message = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "team"},
        event_type=EventType.CHAT_FINAL, metadata={"ws_id": "ws-a"},
    )
    await channel.send(message, routing_target=target)
    assert set(seen) == {("alice", "host"), ("bob", "host")}
    assert sent == [("ws-a", "chat.final")]


async def test_interrupt_and_synthesized_processing_status_decide_with_frame_payloads(boundary):
    channel, bus = boundary
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append((
            event.event_input.event,
            event.event_input.payload["event_type"],
            event.event_input.payload["payload"],
        ))
        return await next_handler(event)

    bus.register_event_handler("gateway.delivery_decide", delivery, {})
    channel._ws_by_id["ws-1"] = SimpleNamespace(_web_connection_user_id="bob")
    interrupt_payload = {"event_type": "chat.interrupt_result", "intent": "cancel", "source": "user"}
    msg = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload=interrupt_payload,
        event_type=EventType("chat.interrupt_result"),
        metadata={"ws_id": "ws-1", "user_id": "bob"},
    )
    interrupt_frame = {"type": "event", "event": "chat.interrupt_result", "payload": interrupt_payload}
    status_payload = {"session_id": "s1", "is_processing": False}
    status_frame = {"type": "event", "event": "chat.processing_status", "payload": status_payload}
    await channel._resolve_web_frames(msg, (interrupt_frame,))
    await channel._resolve_web_frames(msg, (status_frame,))
    assert seen[0] == ("chat.interrupt_result", "chat.interrupt_result", interrupt_payload)
    assert seen[1] == ("chat.processing_status", "chat.processing_status", status_payload)


async def test_no_handler_delivery_matches_baseline(boundary, monkeypatch):
    channel, _bus = boundary
    persisted = []

    async def persist(frame):
        persisted.append(frame)

    monkeypatch.setattr(channel, "_persist_frontend_context_usage", persist)
    channel._ws_by_id["ws-1"] = SimpleNamespace(_web_connection_user_id="bob")
    drifted = Message(
        id="m1", type="event", channel_id="web", session_id="s1", params={},
        timestamp=time.time(), ok=True, payload={"content": "he"},
        event_type=EventType.CHAT_DELTA,
        metadata={"ws_id": "ws-1", "user_id": "alice"},
    )
    assert await channel._resolve_web_frames(drifted, (_frame(),)) == ([_frame()], "")
    recipients = (
        SimpleNamespace(_web_connection_user_id="alice"),
        SimpleNamespace(_web_connection_user_id="bob"),
    )
    assert await channel._resolve_web_frames(
        _message(), (_frame(),), recipients=recipients,
    ) == ([_frame()], "")
    assert await channel._resolve_web_frames(
        _message(), (_frame(),), recipients=(),
    ) == ([_frame()], "")
    control_frame = {"type": "event", "event": "chat.processing_status", "payload": {"status": "ok"}}
    assert await channel._resolve_web_frames(drifted, (control_frame,)) == ([control_frame], "")
    usage = {"type": "event", "event": "context.usage", "payload": {"session_id": "s1", "usage": {}}}
    projected, _, reason = await channel._resolve_web_frames_groups(
        _message(), (usage,),
        recipient_groups=[
            (SimpleNamespace(_web_connection_user_id="alice"),),
            (SimpleNamespace(_web_connection_user_id="bob"),),
        ],
    )
    assert (projected, reason) == ([usage], "")
    assert persisted == [usage]


async def test_no_handler_projection_failure_matches_baseline(boundary, monkeypatch):
    from agent_gateway.extensions_v2 import business_runtime

    channel, _bus = boundary
    original = business_runtime.invoke_business

    async def boom(name, *args, **kwargs):
        if name == "gateway.event_project":
            raise RuntimeError("boom")
        return await original(name, *args, **kwargs)

    monkeypatch.setattr(business_runtime, "invoke_business", boom)
    assert await channel._project_web_frames(_message(), (_frame(),)) == []
