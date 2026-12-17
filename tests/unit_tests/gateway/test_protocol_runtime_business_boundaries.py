# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TUI business decisions are consumed before transport registration."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.routing.protocol_runtime import RouteConfig
from agent_gateway.extensions_v2 import assembly, business_runtime
from agent_gateway.extensions_v2.business_models import DirectValue, LocalRoute, Rejected, SouthboundRoute
from agent_gateway.extensions_v2.business_runtime import register_business_events


@pytest.fixture
async def boundary(monkeypatch):
    bus = ExtensionEventBus()
    register_business_events(bus)
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    extension = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: extension)
    monkeypatch.setenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", "1")
    from agent_gateway.app_gateway import GatewayServer, GatewayServerConfig
    local = AsyncMock()
    channel = SimpleNamespace(register_ws=AsyncMock())
    route = RouteConfig(
        path="/tui", channel_id="tui", forward_methods=frozenset({"chat.send"}),
        forward_no_local_handler_methods=frozenset({"chat.send"}),
        local_handlers={"session.list": local, "chat.send": local}, ws_channel=channel,
    )
    server = GatewayServer(GatewayServerConfig(routes={"/tui": route}), SimpleNamespace())
    forwarded = []
    server.on_message(forwarded.append)
    frames = []
    async def send(raw):
        frames.append(json.loads(raw))
    ws = SimpleNamespace(send=send, closed=False, request_headers={})
    server._bind_request_session = AsyncMock()
    async def request(method="chat.send", **overrides):
        data = {"type": "req", "id": "client-1", "method": method,
                "params": {"session_id": "s1", "query": "original"}, "timeout_ms": 1234}
        data.update(overrides)
        await server._handle_raw_message(ws, json.dumps(data), "/tui", route)
    return SimpleNamespace(bus=bus, extension=extension, server=server, route=route,
                           local=local, channel=channel, forwarded=forwarded,
                           frames=frames, request=request)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("method", ["chat.send", "session.list", "future.method"])
async def test_native_and_next_preserve_execution(boundary, enabled, method):
    b = boundary
    b.extension.config.enabled = enabled
    seen = []
    async def passthrough(event, ops, next_handler):
        seen.append(event.event_type)
        return await next_handler(event)
    for name in ("gateway.method_route", "gateway.authorization_decide"):
        b.bus.register_event_handler(name, passthrough, {})
    await b.request(method)
    assert seen == (["gateway.method_route", "gateway.authorization_decide"] if enabled else [])
    if method == "session.list":
        b.local.assert_awaited_once()
        assert b.forwarded == []
        b.channel.register_ws.assert_not_awaited()
    else:
        assert len(b.forwarded) == 1
        msg = b.forwarded[0]
        assert msg.id.startswith("tui-forward-")
        assert b.server._tui_request_origins[msg.id].client_id == "client-1"
        assert msg.metadata["client_timeout_ms"] == 1234
        assert len(b.server._request_to_client) == 1
        b.channel.register_ws.assert_awaited_once()
        b.local.assert_not_awaited()
        if method == "chat.send":
            b.server._bind_request_session.assert_awaited_once()
            assert b.server._bind_request_session.await_args.args[1] == "s1"


@pytest.mark.parametrize("local", [False, True])
async def test_rewrite_is_executed_and_authorized(boundary, local):
    b = boundary
    async def rewrite(event, ops, next_handler):
        params = {"session_id": "changed", "query": "rewritten"}
        return LocalRoute("session.list", params, "tui") if local else SouthboundRoute("future.changed", params)
    async def authorize(event, ops, next_handler):
        assert event.event_input.resource["session_id"] == "changed"
        assert event.event_input.action == ("session.list" if local else "future.changed")
        return await next_handler(event)
    b.bus.register_event_handler("gateway.method_route", rewrite, {})
    b.bus.register_event_handler("gateway.authorization_decide", authorize, {})
    await b.request()
    if local:
        b.local.assert_awaited_once()
        assert b.local.call_args.args[2]["query"] == "rewritten"
        assert not b.forwarded
    else:
        assert b.forwarded[0].session_id == "changed"
        assert b.forwarded[0].params["query"] == "rewritten"
        assert b.forwarded[0].req_method == "future.changed"
        b.local.assert_not_awaited()


@pytest.mark.parametrize("stage", ["gateway.method_route", "gateway.authorization_decide"])
@pytest.mark.parametrize("method", ["chat.send", "session.list", "session.switch"])
async def test_rejection_has_no_transport_side_effects(boundary, stage, method):
    b = boundary
    async def deny(event, ops, next_handler):
        return Rejected("USER_DENIED", "denied")
    b.bus.register_event_handler(stage, deny, {})
    await b.request(method)
    assert b.frames[0]["code"] == "USER_DENIED"
    assert not b.forwarded
    b.local.assert_not_awaited()
    b.channel.register_ws.assert_not_awaited()
    b.server._bind_request_session.assert_not_awaited()
    assert not b.server._request_to_client
    assert not b.server._tui_request_origins
    assert not b.server._pending_tui_switches


async def test_direct_response_replies_without_original_action(boundary):
    b = boundary
    async def respond(event, ops, next_handler):
        return DirectValue({"intercepted": True})
    b.bus.register_event_handler("gateway.method_route", respond, {})
    await b.request("session.switch")
    assert b.frames[0]["id"] == "client-1"
    assert b.frames[0]["payload"] == {"intercepted": True}
    assert not b.forwarded
    assert not b.server._request_to_client
    assert not b.server._pending_tui_switches
    b.channel.register_ws.assert_not_awaited()
    b.server._bind_request_session.assert_not_awaited()


async def test_business_failure_returns_error_frame(boundary, monkeypatch):
    b = boundary

    async def boom(*args, **kwargs):
        raise RuntimeError("extension runtime failed")

    monkeypatch.setattr(business_runtime, "invoke_business", boom)
    await b.request()
    assert b.frames[0]["ok"] is False
    assert b.frames[0]["code"] == "INTERNAL_ERROR"
    assert not b.forwarded
    b.local.assert_not_awaited()
    b.channel.register_ws.assert_not_awaited()
    assert not b.server._request_to_client
    assert not b.server._tui_request_origins


@pytest.mark.parametrize("stage", ["gateway.method_route", "gateway.authorization_decide"])
async def test_invalid_decision_returns_error_frame(boundary, monkeypatch, stage):
    b = boundary
    calls = []

    async def weird(event_type, value, native, **kwargs):
        calls.append(event_type)
        if event_type == "gateway.method_route" and stage != "gateway.method_route":
            return LocalRoute("session.list", dict(value.params), "tui")
        return object()

    monkeypatch.setattr(business_runtime, "invoke_business", weird)
    await b.request()
    assert calls == (
        ["gateway.method_route"]
        if stage == "gateway.method_route"
        else ["gateway.method_route", "gateway.authorization_decide"]
    )
    assert b.frames[0]["ok"] is False
    assert b.frames[0]["code"] == "INTERNAL_ERROR"
    assert not b.forwarded
    b.local.assert_not_awaited()
    assert not b.server._request_to_client


@pytest.mark.parametrize(("route", "code"), [
    (LocalRoute("", {}, "tui"), "INTERNAL_ERROR"),
    (LocalRoute("session.list", [], "tui"), "NOT_SUPPORTED"),
])
async def test_invalid_route_shape_returns_error_frame(boundary, route, code):
    b = boundary

    async def weird(event, ops, next_handler):
        return route

    b.bus.register_event_handler("gateway.method_route", weird, {})
    await b.request()
    assert b.frames[0]["ok"] is False
    assert b.frames[0]["code"] == code
    assert not b.forwarded
    b.local.assert_not_awaited()
    assert not b.server._request_to_client


@pytest.mark.parametrize("enabled", [False, True])
async def test_native_unknown_switch_and_denied_code(boundary, monkeypatch, enabled):
    b = boundary
    b.extension.config.enabled = enabled
    monkeypatch.setenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", "0")
    await b.request("future.method")
    assert b.frames[-1]["error"] == "unknown method: future.method"
    assert not b.forwarded
    await b.request("admin.delete")
    assert b.frames[-1]["code"] == "METHOD_NOT_ALLOWED"
    assert not b.server._tui_request_origins


async def test_no_runtime_preserves_native_forward(boundary, monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    await boundary.request()
    assert len(boundary.forwarded) == 1
    boundary.local.assert_not_awaited()
    boundary.server._bind_request_session.assert_awaited_once()


async def test_continue_local_is_consumed_after_forward(boundary):
    b = boundary
    b.route.forward_no_local_handler_methods = frozenset()
    order = []
    async def rewrite(event, ops, next_handler):
        return SouthboundRoute("chat.send", {"session_id": "s1", "query": "changed"}, continue_local=True)
    b.bus.register_event_handler("gateway.method_route", rewrite, {})
    b.server.on_message(lambda msg: order.append("forward"))
    b.local.side_effect = lambda *args: order.append("local")
    await b.request()
    assert order == ["forward", "local"]
    assert b.local.call_args.args[2]["query"] == "changed"
    b.channel.register_ws.assert_awaited_once()
    b.server._bind_request_session.assert_awaited()
    assert b.server._bind_request_session.await_args.args[1] == "s1"


async def test_continue_local_does_not_bypass_forward_no_local_guard(boundary):
    b = boundary

    async def rewrite(event, ops, next_handler):
        return SouthboundRoute("chat.send", {"session_id": "s1", "query": "changed"}, continue_local=True)

    b.bus.register_event_handler("gateway.method_route", rewrite, {})
    await b.request()
    assert len(b.forwarded) == 1
    b.local.assert_not_awaited()
    assert not b.frames


async def test_continue_local_does_not_bypass_forward_unknown_guard(boundary):
    b = boundary

    async def rewrite(event, ops, next_handler):
        return SouthboundRoute("future.method", {"session_id": "s1"}, continue_local=True)

    b.bus.register_event_handler("gateway.method_route", rewrite, {})
    await b.request("future.method")
    assert len(b.forwarded) == 1
    b.local.assert_not_awaited()
    assert not b.frames


async def test_acp_interceptor_remains_before_business_boundaries(boundary):
    b = boundary
    b.route.channel_id = "acp"
    b.server._acp_bridge = SimpleNamespace(
        handle_jsonrpc_request=AsyncMock(return_value=False), is_jsonrpc_request=lambda data: False,
    )
    b.route.inbound_interceptor = AsyncMock(return_value=True)
    async def fail_if_reached(event, ops, next_handler):
        pytest.fail("ACP must not enter TUI boundary")
    b.bus.register_event_handler("gateway.method_route", fail_if_reached, {})
    await b.request()
    b.route.inbound_interceptor.assert_awaited_once()
    assert not b.forwarded
    assert not b.frames
