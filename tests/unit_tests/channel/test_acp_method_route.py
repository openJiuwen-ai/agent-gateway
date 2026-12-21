# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ACP JSON-RPC requests consume the method-route business decision."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.protocol.acp.acp_connect import AcpGatewayBridge
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import DirectValue, LocalRoute, Rejected, SouthboundRoute
from agent_gateway.extensions_v2.business_runtime import register_business_events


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

    b.bus.register_event_handler("gateway.method_route", passthrough, {})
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
    await b.request("initialize")
    assert "result" in b.frames[-1]
    assert b.bind.call_count == 2
    assert seen == (["gateway.method_route"] * 6 if enabled else [])


@pytest.mark.parametrize("stage", ["gateway.method_route", "gateway.authorization_decide"])
async def test_rejection_without_side_effects(boundary, stage):
    b = boundary

    async def deny(event, ops, next_handler):
        return Rejected("USER_DENIED", "denied")

    b.bus.register_event_handler(stage, deny, {})
    await b.request("session/prompt")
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
    assert not b.bridge._active_prompt_request_by_session


@pytest.mark.parametrize(("route", "method"), [
    (SouthboundRoute("future.method", {}), "future.method"),
    (SouthboundRoute("session/prompt", {}, True), "session/prompt"),
    (LocalRoute("session/prompt", {}, "acp"), "session/prompt"),
    (LocalRoute("session/new", {}, "other"), "session/new"),
])
async def test_unimplemented_route_semantics_rejected(boundary, route, method):
    b = boundary

    async def select(event, ops, next_handler):
        return route

    b.bus.register_event_handler("gateway.method_route", select, {})
    await b.request(method)
    assert b.frames[-1]["error"]["code"] == -32000
    assert b.frames[-1]["error"]["message"] == "Unsupported ACP route execution"
    b.bind.assert_not_called()
    assert not b.messages
    assert not b.bridge.request_contexts
    assert not b.bridge._known_sessions_for(b.ws)
    assert not b.bridge._active_prompt_request_by_session


async def test_invalid_route_shape_rejected(boundary):
    b = boundary

    async def select(event, ops, next_handler):
        return LocalRoute("session/prompt", ["not", "a", "dict"], "acp")

    b.bus.register_event_handler("gateway.method_route", select, {})
    await b.request()
    assert b.frames[-1]["error"]["code"] == -32000
    assert b.frames[-1]["error"]["message"] == "invalid method route params"
    b.bind.assert_not_called()
    assert not b.messages
    assert not b.bridge.request_contexts


@pytest.mark.parametrize(("error", "code", "message"), [
    (ValueError("secret invalid value"), -32000, "ACP connection decision failed"),
    (RuntimeError("secret internal path /tmp/private"), -32000, "ACP connection decision failed"),
])
async def test_business_exception_does_not_leak_details(boundary, monkeypatch, error, code, message):
    b = boundary
    calls = 0

    async def boom(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise error

    monkeypatch.setattr(
        "agent_gateway.channel_manager.protocol.acp.acp_connect.invoke_business", boom,
    )
    await b.request()
    assert b.frames[-1]["error"]["code"] == code
    assert b.frames[-1]["error"]["message"] == message
    assert "secret" not in b.frames[-1]["error"]["message"]
    # 瞬时内部错误不应被缓存为永久拒绝，下一次请求仍需重新判定。
    await b.request()
    assert calls == 2
