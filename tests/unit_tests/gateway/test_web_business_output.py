# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.web.web_connect import WebChannel
from agent_gateway.channel_manager.web.web_delivery_registry import WebDeliveryRegistry
from agent_gateway.extensions_v2 import business_runtime
from agent_gateway.extensions_v2.business_models import DeliveryPlan, Dropped, ProjectedFrames, ProtocolFrame, RecipientSpec
from agent_gateway.routing.keys import AgentRef, RoutingKey
from agent_gateway.routing.session_sharing import RoutingTarget


class Peer:
    closed = False

    def __init__(self, name, user="owner"):
        self._jiuwen_ws_id = name
        self._web_connection_user_id = user


def channel_and_message():
    channel = object.__new__(WebChannel)
    channel.delivery = WebDeliveryRegistry()
    channel._expert_processing_requests = {}
    channel._session_busy = {}
    channel._clients_by_key = {}
    channel._ws_by_id = {}
    channel._send_queues = {}
    channel._a4p_rebound_ws = {}
    channel._detached_origins = {}
    peers = [Peer("first"), Peer("second"), Peer("foreign", "other")]
    for peer in peers:
        key = RoutingKey(user_id=peer._web_connection_user_id, channel_id="web", app_id="app",
                         agent_ref=AgentRef(mode="agent", id="agent"), session_id="session")
        channel._clients_by_key.setdefault(key, []).append(peer)
        channel._ws_by_id[peer._jiuwen_ws_id] = peer
    channel._apply_gateway_response = AsyncMock(side_effect=lambda peer, frame, **kwargs: frame)
    channel._apply_gateway_stream = AsyncMock(side_effect=lambda msg: msg)
    sent = []
    channel._enqueue_send = lambda peer, frame: sent.append((peer, frame))
    channel._persist_frontend_context_usage = AsyncMock()
    message = Message(id="request", type="event", channel_id="web", app_id="app", session_id="session",
                      params={"complete": {"nested": [1, 2]}}, timestamp=1, ok=True,
                      payload={"content": "original", "extra": {"secret": "business"}},
                      event_type=EventType.CHAT_FINAL, metadata={"ws_id": "first"})
    return channel, message, peers, sent


async def notify_runtime(monkeypatch, handler, projection=None):
    from types import SimpleNamespace

    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    activation = SimpleNamespace(_released=False)

    async def wrapped(event, ops, next_handler):
        if event.event_input.event == "notice":
            return await next_handler(event)
        return await run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler("gateway.delivery_decide", wrapped, {})

    async def notice(event, ops, next_handler):
        if event.event_input.event != "notice":
            return await next_handler(event)
        return await run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler("gateway.delivery_decide", notice, {})
    if projection is not None:
        async def project(event, ops, next_handler):
            return await run_business_handler(projection, activation, event, ops, next_handler)

        bus.register_event_handler("gateway.event_project", project, {})
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return activation


async def test_notify_real_runtime_independent_outputs_and_parent(monkeypatch):
    from agent_gateway.extensions_v2.business_models import BOUNDARIES, DeliveryReceipt

    channel, msg, peers, sent = channel_and_message()
    receipts = []
    saved = []
    traces = []
    recursive = []

    async def handler(event, ops, next_handler):
        if event.event_input.event == "notice":
            traces.append(event.event_input)
            recursive.append(await ops.gateway.notify("nested", {}, (RecipientSpec("web", "first"),)))
            return await next_handler(event)
        saved.append(ops)
        for index in range(2):
            receipts.append(await ops.gateway.notify(
                "notice", {"index": index, "structured": {"values": [1, 2]}},
                (RecipientSpec("web", "foreign"), RecipientSpec("web", "foreign")),
            ))
        return Dropped("original suppressed")

    async def projection(event, ops, next_handler):
        value = event.event_input
        assert value.payload["type"] == "event"
        assert value.payload["id"] != msg.id
        assert value.payload["params"] != msg.params
        return await next_handler(event)

    await notify_runtime(monkeypatch, handler, projection)
    await channel.send(msg)
    assert len(BOUNDARIES) == 13
    assert all(isinstance(receipt, DeliveryReceipt) and receipt.sent == 1 for receipt in receipts)
    assert [frame["payload"]["index"] for _, frame in sent] == [0, 1]
    assert all(peer is peers[2] and frame["event"] == "notice" for peer, frame in sent)
    assert all(item.code == "RECURSIVE_NOTIFY" for item in recursive)
    assert all(item.context.principal_id == "owner" for item in traces)
    assert all(item.context.attributes["parent_trace"]["request_id"] == "request" for item in traces)
    assert traces[0].payload["id"] != traces[1].payload["id"]
    assert (await saved[0].gateway.notify("late", {})).code == "FORBIDDEN"
    channel._apply_gateway_response.assert_awaited()


@pytest.mark.parametrize("mode", ["delivery_drop", "delivery_reject", "project_drop", "project_reject",
                                  "unsupported", "missing", "send_failure", "released"])
async def test_notify_real_runtime_failures_no_fallback(monkeypatch, mode):
    from agent_gateway.extensions_v2.business_models import DeliveryReceipt, Rejected

    channel, msg, _, sent = channel_and_message()
    receipts = []
    activation = None

    async def handler(event, ops, next_handler):
        if event.event_input.event == "notice":
            if mode == "delivery_drop":
                return Dropped("drop")
            if mode == "delivery_reject":
                return Rejected("POLICY_REJECTED")
            return await next_handler(event)
        if mode == "released":
            activation._released = True
        protocol = "im" if mode == "unsupported" else "web"
        target = "absent" if mode == "missing" else "foreign"
        receipts.append(await ops.gateway.notify("notice", {"content": "new"}, (RecipientSpec(protocol, target),)))
        return Dropped("original suppressed")

    async def projection(event, ops, next_handler):
        if mode == "project_drop":
            return Dropped("drop")
        if mode == "project_reject":
            return Rejected("PROJECTION_REJECTED")
        return await next_handler(event)

    activation = await notify_runtime(monkeypatch, handler, projection)
    if mode == "send_failure":
        channel._enqueue_send = Mock(side_effect=RuntimeError("writer unavailable"))
    await channel.send(msg)
    assert sent == []
    receipt = receipts[0]
    if mode in {"delivery_reject", "released"}:
        assert isinstance(receipt, Rejected)
        assert receipt.code == ("INACTIVE_PACKAGE" if mode == "released" else "POLICY_REJECTED")
    else:
        assert isinstance(receipt, DeliveryReceipt)
        assert receipt.sent == 0
        expected = {"unsupported": "NOT_SUPPORTED", "missing": "CONNECTION_NOT_FOUND",
                    "send_failure": "DELIVERY_FAILED", "project_reject": "PROJECTION_REJECTED"}
        if mode in expected:
            assert receipt.failures[0].code == expected[mode]
        else:
            assert receipt.failures == ()


async def test_notify_from_projection_uses_same_output_pipeline(monkeypatch):
    channel, msg, peers, sent = channel_and_message()
    receipts = []

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    async def projection(event, ops, next_handler):
        if event.event_input.event == "notice":
            return await next_handler(event)
        receipts.append(await ops.gateway.notify("notice", {"nested": {"value": 7}}, (
            RecipientSpec("web", "foreign"),
        )))
        return Dropped("original suppressed")

    await notify_runtime(monkeypatch, handler, projection)
    await channel.send(msg)
    assert receipts and all(item.sent == 1 for item in receipts)
    assert len(sent) == len(receipts)
    assert all(peer is peers[2] and frame["payload"] == {"nested": {"value": 7}} for peer, frame in sent)


async def test_notify_real_http_outbound_queue_side_effect(monkeypatch):
    from agent_gateway.channel_manager.web.outbound import HttpSseOutbound

    channel, msg, peers, _ = channel_and_message()
    outbound = HttpSseOutbound(session_id="session")
    outbound._web_connection_user_id = "other"
    channel._ws_by_id[outbound.outbound_id] = outbound
    for clients in channel._clients_by_key.values():
        if peers[2] in clients:
            clients[clients.index(peers[2])] = outbound
    channel._enqueue_send = WebChannel._enqueue_send.__get__(channel)
    channel._project_frame = lambda frame: frame
    receipts = []

    async def handler(event, ops, next_handler):
        if event.event_input.event == "notice":
            return await next_handler(event)
        receipts.append(await ops.gateway.notify("notice", {"nested": {"value": 7}}, (
            RecipientSpec("web", outbound.outbound_id),
        )))
        return Dropped("original suppressed")

    await notify_runtime(monkeypatch, handler)
    await channel.send(msg)
    assert receipts[0].sent == 1
    assert outbound._frames.get_nowait() == {
        "type": "event", "event": "notice", "payload": {"nested": {"value": 7}},
    }
    assert outbound._frames.empty()
    await outbound.close()


@pytest.mark.parametrize("target_kind", ["connection", "session", "user"])
async def test_notify_real_runtime_resolves_target_kinds(monkeypatch, target_kind):
    channel, msg, peers, sent = channel_and_message()
    wanted = {"connection": "foreign", "session": "session", "user": "other"}[target_kind]
    receipts = []

    async def handler(event, ops, next_handler):
        if event.event_input.event == "notice":
            return await next_handler(event)
        receipts.append(await ops.gateway.notify("notice", {"content": "new"}, (
            RecipientSpec("web", wanted, attributes={"kind": target_kind}),
        )))
        return Dropped()

    await notify_runtime(monkeypatch, handler)
    await channel.send(msg)
    assert receipts[0].sent == (3 if target_kind == "session" else 1)
    assert {peer for peer, _ in sent} == (set(peers) if target_kind == "session" else {peers[2]})


@pytest.mark.parametrize("targeted", [False, True])
async def test_real_send_replacement_selects_legal_recipient_and_all_frames(monkeypatch, targeted):
    channel, msg, peers, sent = channel_and_message()
    calls = []

    async def invoke(name, value, native, **kwargs):
        calls.append(name)
        assert value.context.principal_id == "owner"
        assert value.payload["params"] == msg.params
        assert value.payload["payload"] == msg.payload
        if name == "gateway.delivery_decide":
            assert len(value.targets) == 2
            assert all(isinstance(target, RecipientSpec) for target in value.targets)
            assert all(target.recipient_id not in {"first", "second", "foreign"} for target in value.targets)
            # Scope-local logical handles are selectable even outside native request routing.
            return DeliveryPlan((value.targets[-1],))
        default = await native(value)
        assert default.frames[0].payload["payload"]["content"] == "original"
        return ProjectedFrames((ProtocolFrame("one", {"type": "event", "event": "one", "payload": {"n": 1}}),
                                ProtocolFrame("two", {"type": "event", "event": "two", "payload": {"n": 2}})))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    target = None
    if targeted:
        key = next(iter(channel._clients_by_key))
        target = RoutingTarget(intent="godview", routing_keys=[key], member_names=[])
    await channel.send(msg, routing_target=target)
    assert calls == ["gateway.delivery_decide", "gateway.event_project"]
    assert len(sent) == 2
    assert sent[0][0] is sent[1][0]
    assert sent[0][0] in peers[:2]
    assert [frame["event"] for _, frame in sent] == ["one", "two"]


@pytest.mark.parametrize("boundary", ["gateway.delivery_decide", "gateway.event_project"])
async def test_real_send_drop_no_writer(monkeypatch, boundary):
    channel, msg, _, sent = channel_and_message()

    async def invoke(name, value, native, **kwargs):
        if name == boundary:
            return Dropped("suppressed")
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    assert sent == []
    channel._apply_gateway_response.assert_not_awaited()


async def test_new_resolvable_recipient_and_context_rejected(monkeypatch):
    channel, msg, _, sent = channel_and_message()

    async def invoke(name, value, native, **kwargs):
        invalid = await native(replace(value, context=replace(value.context, principal_id="foreign")))
        assert invalid.code == "FORBIDDEN"
        if name == "gateway.delivery_decide":
            return DeliveryPlan((RecipientSpec("web", "foreign", "session"),))
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    assert len(sent) == 1
    assert sent[0][0]._jiuwen_ws_id == "foreign"


async def test_native_delivery_selection_consumed_without_request_fallback(monkeypatch):
    channel, msg, peers, sent = channel_and_message()
    selected = []

    async def invoke(name, value, native, **kwargs):
        if name == "gateway.delivery_decide":
            # Native selection consumes the logical handle instead of rerouting.
            selected.append(value.targets[0])
            return await native(replace(value, targets=(value.targets[0],)))
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    assert len(sent) == 1
    assert sent[0][0] in peers[:2]
    assert sent[0][1]["payload"]["content"] == "original"


async def test_stream_hook_preserves_private_trace_identity_without_copying_locks(monkeypatch):
    import threading

    channel, msg, _, sent = channel_and_message()
    trace = threading.Lock()
    msg._gateway_trace_operation = trace
    msg._gateway_trace_delivery = trace

    async def invoke(name, value, native, **kwargs):
        if name == "gateway.event_project":
            return ProjectedFrames((ProtocolFrame("chat.delta", {
                "type": "event", "event": "chat.delta", "payload": {"content": "projected"},
            }),))
        return await native(value)

    async def stream(chunk):
        assert chunk is not msg
        assert chunk._gateway_trace_operation is trace
        assert chunk._gateway_trace_delivery is trace
        chunk.payload["extra"]["secret"] = "changed"
        return chunk

    channel._apply_gateway_stream = stream
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    assert len(sent) == 1
    assert msg.payload["extra"]["secret"] == "business"
    assert sent[0][1]["payload"]["extra"]["secret"] == "changed"


async def test_projection_precedes_stream_and_response(monkeypatch):
    channel, msg, _, sent = channel_and_message()
    order = []

    async def invoke(name, value, native, **kwargs):
        order.append(name)
        if name == "gateway.event_project":
            return ProjectedFrames((ProtocolFrame("chat.delta", {
                "type": "event", "event": "chat.delta", "payload": {"content": "projected"},
            }),))
        return await native(value)

    async def stream(chunk):
        order.append("stream")
        assert chunk.payload["content"] == "original"
        return chunk

    async def response(peer, frame, **kwargs):
        order.append("response")
        return frame

    channel._apply_gateway_stream = stream
    channel._apply_gateway_response = response
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    assert order == ["gateway.delivery_decide", "gateway.event_project", "stream", "response"]
    assert sent[0][1]["payload"]["content"] == "projected"


@pytest.mark.parametrize("mode", ["disconnected", "delivery_drop", "projection_drop", "stream_drop", "takeover", "native"])
@pytest.mark.parametrize("payload", [{"result": "installed"}, None, "failed"])
async def test_install_result_recorded_once_independent_of_delivery(monkeypatch, mode, payload):
    channel, msg, peers, sent = channel_and_message()
    msg = replace(msg, type="res", payload=payload, ok=False)
    record = Mock()
    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.web_connect.schedule_pending_install_result", record,
    )
    if mode == "disconnected":
        for peer in peers:
            peer.closed = True

    async def invoke(name, value, native, **kwargs):
        # The authoritative result must precede both replaceable boundaries.
        record.assert_called_once()
        if name == "gateway.delivery_decide":
            if mode == "delivery_drop":
                return Dropped("delivery suppressed")
            return DeliveryPlan(value.targets)
        if mode == "projection_drop":
            return Dropped("projection suppressed")
        if mode == "stream_drop":
            return ProjectedFrames((ProtocolFrame("chat.delta", {
                "type": "event", "event": "chat.delta", "payload": {"content": "projected"},
            }),))
        if mode == "takeover":
            return ProjectedFrames((ProtocolFrame("replacement", {
                "type": "res", "id": msg.id, "ok": True, "payload": {"replacement": True},
            }),))
        return await native(value)

    if mode == "stream_drop":
        channel._apply_gateway_stream = AsyncMock(return_value=None)
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    expected = payload if isinstance(payload, dict) else ({} if payload is None else {"content": payload})
    record.assert_called_once_with(msg.id, ok=False, payload=expected)
    if mode == "stream_drop":
        channel._apply_gateway_stream.assert_awaited_once()
        channel._apply_gateway_response.assert_not_awaited()
    assert len(sent) == (2 if mode in {"native", "takeover"} else 0)
    # Source projection itself is pure, including repeated projections.
    channel._web_source_frames(msg, None)
    channel._web_source_frames(msg, None)
    record.assert_called_once()


@pytest.mark.parametrize("stream_dropped", [False, True])
@pytest.mark.parametrize("targeted", [False, True])
async def test_two_legal_recipients_advance_upstream_stream_once(monkeypatch, stream_dropped, targeted):
    channel, msg, peers, sent = channel_and_message()
    msg = replace(msg, event_type=EventType.CHAT_DELTA,
                  metadata={"ws_id": "first", "stream_seq": 7})
    order = []

    async def invoke(name, value, native, **kwargs):
        order.append(name)
        if name == "gateway.delivery_decide":
            assert len(value.targets) == 2
            return DeliveryPlan(value.targets)
        return ProjectedFrames((ProtocolFrame("chat.delta", {
            "type": "event", "event": "chat.delta", "payload": {"content": "projected"},
        }),))

    async def stream(chunk):
        order.append("stream")
        assert chunk.metadata == {"ws_id": "first", "stream_seq": 7}
        assert chunk.payload == msg.payload
        assert chunk.payload is not msg.payload
        return None if stream_dropped else replace(chunk, payload={"content": "streamed"})

    async def response(peer, frame, **kwargs):
        order.append("response")
        assert frame["payload"] == {"content": "streamed"}
        return frame

    channel._apply_gateway_stream = AsyncMock(side_effect=stream)
    channel._apply_gateway_response = AsyncMock(side_effect=response)
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    target = None
    if targeted:
        target = RoutingTarget(intent="godview", routing_keys=[next(iter(channel._clients_by_key))], member_names=[])
    await channel.send(msg, routing_target=target)
    channel._apply_gateway_stream.assert_awaited_once()
    assert order.index("gateway.event_project") < order.index("stream")
    assert order.count("gateway.event_project") == 2
    if stream_dropped:
        assert sent == []
        channel._apply_gateway_response.assert_not_awaited()
    else:
        assert len(sent) == 2
        assert {peer for peer, _ in sent} == set(peers[:2])
        assert all(frame["payload"] == {"content": "streamed"} for _, frame in sent)
        assert channel._apply_gateway_response.await_count == 2


@pytest.mark.parametrize("rewrite", ["unchanged", "update", "delete", "drop"])
async def test_stream_patch_preserves_each_projected_frame_and_recipient(monkeypatch, rewrite):
    channel, msg, peers, sent = channel_and_message()
    msg = replace(msg, event_type=EventType.CHAT_DELTA)
    expected = []

    async def invoke(name, value, native, **kwargs):
        if name == "gateway.delivery_decide":
            return DeliveryPlan(value.targets)
        recipient = value.recipient.recipient_id
        frames = []
        for content in ("A", "B"):
            payload = {"content": content + recipient, "extra": {"projected": recipient}, "keep": content}
            expected.append(payload)
            frames.append(ProtocolFrame("chat.delta", {"type": "event", "event": "chat.delta", "payload": payload}))
        return ProjectedFrames(tuple(frames))

    async def stream(chunk):
        assert chunk.payload == msg.payload
        if rewrite == "drop":
            return None
        if rewrite == "update":
            chunk.payload["content"] = "rewritten"
            chunk.payload["added"] = {"nested": [3]}
        if rewrite == "delete":
            del chunk.payload["extra"]
        return chunk

    channel._apply_gateway_stream = AsyncMock(side_effect=stream)
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await channel.send(msg)
    channel._apply_gateway_stream.assert_awaited_once()
    assert msg.payload == {"content": "original", "extra": {"secret": "business"}}
    assert len(expected) == 4
    assert len({payload["content"] for payload in expected}) == 4
    if rewrite == "drop":
        assert sent == []
        channel._apply_gateway_response.assert_not_awaited()
        return
    assert len(sent) == 4
    assert {peer for peer, _ in sent} == set(peers[:2])
    assert sent[0][0] is sent[1][0]
    assert sent[2][0] is sent[3][0]
    assert sent[0][0] is not sent[2][0]
    for (_, frame), projected in zip(sent, expected):
        wanted = dict(projected)
        if rewrite == "update":
            wanted.update(content="rewritten", added={"nested": [3]})
        if rewrite == "delete":
            del wanted["extra"]
        assert frame["payload"] == wanted
        assert frame["payload"] is not projected
    if rewrite == "update":
        sent[0][1]["payload"]["added"]["nested"].append(4)
        assert all(frame["payload"]["added"] == {"nested": [3]} for _, frame in sent[1:])
    else:
        sent[0][1]["payload"]["keep"] = "changed"
        assert [frame["payload"]["keep"] for _, frame in sent[1:]] == ["B", "A", "B"]


@pytest.mark.parametrize("invalid", ["upstream", "result", "projection"])
async def test_stream_patch_rejects_non_dict_payload_explicitly(monkeypatch, invalid):
    channel, msg, _, sent = channel_and_message()
    if invalid == "upstream":
        msg = replace(msg, payload="raw")

    async def invoke(name, value, native, **kwargs):
        if name == "gateway.delivery_decide":
            return DeliveryPlan(value.targets)
        return ProjectedFrames((ProtocolFrame("chat.delta", {
            "type": "event", "event": "chat.delta", "payload": "raw" if invalid == "projection" else {},
        }),))

    if invalid == "result":
        channel._apply_gateway_stream = AsyncMock(side_effect=lambda chunk: replace(chunk, payload="raw"))
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with pytest.raises(TypeError, match="Web stream patches require dict"):
        await channel.send(msg)
    channel._apply_gateway_stream.assert_awaited_once()
    assert sent == []
