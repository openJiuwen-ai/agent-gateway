# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpChannel, AcpChannelConfig, AcpGatewayBridge
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import AnonymousPrincipal, ResolvedPrincipal, BoundSession, DirectResponse, DirectValue, LocalRoute, Rejected, SouthboundRoute
from agent_gateway.extensions_v2.business_runtime import register_business_events


from tests.unit_tests.gateway.test_session_input_forwarding import gateway
from agent_gateway.extensions_v2.business_models import BusinessMessage, Dropped, NormalizedMessages
from agent_gateway.message_handler import message_handler as handler_module


@pytest.fixture
async def boundary(monkeypatch):
    bus = ExtensionEventBus()
    register_business_events(bus)
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    messages, frames = [], []
    bind = Mock()
    bridge = AcpGatewayBridge(messages.append, bind_session_client=bind)

    async def send(raw):
        frames.append(json.loads(raw))

    ws = SimpleNamespace(send=send)

    async def request(method="session/prompt", params=None):
        return await bridge.handle_jsonrpc_request(ws, {
            "jsonrpc": "2.0", "id": 17, "method": method,
            "params": params if params is not None else {"sessionId": "s1", "text": "original"},
        })

    return SimpleNamespace(bus=bus, runtime=runtime, bridge=bridge, bind=bind,
                           ws=ws, messages=messages, frames=frames, request=request)


async def test_connection_identity_is_consumed_once(boundary):
    b = boundary
    identities, contexts = [], []

    async def identify(event, ops, next_handler):
        identities.append(event.event_input)
        assert isinstance(await next_handler(event), AnonymousPrincipal)
        assert isinstance(await next_handler(event), AnonymousPrincipal)
        return ResolvedPrincipal("extension-user", "tenant", "extension")

    async def observe(event, ops, next_handler):
        contexts.append(event.event_input.context)
        first = await next_handler(event)
        assert await next_handler(event) == first
        return first

    b.bus.register_event_handler("gateway.identity_resolve", identify, {})
    for stage in ("gateway.admission_decide", "gateway.method_route", "gateway.authorization_decide", "gateway.session_bind_decide"):
        b.bus.register_event_handler(stage, observe, {})
    await b.request("session/new")
    await b.request()
    assert len(identities) == 1
    assert all(c.principal_id == "extension-user" and c.tenant_id == "tenant" for c in contexts)
    assert len(b.messages) == 1
    assert b.messages[0].metadata["user_id"] == "extension-user"
    assert b.messages[0].user_id == "extension-user"
    b.bridge.cleanup(b.ws)
    await b.request("initialize")
    assert len(identities) == 2


@pytest.mark.parametrize("stage", ["gateway.identity_resolve", "gateway.admission_decide"])
async def test_connection_denial_is_cached_before_any_binding(boundary, stage):
    b = boundary
    calls = []

    async def deny(event, ops, next_handler):
        calls.append(event.event_type)
        first = await next_handler(event)
        assert await next_handler(event) == first
        return Rejected("DENIED", "connection denied")

    b.bus.register_event_handler(stage, deny, {})
    await b.request("session/new")
    await b.request()
    assert len(calls) == 1
    assert all(frame["error"]["message"] == "connection denied" for frame in b.frames)
    b.bind.assert_not_called()
    assert not b.messages and not b.bridge.request_contexts
    assert not b.bridge._known_sessions_for(b.ws)


async def test_claimed_rpc_identity_is_still_anonymous(boundary):
    b = boundary
    await b.request(params={"sessionId": "s1", "text": "hello", "user_id": "claimed", "token": "not-verified"})
    assert "user_id" not in b.messages[0].metadata
    assert b.messages[0].user_id is None


async def test_connection_decisions_do_not_serialize_across_connections(boundary):
    b = boundary
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    calls = []

    async def identify(event, ops, next_handler):
        calls.append(event.event_input.context.attributes["transport"])
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
        return AnonymousPrincipal()

    b.bus.register_event_handler("gateway.identity_resolve", identify, {})
    first_ws = SimpleNamespace()
    second_ws = SimpleNamespace()
    first = asyncio.create_task(b.bridge.ensure_connection(first_ws, transport="first"))
    await first_started.wait()
    second = asyncio.create_task(b.bridge.ensure_connection(second_ws, transport="second"))
    try:
        second_result = await asyncio.wait_for(second, timeout=0.5)
        assert second_result is not None
    finally:
        release_first.set()
        await asyncio.wait_for(first, timeout=0.5)
    assert calls == ["first", "second"]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("denied", [False, True])
async def test_stdio_raw_entry_identity_and_admission(boundary, monkeypatch, legacy, denied):
    b = boundary
    channel = AcpChannel(AcpChannelConfig(), Mock())
    messages, errors, calls = [], [], []
    channel.on_message(lambda msg: messages.append(msg) or True)

    async def error(*args):
        errors.append(args)

    monkeypatch.setattr(channel, "_write_jsonrpc_error", error)

    async def identify(event, ops, next_handler):
        calls.append(event.event_type)
        assert event.event_input.context.attributes["transport"] == "stdio"
        return ResolvedPrincipal("stdio-user")

    async def admit(event, ops, next_handler):
        assert event.event_input.context.principal_id == "stdio-user"
        first = await next_handler(event)
        assert await next_handler(event) == first
        return Rejected("DENIED", "denied") if denied else first

    b.bus.register_event_handler("gateway.identity_resolve", identify, {})
    b.bus.register_event_handler("gateway.admission_decide", admit, {})
    data = {"jsonrpc": "2.0", "id": 23, "method": "session/prompt", "params": {"sessionId": "s1", "text": "hello"}}
    if legacy:
        data = {"request_id": "legacy", "method": "session/prompt", "session_id": "s1", "params": {"text": "hello"}}
    await channel._handle_raw_line(json.dumps(data))
    await channel._handle_raw_line(json.dumps(data))
    assert len(calls) == 1
    if denied:
        assert len(errors) == 2
        assert not messages and not channel._request_ctx and not channel._known_sessions
    else:
        assert not errors and len(messages) == 2
        assert all(msg.metadata["user_id"] == "stdio-user" and msg.user_id == "stdio-user" for msg in messages)
    await channel.stop()


async def test_stdio_request_routing_and_binding_boundaries(boundary, monkeypatch):
    channel = AcpChannel(AcpChannelConfig(), Mock())
    messages, results = [], []
    channel.on_message(lambda msg: messages.append(msg) or True)
    seen = []

    async def observe(event, ops, next_handler):
        seen.append(event.event_type)
        first = await next_handler(event)
        assert await next_handler(event) == first
        return first

    for stage in ("gateway.method_route", "gateway.authorization_decide", "gateway.session_bind_decide"):
        boundary.bus.register_event_handler(stage, observe, {})

    async def result(rpc_id, value):
        results.append((rpc_id, value))

    monkeypatch.setattr(channel, "_write_jsonrpc_result", result)
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"sessionId": "s1"},
    }))
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 2, "method": "session/prompt",
        "params": {"sessionId": "s1", "text": "hello"},
    }))
    assert seen == [
        "gateway.method_route", "gateway.authorization_decide", "gateway.session_bind_decide",
    ] * 2
    assert [value for _, value in results] == [{"sessionId": "s1", "configOptions": []}]
    assert len(messages) == 1 and messages[0].session_id == "s1"
    await channel.stop()


async def test_stdio_route_rejection_blocks_side_effects(boundary, monkeypatch):
    channel = AcpChannel(AcpChannelConfig(), Mock())
    messages, errors = [], []
    channel.on_message(lambda msg: messages.append(msg) or True)

    async def reject(event, ops, next_handler):
        return Rejected("USER_DENIED", "denied")

    boundary.bus.register_event_handler("gateway.method_route", reject, {})

    async def error(*args):
        errors.append(args)

    monkeypatch.setattr(channel, "_write_jsonrpc_error", error)
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "session/prompt",
        "params": {"sessionId": "s1", "text": "hello"},
    }))
    assert errors and errors[0][:3] == (1, -32000, "denied")
    assert not messages and not channel._known_sessions and not channel._request_ctx
    await channel.stop()


async def test_stdio_direct_response_skips_binding(boundary, monkeypatch):
    channel = AcpChannel(AcpChannelConfig(), Mock())
    messages, results = [], []
    channel.on_message(lambda msg: messages.append(msg) or True)

    async def respond(event, ops, next_handler):
        return DirectValue({"intercepted": True})

    boundary.bus.register_event_handler("gateway.method_route", respond, {})

    async def result(rpc_id, value):
        results.append((rpc_id, value))

    monkeypatch.setattr(channel, "_write_jsonrpc_result", result)
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 7, "method": "session/new", "params": {"sessionId": "s1"},
    }))
    assert results == [(7, {"intercepted": True})]
    assert not messages and not channel._known_sessions and not channel._request_ctx
    await channel.stop()


async def test_stdio_session_binding_takeover_uses_bound_session(boundary, monkeypatch):
    channel = AcpChannel(AcpChannelConfig(), Mock())
    messages, results = [], []
    channel.on_message(lambda msg: messages.append(msg) or True)
    proposals = []

    async def bind(event, ops, next_handler):
        proposals.append(event.event_input.session_id)
        return BoundSession("bound")

    boundary.bus.register_event_handler("gateway.session_bind_decide", bind, {})

    async def result(rpc_id, value):
        results.append((rpc_id, value))

    monkeypatch.setattr(channel, "_write_jsonrpc_result", result)
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"sessionId": "s1"},
    }))
    await channel._handle_raw_line(json.dumps({
        "jsonrpc": "2.0", "id": 2, "method": "session/prompt",
        "params": {"sessionId": "s1", "text": "hello"},
    }))
    assert proposals == ["s1", "s1"]
    assert results == [(1, {"sessionId": "bound", "configOptions": []})]
    assert messages[0].session_id == "bound"
    assert messages[0].params["sessionId"] == "bound"
    assert channel._known_sessions == {"bound"}
    assert channel._session_ctx["bound"]["sessionId"] == "bound"
    await channel.stop()


@pytest.mark.parametrize("decision", ["resolved", "anonymous", "identity_denied", "admission_denied"])
async def test_runtime_connection_gate_precedes_registration(boundary, decision):
    from tests.unit_tests.gateway.test_app_gateway_acp import (
        IterableFakeWebSocket, _FakeRequestHeaders, build_server,
    )

    b = boundary
    server = build_server()
    ws = IterableFakeWebSocket([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {"sessionId": "s1"}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/prompt", "params": {"sessionId": "s1", "text": "hello"}}),
    ])
    ws._gateway_iam_username = "untrusted-for-acp"
    ws.request = SimpleNamespace(
        headers=_FakeRequestHeaders({"X-User-Id": "claimed-acp"}),
        path="/acp?user_id=claimed-query",
    )
    calls, hooks, messages = [], [], []
    server._acp_bridge._on_message_cb = messages.append

    async def identify(event, ops, next_handler):
        assert ws not in server._clients
        assert not server._session_to_client and not server._request_to_client
        calls.append("identity")
        assert isinstance(await next_handler(event), AnonymousPrincipal)
        assert isinstance(await next_handler(event), AnonymousPrincipal)
        if decision == "identity_denied":
            return Rejected("DENIED", "denied")
        return AnonymousPrincipal() if decision == "anonymous" else ResolvedPrincipal("runtime-user")

    async def admit(event, ops, next_handler):
        assert ws not in server._clients
        calls.append("admission")
        expected = None if decision == "anonymous" else "runtime-user"
        assert event.event_input.context.principal_id == expected
        first = await next_handler(event)
        assert await next_handler(event) == first
        return Rejected("DENIED", "denied") if decision == "admission_denied" else first

    def connected(connection):
        assert connection in server._clients
        hooks.append(connection._gateway_user_id)

    b.bus.register_event_handler("gateway.identity_resolve", identify, {})
    b.bus.register_event_handler("gateway.admission_decide", admit, {})
    server._connect_hooks.append(connected)
    await server._connection_handler(ws, "/acp")
    assert calls == (["identity"] if decision == "identity_denied" else ["identity", "admission"])
    assert not server._clients
    if decision.endswith("denied"):
        assert ws.closed and not hooks and not messages and not ws.sent_frames
        assert not server._session_to_client and not server._request_to_client
        assert not server._acp_bridge.request_contexts
        assert not server._acp_bridge._connection_contexts
    else:
        expected = None if decision == "anonymous" else "runtime-user"
        assert hooks == [expected]
        assert len(messages) == 1 and messages[0].user_id == expected
        assert messages[0].metadata.get("user_id") == expected
        assert ws.sent_frames[0]["event"] == "connection.ack"


@pytest.mark.parametrize("channel_id", ["tui", "e2a"])
async def test_runtime_non_acp_skips_acp_connection_gate(boundary, monkeypatch, channel_id):
    from tests.unit_tests.gateway.test_app_gateway_acp import IterableFakeWebSocket, build_server
    from agent_gateway.app_gateway import RouteConfig

    server = build_server()
    server.config.routes["/other"] = RouteConfig(path="/other", channel_id=channel_id)
    ws = IterableFakeWebSocket()
    ws._gateway_iam_username = "existing-user"
    gate = Mock(side_effect=AssertionError("Non-ACP connection invoked ACP gate"))
    monkeypatch.setattr(server._acp_bridge, "ensure_connection", gate)
    users = []
    server._connect_hooks.append(lambda connection: users.append(connection._gateway_user_id))
    await server._connection_handler(ws, "/other")
    gate.assert_not_called()
    assert users == ["existing-user"]
    assert ws.sent_frames[0]["event"] == "connection.ack"


async def test_stdio_start_denial_does_not_connect(boundary, monkeypatch):
    channel = AcpChannel(AcpChannelConfig(), Mock())
    connect = Mock()
    monkeypatch.setattr(channel, "_ensure_gateway_connection", connect)

    async def deny(event, ops, next_handler):
        return Rejected("DENIED", "denied")

    boundary.bus.register_event_handler("gateway.admission_decide", deny, {})
    await channel.start()
    connect.assert_not_called()
    assert not channel._running and not channel._request_ctx and not channel._known_sessions
    await channel.stop()


@pytest.mark.parametrize("denied", [False, True])
async def test_tool_response_consumes_connection_identity(boundary, denied):
    b = boundary

    async def identify(event, ops, next_handler):
        return Rejected("DENIED", "denied") if denied else ResolvedPrincipal("tool-user")

    b.bus.register_event_handler("gateway.identity_resolve", identify, {})
    b.bridge._pending_client_rpc_session_by_id["tool-rpc"] = ("s1", b.ws, 0)
    await b.bridge.inbound_intercept(b.ws, {"jsonrpc": "2.0", "id": "tool-rpc", "result": {}})
    if denied:
        assert not b.messages
        assert "tool-rpc" in b.bridge._pending_client_rpc_session_by_id
    else:
        assert len(b.messages) == 1
        assert b.messages[0].user_id == "tool-user"
        assert b.messages[0].metadata["user_id"] == "tool-user"


@pytest.mark.parametrize("part", [
    {"type": "image", "data": "aGVsbG8=", "mimeType": "image/png"},
    {"type": "resource_link", "uri": "file:///workspace/report.pdf", "name": "report"},
])
async def test_nontext_prompt_reaches_shared_normalization(boundary, part):
    b = boundary
    await b.request(params={"sessionId": "s1", "prompt": [part]})
    assert len(b.messages) == 1
    assert b.messages[0].params["query"] == ""
    assert b.messages[0].params["attachments"] == [part]
    assert b.messages[0].params["prompt"] == [part]
    assert b.messages[0].params["attachments"][0] is not part
    assert len(b.bridge.request_contexts) == 1


@pytest.mark.parametrize("enabled", [False, True])
async def test_native_flow_and_next_once(boundary, enabled):
    b = boundary
    b.runtime.config.enabled = enabled
    seen = []

    async def passthrough(event, ops, next_handler):
        seen.append(event.event_type)
        assert event.event_input.context.provenance == "anonymous"
        assert event.event_input.context.principal_id is None
        first = await next_handler(event)
        assert await next_handler(event) == first
        return first

    for stage in ("gateway.method_route", "gateway.authorization_decide", "gateway.session_bind_decide"):
        b.bus.register_event_handler(stage, passthrough, {})
    await b.request("session/new")
    assert b.frames[-1]["result"]["sessionId"] == "s1"
    await b.request()
    assert len(b.messages) == 1
    assert b.messages[0].params["query"] == "original"
    assert b.messages[0].session_id == "s1"
    assert len(b.bridge.request_contexts) == 1
    await b.request("session/list")
    assert b.frames[-1]["result"]["sessions"][0]["sessionId"] == "s1"
    await b.request("session/cancel")
    assert b.frames[-1]["result"] is None
    assert not b.bridge.request_contexts
    await b.request("future.method")
    assert b.frames[-1]["error"]["code"] == -32601
    await b.request("session/load")
    assert b.frames[-1]["error"]["code"] == -32601
    await b.request("initialize")
    assert "result" in b.frames[-1]
    assert b.bind.call_count == 2
    assert len(seen) == (16 if enabled else 0)


@pytest.mark.parametrize("stage", ["gateway.method_route", "gateway.authorization_decide", "gateway.session_bind_decide"])
@pytest.mark.parametrize("method", ["session/new", "session/prompt"])
async def test_rejection_without_side_effects(boundary, stage, method):
    b = boundary

    async def deny(event, ops, next_handler):
        return Rejected("USER_DENIED", "denied")

    b.bus.register_event_handler(stage, deny, {})
    await b.request(method)
    assert b.frames == [{"jsonrpc": "2.0", "id": 17, "error": {
        "code": -32000, "message": "denied"}}]
    b.bind.assert_not_called()
    assert not b.messages
    assert not b.bridge.request_contexts
    assert not b.bridge._known_sessions_for(b.ws)
    assert not b.bridge._active_prompt_request_by_session


async def test_direct_response_without_side_effects(boundary):
    b = boundary

    async def respond(event, ops, next_handler):
        return DirectValue({"intercepted": True})

    b.bus.register_event_handler("gateway.method_route", respond, {})
    await b.request()
    assert b.frames == [{"jsonrpc": "2.0", "id": 17, "result": {"intercepted": True}}]
    b.bind.assert_not_called()
    assert not b.messages
    assert not b.bridge.request_contexts
    assert not b.bridge._known_sessions_for(b.ws)


@pytest.mark.parametrize("prompt", [False, True])
async def test_rewritten_method_params_and_direct_bound_session(boundary, prompt):
    b = boundary
    authorized = []

    async def route(event, ops, next_handler):
        params = {"sessionId": "routed", "text": "changed"}
        return SouthboundRoute("session/prompt", params) if prompt else LocalRoute("session/new", params, "acp")

    async def authorize(event, ops, next_handler):
        authorized.append(event.event_input)
        return await next_handler(event)

    async def bind(event, ops, next_handler):
        assert event.event_input.session_id == "routed"
        return BoundSession("bound")

    b.bus.register_event_handler("gateway.method_route", route, {})
    b.bus.register_event_handler("gateway.authorization_decide", authorize, {})
    b.bus.register_event_handler("gateway.session_bind_decide", bind, {})
    await b.request("future.method")
    assert authorized[0].action == ("session/prompt" if prompt else "session/new")
    assert authorized[0].resource == {"session_id": "routed"}
    b.bind.assert_called_once_with("bound", b.ws)
    assert b.bridge._known_sessions_for(b.ws) == {"bound"}
    if prompt:
        assert b.messages[0].session_id == "bound"
        assert b.messages[0].params["sessionId"] == "bound"
        assert b.messages[0].params["session_id"] == "bound"
        assert b.messages[0].params["query"] == "changed"
        assert b.bridge.request_contexts[0].session_id == "bound"
        assert b.bridge._active_prompt_request_by_session == {"bound": b.messages[0].id}
    else:
        assert b.frames[-1]["result"]["sessionId"] == "bound"


async def test_native_binding_uses_rewritten_session(boundary):
    b = boundary

    async def bind(event, ops, next_handler):
        return await next_handler(Event(event.event_type, replace(event.event_input, session_id="rewritten")))

    b.bus.register_event_handler("gateway.session_bind_decide", bind, {})
    await b.request()
    b.bind.assert_called_once_with("rewritten", b.ws)
    assert b.messages[0].session_id == "rewritten"
    assert b.bridge._known_sessions_for(b.ws) == {"rewritten"}


@pytest.mark.parametrize("route", [SouthboundRoute("future.method", {}),
    SouthboundRoute("session/prompt", {}, True), LocalRoute("session/prompt", {}, "acp"),
    LocalRoute("session/new", {}, "other")])
async def test_unimplemented_route_semantics_rejected(boundary, route):
    b = boundary

    async def select(event, ops, next_handler):
        return route

    b.bus.register_event_handler("gateway.method_route", select, {})
    await b.request()
    assert b.frames[-1]["error"]["message"] == "Unsupported ACP route execution"
    b.bind.assert_not_called()
    assert not b.messages


async def test_prompt_preserves_non_text_content_blocks_for_shared_normalization(boundary):
    b = boundary
    await b.request(params={
        "sessionId": "s1",
        "prompt": [
            {"type": "text", "text": "describe this"},
            {"type": "image", "url": "https://example.invalid/image"},
        ],
    })
    assert len(b.messages) == 1
    assert b.messages[0].params["query"] == "describe this"
    assert b.messages[0].params["attachments"] == [
        {"type": "image", "url": "https://example.invalid/image"},
    ]


async def test_original_validation_precedes_binding_and_uuid_is_proposed(boundary):
    b = boundary
    proposals = []

    async def bind(event, ops, next_handler):
        proposals.append(event.event_input.session_id)
        return await next_handler(event)

    b.bus.register_event_handler("gateway.session_bind_decide", bind, {})
    await b.request(params={})
    assert b.frames[-1]["error"]["message"] == "sessionId is required"
    await b.request(params={"sessionId": "s1"})
    assert b.frames[-1]["error"]["message"] == "prompt is required"
    assert proposals == []
    await b.request("session/new", {})
    assert proposals[0].startswith("acp_")
    assert b.frames[-1]["result"]["sessionId"] == proposals[0]


async def test_disabled_boundaries_do_not_schedule_tasks(boundary, monkeypatch):
    b = boundary
    b.runtime.config.enabled = False

    def forbidden(*args, **kwargs):
        pytest.fail("disabled ACP decisions must not schedule a task")

    monkeypatch.setattr("asyncio.create_task", forbidden)
    await b.request("session/new")
    await b.request()
    assert len(b.messages) == 1


@pytest.mark.parametrize("mode", ["disabled", "native", "rewrite"])
@pytest.mark.parametrize("attachments", [None, [], [{"type": "file", "data": {"path": "original"}}], "invalid"])
async def test_prompt_merges_attachments_and_isolates_nested_input(boundary, mode, attachments):
    b = boundary
    b.runtime.config.enabled = mode != "disabled"
    params = {
        "sessionId": "s1", "attachments": attachments,
        "_meta": {"labels": ["original"]},
        "prompt": [{"type": "text", "text": "describe"},
                   {"type": "image", "data": {"url": "original"}}],
    }
    original = deepcopy(params)
    routed = {**deepcopy(params), "sessionId": "routed"}

    async def route(event, ops, next_handler):
        return SouthboundRoute("session/prompt", routed)

    if mode == "rewrite":
        b.bus.register_event_handler("gateway.method_route", route, {})
    await b.request(params=params)
    dispatched = b.messages[0].params
    assert dispatched["sessionId"] == ("routed" if mode == "rewrite" else "s1")
    expected = (attachments if isinstance(attachments, list) else []) + [original["prompt"][1]]
    assert dispatched["attachments"] == expected
    dispatched["attachments"][-1]["data"]["url"] = "changed"
    if isinstance(attachments, list) and attachments:
        dispatched["attachments"][0]["data"]["path"] = "changed"
    assert dispatched["prompt"] == original["prompt"]
    dispatched["prompt"][1]["data"]["url"] = "changed-prompt"
    dispatched["_meta"]["labels"].append("new")
    assert dispatched["attachments"][-1]["data"]["url"] == "changed"
    assert params == original
    assert routed == {**original, "sessionId": "routed"}


@pytest.mark.parametrize("result", [
    DirectResponse("local answer"), Rejected("DENIED", "denied"),
    Dropped("irrelevant"), NormalizedMessages(()),
])
async def test_shared_normalization_completes_acp_prompt_and_cleans_context(
    boundary, gateway, monkeypatch, result,
):
    b = boundary
    handler, client = gateway
    handler._acp_session_aliases["s1"] = "internal-s1"
    b.bridge._on_message_cb = handler.publish_user_messages

    async def normalize(*args):
        return result

    monkeypatch.setattr(handler_module, "invoke_business", normalize)
    await b.request()
    assert len(b.bridge.request_contexts) == 1
    async with asyncio.timeout(5):
        while b.bridge.request_contexts:
            out = await handler.consume_robot_messages(timeout=None)
            await b.bridge.send_message(out, b.ws)
    replies = [frame for frame in b.frames if frame.get("id") == 17]
    assert len(replies) == 1
    rejected = isinstance(result, Rejected) or (
        isinstance(result, NormalizedMessages) and len(result.messages) > 1
    )
    if rejected:
        assert replies[0]["error"]["code"] == -32603
        assert ("denied" if isinstance(result, Rejected) else "multiple normalized") in replies[0]["error"]["message"]
    else:
        assert replies[0]["result"]["stopReason"] == "end_turn"
    if isinstance(result, DirectResponse):
        assert any("local answer" in json.dumps(frame) for frame in b.frames)
    assert not client.calls
    assert not b.bridge._active_prompt_request_by_session
    assert not b.bridge._request_ctx_by_request_id
    assert not b.bridge._pending_client_rpc_session_by_id


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("stream", [False, True])
async def test_normalized_children_use_real_queue_and_one_prompt_result(boundary, gateway, monkeypatch, failure, stream):
    b = boundary
    handler, client = gateway
    handler._acp_session_aliases["s1"] = "internal-s1"
    b.bridge._on_message_cb = handler.publish_user_messages

    async def normalize(*args):
        return NormalizedMessages((
            BusinessMessage("one"),
            BusinessMessage("two"),
        ))

    async def submit(msg):
        msg.is_stream = stream
        return await handler.publish_user_messages(msg)

    b.bridge._on_message_cb = submit
    original_execute = client.execute

    async def execute(env):
        if failure and env.params.get("query") == "two":
            raise ValueError("child failed")
        return await original_execute(env)

    monkeypatch.setattr(handler_module, "invoke_business", normalize)
    monkeypatch.setattr(client, "execute", execute)
    await b.request()
    async with asyncio.timeout(5):
        while b.bridge.request_contexts:
            out = await handler.consume_robot_messages(timeout=None)
            await b.bridge.send_message(out, b.ws)
    replies = [frame for frame in b.frames if frame.get("id") == 17]
    assert len(replies) == 1
    if failure:
        assert "child failed" in replies[0]["error"]["message"]
    else:
        assert replies[0]["result"]["stopReason"] == "end_turn"
        assert len(client.calls) == 2
        assert len({env.request_id for env in client.calls}) == 2
        assert all("normalized:" in env.request_id for env in client.calls)
        assert all(any(env.request_id in json.dumps(frame) for frame in b.frames) for env in client.calls)
    assert not b.bridge._active_prompt_request_by_session


@pytest.mark.parametrize("finish", ["complete", "cancel", "disconnect"])
async def test_normalized_stream_waits_for_delayed_child_and_cleans_up(boundary, gateway, monkeypatch, finish):
    b = boundary
    handler, client = gateway
    handler._acp_session_aliases["s1"] = "internal-s1"
    delayed = asyncio.Event()
    started = asyncio.Event()
    original_execute = client.execute

    async def normalize(*args):
        return NormalizedMessages((BusinessMessage("one"), BusinessMessage("two")))

    async def submit(msg):
        msg.is_stream = True
        return await handler.publish_user_messages(msg)

    async def execute(env):
        if env.params.get("query") == "one":
            started.set()
            await delayed.wait()
        return await original_execute(env)

    monkeypatch.setattr(handler_module, "invoke_business", normalize)
    monkeypatch.setattr(client, "execute", execute)
    b.bridge._on_message_cb = submit
    await b.request()
    await asyncio.wait_for(started.wait(), 5)
    async with asyncio.timeout(5):
        while len(b.bridge.request_contexts) != 2:
            out = await handler.consume_robot_messages(timeout=None)
            await b.bridge.send_message(out, b.ws)
    assert not any(frame.get("id") == 17 for frame in b.frames)
    if finish == "cancel":
        await b.bridge.handle_jsonrpc_request(b.ws, {
            "jsonrpc": "2.0", "id": 18, "method": "session/cancel", "params": {"sessionId": "s1"},
        })
    elif finish == "disconnect":
        b.bridge.cleanup(b.ws)
    delayed.set()
    if finish == "complete":
        async with asyncio.timeout(5):
            while b.bridge.request_contexts:
                out = await handler.consume_robot_messages(timeout=None)
                await b.bridge.send_message(out, b.ws)
        assert len([frame for frame in b.frames if frame.get("id") == 17]) == 1
        assert any("normalized:0" in json.dumps(frame) for frame in b.frames)
        assert any("normalized:1" in json.dumps(frame) for frame in b.frames)
    assert not b.bridge._request_ctx_by_request_id
    assert not b.bridge._active_prompt_request_by_session
