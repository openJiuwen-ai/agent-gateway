# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP session binding executes inside the replaceable business boundary."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_http_dispatch as dispatch
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import BoundSession, Rejected
from agent_gateway.extensions_v2.business_runtime import register_business_events


@pytest.fixture
def http_entry(monkeypatch):
    captured = {}
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())

    async def invoke(_channel, **kwargs):
        captured.update(kwargs)

    async def intercept(**kwargs):
        return False, kwargs["params"], None

    monkeypatch.setattr(dispatch, "invoke_web_request", invoke)
    monkeypatch.setattr(dispatch, "_intercept_http_dispatch", intercept)
    monkeypatch.setattr(dispatch, "is_enterprise", lambda: False)
    monkeypatch.setattr(dispatch, "user_plane_gates_method", lambda method: False)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    return channel, captured


async def install_handler(monkeypatch, handler):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    bus.register_event_handler("gateway.session_bind_decide", handler, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


async def test_http_bind_native_uses_changed_session_and_params(monkeypatch, http_entry):
    channel, captured = http_entry
    real_bind = dispatch.bind_http_session
    bind = Mock(wraps=real_bind)
    monkeypatch.setattr(dispatch, "bind_http_session", bind)

    async def handler(event, ops, next_handler):
        assert bind.call_count == 0
        changed = replace(
            event.event_input,
            session_id="changed-session",
            metadata={"params": {"session_id": "stale", "user_id": "changed-user", "mode": "agent"}},
        )
        first = await next_handler(Event(event.event_type, changed))
        assert await next_handler(Event(event.event_type, changed)) is first
        return first

    await install_handler(monkeypatch, handler)
    outbound, _, sid = await dispatch.dispatch_http_request(
        channel, method="chat.send",
        params={"session_id": "original", "content": "hello", "user_id": "original-user"},
        headers={"X-Session-Id": "header-session"},
    )
    assert bind.call_count == 1
    assert bind.call_args.args[1]["session_id"] == "changed-session"
    assert bind.call_args.args[1]["user_id"] == "changed-user"
    assert sid == outbound.session_id == captured["session_id"] == "changed-session"
    assert captured["params"] == {
        "session_id": "changed-session", "user_id": "changed-user", "mode": "agent", "content": "hello",
    }
    assert captured["user_message"].session_id == "changed-session"
    await channel.unregister_request_outbound(outbound)


async def test_http_bind_direct_result_skips_native_and_hides_credentials(monkeypatch, http_entry):
    channel, captured = http_entry
    bind = Mock(side_effect=AssertionError("native binding must not execute"))
    monkeypatch.setattr(dispatch, "bind_http_session", bind)

    async def handler(event, ops, next_handler):
        value = event.event_input
        assert value.session_id == "conversation"
        assert value.context.principal_id is None
        assert value.metadata == {"params": {"session_id": "conversation", "mode": "agent"}}
        assert "secret" not in repr(value)
        return BoundSession("replacement", metadata={"params": {"session_id": "replacement", "mode": "agent"}})

    await install_handler(monkeypatch, handler)
    outbound, _, sid = await dispatch.dispatch_http_request(
        channel, method="chat.send",
        params={"session_id": "conversation", "mode": "agent", "content": "hello", "api_key": "secret-param"},
        headers={"Authorization": "Bearer secret-header", "X-Auth-Session": "secret-login"},
    )
    bind.assert_not_called()
    assert sid == captured["params"]["session_id"] == "replacement"
    assert captured["params"]["api_key"] == "secret-param"
    assert captured["authorization"] == "Bearer secret-header"
    assert captured["user_message"].metadata.get("auth_session") != "replacement"
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize("use_sse", [False, True])
async def test_http_bind_rejected_uses_protocol_error(monkeypatch, http_entry, use_sse):
    channel, captured = http_entry
    bind = Mock(side_effect=AssertionError("rejection must precede binding"))
    monkeypatch.setattr(dispatch, "bind_http_session", bind)

    async def handler(event, ops, next_handler):
        return Rejected("FORBIDDEN", "session denied")

    await install_handler(monkeypatch, handler)
    outbound, rid, sid = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={"session_id": "existing"}, request_id="request",
        use_sse=use_sse,
    )
    bind.assert_not_called()
    assert not captured
    frame = await outbound._frames.get()
    assert frame == {"type": "res", "id": rid, "ok": False, "payload": {},
                     "error": "session denied", "code": "FORBIDDEN"}
    assert sid == "existing"
    assert outbound.closed is use_sse
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize(
    "method, params, bind_param",
    [
        ("chat.send", {"content": "hello"}, True),
        ("chat.send", {"session_id": "body", "content": "hello"}, True),
        ("session.create", {"mode": "agent"}, True),
        ("session.list", {"user_id": "user"}, True),
        ("settings.get", {"user_id": "user"}, False),
    ],
)
async def test_http_bind_default_matches_original(monkeypatch, http_entry, method, params, bind_param):
    channel, captured = http_entry
    monkeypatch.setattr("agent_gateway.channel_manager.web.outbound.uuid.uuid4", lambda: SimpleNamespace(hex="a" * 32))
    expected_sid, expected_params = dispatch.bind_http_session(method, params, bind_param=bind_param)
    outbound, _, sid = await dispatch.dispatch_http_request(
        channel, method=method, params=params, bind_session_param=bind_param,
    )
    assert sid == outbound.session_id == expected_sid
    assert captured["params"] == expected_params
    await channel.unregister_request_outbound(outbound)
