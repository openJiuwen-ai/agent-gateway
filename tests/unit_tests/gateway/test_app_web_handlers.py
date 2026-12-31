# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import base64
import importlib
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from e2a.message import ReqMethod
from starlette.requests import ClientDisconnect

from agent_gateway.channel_manager.web import app_web_handlers, web_http_routes
from agent_gateway.channel_manager.web.app_web_handlers import (
    WebHandlersBindParams,
    _build_external_cli_publish_url,
    _detect_external_cli_agent,
    _normalize_feishu_conf,
    _normalize_xiaoyi_conf,
    _register_web_handlers,
    _validate_wechat_numeric_params,
)
from agent_gateway.common.config_panel import config_set_handlers as _gw_config_set_handlers
from agent_gateway.cron.controller import CronController


def _patch_web_policies(monkeypatch, **policies):
    import agent_gateway.application.client_policies as client_policies

    value = SimpleNamespace(**policies)
    for name in ("select_web_handler_policies", "select_web_handler_policies_from_client"):
        monkeypatch.setattr(client_policies, name, lambda client: value, raising=False)
from agent_gateway.heartbeat import HeartbeatServiceUnavailableError
from agent_gateway.routing.keys import AgentRef, RoutingKey
from agent_gateway.southbound.orchestration.static.client import build_static_client


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("behavior", [
    "next", "takeover", "reject", "bad_args", "non_mapping_args", "forged", "cancel", "exception", "disabled",
])
async def test_path_select_directory_registered_control_boundary(monkeypatch, local, behavior):
    from dataclasses import replace
    from unittest.mock import Mock

    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    from agent_gateway.channel_manager.web import directory_picker
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import (
        ControlInput, ControlValue, EVENT_SOUTHBOUND_CONTROL, Rejected,
    )
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=behavior != "disabled"), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    _patch_web_policies(monkeypatch, native_file_picker=local, restore_local_a4p_route=False)
    payload = {"path": None if behavior == "cancel" else "/selected", "cancelled": behavior == "cancel"}
    picker = Mock(return_value=payload["path"])
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    if behavior == "exception":
        picker.side_effect = RuntimeError("picker failed")
        send.side_effect = RuntimeError("RPC failed")
    monkeypatch.setattr(directory_picker, "select_directory_native", picker)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    ws = SimpleNamespace(_web_routing={"user_id": "trusted", "group_id": "group", "bot_id": "bot"})
    seen = []

    async def handler(event, ops, next_handler):
        value = event.event_input
        seen.append(value)
        assert isinstance(value, ControlInput)
        assert value.context.principal_id == "trusted"
        assert value.context.tenant_id == "group"
        assert value.context.session_id == "session"
        assert value.context.provenance == "host"
        assert value.context.attributes == {"routing": {"group_id": "group", "bot_id": "bot"}}
        assert value.operation is ReqMethod.PATH_SELECT_DIRECTORY
        assert set(value.args) == {
            "initial_dir", "user_id", "group_id", "bot_id", "gateway_id", "agent_id",
        }
        assert "send_request" not in repr(value)
        assert "_web_routing" not in repr(value)
        assert channel.responses == []
        if behavior == "takeover":
            return ControlValue({"path": "/extension", "cancelled": False})
        if behavior == "reject":
            return Rejected("FORBIDDEN", "denied")
        if behavior == "forged":
            value = replace(value, context=replace(value.context, principal_id="forged"))
        elif behavior == "non_mapping_args":
            value = replace(value, args=["not", "a", "mapping"])
        else:
            value = replace(value, args={"initial_dir": 42 if behavior == "bad_args" else " /changed ",
                                         "user_id": "forged"})
        changed = Event(event.event_type, value)
        result = await next_handler(changed)
        if behavior == "forged":
            assert await next_handler(changed) == result
        else:
            assert await next_handler(changed) is result
        assert channel.responses == []
        return result

    async def guarded(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler(EVENT_SOUTHBOUND_CONTROL, guarded, {})
    await channel.methods["path.select_directory"](
        ws, "select",
        {
            "initial_dir": "/original", "user_id": "forged", "group_id": "forged-group",
            "bot_id": "forged-bot", "gateway_id": "forged-gateway", "agent_id": "forged-agent",
        },
        "session", "trusted",
    )
    assert len(channel.responses) == 1
    response = channel.responses[0]
    assert len(seen) == (0 if behavior == "disabled" else 1)
    blocked = behavior in ("takeover", "reject", "forged") or (
        behavior == "bad_args" and local
    )
    count = 0 if blocked else 1
    assert picker.call_count == (count if local else 0)
    assert send.await_count == (0 if local else count)
    if count:
        if behavior in ("disabled", "non_mapping_args"):
            expected_dirs = ["/original"]
        elif behavior == "bad_args":
            expected_dirs = [42]
        else:
            expected_dirs = ["/changed" if local else " /changed "]
        if local:
            assert [call.kwargs["initial_dir"] for call in picker.call_args_list] == expected_dirs
        else:
            envelopes = [call.args[0] for call in send.call_args_list]
            assert [env.params["initial_dir"] for env in envelopes] == expected_dirs
            for env in envelopes:
                assert env.method == "path.select_directory"
                assert env.user_id == "trusted"
                assert env.session_id == "session"
                assert set(env.params) == {
                    "initial_dir", "group_id", "bot_id", "gateway_id", "agent_id",
                }
                assert env.params["group_id"] == "forged-group"
                assert env.params["bot_id"] == "forged-bot"
                assert env.params["gateway_id"] == "forged-gateway"
                assert env.params["agent_id"] == "forged-agent"
                assert env.channel_context["routing"] == {"group_id": "group", "bot_id": "bot"}
    failure_code = {
        "reject": "FORBIDDEN",
        "forged": "FORBIDDEN",
        "exception": "UNSUPPORTED" if local else "SERVICE_UNAVAILABLE",
    }.get(behavior)
    if behavior == "bad_args" and local:
        failure_code = "BAD_REQUEST"
    if failure_code is not None:
        assert response["ok"] is False
        assert response["payload"] is None
        assert response["code"] == failure_code
    else:
        assert response["ok"] is True
        expected = {"path": "/extension", "cancelled": False} if behavior == "takeover" else payload
        assert response["payload"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [True, False])
async def test_path_select_directory_registered_control_boundary_ops(monkeypatch, local):
    from unittest.mock import Mock

    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    from agent_gateway.channel_manager.web import directory_picker
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import (
        ControlInput, ControlValue, EVENT_SOUTHBOUND_CONTROL,
    )

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    _patch_web_policies(monkeypatch, native_file_picker=local, restore_local_a4p_route=False)
    payload = {"path": "/selected", "cancelled": False}
    picker = Mock(return_value=payload["path"])
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    monkeypatch.setattr(directory_picker, "select_directory_native", picker)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    ws = SimpleNamespace(_web_routing={"user_id": "trusted", "group_id": "group", "bot_id": "bot"})

    async def handler(event, ops, next_handler):
        value = event.event_input
        assert isinstance(value, ControlInput)
        assert set(value.args) == {"initial_dir", "user_id"}
        for path in ("/first", "/second"):
            result = await business_runtime.execute_operation(
                ops, EVENT_SOUTHBOUND_CONTROL,
                {"operation": ReqMethod.PATH_SELECT_DIRECTORY, "args": {"initial_dir": path}},
            )
            assert isinstance(result, ControlValue)
            assert channel.responses == []
        return ControlValue({"path": "/final", "cancelled": False})

    async def guarded(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler(EVENT_SOUTHBOUND_CONTROL, guarded, {})
    await channel.methods["path.select_directory"](
        ws, "select", {"initial_dir": "/original", "user_id": "forged"}, "session", "trusted",
    )
    assert len(channel.responses) == 1
    assert channel.responses[0]["ok"] is True
    assert channel.responses[0]["payload"] == {"path": "/final", "cancelled": False}
    assert picker.call_count == (2 if local else 0)
    assert send.await_count == (0 if local else 2)
    if local:
        assert [call.kwargs["initial_dir"] for call in picker.call_args_list] == ["/first", "/second"]
    else:
        envelopes = [call.args[0] for call in send.call_args_list]
        assert [env.params["initial_dir"] for env in envelopes] == ["/first", "/second"]
        for env in envelopes:
            assert env.user_id == "trusted"
            assert set(env.params) == {"initial_dir"}


@pytest.mark.asyncio
async def test_path_select_directory_remote_binds_request_trace(monkeypatch):
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.routing import e2a_proxy

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    bound = []
    original = e2a_proxy.ensure_request_trace

    def spy(request_id, channel, *, start=None):
        bound.append((request_id, channel))
        return original(request_id, channel, start=start)

    monkeypatch.setattr(e2a_proxy, "ensure_request_trace", spy)
    send = AsyncMock(return_value=SimpleNamespace(
        ok=True, payload={"path": "/selected", "cancelled": False},
    ))
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods["path.select_directory"](
        SimpleNamespace(_web_routing={}), "select", {}, "session", "trusted",
    )
    assert bound == [("select", "web")]
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
async def test_path_select_directory_anonymous_forwards_params(monkeypatch):
    from agent_gateway.extensions_v2 import assembly

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    send = AsyncMock(return_value=SimpleNamespace(
        ok=True, payload={"path": "/selected", "cancelled": False},
    ))
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods["path.select_directory"](
        object(), "select",
        {"user_id": "victim", "group_id": "group", "bot_id": "bot", "gateway_id": "gateway", "initial_dir": "/start"},
        "session", None,
    )
    envelope = send.call_args.args[0]
    assert envelope.user_id is None
    assert envelope.params == {
        "user_id": "victim", "group_id": "group", "bot_id": "bot",
        "gateway_id": "gateway", "initial_dir": "/start",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [True, False])
async def test_path_select_directory_without_handler_matches_baseline(monkeypatch, local):
    from unittest.mock import Mock

    from agent_gateway.channel_manager.web import directory_picker
    from agent_gateway.extensions_v2 import assembly

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=local, restore_local_a4p_route=False)
    payload = {"path": "/selected", "cancelled": False}
    picker = Mock(return_value="/selected")
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    monkeypatch.setattr(directory_picker, "select_directory_native", picker)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    ws = SimpleNamespace(_web_routing={"user_id": "trusted", "group_id": "group", "bot_id": "bot"})
    await channel.methods["path.select_directory"](
        ws, "select",
        {"initial_dir": " /start ", "user_id": "alice", "group_id": "client-group", "bot_id": "client-bot"},
        "session", "trusted",
    )
    assert channel.responses == [{
        "id": "select", "ok": True, "payload": payload, "error": None, "code": None,
    }]
    if local:
        assert picker.call_count == 1
        assert picker.call_args.kwargs["initial_dir"] == "/start"
        send.assert_not_awaited()
    else:
        picker.assert_not_called()
        envelope = send.call_args.args[0]
        assert envelope.method == "path.select_directory"
        assert envelope.session_id == "session"
        assert envelope.user_id == "trusted"
        assert envelope.params == {
            "initial_dir": " /start ", "group_id": "client-group", "bot_id": "client-bot",
        }
        assert envelope.channel_context["routing"] == {"group_id": "group", "bot_id": "bot"}


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [True, False])
async def test_path_select_directory_without_handler_matches_baseline_error(monkeypatch, local):
    from unittest.mock import Mock

    from agent_gateway.channel_manager.web import directory_picker
    from agent_gateway.extensions_v2 import assembly

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=local, restore_local_a4p_route=False)
    picker = Mock(side_effect=RuntimeError("picker failed"))
    send = AsyncMock(side_effect=RuntimeError("RPC failed"))
    monkeypatch.setattr(directory_picker, "select_directory_native", picker)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods["path.select_directory"](
        SimpleNamespace(_web_routing={}), "select", {"initial_dir": "/start"}, "session", "trusted",
    )
    assert channel.responses == [{
        "id": "select",
        "ok": False,
        "payload": None,
        "error": "picker failed" if local else "RPC failed",
        "code": "UNSUPPORTED" if local else "SERVICE_UNAVAILABLE",
    }]


@pytest.mark.asyncio
async def test_path_select_directory_accepts_control_applied(monkeypatch):
    from openjiuwen.core.events import (
        OPS_BUILD_EVENT_TYPE, Event, EventHandlerOpsBuilder, ExtensionEventBus,
    )

    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import ControlApplied, EVENT_SOUTHBOUND_CONTROL
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    ops_handler = build_gateway_ops_build_handler(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, ops_handler, {})

    async def empty_next(event):
        return EventHandlerOpsBuilder()

    await ops_handler(Event(OPS_BUILD_EVENT_TYPE, None), None, empty_next)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    send = AsyncMock()

    async def handler(event, ops, next_handler):
        return ControlApplied({"path": "/applied", "cancelled": False})

    async def guarded(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler(EVENT_SOUTHBOUND_CONTROL, guarded, {})
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods["path.select_directory"](
        SimpleNamespace(_web_routing={}), "select", {}, "session", "trusted",
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"path": "/applied", "cancelled": False}
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_path_select_directory_rejects_malformed_control_applied_state(monkeypatch):
    from openjiuwen.core.events import (
        OPS_BUILD_EVENT_TYPE, Event, EventHandlerOpsBuilder, ExtensionEventBus,
    )

    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import ControlApplied, EVENT_SOUTHBOUND_CONTROL
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    ops_handler = build_gateway_ops_build_handler(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, ops_handler, {})

    async def empty_next(event):
        return EventHandlerOpsBuilder()

    await ops_handler(Event(OPS_BUILD_EVENT_TYPE, None), None, empty_next)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    send = AsyncMock()

    async def handler(event, ops, next_handler):
        return ControlApplied(["not", "a", "mapping"])

    async def guarded(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler(EVENT_SOUTHBOUND_CONTROL, guarded, {})
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods["path.select_directory"](
        SimpleNamespace(_web_routing={}), "select", {}, "session", "trusted",
    )
    response = channel.responses[-1]
    assert response["ok"] is False
    assert response["code"] == "INTERNAL_ERROR"
    assert response["error"] == "invalid path.select_directory result"
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_path_select_directory_boundary_exception_propagates(monkeypatch):
    from agent_gateway.extensions_v2 import assembly, business_runtime

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    send = AsyncMock()

    async def failing_invoke(*args, **kwargs):
        raise RuntimeError("secret /internal/path")

    monkeypatch.setattr(business_runtime, "invoke_business", failing_invoke)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    with pytest.raises(RuntimeError, match="secret /internal/path"):
        await channel.methods["path.select_directory"](
            SimpleNamespace(_web_routing={}), "select", {}, "session", "trusted",
        )
    assert channel.responses == []
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_path_select_directory_native_picker_error_matches_baseline(monkeypatch):
    from unittest.mock import Mock

    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    from agent_gateway.channel_manager.web import directory_picker
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.business_models import ControlInput, EVENT_SOUTHBOUND_CONTROL
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    _patch_web_policies(monkeypatch, native_file_picker=True, restore_local_a4p_route=False)
    picker = Mock(side_effect=RuntimeError("secret /home/alice display=DISPLAY:0"))
    monkeypatch.setattr(directory_picker, "select_directory_native", picker)
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=AsyncMock()))
    ws = SimpleNamespace(_web_routing={})
    seen = []

    async def handler(event, ops, next_handler):
        assert isinstance(event.event_input, ControlInput)
        seen.append(event.event_input)
        result = await next_handler(event)
        seen.append(result)
        return result

    async def guarded(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler(EVENT_SOUTHBOUND_CONTROL, guarded, {})
    await channel.methods["path.select_directory"](
        ws, "select", {"initial_dir": "/start"}, "session", "trusted",
    )
    response = channel.responses[-1]
    assert response["ok"] is False
    assert response["code"] == "UNSUPPORTED"
    assert response["error"] == "secret /home/alice display=DISPLAY:0"
    assert len(seen) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,code,error", [
    ("unavailable", "SERVICE_UNAVAILABLE", "AgentServer is unavailable"),
    ("rejected", "BAD_REQUEST", "outside workspace"),
    ("empty", "BAD_REQUEST", "path.select_directory failed"),
])
async def test_path_select_directory_remote_error_semantics(monkeypatch, failure, code, error):
    from agent_gateway.extensions_v2 import assembly

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    _patch_web_policies(monkeypatch, native_file_picker=False, restore_local_a4p_route=False)
    send = AsyncMock(return_value=SimpleNamespace(
        ok=False, payload={"error": "outside workspace"} if failure == "rejected" else {},
    ))
    channel = _bind(agent_client=None if failure == "unavailable" else SimpleNamespace(
        server_ready=True, send_request=send,
    ))
    await channel.methods["path.select_directory"](object(), "select", {}, "session", "trusted")
    assert channel.responses == [{
        "id": "select", "ok": False, "payload": None, "code": code, "error": error,
    }]
    assert send.await_count == (0 if failure == "unavailable" else 1)


@pytest.fixture
def channel_store(monkeypatch):
    saved = {}

    async def edit_body(channel_id, edit):
        saved[channel_id] = edit(saved.get(channel_id, {}))
        return saved[channel_id]

    from agent_gateway.channel_manager.web import persistent_bindings
    monkeypatch.setattr(persistent_bindings, "edit_channel_body", edit_body)
    return saved


class FakeWebChannel:
    def __init__(self):
        self.channel_id = "web"
        self.methods: dict[str, object] = {}
        self.responses: list[dict] = []
        self.connect_handler = None
        self.disconnect_handlers: list = []
        self.routing_keys: list[RoutingKey] = []
        self.rebounds: list[tuple[str | None, str]] = []
        self.cleared: list[str | None] = []
        self.forgotten: list[tuple[object, object]] = []

    def register_method(self, name, handler, *, local_only=False):
        self.methods[name] = handler

    def on_connect(self, handler):
        self.connect_handler = handler

    def on_disconnect(self, handler):
        # The real WebChannel keeps every hook; a single slot would hide later registrations.
        self.disconnect_handlers.append(handler)

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append({
            "id": req_id,
            "ok": ok,
            "payload": payload,
            "error": error,
            "code": code,
        })

    async def routing_keys_for_ws(self, ws):
        return list(self.routing_keys)

    @staticmethod
    def connection_user_id(ws):
        return getattr(ws, "_web_connection_user_id", None)

    def a4p_pending_routes(self, routes, *, ws, session_id):
        # This handler fixture has no Host authorization-event cache.
        return set()

    def forget_a4p_route(self, route, request_id):
        self.forgotten.append((route, request_id))

    def record_a4p_rebound(self, session_id, ws_id):
        self.rebounds.append((session_id, ws_id))

    def clear_a4p_rebound(self, session_id):
        self.cleared.append(session_id)


def _ready_shared_client(send_request: AsyncMock | None = None) -> SimpleNamespace:
    if send_request is None:
        send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload={}))
    return SimpleNamespace(
        server_ready=True, agent_ready=True, shared_directory_layout=True, send_request=send_request,
    )


def _offline_local_client():
    return build_static_client("ws://agentserver:18092", shared_directory_layout=True)


def _bind(channel: FakeWebChannel | None = None, **kwargs) -> FakeWebChannel:
    channel = channel or FakeWebChannel()
    _register_web_handlers(WebHandlersBindParams(channel=channel, **kwargs))
    return channel


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize("method", [
    "multimodal.models.list",
    "multimodal.models.get",
    "multimodal.models.upsert",
    "multimodal.models.delete",
    "multimodal.tools.update",
    "multimodal.config.apply",
])
async def test_multimodal_uses_existing_config_routing_and_preserves_payload(monkeypatch, method, enterprise):
    from agent_gateway.routing import e2a_proxy
    from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)
    payload = {"code": "MM_CONFIRM_REQUIRED", "affected_tools": ["vision"]}
    send = AsyncMock(return_value=SimpleNamespace(ok=False, payload=payload))
    client = _ready_shared_client(send)
    proxy = AsyncMock(wraps=e2a_proxy.proxy_unary_request)
    monkeypatch.setattr(e2a_proxy, "proxy_unary_request", proxy)
    channel = _bind(agent_client=client)
    ws = SimpleNamespace(_jiuwen_auth_session="authenticated-session")
    await channel.methods[method](ws, "multimodal-request", {E2A_AUTH_SESSION_PARAM_KEY: "spoofed"}, "settings", "user-42")
    send.assert_awaited_once()
    request = send.call_args.args[0]
    assert request.method == method
    assert request.user_id == "user-42"
    assert request.params[E2A_AUTH_SESSION_PARAM_KEY] == "authenticated-session"
    assert channel.responses[-1]["payload"] == payload
    assert channel.responses[-1]["ok"] is False
    assert "timeout_seconds" not in proxy.call_args.kwargs
    assert proxy.call_args.kwargs["preserve_error_payload"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize("method", [
    "multimodal.models.list", "multimodal.models.get", "multimodal.models.upsert",
    "multimodal.models.delete", "multimodal.tools.update", "multimodal.config.apply",
])
async def test_multimodal_without_agent_server_uses_existing_unavailable_error(monkeypatch, method, enterprise):
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)
    channel = _bind()
    await channel.methods[method](object(), "unavailable-multimodal", {}, None)
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "SERVICE_UNAVAILABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["locale.get_conf", "locale.set_conf"])
async def test_enterprise_locale_uses_user_preference_service(monkeypatch, method):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: True)

    def fail_local(*args, **kwargs):
        pytest.fail("Enterprise locale must not use Gateway yaml")

    monkeypatch.setattr(app_web_handlers, "get_config", fail_local)
    monkeypatch.setattr(app_web_handlers, "update_preferred_language_in_config", fail_local)

    class _Svc:
        async def get_language(self, user_id):
            assert user_id == "user"
            return "en"

        async def upsert_user_language(self, user_id, lang):
            assert user_id == "user"
            assert lang == "en"
            return "en"

    monkeypatch.setattr(
        "agent_gateway.config.user_preference.get_user_preference_service",
        lambda: _Svc(),
    )

    class _ModelSvc:
        async def get_effective(self, user_id):
            assert user_id == "user"
            return "auto"

    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.get_model_response_language_service",
        lambda: _ModelSvc(),
    )
    send = AsyncMock(side_effect=AssertionError("enterprise locale must not E2A"))
    channel = _bind(agent_client=SimpleNamespace(server_ready=True, send_request=send))
    await channel.methods[method](object(), "req", {"preferred_language": " EN "}, "sess", "user")
    assert send.await_count == 0
    payload = channel.responses[-1]["payload"]
    assert payload["preferred_language"] == "en"
    if method == "locale.get_conf":
        assert payload["model_response_language"] == "auto"
        assert "model_response_language_source" not in payload
    else:
        assert payload == {"preferred_language": "en"}
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
async def test_enterprise_locale_set_model_response_language_only(monkeypatch):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: True)

    class _ModelSvc:
        async def upsert_user(self, user_id, language):
            assert user_id == "user"
            assert language == "zh"
            return "zh"

    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.get_model_response_language_service",
        lambda: _ModelSvc(),
    )
    channel = _bind(agent_client=None)
    await channel.methods["locale.set_conf"](
        object(), "req", {"model_response_language": " ZH "}, "sess", "user"
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"model_response_language": "zh"}


@pytest.mark.asyncio
async def test_personal_locale_rejects_model_response_language(monkeypatch):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: False)
    channel = _bind(agent_client=None)
    await channel.methods["locale.set_conf"](
        object(),
        "req",
        {"preferred_language": "en", "model_response_language": "zh"},
        "sess",
        "user",
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "NOT_SUPPORTED"

    from agent_gateway.channel_manager.web.web_http_routes import _envelope_from_res

    body, status = _envelope_from_res(
        channel.responses[-1], "req", rpc_method="locale.set_conf"
    )
    assert status == 400
    assert body["error"]["code"] == "NOT_SUPPORTED"


@pytest.mark.asyncio
async def test_enterprise_locale_set_requires_user_id(monkeypatch):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: True)
    channel = _bind(agent_client=None)
    await channel.methods["locale.set_conf"](
        object(), "req", {"preferred_language": "en"}, "sess", None
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["locale.get_conf", "locale.set_conf"])
async def test_personal_locale_with_client_routes_to_agent_server(monkeypatch, method):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: False)

    def fail_local(*args, **kwargs):
        pytest.fail("Personal locale with a client must not use Gateway config")

    monkeypatch.setattr(app_web_handlers, "get_config", fail_local)
    monkeypatch.setattr(app_web_handlers, "update_preferred_language_in_config", fail_local)
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"preferred_language": "en"}))
    client = _ready_shared_client(send)
    channel = _bind(agent_client=client)
    await channel.methods[method](object(), "req", {"preferred_language": " EN "}, "sess", "user")
    envelope = send.await_args.args[0]
    assert envelope.method == method
    assert envelope.params == ({"preferred_language": "en"} if method.endswith("set_conf") else {})
    assert envelope.user_id == "user"
    assert envelope.session_id == "sess"
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"preferred_language": "en"}


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["locale.get_conf", "locale.set_conf"])
async def test_personal_locale_without_client_uses_local_fallback(monkeypatch, method):
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: False)
    monkeypatch.setattr(app_web_handlers, "get_config", lambda: {"preferred_language": "en"})
    saved = []
    monkeypatch.setattr(app_web_handlers, "update_preferred_language_in_config", saved.append)
    channel = _bind(agent_client=None)
    await channel.methods[method](object(), "req", {"preferred_language": " EN "}, "sess", "user")
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"preferred_language": "en"}
    assert saved == (["en"] if method.endswith("set_conf") else [])


class _FakeModelsResponse:
    def __init__(self, model_ids):
        self.status_code = 200
        self._model_ids = model_ids

    def json(self):
        return {
            "object": "list",
            "data": [
                {"id": model_id, "object": "model", "owned_by": "system"}
                for model_id in self._model_ids
            ],
        }


class _CapturingSessionListAgentClient:
    def __init__(self):
        self.server_ready = True
        self.envelopes: list = []

    async def send_request(self, envelope):
        self.envelopes.append(envelope)
        if str(getattr(envelope, "method", "") or "") == "project.cron.resolve_binding":
            return SimpleNamespace(
                ok=True,
                payload={"project_id": "user-proj-1", "work_mode": "code"},
            )
        return SimpleNamespace(
            ok=True,
            payload={
                "sessions": [{
                    "session_id": "sess-team-1",
                    "mode": "team",
                    "team_name": "dev-team-swarm_sess-team-1",
                    "title": "team task",
                }],
                "total": 1,
                "limit": 20,
                "offset": 0,
            },
        )


class _OfflineRemoteAgentClient:
    server_ready = False


class _CapturingCronController:
    def __init__(self) -> None:
        self.params = None

    async def create_job(self, params):
        self.params = dict(params)
        return {"id": "cron-1"}


async def _fail_if_asked_agent_binding(**_kwargs):
    raise AssertionError("must not ask the Agent to resolve the default project binding")


class _OwnedCronController:
    def __init__(self) -> None:
        self.job = SimpleNamespace(id="cron-owner", user_id="user-owner")
        self.update_calls = 0

    async def get_job(self, job_id, **_kwargs):
        return self.job if job_id == self.job.id else None

    async def update_job(self, job_id, patch, **_kwargs):
        self.update_calls += 1
        return {"id": job_id, **patch}


class _DictOwnedCronController:
    def __init__(self) -> None:
        self.job = {"id": "cron-dict-owner", "user_id": "user-owner"}
        self.run_now_calls = 0
        self.get_kwargs: dict = {}

    async def get_job(self, job_id, **kwargs):
        self.get_kwargs = kwargs
        return self.job if job_id == self.job["id"] else None

    async def run_now_info(self, job_id):
        self.run_now_calls += 1
        return {"run_id": "run-1", "session_id": "sess-1"}


class FakeMessageHandler:
    def __init__(self):
        self.disconnected_websockets: list[tuple[str, str]] = []

    async def unregister_ws_subscriptions(self, channel_id: str, ws_id: str) -> int:
        self.disconnected_websockets.append((channel_id, ws_id))
        return 1


class FakeChannelManager:
    def __init__(self):
        self.configs: dict[str, dict] = {}

    async def set_conf(self, channel_id, new_conf):
        self.configs[channel_id] = dict(new_conf)

    def get_conf(self, channel_id):
        return dict(self.configs.get(channel_id, {}))


class FakeHeartbeatService:
    def __init__(self):
        self.config = {"every": 60.0, "target": "web"}

    async def set_health_check_conf(self, *, every=None, target=None, active_hours=None):
        if every is not None:
            self.config["every"] = every
        if target is not None:
            self.config["target"] = target
        if active_hours is not None:
            self.config["active_hours"] = active_hours

    def get_health_check_conf(self):
        return dict(self.config)


class FakeHeartbeatController:
    def __init__(self):
        self.calls: list[tuple] = []

    def get_meta(self):
        return {"statuses": ["scheduled"]}

    async def list_jobs(self, params, *, access_session_id=None, user_id=""):
        self.calls.append(("list", dict(params), access_session_id, user_id))
        return {"jobs": []}

    async def create_job(self, params, *, user_id=""):
        self.calls.append(("create", dict(params), user_id))
        return dict(params, id="hb-test")


class FakeReloadAgentClient:
    def __init__(self):
        self.reload_started = asyncio.Event()
        self.release_reload = asyncio.Event()
        self.reload_finished = asyncio.Event()

    async def send_request(self, envelope):
        self.reload_started.set()
        try:
            await self.release_reload.wait()
            return SimpleNamespace(ok=True, payload={})
        finally:
            self.reload_finished.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [
    "a4p.authorization.reprepare",
    "a4p.authorization.complete", "a4p.authorization.reject", "a4p.authorization.pending",
])
@pytest.mark.parametrize("user_id", ["authenticated-user", None])
async def test_a4p_rpc_uses_current_websocket_route(method, user_id) -> None:
    class _AgentClient:
        server_ready = True

        def __init__(self) -> None:
            self.envelope = None

        async def send_request(self, envelope):
            self.envelope = envelope
            return SimpleNamespace(ok=True, payload={"ok": True})

    channel = FakeWebChannel()
    channel.routing_keys = [RoutingKey(
        user_id="local",
        channel_id="web",
        app_id="app-1",
        agent_ref=AgentRef(mode="team", id="research"),
        session_id="session-1",
    )]
    agent_client = _AgentClient()
    _bind(channel, agent_client=agent_client)
    ws = SimpleNamespace(_jiuwen_ws_id="ws-1", _web_connection_user_id=user_id)

    params = {
        "requestId": "intent-1",
        "user_id": "untrusted",
        "agent_ref": {"mode": "agent", "id": "untrusted"},
    }
    original_params = dict(params)
    await channel.methods[method](
        ws,
        "rpc-1",
        params,
        "session-1",
        user_id=user_id,
    )

    assert params == original_params
    assert agent_client.envelope.params == {
        key: value for key, value in original_params.items() if key != "user_id"
    }
    assert agent_client.envelope.user_id == user_id
    assert channel.responses[-1]["ok"] is True
    assert agent_client.envelope.channel_context == {
        "ws_id": "ws-1",
        "app_id": "app-1",
        "agent_ref": {"mode": "team", "id": "research"},
    }
    if method in {"a4p.authorization.complete", "a4p.authorization.reject"}:
        assert channel.rebounds == [("session-1", "ws-1")]
    else:
        assert channel.rebounds == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [
    "a4p.authorization.pending",
    "a4p.authorization.complete",
    "a4p.authorization.reject",
    "a4p.authorization.reprepare",
])
async def test_a4p_rpc_forwards_web_routing_identity(method) -> None:
    """Enterprise AS needs group/bot from the trusted Web connection, not params."""

    class _AgentClient:
        server_ready = True

        def __init__(self) -> None:
            self.envelope = None

        async def send_request(self, envelope):
            self.envelope = envelope
            return SimpleNamespace(ok=True, payload={"ok": True})

    channel = FakeWebChannel()
    channel.routing_keys = [RoutingKey(
        user_id="alice",
        channel_id="web",
        app_id="app-1",
        agent_ref=AgentRef(mode="agent.code.normal", id="coder"),
        session_id="session-1",
    )]
    agent_client = _AgentClient()
    _bind(channel, agent_client=agent_client)
    ws = SimpleNamespace(
        _jiuwen_ws_id="ws-1",
        _web_connection_user_id="alice",
        _web_routing={"user_id": "alice", "group_id": "group-1", "bot_id": "bot-1"},
    )

    await channel.methods[method](
        ws,
        "rpc-1",
        {
            "requestId": "intent-1",
            "user_id": "spoofed",
            "group_id": "spoofed-group",
            "bot_id": "spoofed-bot",
        },
        "session-1",
        user_id="alice",
    )

    assert channel.responses[-1]["ok"] is True
    assert agent_client.envelope.user_id == "alice"
    assert agent_client.envelope.params == {"requestId": "intent-1"}
    assert agent_client.envelope.channel_context == {
        "ws_id": "ws-1",
        "app_id": "app-1",
        "agent_ref": {"mode": "agent.code.normal", "id": "coder"},
        "user_id": "alice",
        "routing": {"group_id": "group-1", "bot_id": "bot-1"},
    }


@pytest.mark.asyncio
async def test_a4p_pending_rejects_websocket_without_session_route() -> None:
    channel = _bind(agent_client=SimpleNamespace(server_ready=True))
    await channel.methods["a4p.authorization.pending"](
        SimpleNamespace(_jiuwen_ws_id="ws-1"), "rpc-1", {}, "session-1"
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "A4P_SESSION_IDENTITY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_a4p_pending_http_outbound_allows_empty_agent_ref_without_route() -> None:
    """HTTP Outbound 无 WS 路由时仍可转发，metadata 留空 app/agent 交给 AS 跳过匹配。"""

    class _AgentClient:
        server_ready = True

        def __init__(self) -> None:
            self.envelope = None

        async def send_request(self, envelope):
            self.envelope = envelope
            return SimpleNamespace(ok=True, payload={"ok": True})

    channel = FakeWebChannel()
    agent_client = _AgentClient()
    _bind(channel, agent_client=agent_client)
    ws = SimpleNamespace(
        _jiuwen_ws_id="http-out-1",
        is_http_outbound=True,
        _web_routing={"user_id": "alice", "group_id": "group-1", "bot_id": "bot-1"},
    )

    await channel.methods["a4p.authorization.pending"](ws, "rpc-1", {}, "session-1")

    assert channel.responses[-1]["ok"] is True
    assert agent_client.envelope.channel_context == {
        "ws_id": "http-out-1",
        "app_id": "",
        "agent_ref": {"mode": "", "id": ""},
        "user_id": "alice",
        "routing": {"group_id": "group-1", "bot_id": "bot-1"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [
    "a4p.authorization.complete",
    "a4p.authorization.reject",
])
async def test_a4p_http_outbound_complete_without_route_does_not_crash(method) -> None:
    """HTTP authorize after Agent 200 must not call forget_a4p_route on bool sentinel."""

    class _AgentClient:
        server_ready = True

        async def send_request(self, envelope):
            return SimpleNamespace(ok=True, payload={"ok": True})

    channel = FakeWebChannel()
    _bind(channel, agent_client=_AgentClient())
    ws = SimpleNamespace(
        _jiuwen_ws_id="http-out-1",
        is_http_outbound=True,
        _web_routing={"user_id": "alice", "group_id": "group-1", "bot_id": "bot-1"},
    )

    await channel.methods[method](
        ws,
        "rpc-1",
        {"requestId": "intent-1"},
        "session-1",
        user_id="alice",
    )

    assert channel.responses[-1]["ok"] is True
    assert channel.forgotten == []
    assert channel.rebounds == [("session-1", "http-out-1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "id_key", "legacy"),
    [("feishu", "app_id", False), ("dingtalk", "client_id", False), ("dingtalk", "client_id", True)],
)
async def test_personal_channel_rpcs_hide_employee_apps_and_reject_conflicts(channel_store, platform, id_key, legacy):
    cm = FakeChannelManager()
    team_app = {id_key: "team", "persistent_agent_id": "mate", "is_default": True}
    personal_app = {id_key: "personal"}
    mixed = {"apps": [team_app, personal_app]}
    await cm.set_conf(platform, mixed)
    channel_store[platform] = mixed
    channel = _bind(channel_manager=cm)
    get_conf = channel.methods[f"channel.{platform}.get_conf"]
    set_conf = channel.methods[f"channel.{platform}.set_conf"]

    await get_conf(object(), "get-personal", {}, "session")
    assert [app[id_key] for app in channel.responses[-1]["payload"]["config"]["apps"]] == ["personal"]

    conflict = {id_key: "team"}
    await set_conf(object(), "conflict", conflict if legacy else {"apps": [conflict]}, "session")
    assert channel.responses[-1]["code"] == "CHANNEL_BOUND_TO_EMPLOYEE"
    assert channel_store[platform] == mixed

    if legacy:
        await set_conf(object(), "missing-client-id", {"enabled": False}, "session")
        assert channel.responses[-1]["code"] == "BAD_REQUEST"
        assert channel_store[platform] == mixed

    await set_conf(object(), "remove-personal", {"apps": []}, "session")
    assert channel.responses[-1]["payload"]["config"]["apps"] == []
    assert [app[id_key] for app in channel_store[platform]["apps"]] == ["team"]
    assert not channel_store[platform]["apps"][0]["is_default"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cli_agent", "package", "relative"),
    [("claude", "claude_agent_sdk", "_bundled/claude"), ("codex", "codex_cli_bin", "bin/codex")],
)
@pytest.mark.parametrize("runtime_state", ["current", "update_required"])
@pytest.mark.parametrize("platform_name", ["nt", "posix"])
async def test_external_cli_detect_finds_compatible_sdk_on_cold_gateway(
    monkeypatch, tmp_path, cli_agent, package, relative, runtime_state, platform_name
):
    from agent_gateway.common import external_cli_runtime as runtime

    site = tmp_path / cli_agent / "site-packages"
    suffix = ".exe" if platform_name == "nt" else ""
    executable = site / package / (relative + suffix)
    executable.parent.mkdir(parents=True)
    executable.touch()
    (site / package / "__init__.py").touch()
    monkeypatch.setattr(sys, "path", list(sys.path))
    original_find_spec = importlib.util.find_spec

    def find_spec(name, *args, **kwargs):
        if name == package:
            if str(site) not in sys.path:
                return None
            return importlib.util.spec_from_file_location(name, site / package / "__init__.py")
        return original_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    monkeypatch.setattr(app_web_handlers, "_is_frozen_runtime", lambda: True)
    monkeypatch.setattr(runtime, "_is_frozen_windows", lambda: True)
    monkeypatch.setattr(runtime, "external_cli_runtime_names", lambda: [cli_agent])
    monkeypatch.setattr(runtime, "_runtime_site_packages", lambda _agent: site)
    monkeypatch.setattr(
        runtime,
        "get_external_cli_runtime_status",
        lambda _agent: {"runtime_state": runtime_state},
    )
    monkeypatch.setattr(_gw_config_set_handlers, "os", SimpleNamespace(name=platform_name))
    competing_cli = tmp_path / "path-bin" / (cli_agent + suffix)
    competing_cli.parent.mkdir()
    competing_cli.touch()
    monkeypatch.setattr(
        _gw_config_set_handlers.shutil,
        "which",
        lambda name: str(competing_cli) if name == cli_agent and runtime_state == "current" else None,
    )
    monkeypatch.setattr(_gw_config_set_handlers, "external_cli_reference_version", lambda _agent: "1.2.3")
    monkeypatch.setattr(
        _gw_config_set_handlers,
        "run_external_cli_version_command",
        lambda *_args: ("1.2.3", ""),
    )
    assert _gw_config_set_handlers.external_cli_managed_cli_path(cli_agent) == ""
    channel = _bind(agent_client=SimpleNamespace(server_ready=True))

    await channel.methods["external_cli.detect"](
        object(), "detect-cold", {"cli_agent": cli_agent, "use_builtin": True}, "session"
    )

    result = channel.responses[-1]
    assert result["ok"] is True
    if runtime_state == "current":
        assert result["payload"]["status"] == "ok"
        assert Path(result["payload"]["path"]) == executable
        assert result["payload"]["version"] == "1.2.3"
    else:
        assert result["payload"]["status"] == "missing"
        assert str(site) not in sys.path


def test_client_attach_methods_are_plain_forwards_to_agent_server() -> None:
    channel = _bind()
    methods = {"client.attach", "client.renew", "client.list", "client.conversation.messages"}
    assert methods <= app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS
    assert methods <= app_web_handlers._FORWARD_REQ_METHODS
    assert not methods & channel.methods.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("modality", "expected"),
    [
        ("image", ["doubao-seedream-active", "doubao-seedream-retiring"]),
        ("video", ["doubao-seedance-active", "doubao-seedance-shutdown"]),
    ],
)
async def test_vendors_fetch_models_filters_ark_generation_domain_without_dropping_lifecycle_status(
    monkeypatch, modality, expected,
):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [
                {"id": "doubao-seedream-active", "domain": "ImageGeneration"},
                {"id": "doubao-seedream-retiring", "domain": "ImageGeneration", "status": "Retiring"},
                {"id": "doubao-seedance-active", "domain": "VideoGeneration"},
                {"id": "doubao-seedance-shutdown", "domain": "VideoGeneration", "status": "Shutdown"},
                {"id": "doubao-vision", "domain": "VLM", "modalities": {"input_modalities": ["image"]}},
            ]}

    requested = []

    def fake_get(url, **kwargs):
        requested.append(url)
        return FakeResponse()

    monkeypatch.setattr("httpx.get", fake_get)
    channel = _bind()
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-ark-models",
        {
            "vendor_key": "volcengine",
            "plan": "custom_api",
            "api_key": "secret",
            "api_base": "https://ark.ap-southeast.bytepluses.com/api/v3",
            "modality": modality,
        },
        "sess-1",
    )
    assert requested == ["https://ark.ap-southeast.bytepluses.com/api/v3/models"]
    assert channel.responses[-1]["payload"] == {"models": expected, "source": "remote"}


@pytest.mark.asyncio
@pytest.mark.parametrize("api_base", [
    "https://ark.cn-beijing.volces.com.evil.example/api/v3",
    "https://ark.cn-beijing.volces.com/api/coding/v3",
])
async def test_vendors_fetch_models_rejects_untrusted_ark_generation_base(monkeypatch, api_base):
    monkeypatch.setattr("httpx.get", lambda *args, **kwargs: pytest.fail("unexpected remote request"))
    channel = _bind()
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-ark-models",
        {
            "vendor_key": "volcengine",
            "plan": "custom_api",
            "api_key": "secret",
            "api_base": api_base,
            "modality": "image",
        },
        "sess-1",
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_external_cli_validate_paths_survives_unreadable_paths(monkeypatch, tmp_path):
    channel = _bind()
    usable_file = tmp_path / "claude.cmd"
    usable_file.write_text("demo")
    locked_path = str(tmp_path / "locked" / "codex.cmd")
    original_is_file = Path.is_file

    def flaky_is_file(self):
        if self.name == "codex.cmd":
            raise PermissionError(13, "Permission denied")
        return original_is_file(self)

    monkeypatch.setattr(Path, "is_file", flaky_is_file)
    await channel.methods["external_cli.validate_paths"](
        object(),
        "req-validate-paths-eacces",
        {"paths": [str(usable_file), locked_path]},
        "sess-validate-paths-eacces",
    )
    assert channel.responses[-1]["ok"] is True
    results = channel.responses[-1]["payload"]["results"]
    assert results[str(usable_file)] is True
    assert results[locked_path] is None


@pytest.mark.asyncio
async def test_vendors_fetch_models_requires_key_without_generation_preset_fallback(monkeypatch):
    monkeypatch.setattr("httpx.get", lambda *args, **kwargs: pytest.fail("unexpected remote request"))
    channel = _bind()
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-ark-models",
        {"vendor_key": "volcengine", "plan": "custom_api", "modality": "image"},
        "sess-1",
    )
    assert channel.responses[-1]["payload"] == {
        "models": [], "source": "unavailable", "reason": "api_key required for fetch",
    }


@pytest.mark.asyncio
async def test_vendors_fetch_models_does_not_show_single_preset_when_ark_generation_catalog_is_empty(monkeypatch):
    monkeypatch.setattr("httpx.get", lambda *args, **kwargs: _FakeModelsResponse(["doubao-text-only"]))
    channel = _bind()
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-ark-models",
        {"vendor_key": "volcengine", "plan": "custom_api", "api_key": "secret", "modality": "image"},
        "sess-1",
    )
    assert channel.responses[-1]["payload"] == {
        "models": [], "source": "unavailable", "reason": "remote returned empty generation model list",
    }


@pytest.mark.asyncio
async def test_vendors_fetch_models_applies_alibaba_allowlist(monkeypatch):
    channel = _bind()
    monkeypatch.setattr(
        "httpx.get",
        lambda *args, **kwargs: _FakeModelsResponse([
            "qwen-turbo-0919",
            "MiniMax-M2.5",
            "MiniMax/MiniMax-M2.5",
            "qwen3.8-max",
            "kimi/kimi-k3",
        ]),
    )
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-fetch-models",
        {"vendor_key": "alibaba", "plan": "custom_api", "api_key": "secret"},
        "sess-1",
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {
        "models": ["qwen3.8-max", "MiniMax-M2.5"],
        "source": "remote",
    }


@pytest.mark.asyncio
async def test_vendors_fetch_models_keeps_namespaced_models_for_other_vendors(monkeypatch):
    channel = _bind()
    monkeypatch.setattr(
        "httpx.get",
        lambda *args, **kwargs: _FakeModelsResponse(["deepseek-chat", "vendor/deepseek-chat"]),
    )
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-fetch-models",
        {"vendor_key": "deepseek", "plan": "custom_api", "api_key": "secret"},
        "sess-1",
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {
        "models": ["deepseek-chat", "vendor/deepseek-chat"],
        "source": "remote",
    }


@pytest.mark.asyncio
async def test_vendors_fetch_models_falls_back_when_all_alibaba_models_are_namespaced(monkeypatch):
    channel = _bind()
    monkeypatch.setattr(
        "httpx.get",
        lambda *args, **kwargs: _FakeModelsResponse(["MiniMax/MiniMax-M2.5"]),
    )
    await channel.methods["vendors.fetch_models"](
        object(),
        "req-fetch-models",
        {"vendor_key": "alibaba", "plan": "custom_api", "api_key": "secret"},
        "sess-1",
    )
    response = channel.responses[-1]
    assert response["ok"] is True
    assert response["payload"]["source"] == "preset"
    assert response["payload"]["models"]
    assert response["payload"]["reason"] == "no remote models matched the Alibaba plan allowlist"


@pytest.mark.asyncio
async def test_personal_recovery_keeps_web_ack_and_exposes_status() -> None:
    snapshot = {"agentserver_connected": False, "runtime_ready": False,
                "runtime_state": None, "instance_state": None, "recovery_state": "restarting"}
    client = SimpleNamespace(server_ready=False, agent_ready=False, lifecycle_status=lambda: snapshot)
    channel = FakeWebChannel()
    sent = []

    async def send(message):
        sent.append(message)

    channel.send = send
    _bind(channel, agent_client=client)
    ws = SimpleNamespace(_jiuwen_initial_sid="sess-web")
    await channel.connect_handler(ws)
    assert len(sent) == 1 and sent[0].event_type.value == "connection.ack"
    await channel.methods["connection.status"](ws, "status", {}, "sess-web")
    assert channel.responses[-1]["payload"] == {**snapshot, "agent_ready": False, "protocol_version": "1.0"}


@pytest.mark.asyncio
async def test_web_disconnect_unregisters_physical_subscriptions() -> None:
    message_handler = FakeMessageHandler()
    channel = _bind(message_handler=message_handler)
    ws = SimpleNamespace(_jiuwen_ws_id="web-ws-dead")
    for handler in channel.disconnect_handlers:
        await handler(ws, {"sess-web"})
    assert message_handler.disconnected_websockets == [("web", "web-ws-dead")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "every"),
    [
        ("health_check.set_conf", "30"),
        ("heartbeat.set_conf", "2.5"),
        ("health_check.set_conf", float("nan")),
        ("heartbeat.set_conf", float("inf")),
        ("health_check.set_conf", True),
        ("heartbeat.set_conf", []),
        pytest.param("health_check.set_conf", 10**400, id="integer-overflow"),
    ],
)
async def test_probe_rejects_invalid_interval_before_config_side_effects(monkeypatch, method, every):
    service = FakeHeartbeatService()
    write = Mock()
    reload_config = AsyncMock()
    monkeypatch.setattr(app_web_handlers, "update_health_check_in_config", write)
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", reload_config)
    channel = _bind(heartbeat_service=service)

    await channel.methods[method](object(), "bad", {"every": every, "target": "other"}, "session")

    assert len(channel.responses) == 1
    assert channel.responses[0]["ok"] is False
    assert channel.responses[0]["code"] == "BAD_REQUEST"
    assert service.config == {"every": 60.0, "target": "web"}
    write.assert_not_called()
    reload_config.assert_not_called()


@pytest.mark.asyncio
async def test_probe_persists_fractional_interval(monkeypatch):
    service = FakeHeartbeatService()
    write = Mock()
    monkeypatch.setattr(app_web_handlers, "update_health_check_in_config", write)
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", AsyncMock())
    channel = _bind(heartbeat_service=service)

    await channel.methods["heartbeat.set_conf"](object(), "ok", {"every": 2.5}, "session")

    assert channel.responses[0]["ok"] is True
    assert channel.responses[0]["payload"] == {"every": 2.5, "target": "web"}
    write.assert_called_once_with({"every": 2.5, "target": "web"})


@pytest.mark.asyncio
async def test_heartbeat_web_methods_preserve_health_check_aliases_and_session() -> None:
    channel = FakeWebChannel()
    controller = FakeHeartbeatController()
    _bind(channel, heartbeat_controller=controller)
    assert "health_check.get_conf" in channel.methods
    assert "health_check.set_conf" in channel.methods
    assert "health_check.get_path" not in channel.methods
    assert "heartbeat.get_conf" in channel.methods
    assert "heartbeat.set_conf" in channel.methods
    assert "heartbeat.get_path" not in channel.methods
    assert channel.methods["heartbeat.get_conf"] is channel.methods["health_check.get_conf"]
    assert channel.methods["heartbeat.set_conf"] is channel.methods["health_check.set_conf"]
    expected = {
        "heartbeat.job.list", "heartbeat.job.meta", "heartbeat.job.get",
        "heartbeat.job.create", "heartbeat.job.update", "heartbeat.job.delete",
        "heartbeat.job.toggle", "heartbeat.job.preview", "heartbeat.job.run_now",
        "heartbeat.job.cancel",
    }
    assert expected <= set(channel.methods)

    await channel.methods["heartbeat.job.list"](
        object(), "list-1", {}, "session-current", user_id="user-current"
    )
    await channel.methods["heartbeat.job.create"](
        object(),
        "create-1",
        {
            "name": "n",
            "prompt": "p",
            "max_runs": None,
            "channel_id": "other",
            "session_id": "other-session",
            "schedule": {"type": "interval", "interval_seconds": 120},
        },
        "session-current",
        user_id="user-current",
    )
    assert controller.calls[0] == ("list", {}, "session-current", "user-current")
    created = controller.calls[1][1]
    assert created["channel_id"] == "web"
    assert created["max_runs"] is None
    assert created["session_id"] == "session-current"
    assert created["source"] == "web_rpc"
    assert controller.calls[1][2] == "user-current"


@pytest.mark.asyncio
async def test_heartbeat_web_reports_unavailable_and_missing_job_codes() -> None:
    channel = _bind()
    await channel.methods["heartbeat.job.list"](object(), "list-unavailable", {}, "session-current")
    assert channel.responses[-1]["code"] == "SERVICE_UNAVAILABLE"

    class Controller:
        async def get_job(self, *_args, **_kwargs):
            raise KeyError("missing")

        async def get_meta(self, **_kwargs):
            raise HeartbeatServiceUnavailableError("agentserver offline")

    channel = _bind(heartbeat_controller=Controller())
    await channel.methods["heartbeat.job.get"](object(), "get-missing", {"id": "missing"}, "session-current")
    assert channel.responses[-1]["code"] == "NOT_FOUND"
    await channel.methods["heartbeat.job.meta"](object(), "meta-unavailable", {}, "session-current")
    assert channel.responses[-1]["code"] == "SERVICE_UNAVAILABLE"


class _RecordingHeartbeatController:
    """记录 heartbeat.job.* 调用；error 存在时每次调用都抛出。"""

    def __init__(self, *, error: BaseException | None = None):
        self.calls: list[tuple] = []
        self.error = error

    async def _call(self, name, *args, **kwargs):
        self.calls.append((name, *args, kwargs))
        if self.error is not None:
            raise self.error
        return {"job": {"id": "job-1"}, "jobs": []}

    async def get_meta(self, **kwargs):
        return await self._call("get_meta", **kwargs)

    async def get_job(self, job_id, **kwargs):
        return await self._call("get_job", job_id, **kwargs)

    async def create_job(self, params, **kwargs):
        return await self._call("create_job", params, **kwargs)

    async def update_job(self, job_id, patch, **kwargs):
        return await self._call("update_job", job_id, patch, **kwargs)

    async def toggle_job(self, job_id, enabled, **kwargs):
        return await self._call("toggle_job", job_id, enabled, **kwargs)


@pytest.mark.asyncio
async def test_heartbeat_web_job_writes_keep_request_user_id() -> None:
    channel = FakeWebChannel()
    controller = _RecordingHeartbeatController()
    _bind(channel, heartbeat_controller=controller)
    ws = SimpleNamespace(_gateway_user_id="conn-user")

    await channel.methods["heartbeat.job.update"](
        ws, "update-1", {"id": "job-1", "patch": {}}, "session-current"
    )
    await channel.methods["heartbeat.job.get"](ws, "get-1", {"id": "job-1"}, "session-current")

    assert controller.calls[0][-1]["user_id"] == ""
    assert controller.calls[1][-1]["user_id"] == ""


@pytest.mark.asyncio
async def test_heartbeat_web_reports_enabled_type_before_missing_id() -> None:
    channel = FakeWebChannel()
    controller = _RecordingHeartbeatController()
    _bind(channel, heartbeat_controller=controller)

    await channel.methods["heartbeat.job.toggle"](
        object(), "toggle-1", {"enabled": "yes"}, "session-current"
    )

    assert controller.calls == []
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    assert channel.responses[-1]["error"] == "enabled must be boolean"


@pytest.mark.asyncio
async def test_heartbeat_web_propagates_unexpected_error_except_create() -> None:
    channel = _bind(heartbeat_controller=_RecordingHeartbeatController(error=TypeError("boom")))

    with pytest.raises(TypeError):
        await channel.methods["heartbeat.job.update"](
            object(), "update-1", {"id": "job-1", "patch": {}}, "session-current"
        )

    await channel.methods["heartbeat.job.create"](
        object(), "create-1", {"name": "n"}, "session-current"
    )
    assert channel.responses[-1]["code"] == "INTERNAL_ERROR"
    assert channel.responses[-1]["error"] == "boom"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "method", "result", "send_error"),
    [
        ("list", "list_jobs", {"jobs": []}, ValueError),
        ("meta", "get_meta", {}, HeartbeatServiceUnavailableError),
        ("get", "get_job", {"id": "job-1"}, KeyError),
        ("get", "get_job", None, PermissionError),
        ("create", "create_job", {}, ValueError),
        ("create", "create_job", {}, TypeError),
        ("update", "update_job", {}, PermissionError),
        ("delete", "delete_job", {}, RuntimeError),
        ("toggle", "toggle_job", {}, KeyError),
        ("preview", "preview_job", {}, ValueError),
        ("run_now", "run_now", {}, HeartbeatServiceUnavailableError),
        ("cancel", "cancel_run", {}, KeyError),
    ],
)
async def test_heartbeat_web_propagates_response_failure_without_retry(
    action, method, result, send_error
) -> None:
    call = AsyncMock(return_value=result)
    channel = _bind(heartbeat_controller=SimpleNamespace(**{method: call}))
    failure = send_error("send failed")
    channel.send_response = AsyncMock(side_effect=[failure, None])
    params = {"id": "job-1", "enabled": True, "patch": {}}

    with pytest.raises(send_error) as raised:
        await channel.methods[f"heartbeat.job.{action}"](object(), "req-1", params, "sess-1")

    assert raised.value is failure
    call.assert_awaited_once()
    channel.send_response.assert_awaited_once()
    response = channel.send_response.await_args.kwargs
    if result is None:
        assert response == {"ok": False, "error": "job not found", "code": "NOT_FOUND"}
    else:
        assert response["ok"] is True


@pytest.mark.asyncio
async def test_session_delete_delegates_heartbeat_lifecycle_to_agentserver() -> None:
    class Agent:
        server_ready = True

        def __init__(self):
            self.requests = []

        async def send_request(self, env):
            self.requests.append(env)
            return SimpleNamespace(ok=True, payload={"session_id": "deleted"})

    agent = Agent()
    channel = _bind(agent_client=agent)
    await channel.methods["session.delete"](
        object(), "delete-1", {"session_id": "session-to-delete"}, "current"
    )
    assert agent.requests[0].method == "session.delete"
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
async def test_path_select_file_returns_selected_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    channel = FakeWebChannel()
    captured: dict[str, str | None] = {}
    selected_path = str(tmp_path / "claude")

    def fake_select_file_native(*, initial_dir: str | None = None, title: str | None = None) -> str:
        captured["initial_dir"] = initial_dir
        captured["title"] = title
        return selected_path

    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.directory_picker.select_file_native",
        fake_select_file_native,
    )
    _bind(channel)
    await channel.methods["path.select_file"](
        object(),
        "req-file",
        {"initial_path": str(tmp_path / "old-claude"), "title": "Choose Claude"},
        "sess-1",
    )
    assert captured == {"initial_dir": str(tmp_path), "title": "Choose Claude"}
    assert channel.responses[-1] == {
        "id": "req-file",
        "ok": True,
        "payload": {"path": selected_path, "cancelled": False},
        "error": None,
        "code": None,
    }


@pytest.mark.asyncio
async def test_path_select_file_returns_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    channel = FakeWebChannel()
    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.directory_picker.select_file_native",
        lambda **_: None,
    )
    _bind(channel)
    await channel.methods["path.select_file"](object(), "req-file-cancel", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"path": None, "cancelled": True}


@pytest.mark.asyncio
async def test_session_list_forwards_via_e2a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    agent_client = _CapturingSessionListAgentClient()
    channel = _bind(agent_client=agent_client)
    await channel.methods["session.list"](
        object(), "req-session-list", {"limit": 5}, "current-session", "user-42"
    )
    assert len(agent_client.envelopes) == 1
    env = agent_client.envelopes[0]
    assert env.method == "session.list"
    assert env.channel == "web"
    assert env.user_id == "user-42"
    assert env.params == {"limit": 5}
    assert env.is_stream is False
    resp = channel.responses[-1]
    assert resp["ok"] is True
    assert resp["payload"]["sessions"][0]["team_name"] == "dev-team-swarm_sess-team-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize("client_kind", ["legacy", "remote", "missing"])
@pytest.mark.parametrize(
    "method, params",
    [
        ("session.list", {"limit": 5}),
        ("session.rename", {"session_id": "current", "title": "New title"}),
        ("session.pin", {"session_id": "current", "pinned": True}),
    ],
)
async def test_session_management_unavailable_without_server(
    monkeypatch, enterprise, client_kind, method, params,
) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)
    clients = {
        "legacy": _offline_local_client(),
        "remote": _OfflineRemoteAgentClient(),
        "missing": None,
    }
    channel = _bind(agent_client=clients[client_kind])
    await channel.methods[method](object(), "req-offline", params, "current", "user-42")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "SERVICE_UNAVAILABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize(
    "method, params, payload",
    [
        ("session.list", {"limit": 5, "offset": 2}, {"sessions": [], "total": 0}),
        ("session.message.continue_queued", {"session_id": "target"}, {"accepted": True}),
        ("session.plan_status", {"session_id": "target"}, {"plan_mode": True}),
        ("session.rename", {"session_id": "target", "title": "New title"}, {"title": "New title"}),
        ("session.pin", {"session_id": "target", "pinned": True}, {"pinned": True, "pin_order": 1}),
    ],
)
async def test_session_management_forwards_to_server(monkeypatch, enterprise, method, params, payload):
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods[method](object(), "req-session", params, "current", "user-42")
    send_request.assert_awaited_once()
    envelope = send_request.call_args.args[0]
    assert envelope.method == method
    assert envelope.channel == "web"
    assert envelope.user_id == "user-42"
    assert envelope.params == params
    assert envelope.session_id == "current"
    assert envelope.is_stream is False
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload


@pytest.mark.parametrize("method", [
    "project.info", "project.get_sessions", "project.get_cron_sessions",
    "project.rename", "project.pin", "project.pinned_sessions",
    "file.import_url", "media.discard", "document.formats",
])
async def test_web_unary_proxy_resolves_client_at_request_time(method):
    ref = {}
    channel = _bind(agent_client=ref)
    send = AsyncMock(return_value=SimpleNamespace(ok=False, payload={"code": "NOT_FOUND", "error": "missing"}))
    client = _ready_shared_client(send)
    ref["value"] = client

    await channel.methods[method](object(), "req", {"id": "target"}, "current", user_id="user-42")

    send.assert_awaited_once()
    envelope = send.call_args.args[0]
    assert (envelope.method, envelope.session_id, envelope.user_id) == (method, "current", "user-42")
    assert envelope.params == {"id": "target"}
    assert channel.responses == [{"id": "req", "ok": False, "payload": None, "code": "NOT_FOUND", "error": "missing"}]


@pytest.mark.parametrize("method, expected", [("project.info", {}), ("session.list", {"limit": 5})])
async def test_web_unary_proxy_non_object_params(method, expected):
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload={}))
    client = _ready_shared_client(send)
    channel = _bind(agent_client=client)
    await channel.methods[method](object(), "req", [["limit", 5]], "current")
    assert send.call_args.args[0].params == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["session.list", "session.rename", "session.pin"])
@pytest.mark.parametrize("failure", ["server-error", "disconnect"])
async def test_enterprise_session_management_preserves_e2a_failures(monkeypatch, method, failure):
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    send_request = AsyncMock(return_value=SimpleNamespace(
        ok=False, payload={"error": "session not found", "code": "NOT_FOUND"}
    ))
    if failure == "disconnect":
        send_request.side_effect = ConnectionError("disconnected")
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods[method](
        object(),
        "req-failure",
        {"session_id": "target", "title": "New title", "pinned": True},
        "current",
        "user-42",
    )
    send_request.assert_awaited_once()
    response = channel.responses[-1]
    assert response["ok"] is False
    assert response["code"] == ("NOT_FOUND" if failure == "server-error" else "SERVICE_UNAVAILABLE")
    assert response["error"] == ("session not found" if failure == "server-error" else "disconnected")


class _CommitOnlyCronController:
    """Cron facade stub: project removal only drives the serialized ``commit``."""

    def __init__(self) -> None:
        self.hidden: list[str] = []

    async def hide_project_jobs(self, project_id, commit=None):
        self.hidden.append(project_id)
        if commit is not None:
            await commit()
        return {"stopped_cron_jobs": 2}


def _bind_project_remove(monkeypatch: pytest.MonkeyPatch):
    """Bind ``project.remove`` on a ready client that records the forwarded envelope."""
    # A deployment may switch prewarming on; the sync task it starts is not under test.
    monkeypatch.setattr("agent_gateway.runtime.agent_prewarm.prewarm_enabled_by_env", lambda: False)
    send_request = AsyncMock(return_value=SimpleNamespace(
        ok=True, payload={"project_id": "proj-1", "hidden": True}
    ))
    client = _ready_shared_client(send_request)
    cron = _CommitOnlyCronController()
    return send_request, cron, _bind(agent_client=client, cron_controller=cron)


@pytest.mark.asyncio
async def test_project_remove_carries_trusted_routing_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """#8381: enterprise ``project.remove`` failed with "Agent routing identity is required".

    The handler forwards through ``fetch_agent_unary`` inside the cron-safe
    commit instead of ``proxy_unary_request``, so the trusted identity of the
    Web connection has to be attached explicitly; business ``params`` are no
    identity source.
    """
    from agent_gateway.southbound.orchestration.delegated.client import identity_from_envelope

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    send_request, cron, channel = _bind_project_remove(monkeypatch)
    ws = SimpleNamespace(_web_routing={"user_id": "alice", "group_id": "group-1", "bot_id": "bot-1"})

    await channel.methods["project.remove"](ws, "req-remove", {"project_id": "proj-1"}, "session-1", "alice")

    assert cron.hidden == ["proj-1"]
    send_request.assert_awaited_once()
    envelope = send_request.call_args.args[0]
    assert envelope.method == "project.remove"
    assert envelope.params == {"project_id": "proj-1"}
    assert identity_from_envelope(envelope) == (
        "session-1", "group-1", "bot-1", envelope.request_id, "alice",
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {
        "project_id": "proj-1", "hidden": True, "stopped_cron_jobs": 2,
    }


@pytest.mark.asyncio
async def test_project_remove_without_web_routing_invents_no_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """Personal edition has no ``_web_routing``: the envelope keeps only the top-level user."""
    from agent_gateway.extensions.runtime_management_extension.invoke_ids import routing_triple_from_envelope

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    send_request, cron, channel = _bind_project_remove(monkeypatch)

    await channel.methods["project.remove"](object(), "req-remove", {"project_id": "proj-1"}, "session-1", "alice")

    assert cron.hidden == ["proj-1"]
    send_request.assert_awaited_once()
    envelope = send_request.call_args.args[0]
    assert envelope.params == {"project_id": "proj-1"}
    assert routing_triple_from_envelope(envelope) == ("", "", "alice")
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edition", "user_id", "params", "routing", "browser", "expected"),
    [
        ("personal", None, {}, None, "local", ["web", "feishu", "feishu-to-web", "other-project"]),
        ("personal", None, {}, None, "wildcard-local", ["web", "feishu", "feishu-to-web", "other-project"]),
        ("personal", None, {}, None, "wildcard-nonlocal", ["web", "other-project"]),
        ("personal", None, {}, None, "local-forwarded", ["web", "other-project"]),
        ("personal", None, {}, None, "local-http", ["web", "feishu", "feishu-to-web", "other-project"]),
        ("personal", None, {}, None, "remote", ["web", "other-project"]),
        ("personal", None, {"user_id": "ou_sender"}, None, "remote", ["web", "other-project"]),
        ("personal", None, {"project_id": "default"}, None, "local", ["web", "feishu", "feishu-to-web"]),
        ("personal", None, {"project_id": "project-two"}, None, "local", ["other-project"]),
        ("personal", None, {"group_id": "", "bot_id": ""}, None, "local", ["web", "other-project"]),
        ("personal", "ou_sender", {}, None, "local", ["feishu", "feishu-to-web", "sender-web"]),
        ("personal", "ou_sender", {}, None, "remote", ["sender-web"]),
        ("personal", "ou_sender", {}, None, "verified", ["feishu", "feishu-to-web", "sender-web"]),
        ("personal", "ou_sender", {}, None, "iam-username", ["sender-web"]),
        ("personal", "ou_sender", {"bot_id": ""}, None, "local", ["sender-web"]),
        # 企业版三元缺一 → BAD_REQUEST（expected=None），不得 200 空列表掩盖漏传。
        ("enterprise", None, {}, None, "remote", None),
        ("enterprise", "ou_sender", {}, None, "remote", None),
        ("enterprise", "other-user", {"user_id": "ou_sender", "group_id": "oc_chat", "bot_id": "bot"}, None, "remote", []),
        ("enterprise", "ou_sender", {"group_id": "wrong-group", "bot_id": "bot"}, None, "remote", []),
        ("enterprise", "ou_sender", {"group_id": "oc_chat", "bot_id": "wrong-bot"}, None, "remote", []),
        (
            "enterprise", "ou_sender", {"group_id": "oc_chat", "bot_id": "bot"}, None, "remote",
            ["feishu", "feishu-to-web"],
        ),
        (
            "enterprise", None, {"group_id": "stale-group", "bot_id": "stale-bot"},
            {"user_id": "ou_sender", "group_id": "oc_chat", "bot_id": "bot"}, "remote", ["feishu", "feishu-to-web"],
        ),
        ("personal", "ou_sender", {}, {"group_id": "wrong-group", "bot_id": "bot"}, "local", []),
    ],
)
async def test_cron_job_list_scopes_identity_by_edition(monkeypatch, edition, user_id, params, routing, browser, expected):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)

    def job(job_id, project_id, user="", group="", bot="", *, targets="web"):
        fields = {
            "id": job_id, "project_id": project_id, "user_id": user,
            "group_id": group, "bot_id": bot, "targets": targets,
        }
        return SimpleNamespace(**fields, to_dict=lambda: dict(fields))

    rows = [
        job("web", "default"),
        job("feishu", "default", "ou_sender", "oc_chat", "bot", targets="feishu"),
        job("feishu-to-web", "default", "ou_sender", "oc_chat", "bot"),
        job("sender-web", "default", "ou_sender"),
        job("employee", "default", "other-user", "oc_chat", "team-bot"),
        job("sender-employee", "default", "ou_sender", "oc_chat", "team-bot"),
        job("other-project", "project-two"),
        job("hidden-feishu", "hidden", "ou_sender", "oc_chat", "bot"),
    ]

    async def project_allowed(project_id, *_):
        return project_id != "hidden"

    controller = CronController(
        store=SimpleNamespace(list_jobs=AsyncMock(return_value=rows)),
        scheduler=SimpleNamespace(
            project_execution_allowed=project_allowed,
            collect_active_exec_sessions=AsyncMock(return_value={}),
        ),
    )
    channel = FakeWebChannel()
    channel.config = SimpleNamespace(host="" if browser.startswith("wildcard-") else "localhost")
    manager = FakeChannelManager()
    manager.configs["feishu"] = {"apps": [{"app_id": "bot"}, {"app_id": "team-bot", "persistent_agent_id": "team"}]}
    client = (
        SimpleNamespace(auth_enabled=True)
        if browser in {"verified", "iam-username"} else _offline_local_client()
    )
    _bind(channel=channel, agent_client=client, channel_manager=manager, cron_controller=controller)
    remote_host = "remote.example.invalid"
    local_origin = browser in {"local", "wildcard-local", "wildcard-nonlocal", "local-forwarded", "local-http"}
    origin_host = "localhost" if local_origin else remote_host
    request_headers = {"origin": f"http://{origin_host}:5173"}
    if browser == "local-forwarded":
        request_headers["X-Forwarded-For"] = remote_host
    ws = SimpleNamespace(
        _web_routing=routing,
        remote_address=("localhost", 12000),
        request_headers=request_headers,
        authenticated_user_id=user_id if browser == "verified" else "iam-id",
    )
    if browser != "local-http":
        ws.local_address = (remote_host if browser == "wildcard-nonlocal" else "localhost", 5173)
    await channel.methods["cron.job.list"](ws, "list-cron", params, None, user_id)
    response = channel.responses[-1]
    if expected is None:
        assert response["ok"] is False
        assert response["code"] == "BAD_REQUEST"
        assert "enterprise cron requires" in str(response["error"])
        return
    assert response["ok"] is True, response
    assert [item["id"] for item in response["payload"]["jobs"]] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["list", "meta", "create", "get", "update", "delete", "toggle", "preview", "run_now"])
async def test_cron_job_checks_availability_before_params(action):
    channel = _bind(cron_controller={"value": None})
    await channel.methods[f"cron.job.{action}"](object(), "unavailable", None, None)
    assert channel.responses == [{
        "id": "unavailable", "ok": False, "payload": None, "error": "cron not available", "code": "INTERNAL_ERROR",
    }]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["get", "update", "delete", "toggle", "preview", "run_now"])
async def test_cron_job_validates_id_before_action_fields_and_ownership(action):
    ref = {"value": None}
    channel = _bind(cron_controller=ref)
    handler = channel.methods[f"cron.job.{action}"]
    lookup = AsyncMock(return_value=None)
    ref["value"] = SimpleNamespace(get_job=lookup)

    await handler(object(), "shape", [], None)
    await handler(object(), "blank", {"id": "  ", "patch": 1, "enabled": 1}, None)
    lookup.assert_not_awaited()
    assert [(r["id"], r["code"], r["error"]) for r in channel.responses] == [
        ("shape", "BAD_REQUEST", "params must be object"),
        ("blank", "BAD_REQUEST", "id is required"),
    ]

    await handler(object(), "lookup", {"id": "  job-1  ", "enabled": False}, None, "owner")
    lookup.assert_awaited_once_with("job-1", project_id=None, user_id="owner", group_id="", bot_id="")
    assert len(channel.responses) == 3
    assert channel.responses[-1]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_cron_job_update_rejects_a_different_authenticated_owner() -> None:
    cron = _OwnedCronController()
    channel = _bind(cron_controller=cron)
    await channel.methods["cron.job.update"](
        object(), "req-cron-owner", {"id": "cron-owner", "patch": {"name": "changed"}}, None, "user-other"
    )
    assert cron.update_calls == 0
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_cron_job_run_now_accepts_matching_owner_with_dict_job() -> None:
    cron = _DictOwnedCronController()
    channel = _bind(cron_controller=cron)
    await channel.methods["cron.job.run_now"](
        object(), "req-cron-run", {"id": "cron-dict-owner"}, None, "user-owner"
    )
    assert cron.run_now_calls == 1
    assert cron.get_kwargs["project_id"] is None
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"]["run_id"] == "run-1"


@pytest.mark.asyncio
async def test_cron_job_run_now_rejects_dict_job_with_different_owner() -> None:
    cron = _DictOwnedCronController()
    channel = _bind(cron_controller=cron)
    await channel.methods["cron.job.run_now"](
        object(), "req-cron-run", {"id": "cron-dict-owner"}, None, "user-other"
    )
    assert cron.run_now_calls == 0
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
@pytest.mark.parametrize("targets", ["web", "feishu:im-app"])
async def test_agentos_cron_create_does_not_read_gateway_session_metadata(monkeypatch, targets) -> None:
    cron = _CapturingCronController()
    client = _CapturingSessionListAgentClient()
    channel = _bind(agent_client=client, cron_controller=cron)
    monkeypatch.setattr("agent_gateway.routing.e2a_proxy.is_agentos_routing_client", lambda _client: True)
    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fail_if_asked_agent_binding,
    )
    await channel.methods["cron.job.create"](
        SimpleNamespace(_jiuwen_app_id="browser-app"),
        "req-cron",
        {"name": "job", "cron_expr": "* * * * *", "targets": targets},
        "user-session",
        "user-1",
    )
    assert channel.responses[-1]["ok"] is True
    assert "_agentos_project_binding_verified" not in cron.params
    assert "project_dir" not in cron.params
    assert cron.params.get("app_id") == ("browser-app" if targets == "web" else None)
    assert cron.params["project_id"] == "default"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "work_mode, expected_project_id",
    [("work", "default"), ("code", "default_code"), (None, "default")],
)
async def test_cron_create_without_project_materializes_default_id(monkeypatch, work_mode, expected_project_id):
    cron = _CapturingCronController()
    channel = _bind(agent_client=object(), cron_controller=cron)
    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fail_if_asked_agent_binding,
    )
    params = {"name": "job", "cron_expr": "* * * * *", "project_dir": ""}
    if work_mode is not None:
        params["work_mode"] = work_mode
    await channel.methods["cron.job.create"](
        SimpleNamespace(), "req-cron-default", params, "user-session", "user-1"
    )
    assert channel.responses[-1]["ok"] is True, channel.responses[-1]
    assert cron.params["project_id"] == expected_project_id
    assert "_agentos_project_binding_verified" not in cron.params


@pytest.mark.asyncio
async def test_cron_create_keeps_explicit_default_project_id(monkeypatch) -> None:
    cron = _CapturingCronController()
    channel = _bind(agent_client=object(), cron_controller=cron)
    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fail_if_asked_agent_binding,
    )
    await channel.methods["cron.job.create"](
        SimpleNamespace(),
        "req-cron-explicit-default",
        {"name": "job", "cron_expr": "* * * * *", "project_id": "default_code"},
        "user-session",
        "user-1",
    )
    assert channel.responses[-1]["ok"] is True, channel.responses[-1]
    assert cron.params["project_id"] == "default_code"
    assert "_agentos_project_binding_verified" not in cron.params


@pytest.mark.asyncio
async def test_cron_create_with_project_asks_the_agent(monkeypatch) -> None:
    cron = _CapturingCronController()
    channel = _bind(agent_client=object(), cron_controller=cron)
    seen: dict = {}

    async def _fake_resolve_agent_cron_project_binding(**kwargs):
        seen.update(kwargs)
        return True, {"project_id": "proj_2e7a6278", "work_mode": "work"}

    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fake_resolve_agent_cron_project_binding,
    )
    ws = SimpleNamespace(_web_routing={"user_id": "zxy", "group_id": "group-1", "bot_id": "bot-1"})
    await channel.methods["cron.job.create"](
        ws,
        "req-cron-project",
        {
            "name": "job",
            "cron_expr": "0 0 8 * * ? *",
            "project_id": "proj_2e7a6278",
            "project_dir": "/work/zxy",
            "work_mode": "work",
        },
        "user-session",
        "zxy",
    )
    assert channel.responses[-1]["ok"] is True, channel.responses[-1]
    assert seen["params"]["project_id"] == "proj_2e7a6278"
    assert seen["metadata"]["routing"]["group_id"] == "group-1"
    assert seen["metadata"]["routing"]["bot_id"] == "bot-1"
    assert cron.params["project_id"] == "proj_2e7a6278"
    assert cron.params["work_mode"] == "work"
    assert cron.params["_agentos_project_binding_verified"] is True
    assert "project_dir" not in cron.params


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old_id", "old_mode", "binding", "new_id", "new_mode"),
    [
        ("default", "work", {"project_id": "default", "work_mode": "work"}, "default", "work"),
        ("default_code", "code", {"project_id": "default_code", "work_mode": "code"}, "default_code", "code"),
        ("proj_1", "code", {"project_id": ""}, "default_code", "code"),
        ("proj_1", "code", {"project_dir": "", "work_mode": None}, "default_code", "code"),
        ("proj_1", "work", {"project_id": None}, "default", "work"),
        ("proj_1", "code", {"project_dir": None, "work_mode": " "}, "default_code", "code"),
        ("proj_1", "work", {"project_id": "", "work_mode": "code"}, "default_code", "code"),
        ("proj_1", "work", {"project_id": "default_code"}, "default_code", "code"),
        ("proj_1", "code", {"project_id": "default"}, "default", "work"),
        ("proj_1", "work", {"project_id": "default_code", "work_mode": "work"}, "default_code", "code"),
        ("proj_1", "code", {"project_id": "", "_agentos_project_binding_verified": True}, "default_code", "code"),
    ],
)
async def test_cron_update_default_binding_without_agent(
    monkeypatch, old_id, old_mode, binding, new_id, new_mode,
) -> None:
    """工作台回传默认项目或主动取消项目绑定，都应保存规范化的项目和工作模式。"""
    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fail_if_asked_agent_binding,
    )
    owner = {"user_id": "u1", "group_id": "g1", "bot_id": "b1"}
    data = dict(owner, id="job-1", project_id=old_id, work_mode=old_mode, targets="web")
    job = SimpleNamespace(**data, to_dict=lambda: dict(data))
    store = SimpleNamespace(get_job=AsyncMock(return_value=job), update_job=AsyncMock(return_value=job))
    scheduler = SimpleNamespace(project_execution_allowed=AsyncMock(return_value=True), reload=AsyncMock())
    channel = _bind(cron_controller=CronController(store=store, scheduler=scheduler))

    await channel.methods["cron.job.update"](
        SimpleNamespace(_web_routing=owner), "req-1",
        {"id": "job-1", "patch": {"name": "new", **binding}}, None, "u1",
    )

    assert channel.responses[-1]["ok"] is True, channel.responses[-1]
    store.update_job.assert_awaited_once_with(
        "job-1", {"name": "new", "project_id": new_id, "work_mode": new_mode},
    )
    scheduler.project_execution_allowed.assert_awaited_once_with(new_id, "u1", "g1", "b1")


@pytest.mark.asyncio
async def test_agentos_cron_update_project_fields_with_dict_job(monkeypatch) -> None:
    class _AgentOSClient:
        server_ready = True

    class _DictUpdateCronController:
        def __init__(self) -> None:
            self.job = {
                "id": "cron-dict-1",
                "user_id": "user-1",
                "work_mode": "work",
                "session_id": "sess-1",
            }
            self.update_calls: list[tuple[str, dict]] = []

        async def get_job(self, job_id, **_kwargs):
            return dict(self.job) if job_id == self.job["id"] else None

        async def update_job(self, job_id, patch, **_kwargs):
            self.update_calls.append((job_id, dict(patch)))
            return {"id": job_id, **patch}

    cron = _DictUpdateCronController()
    channel = _bind(agent_client=_AgentOSClient(), cron_controller=cron)
    monkeypatch.setattr("agent_gateway.routing.e2a_proxy.is_agentos_routing_client", lambda _client: True)

    async def _fake_resolve_agent_cron_project_binding(**kwargs):
        return True, {"project_id": "user-proj-1", "work_mode": "code"}

    monkeypatch.setattr(
        "agent_gateway.routing.e2a_proxy.resolve_agent_cron_project_binding",
        _fake_resolve_agent_cron_project_binding,
    )
    await channel.methods["cron.job.update"](
        object(),
        "req-cron-update",
        {"id": "cron-dict-1", "patch": {"project_id": "user-proj-1"}},
        None,
        "user-1",
    )
    assert channel.responses[-1]["ok"] is True, channel.responses[-1]
    assert cron.update_calls, "controller.update_job must be invoked"
    patch = cron.update_calls[0][1]
    assert patch["project_id"] == "user-proj-1"
    assert patch["work_mode"] == "code"
    assert patch["_agentos_project_binding_verified"] is True


@pytest.mark.asyncio
async def test_path_set_reloads_config_and_resets_agent_browser_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 企业版 + legacy 共享目录：保留本地写回与 runtime 重启语义。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    agent_client = _offline_local_client()
    saved_configs: list[dict] = []
    lifecycle_calls: list[tuple[str, object]] = []
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(app_web_handlers, "update_browser_in_config", lambda config: saved_configs.append(config))
    monkeypatch.setattr(
        app_web_handlers,
        "get_config",
        lambda: {"browser": {"chrome_path": "", "headless": True}},
    )

    async def fake_clear(client):
        lifecycle_calls.append(("reload", client))

    async def fake_restart(client, **kwargs):
        lifecycle_calls.append(("restart", client, kwargs))

    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", fake_clear)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", fake_restart)
    channel = _bind(agent_client=agent_client)
    await channel.methods["path.set"](
        object(),
        "req-path",
        {"chrome_path": " C:\\Chrome\\chrome.exe ", "headless": False},
        "sess-1",
    )
    assert saved_configs == [{"chrome_path": "C:\\Chrome\\chrome.exe", "headless": False}]
    assert lifecycle_calls == [
        ("reload", agent_client),
        ("restart", agent_client, {"previous_chrome_path": "", "previous_headless": True}),
    ]
    assert channel.responses[-1] == {
        "id": "req-path",
        "ok": True,
        "payload": {
            "chrome_path": "C:\\Chrome\\chrome.exe",
            "headless": False,
            "decision_mode": "llm",
            "decision_provider": "typesafe",
            "jev_key_configured": False,
            "decision_model": "jev-1.13.0",
            "decision_api_base": "https://api.typesafe.ai/v1",
            "decision_display_name": "",
        },
        "error": None,
        "code": None,
    }


@pytest.mark.asyncio
async def test_path_set_refuses_jev_without_its_key_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 企业版 + legacy 共享目录：本地校验 hybrid 模式缺 key 时拒绝写回。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    agent_client = _offline_local_client()
    writes: list[object] = []
    monkeypatch.delenv("TEST_JEV_UI_KEY", raising=False)
    monkeypatch.setattr(app_web_handlers, "update_browser_in_config", writes.append)
    monkeypatch.setattr(
        app_web_handlers,
        "get_config",
        lambda: {"browser": {"decision": {"provider": "openrouter", "api_key_env": "TEST_JEV_UI_KEY"}}},
    )

    async def fail_if_called(*_args, **_kwargs):
        writes.append("runtime touched")

    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", fail_if_called)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", fail_if_called)
    channel = _bind(agent_client=agent_client)
    await channel.methods["path.set"](
        object(), "req-jev", {"chrome_path": "", "headless": True, "decision_mode": "hybrid"}, "sess-1"
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    assert writes == []


@pytest.mark.asyncio
async def test_path_set_round_trips_jev_display_name(monkeypatch) -> None:
    # 企业版 + 无 client：本地写回 display_name 并回显。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    from agent_gateway.common import config as config_module

    current = {"browser": {"decision": {"mode": "llm", "provider": "typesafe"}}}
    monkeypatch.setattr(app_web_handlers, "get_config", lambda: current)
    monkeypatch.setattr(app_web_handlers, "update_browser_in_config", lambda updates: None)

    def save_decision(updates):
        for key, value in updates.items():
            if key == "display_name" and value is None:
                current["browser"]["decision"].pop(key, None)
            else:
                current["browser"]["decision"][key] = value

    monkeypatch.setattr(config_module, "update_browser_decision_in_config", save_decision)

    async def no_runtime_change(*_args, **_kwargs):
        return None

    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", no_runtime_change)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", no_runtime_change)
    channel = _bind()
    await channel.methods["path.set"](
        object(), "req-name", {"chrome_path": "", "decision_display_name": "  My Jev  "}, "sess-1"
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"]["decision_display_name"] == "My Jev"
    assert current["browser"]["decision"]["display_name"] == "My Jev"


@pytest.mark.asyncio
async def test_personal_legacy_path_get_proxies_to_agent_server(monkeypatch) -> None:
    # 回归（A4g 对齐）：个人版 legacy 共享目录的 path.get 统一经目标
    # AgentServer——config.save_all 已写 AgentServer 侧环境，读取跟随同一侧
    # 才能看到已保存的 Jev key（修复保存成功后显示"未配置"）。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    payload = {
        "chrome_path": "/usr/bin/chromium",
        "headless": False,
        "decision_mode": "hybrid",
        "jev_key_configured": True,
    }
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods["path.get"](object(), "req-path-get", {}, "sess-1")
    send_request.assert_awaited_once()
    assert send_request.call_args.args[0].method == "path.get"
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload
    assert channel.responses[-1]["payload"]["jev_key_configured"] is True


@pytest.mark.asyncio
async def test_personal_legacy_path_set_proxies_to_agent_server(monkeypatch) -> None:
    # 个人版 legacy 共享目录的 path.set 同样经目标 AgentServer 写入；
    # on_done 维护回调（清 AgentServer config 缓存、重启浏览器 runtime）
    # 仍随成功响应触发。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    payload = {"chrome_path": "/usr/bin/chromium", "headless": False, "jev_key_configured": True}
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    cache_clear = AsyncMock()
    runtime_restart = AsyncMock()
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", cache_clear)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", runtime_restart)
    channel = _bind(agent_client=client)
    await channel.methods["path.set"](
        object(),
        "req-path-set",
        {"chrome_path": "/usr/bin/chromium", "headless": False, "decision_mode": "hybrid"},
        "sess-1",
    )
    proxied_methods = [call.args[0].method for call in send_request.await_args_list]
    assert "path.get" in proxied_methods  # prev fetch for runtime identity
    assert "path.set" in proxied_methods
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload
    cache_clear.assert_awaited_once_with(client)
    runtime_restart.assert_awaited_once()


@pytest.mark.asyncio
async def test_personal_path_get_without_agent_server_is_unavailable(monkeypatch) -> None:
    # 个人版无可用 AgentServer：与 A4g 后的 config.* 一致，返回
    # SERVICE_UNAVAILABLE，不再回落读 Gateway 本地启动环境。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    channel = _bind()
    await channel.methods["path.get"](object(), "req-path-noagent", {}, "sess-1")
    resp = channel.responses[-1]
    assert resp["ok"] is False
    assert resp["code"] == "SERVICE_UNAVAILABLE"
    assert resp["error"] == "AgentServer is unavailable"


@pytest.mark.asyncio
async def test_personal_path_set_without_agent_server_is_unavailable(monkeypatch) -> None:
    # 个人版无可用 AgentServer：path.set 同样返回 SERVICE_UNAVAILABLE，且绝不
    # 回落 Gateway 本地写回——否则"保存成功但写错一侧"的故障将原样回归。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    writes: list[object] = []
    monkeypatch.setattr(app_web_handlers, "update_browser_in_config", lambda updates: writes.append(updates))

    async def fail_if_touched(*_args, **_kwargs):
        raise AssertionError("local maintenance path must not run")

    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", fail_if_touched)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", fail_if_touched)
    channel = _bind()
    await channel.methods["path.set"](
        object(),
        "req-path-set-noagent",
        {"chrome_path": "/usr/bin/chromium", "headless": False},
        "sess-1",
    )
    resp = channel.responses[-1]
    assert resp["ok"] is False
    assert resp["code"] == "SERVICE_UNAVAILABLE"
    assert resp["error"] == "AgentServer is unavailable"
    assert writes == []


@pytest.mark.asyncio
async def test_personal_unready_legacy_client_contract(monkeypatch) -> None:
    # 个人版"有 client 但未 ready"（桌面启动窗口期）的契约随基线不同：
    # - develop：_agent_unavailable 有 can_reconnect 契约（请求驱动重连），
    #   可重连的未 ready client 仍走代理路径；
    # - release/0.1.0：基线早于该契约，未 ready 一律视为不可用 →
    #   SERVICE_UNAVAILABLE。两侧都与 config.* 的处理一致。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    client = _offline_local_client()
    assert client.server_ready is False
    has_reconnect_contract = hasattr(type(client), "can_reconnect")
    if has_reconnect_contract:
        monkeypatch.setattr(type(client), "can_reconnect", property(lambda self: True))
    payload = {"chrome_path": "/usr/bin/chromium", "headless": True, "jev_key_configured": True}
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    monkeypatch.setattr(client, "send_request", send_request)
    channel = _bind(agent_client=client)
    await channel.methods["path.get"](object(), "req-path-unready", {}, "sess-1")
    resp = channel.responses[-1]
    if has_reconnect_contract:
        send_request.assert_awaited_once()
        assert send_request.call_args.args[0].method == "path.get"
        assert resp["ok"] is True
        assert resp["payload"] == payload
    else:
        assert resp["ok"] is False
        assert resp["code"] == "SERVICE_UNAVAILABLE"
        assert resp["error"] == "AgentServer is unavailable"


@pytest.mark.asyncio
async def test_enterprise_runtime_routed_path_uses_local_execution(monkeypatch) -> None:
    # 企业版 + RuntimeRouted：与 config.*（_register_config_proxy）同判据走本地。
    # 该判据下 config.set/save_all 本就是 Gateway 本地 handler（runtime HTTP 无
    # config REST，企业配置读 Gateway Manager 库），path 读写保持同侧，避免
    # "保存写 Gateway 侧、读取却代理到 Pod"的企业版读写分离。
    class RenamedRuntimeClient:
        """显式声明 runtime 能力，不依赖实现类名。"""
        agent_client_mode = "runtime"

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    client = RenamedRuntimeClient()
    saved_configs: list[dict] = []
    monkeypatch.setattr(app_web_handlers, "update_browser_in_config", lambda config: saved_configs.append(config))
    monkeypatch.setattr(
        app_web_handlers,
        "get_config",
        lambda: {"browser": {"chrome_path": "", "headless": True}},
    )
    cache_clear = AsyncMock()
    runtime_restart = AsyncMock()
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", cache_clear)
    monkeypatch.setattr(app_web_handlers, "_restart_agent_browser_runtime", runtime_restart)
    channel = _bind(agent_client=client)
    await channel.methods["path.get"](object(), "req-rr-path-get", {}, "sess-1")
    get_resp = channel.responses[-1]
    assert get_resp["ok"] is True
    assert get_resp["payload"]["chrome_path"] == ""
    await channel.methods["path.set"](
        object(),
        "req-rr-path-set",
        {"chrome_path": "/usr/bin/chromium", "headless": False},
        "sess-1",
    )
    set_resp = channel.responses[-1]
    assert saved_configs == [{"chrome_path": "/usr/bin/chromium", "headless": False}]
    assert set_resp["ok"] is True
    assert set_resp["payload"]["chrome_path"] == "/usr/bin/chromium"
    cache_clear.assert_awaited_once_with(client)
    runtime_restart.assert_awaited_once()


@pytest.mark.asyncio
async def test_enterprise_no_runtime_models_list_uses_gateway_manager(monkeypatch) -> None:
    from agent_gateway.enterprise.config.effective.schemas import TemplateRefSlot

    async def _fake_load(_request, _slots):
        return SimpleNamespace(models={
            TemplateRefSlot.DEFAULT_MODEL.value: [{
                "template_id": "mdl-enterprise-default",
                "model_id": "GLM-5.3",
                "template_name": "企业默认",
                "api_base": "https://manager.example/v1",
                "model_provider": "OpenAI",
                "timeout": 60,
                "parameters": {"temperature": 0.7, "reasoning_level": "off"},
            }]
        })

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr("agent_gateway.enterprise.config.effective.loader.load_effective_enterprise_config", _fake_load)
    channel = _bind()
    await channel.methods["models.list"](object(), "req-ent-models", {}, "session-1")
    resp = channel.responses[-1]
    assert resp["ok"] is True
    assert resp["payload"]["model_source"] == "enterprise"
    assert resp["payload"]["active_model"] == "GLM-5.3"
    assert resp["payload"]["models"][0]["model_name"] == "GLM-5.3"
    assert resp["payload"]["models"][0]["model_id"] == "mdl-enterprise-default"
    assert resp["payload"]["models"][0]["alias"] == "企业默认"
    assert resp["payload"]["models"][0]["api_key"] == ""


@pytest.mark.asyncio
async def test_enterprise_e2a_models_list_uses_gateway_manager_catalog(monkeypatch) -> None:
    """Enterprise E2A (websocket AgentServer) clients also get the Manager catalog.

    models.list is registered with enterprise_local=True: the local enterprise
    branch must not depend on gateway_owns_config, otherwise the AgentServer
    config.yaml catalog (with unresolvable placeholder entries) leaks to the
    frontend as unknown model_id (B_20261208_2134-enterprise-models-catalog).
    """
    from agent_gateway.enterprise.config.effective.schemas import TemplateRefSlot

    async def _fake_load(_request, _slots):
        return SimpleNamespace(models={
            TemplateRefSlot.DEFAULT_MODEL.value: [{
                "template_id": "mdl-e2a-enterprise",
                "model_id": "GLM-5.2",
                "template_name": "e2a-default",
                "api_base": "https://manager.example/v1",
                "model_provider": "OpenAI",
                "timeout": 60,
                "parameters": {"temperature": 0.9},
            }]
        })

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.loader.load_effective_enterprise_config",
        _fake_load,
    )
    send_request = AsyncMock()
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods["models.list"](object(), "req-ent-e2a-models", {}, "session-1")
    resp = channel.responses[-1]
    assert resp["ok"] is True
    assert resp["payload"]["model_source"] == "enterprise"
    assert resp["payload"]["active_model"] == "GLM-5.2"
    assert resp["payload"]["models"][0]["model_id"] == "mdl-e2a-enterprise"
    assert resp["payload"]["models"][0]["model_name"] == "GLM-5.2"
    assert resp["payload"]["models"][0]["api_key"] == ""
    # The E2A websocket client must not be proxied for the enterprise catalog.
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_runtime_models_list_uses_gateway_manager_catalog(monkeypatch) -> None:
    """Runtime-managed enterprise deployments keep using the local branch."""
    from agent_gateway.enterprise.config.effective.schemas import TemplateRefSlot

    class RuntimeClient:
        agent_client_mode = "runtime"

    async def _fake_load(_request, _slots):
        return SimpleNamespace(models={
            TemplateRefSlot.DEFAULT_MODEL.value: [{
                "template_id": "mdl-runtime-enterprise",
                "model_id": "GLM-5.2",
                "template_name": "runtime-default",
            }]
        })

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.loader.load_effective_enterprise_config",
        _fake_load,
    )
    channel = _bind(agent_client=RuntimeClient())
    await channel.methods["models.list"](object(), "req-ent-runtime-models", {}, "session-1")
    resp = channel.responses[-1]
    assert resp["ok"] is True
    assert resp["payload"]["model_source"] == "enterprise"
    assert resp["payload"]["models"][0]["model_id"] == "mdl-runtime-enterprise"


@pytest.mark.asyncio
async def test_enterprise_e2a_models_list_manager_failure_does_not_fall_back(monkeypatch) -> None:
    """Manager catalog failures surface as INTERNAL_ERROR without E2A fallback.

    Falling back would re-deliver the AgentServer config.yaml catalog and
    reintroduce the ghost entry the unification removes. The raw exception
    must not leak to the frontend: the error text stays generic.
    """
    async def _broken_load(_request, _slots):
        raise RuntimeError("manager db unavailable")

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.effective.loader.load_effective_enterprise_config",
        _broken_load,
    )
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"models": []}))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods["models.list"](object(), "req-ent-e2a-fail", {}, "session-1")
    resp = channel.responses[-1]
    assert resp["ok"] is False
    assert resp["code"] == "INTERNAL_ERROR"
    assert resp["error"] == "enterprise model catalog unavailable"
    assert "manager db unavailable" not in resp["error"]
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_enterprise_e2a_models_list_unready_or_empty_catalog_errors(monkeypatch) -> None:
    """Unready (loader None) or empty enterprise catalogs must not look ok.

    A silent 200 + empty catalog leaves the frontend picker blank with no
    hint, which is harder to diagnose than an explicit error.
    """
    from agent_gateway.enterprise.config.effective.schemas import TemplateRefSlot

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"models": []}))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)

    async def _none_load(_request, _slots):
        return None

    async def _empty_load(_request, _slots):
        return SimpleNamespace(models={TemplateRefSlot.DEFAULT_MODEL.value: []})

    for _name, _load in (("_none", _none_load), ("_empty", _empty_load)):
        monkeypatch.setattr(
            "agent_gateway.enterprise.config.effective.loader.load_effective_enterprise_config",
            _load,
        )
        await channel.methods["models.list"](object(), f"req-ent-{_name}", {}, "session-1")
        resp = channel.responses[-1]
        assert resp["ok"] is False
        assert resp["code"] == "INTERNAL_ERROR"
        assert resp["error"] == "enterprise model catalog unavailable"
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_personal_legacy_models_list_still_proxies_to_agent_server(monkeypatch) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    payload = {
        "model_source": "agent_server",
        "active_model": "personal-from-yaml",
        "models": [{"model_name": "personal-from-yaml"}],
    }
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods["models.list"](object(), "req-personal", {}, "session-1")
    send_request.assert_awaited_once()
    assert send_request.call_args.args[0].method == "models.list"
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload
    assert channel.responses[-1]["payload"].get("model_source") != "enterprise"
    assert channel.responses[-1]["payload"]["models"][0]["model_name"] == "personal-from-yaml"


@pytest.mark.asyncio
async def test_personal_legacy_memory_forbidden_get_proxies_to_agent_server(monkeypatch) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    payload = {"enabled": True, "patterns": ["secret"], "description": {"zh": "x"}}
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    await channel.methods["memory.forbidden.get"](object(), "req-memory-get", {}, "session-1")
    send_request.assert_awaited_once()
    assert send_request.call_args.args[0].method == "memory.forbidden.get"
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload


@pytest.mark.asyncio
async def test_personal_legacy_memory_forbidden_set_proxies_to_agent_server(monkeypatch) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    payload = {"ok": True}
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    params = {"enabled": True, "patterns": ["secret"]}
    await channel.methods["memory.forbidden.set"](
        object(), "req-memory-set", params, "session-1"
    )
    send_request.assert_awaited_once()
    request = send_request.call_args.args[0]
    assert request.method == "memory.forbidden.set"
    assert request.params == params
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
async def test_memory_forbidden_without_agent_server_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    channel = _bind()
    await channel.methods["memory.forbidden.get"](
        object(), "req-memory-no-agent", {}, "session-1"
    )
    resp = channel.responses[-1]
    assert resp["ok"] is False
    assert resp["code"] == "SERVICE_UNAVAILABLE"
    assert resp["error"] == "AgentServer is unavailable"


@pytest.mark.asyncio
async def test_memory_forbidden_set_without_agent_server_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    channel = _bind()
    await channel.methods["memory.forbidden.set"](
        object(), "req-memory-set-no-agent", {"enabled": True}, "session-1"
    )
    resp = channel.responses[-1]
    assert resp["ok"] is False
    assert resp["code"] == "SERVICE_UNAVAILABLE"
    assert resp["error"] == "AgentServer is unavailable"


@pytest.mark.asyncio
async def test_models_delete_forwards_without_reference_gate(monkeypatch) -> None:
    """Session-bound models stay deletable; AgentServer owns the delete policy."""
    from agent_gateway.routing import e2a_proxy

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    client = _ready_shared_client()
    fetch = AsyncMock()
    proxy = AsyncMock()
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", fetch)
    monkeypatch.setattr(e2a_proxy, "proxy_unary_request", proxy)
    channel = _bind(agent_client=client)

    await channel.methods["models.delete"](
        object(), "delete-model", {"model_id": "mdl_test"}, "session-1", "user-1",
    )

    fetch.assert_not_awaited()
    request = proxy.call_args.kwargs
    assert request["req_method"] is ReqMethod.MODELS_DELETE
    assert request["params"] == {"model_id": "mdl_test"}


@pytest.mark.asyncio
async def test_hooks_list_degrades_when_agent_is_unavailable(monkeypatch) -> None:
    from agent_gateway.routing import e2a_proxy

    client = _ready_shared_client()
    fetch = AsyncMock(return_value=(False, {"error": "down"}))
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", fetch)
    channel = _bind(agent_client=client)

    await channel.methods["hooks.list"](
        object(), "hooks-degraded", {}, "session-1", "user-1",
    )

    assert fetch.await_args.kwargs["agent_client"] is client
    assert fetch.await_args.kwargs["user_id"] == "user-1"
    payload = channel.responses[-1]["payload"]
    assert payload["degraded"] is True
    assert payload["source"] == "gateway"
    assert payload["events"]


@pytest.mark.asyncio
async def test_hooks_list_degrades_on_non_dict_agent_payload(monkeypatch) -> None:
    from agent_gateway.routing import e2a_proxy

    client = _ready_shared_client()
    fetch = AsyncMock(return_value=(True, "not-a-dict"))
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", fetch)
    client_ref = {}
    channel = _bind(agent_client=client_ref)
    client_ref["value"] = client

    await channel.methods["hooks.list"](
        SimpleNamespace(_gateway_user_id="tui-only"), "hooks-bad-payload", {}, "session-1",
    )

    assert fetch.await_args.kwargs["agent_client"] is client
    assert fetch.await_args.kwargs["user_id"] is None
    payload = channel.responses[-1]["payload"]
    assert payload["degraded"] is True
    assert payload["source"] == "gateway"
    assert payload["events"]


@pytest.mark.asyncio
async def test_models_delete_uses_connection_auth_session(monkeypatch) -> None:
    from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY
    from agent_gateway.routing import e2a_proxy

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: False)
    client = _ready_shared_client()
    proxy = AsyncMock()
    monkeypatch.setattr(e2a_proxy, "proxy_unary_request", proxy)
    channel = _bind(agent_client=client)
    ws = SimpleNamespace(_jiuwen_auth_session="trusted-session")

    await channel.methods["models.delete"](
        ws,
        "delete-model-auth",
        {"model_id": "mdl_test", E2A_AUTH_SESSION_PARAM_KEY: "client-session"},
        "session-1",
        "user-1",
    )

    request = proxy.call_args.kwargs
    assert request["req_method"] is ReqMethod.MODELS_DELETE
    assert request["params"] == {
        "model_id": "mdl_test",
        E2A_AUTH_SESSION_PARAM_KEY: "trusted-session",
    }


@pytest.fixture
def cleared_openai_account_login_jobs():
    with app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS_LOCK:
        app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS.clear()
    yield
    with app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS_LOCK:
        app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS.clear()


class FakeOpenAIAccountAuthManager:
    authenticated = False
    needs_refresh = False
    poll_started = threading.Event()
    release_poll = threading.Event()

    def __init__(self):
        self.base_url = "https://chatgpt.com/backend-api/codex"

    @classmethod
    def reset(cls):
        cls.authenticated = False
        cls.needs_refresh = False
        cls.poll_started = threading.Event()
        cls.release_poll = threading.Event()

    def status(self):
        return SimpleNamespace(
            authenticated=self.authenticated,
            auth_path=Path("test-auth.json"),
            has_refresh_token=self.authenticated,
            expires_at=None,
            needs_refresh=self.needs_refresh,
            error=None,
        )

    def poll_device_login(self, device_code):
        del device_code
        self.poll_started.set()
        if not self.release_poll.wait(timeout=2):
            raise TimeoutError("test poll was not released")
        type(self).authenticated = True
        type(self).needs_refresh = False
        return object()

    def logout(self):
        type(self).authenticated = False
        type(self).needs_refresh = False
        return True


class FakeOpenAIAccountModelCatalog:
    def __init__(self, *, base_url):
        self.base_url = base_url

    def list_model_ids(self, *, auth_manager):
        type(auth_manager).authenticated = True
        type(auth_manager).needs_refresh = False
        return ["gpt-test"]


@pytest.mark.asyncio
async def test_openai_account_models_list_returns_refreshed_auth_status(
    monkeypatch,
    cleared_openai_account_login_jobs,
):
    del cleared_openai_account_login_jobs
    FakeOpenAIAccountAuthManager.reset()
    FakeOpenAIAccountAuthManager.needs_refresh = True
    monkeypatch.setattr(app_web_handlers, "OpenAIAccountAuthManager", FakeOpenAIAccountAuthManager)
    monkeypatch.setattr(app_web_handlers, "OpenAIAccountModelCatalog", FakeOpenAIAccountModelCatalog)
    channel = _bind()
    await channel.methods["openai_account.models.list"](object(), "req-models", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {
        "models": ["gpt-test"],
        "base_url": "https://chatgpt.com/backend-api/codex",
        "auth": {
            "authenticated": True,
            "auth_path": "test-auth.json",
            "has_refresh_token": True,
            "expires_at": None,
            "needs_refresh": False,
            "error": None,
            "base_url": "https://chatgpt.com/backend-api/codex",
        },
    }


@pytest.mark.asyncio
async def test_openai_account_logout_clears_pending_login_jobs(
    monkeypatch,
    cleared_openai_account_login_jobs,
):
    del cleared_openai_account_login_jobs
    FakeOpenAIAccountAuthManager.reset()
    FakeOpenAIAccountAuthManager.authenticated = True
    monkeypatch.setattr(app_web_handlers, "OpenAIAccountAuthManager", FakeOpenAIAccountAuthManager)
    app_web_handlers._store_openai_account_login_job(
        "login-1",
        app_web_handlers._OpenAIAccountLoginJob(
            device_code=SimpleNamespace(),
            created_at=time.time(),
            expires_at=time.time() + 60,
        ),
    )
    channel = _bind()
    await channel.methods["openai_account.auth.logout"](object(), "req-logout", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    assert app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS == {}


@pytest.mark.asyncio
async def test_openai_account_logout_wins_against_inflight_poll(
    monkeypatch,
    cleared_openai_account_login_jobs,
):
    del cleared_openai_account_login_jobs
    FakeOpenAIAccountAuthManager.reset()
    monkeypatch.setattr(app_web_handlers, "OpenAIAccountAuthManager", FakeOpenAIAccountAuthManager)
    app_web_handlers._store_openai_account_login_job(
        "login-1",
        app_web_handlers._OpenAIAccountLoginJob(
            device_code=SimpleNamespace(),
            created_at=time.time(),
            expires_at=time.time() + 60,
        ),
    )
    channel = _bind()
    poll_task = asyncio.create_task(channel.methods["openai_account.auth.poll_login"](
        object(), "req-poll", {"login_id": "login-1"}, "sess-1"
    ))
    await asyncio.wait_for(asyncio.to_thread(FakeOpenAIAccountAuthManager.poll_started.wait), timeout=1)
    logout_task = asyncio.create_task(channel.methods["openai_account.auth.logout"](
        object(), "req-logout", {}, "sess-1"
    ))
    await asyncio.sleep(0.05)
    FakeOpenAIAccountAuthManager.release_poll.set()
    await asyncio.gather(poll_task, logout_task)
    assert FakeOpenAIAccountAuthManager.authenticated is False
    assert app_web_handlers._OPENAI_ACCOUNT_LOGIN_JOBS == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("channel.feishu.set_conf", {"apps": [{"app_id": "app-1"}]}),
        ("channel.dingtalk.set_conf", {"enabled": False, "client_id": "client-1"}),
        ("health_check.set_conf", {"every": 30, "target": "web"}),
        ("heartbeat.set_conf", {"every": 30, "target": "web"}),
    ],
)
async def test_config_save_handlers_respond_before_agent_reload_finishes(monkeypatch, method, params, channel_store):
    agent_client = FakeReloadAgentClient()
    channel_manager = FakeChannelManager()
    heartbeat_service = FakeHeartbeatService()
    persisted: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        app_web_handlers,
        "update_channel_in_config",
        lambda channel_id, conf: persisted.append((channel_id, dict(conf))),
    )
    monkeypatch.setattr(
        app_web_handlers,
        "update_health_check_in_config",
        lambda payload: persisted.append(("health_check", dict(payload))),
    )
    channel = _bind(
        agent_client=agent_client,
        channel_manager=channel_manager,
        heartbeat_service=heartbeat_service,
    )
    task = asyncio.create_task(channel.methods[method](object(), "req-save", params, "sess-1"))
    try:
        await asyncio.wait_for(agent_client.reload_started.wait(), timeout=0.5)
        if method.startswith("channel."):
            assert channel_store.get(method.split(".")[1])
        else:
            assert persisted
        assert channel.responses[-1]["id"] == "req-save"
        assert channel.responses[-1]["ok"] is True
    finally:
        agent_client.release_reload.set()
        await task
        await asyncio.wait_for(agent_client.reload_finished.wait(), timeout=0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["health_check.set_conf", "project.create", "project.remove", "project.restore"])
async def test_web_maintenance_task_is_retained_until_completion(monkeypatch, method):
    monkeypatch.setattr("agent_gateway.runtime.agent_prewarm.prewarm_enabled_by_env", lambda: True)
    monkeypatch.setattr(app_web_handlers, "update_health_check_in_config", lambda payload: None)
    started = asyncio.get_running_loop().create_future()
    release = asyncio.Event()

    async def send_request(envelope):
        if envelope.method in (ReqMethod.AGENT_RELOAD_CONFIG.value, ReqMethod.AGENT_PREWARM_SYNC.value):
            started.set_result((asyncio.current_task(), envelope))
            await release.wait()
        return SimpleNamespace(ok=True, payload={"project_id": "p1"})

    channel = _bind(
        agent_client=_ready_shared_client(AsyncMock(side_effect=send_request)),
        heartbeat_service=FakeHeartbeatService(),
        cron_controller=_CommitOnlyCronController(),
        channel_manager=SimpleNamespace(enabled_channels=["web", "acp", "tui", "web", "a2a"]),
    )
    is_project = method.startswith("project.")
    params = {"project_id": "p1"} if is_project else {"every": 30, "target": "web"}
    async with asyncio.timeout(2):
        await channel.methods[method](object(), "req-maintenance", params, "session")
        task, request = await started
        try:
            assert channel.responses[-1]["ok"] is True
            assert task in app_web_handlers._PENDING_BACKGROUND_TASKS
            if is_project:
                assert request.method == ReqMethod.AGENT_PREWARM_SYNC.value
                assert request.params == {"enabled_channels": ["tui", "web"]}
            else:
                assert request.method == ReqMethod.AGENT_RELOAD_CONFIG.value
        finally:
            release.set()
            await task
        assert task not in app_web_handlers._PENDING_BACKGROUND_TASKS


@pytest.mark.asyncio
async def test_task_asr_rpc_returns_transcript(monkeypatch):
    from agent_gateway.routing import e2a_proxy

    async def fetch_config(**kwargs):
        assert kwargs['req_method'].value == 'config.get'
        assert kwargs['timeout_seconds'] == 5
        assert kwargs['session_id'] == 'session'
        assert kwargs['user_id'] == 'user-1'
        return True, {'asr_api_base': 'https://asr.example/v1', 'asr_api_key': 'saved-key', 'asr_model': 'saved-model'}

    async def fake_transcribe(params, *, environ):
        assert params == {"audio_base64": "YXVkaW8=", "mime_type": "audio/webm"}
        assert environ == {'ASR_API_BASE': 'https://asr.example/v1', 'ASR_API_KEY': 'saved-key', 'ASR_MODEL_NAME': 'saved-model'}
        return "transcribed speech"

    monkeypatch.setattr(app_web_handlers, '_is_enterprise_edition', lambda: False)
    monkeypatch.setattr(e2a_proxy, 'fetch_agent_unary', fetch_config)
    monkeypatch.setattr(app_web_handlers, "transcribe_task_audio", fake_transcribe)
    channel = _bind()
    await channel.methods["task.asr.transcribe"](
        object(),
        "req-task-asr",
        {"audio_base64": "YXVkaW8=", "mime_type": "audio/webm"},
        "session",
        "user-1",
    )
    assert channel.responses[-1] == {
        "id": "req-task-asr",
        "ok": True,
        "payload": {"text": "transcribed speech"},
        "error": None,
        "code": None,
    }


@pytest.mark.asyncio
async def test_task_asr_config_failure_does_not_use_gateway_credentials(monkeypatch):
    from agent_gateway.routing import e2a_proxy

    async def unavailable(**kwargs):
        return False, {'error': 'AgentServer is unavailable', 'code': 'SERVICE_UNAVAILABLE'}

    async def unexpected_transcribe(*args, **kwargs):
        pytest.fail('must not use stale Gateway configuration')

    monkeypatch.setattr(app_web_handlers, '_is_enterprise_edition', lambda: False)
    monkeypatch.setattr(e2a_proxy, 'fetch_agent_unary', unavailable)
    monkeypatch.setattr(app_web_handlers, 'transcribe_task_audio', unexpected_transcribe)
    channel = _bind()
    await channel.methods['task.asr.transcribe'](object(), 'asr-unavailable', {}, 'session')
    assert channel.responses[-1]['ok'] is False
    assert channel.responses[-1]['code'] == 'SERVICE_UNAVAILABLE'


@pytest.mark.asyncio
async def test_external_cli_validate_paths_reports_existence(tmp_path):
    channel = _bind()
    existing_file = tmp_path / "claude.cmd"
    existing_file.write_text("demo")
    existing_dir = tmp_path / "cli-dir"
    existing_dir.mkdir()
    await channel.methods["external_cli.validate_paths"](
        object(),
        "req-validate-paths",
        {"paths": [str(existing_file), str(existing_dir), str(tmp_path / "missing"), " "]},
        "sess-validate-paths",
    )
    assert channel.responses[-1]["ok"] is True
    results = channel.responses[-1]["payload"]["results"]
    assert results[str(existing_file)] is True
    assert results[str(existing_dir)] is False
    assert results[str(tmp_path / "missing")] is False
    await channel.methods["external_cli.validate_paths"](
        object(),
        "req-validate-paths-bad",
        {"paths": "not-an-array"},
        "sess-validate-paths-bad",
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_external_cli_prune_path_histories_drops_only_confirmed_misses(monkeypatch):
    channel = _bind()
    pruned: list[tuple[str, list[str]]] = []

    def fake_prune(cli_agent, remove_paths):
        pruned.append((cli_agent, list(remove_paths)))
        return ["/kept/codex"]

    monkeypatch.setattr(
        "agent_gateway.common.config.prune_external_cli_path_histories_in_config",
        fake_prune,
    )
    await channel.methods["external_cli.prune_path_histories"](
        object(),
        "req-prune-paths",
        {"cli_agent": "Codex", "remove_paths": ["/gone/codex", " "]},
        "sess-prune-paths",
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"]["histories"] == ["/kept/codex"]
    assert pruned == [("codex", ["/gone/codex", " "])]
    await channel.methods["external_cli.prune_path_histories"](
        object(),
        "req-prune-paths-no-agent",
        {"remove_paths": ["/gone/codex"]},
        "sess-prune-paths-no-agent",
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    await channel.methods["external_cli.prune_path_histories"](
        object(),
        "req-prune-paths-bad",
        {"cli_agent": "codex", "remove_paths": "not-an-array"},
        "sess-prune-paths-bad",
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_config_save_all_nested_shape_triggers_install_gate(monkeypatch):
    client = _ready_shared_client()
    send_request = client.send_request
    monkeypatch.setattr(
        app_web_handlers,
        "_ensure_codex_dependency_available_or_start_install",
        lambda: {"status": "running", "error": "", "started_at": 1.0, "finished_at": 0.0},
    )
    channel = _bind(agent_client=client)
    await channel.methods["config.save_all"](
        object(),
        "req-save-all-nested-install",
        {"config": {
            "external_cli_agent_codex_enabled": "true",
            "external_cli_agent_codex_use_builtin": "true",
        }},
        "sess-save-all-nested",
    )
    assert channel.responses[-1]["ok"] is True
    installs = channel.responses[-1]["payload"]["external_cli_dependency_installs"]
    assert installs["codex"]["status"] == "running"
    assert channel.responses[-1]["payload"]["updated"] == []
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_install_gate_team_collision_top_level_wins(monkeypatch):
    client = _ready_shared_client()
    send_request = client.send_request
    ensure_calls: list[None] = []
    monkeypatch.setattr(
        app_web_handlers,
        "_ensure_codex_dependency_available_or_start_install",
        lambda: ensure_calls.append(None) or {
            "status": "running", "error": "", "started_at": 1.0, "finished_at": 0.0,
        },
    )
    channel = _bind(agent_client=client)
    await channel.methods["config.save_all"](
        object(),
        "req-team-collision",
        {
            "team": [{"team_name": "alpha", "external_cli_agents": [{"cli_agent": "codex"}]}],
            "config": {
                "team": [{"team_name": "alpha", "external_cli_agents": [{"cli_agent": "claude"}]}],
            },
        },
        "sess-team-collision",
    )
    assert ensure_calls
    assert channel.responses[-1]["ok"] is True
    installs = channel.responses[-1]["payload"]["external_cli_dependency_installs"]
    assert installs["codex"]["status"] == "running"
    assert channel.responses[-1]["payload"]["updated"] == []
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_config_set_starts_codex_dependency_install_without_saving_codex(monkeypatch):
    client = _ready_shared_client()
    send_request = client.send_request
    monkeypatch.setattr(
        app_web_handlers,
        "_ensure_codex_dependency_available_or_start_install",
        lambda: {"status": "running", "error": "", "started_at": 1.0, "finished_at": 0.0},
    )
    channel = _bind(agent_client=client)
    await channel.methods["config.set"](
        object(),
        "req-codex-installing",
        {
            "external_cli_agent_codex_enabled": "true",
            "external_cli_agent_codex_use_builtin": "true",
        },
        "sess-codex-installing",
    )
    assert channel.responses[-1]["ok"] is True
    installs = channel.responses[-1]["payload"]["external_cli_dependency_installs"]
    assert installs["codex"]["status"] == "running"
    send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_config_set_saves_claude_while_codex_dependency_is_installing(monkeypatch):
    client = _ready_shared_client()
    send_request = client.send_request
    monkeypatch.setattr(
        app_web_handlers,
        "_ensure_codex_dependency_available_or_start_install",
        lambda: {"status": "running", "error": "", "started_at": 1.0, "finished_at": 0.0},
    )
    monkeypatch.setattr(
        app_web_handlers,
        "_ensure_claude_dependency_available_or_start_install",
        lambda: None,
    )
    channel = _bind(agent_client=client)
    await channel.methods["config.set"](
        object(),
        "req-claude-codex-installing",
        {
            "external_cli_agent_claude_enabled": "true",
            "external_cli_agent_claude_use_builtin": "true",
            "external_cli_agent_codex_enabled": "true",
            "external_cli_agent_codex_use_builtin": "true",
        },
        "sess-claude-codex-installing",
    )
    assert channel.responses[-1]["ok"] is True
    installs = channel.responses[-1]["payload"]["external_cli_dependency_installs"]
    assert installs["codex"]["status"] == "running"
    assert "claude" not in installs
    send_request.assert_not_awaited()


def test_build_external_cli_publish_url_uses_web_channel_env(monkeypatch):
    monkeypatch.setenv("WEB_HOST", "0.0.0.0")
    monkeypatch.setenv("WEB_PORT", "29100")
    assert _build_external_cli_publish_url() == "ws://127.0.0.1:29100/ws"


def test_codex_dependency_install_is_not_started_twice(monkeypatch):
    install_started = threading.Event()
    release_install = threading.Event()
    install_calls: list[None] = []
    with app_web_handlers._CODEX_DEPENDENCY_INSTALL_LOCK:
        app_web_handlers._CODEX_DEPENDENCY_INSTALL_STATUS.update({
            "status": "idle", "error": "", "started_at": 0.0, "finished_at": 0.0,
        })
    original_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        app_web_handlers.importlib.util,
        "find_spec",
        lambda name: None if name == "openai_codex" else original_find_spec(name),
    )

    def install_once(force_reinstall: bool = False) -> None:
        install_calls.append(None)
        install_started.set()
        release_install.wait(timeout=5)

    monkeypatch.setattr(app_web_handlers, "_install_codex_dependency", install_once)
    real_thread = threading.Thread
    started_threads: list[threading.Thread] = []

    class _RecordingThread(real_thread):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            started_threads.append(self)

    monkeypatch.setattr(app_web_handlers.threading, "Thread", _RecordingThread)
    first = app_web_handlers._ensure_codex_dependency_available_or_start_install()
    assert install_started.wait(timeout=5)
    second = app_web_handlers._ensure_codex_dependency_available_or_start_install()
    release_install.set()
    for thread in started_threads:
        thread.join(timeout=5)
    assert first and first["status"] == "running"
    assert first["progress_kind"] == "installer_activity"
    assert second and second["status"] == "running"
    assert len(install_calls) == 1


def test_claude_dependency_install_running_snapshot_does_not_reenter_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailOnReentryLock:
        def __init__(self) -> None:
            self.locked = False

        def __enter__(self) -> None:
            if self.locked:
                raise AssertionError("Claude dependency lock was re-entered")
            self.locked = True

        def __exit__(self, *_args: object) -> None:
            self.locked = False

    lock = FailOnReentryLock()
    monkeypatch.setattr(app_web_handlers, "_CLAUDE_DEPENDENCY_INSTALL_LOCK", lock)
    monkeypatch.setitem(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS, "claude", lock)
    monkeypatch.setattr(app_web_handlers, "_activate_managed_external_cli_paths_if_needed", lambda: None)
    monkeypatch.setattr(app_web_handlers.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(app_web_handlers, "_is_frozen_runtime", lambda: False)
    app_web_handlers._CLAUDE_DEPENDENCY_INSTALL_STATUS.update({
        "status": "running", "phase": "downloading", "error": "", "log_tail": [],
    })
    snapshot = app_web_handlers._ensure_claude_dependency_available_or_start_install()
    assert snapshot is not None
    assert snapshot["status"] == "running"
    assert snapshot["phase"] == "downloading"


@pytest.mark.parametrize(
    ("cli_agent", "required_module"),
    [("claude", "claude_agent_sdk"), ("codex", "openai_codex")],
)
def test_external_cli_dependency_install_starts_managed_runtime_in_frozen_desktop(
    monkeypatch: pytest.MonkeyPatch,
    cli_agent: str,
    required_module: str,
) -> None:
    # Isolate the install registry: a lingering install thread from another
    # test can otherwise flip the shared status between the two ensure calls,
    # making the second call start a duplicate install. That thread re-reads
    # the registry entry on every write, so block the writer too.
    lock = threading.Lock()
    status = dict(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_IDLE_STATUS)
    monkeypatch.setitem(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS, cli_agent, lock)
    monkeypatch.setitem(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_STATUSES, cli_agent, status)
    monkeypatch.setattr(
        app_web_handlers,
        "_update_external_cli_dependency_install_status",
        lambda *_args, **_kwargs: None,
    )
    original_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        app_web_handlers.importlib.util,
        "find_spec",
        lambda name: None if name == required_module else original_find_spec(name),
    )
    monkeypatch.setattr(app_web_handlers.sys, "frozen", True, raising=False)
    created_threads: list[SimpleNamespace] = []

    class _Thread:
        def __init__(self, *, target: object, args: tuple[str, ...], name: str, daemon: bool) -> None:
            created_threads.append(SimpleNamespace(
                target=target, args=args, name=name, daemon=daemon, started=False
            ))

        def start(self) -> None:
            created_threads[-1].started = True

    monkeypatch.setattr(app_web_handlers.threading, "Thread", _Thread)
    ensure_dependency = (
        app_web_handlers._ensure_claude_dependency_available_or_start_install
        if cli_agent == "claude"
        else app_web_handlers._ensure_codex_dependency_available_or_start_install
    )
    first = ensure_dependency()
    second = ensure_dependency()
    assert first and first["status"] == "running"
    assert first["phase"] == "preparing"
    assert first["progress_kind"] == "download_metrics"
    assert second and second["status"] == "running"
    assert len(created_threads) == 1
    assert created_threads[0].target is app_web_handlers._run_managed_external_cli_runtime_install
    assert created_threads[0].args == (cli_agent,)
    assert created_threads[0].name == f"{cli_agent}-managed-runtime-install"
    assert created_threads[0].daemon is True
    assert created_threads[0].started is True


@pytest.mark.parametrize(
    ("cli_agent", "required_module", "install_target", "thread_name"),
    [
        ("claude", "claude_agent_sdk", "_install_claude_dependency_background", "claude-dependency-install"),
        ("codex", "openai_codex", "_run_codex_dependency_install_background", "codex-dependency-install"),
    ],
)
def test_dependency_ensure_force_reinstalls_when_bundled_cli_file_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    cli_agent: str,
    required_module: str,
    install_target: str,
    thread_name: str,
) -> None:
    original_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        app_web_handlers.importlib.util,
        "find_spec",
        lambda name: SimpleNamespace() if name == required_module else original_find_spec(name),
    )
    monkeypatch.setattr(app_web_handlers, "_external_cli_managed_cli_path", lambda _cli_agent: "")
    monkeypatch.setattr(app_web_handlers, "_is_frozen_runtime", lambda: False)
    monkeypatch.setattr(app_web_handlers, "_activate_managed_external_cli_paths_if_needed", lambda: None)
    created_threads: list[SimpleNamespace] = []

    class _Thread:
        def __init__(self, *, target: object, args: tuple[bool], name: str, daemon: bool) -> None:
            created_threads.append(SimpleNamespace(
                target=target, args=args, name=name, daemon=daemon, started=False
            ))

        def start(self) -> None:
            created_threads[-1].started = True

    monkeypatch.setattr(app_web_handlers.threading, "Thread", _Thread)
    lock = app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS[cli_agent]
    status = app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_STATUSES[cli_agent]
    with lock:
        status.update({
            "status": "idle", "phase": "idle", "error": "", "last_log": "",
            "log_tail": [], "started_at": 0.0, "finished_at": 0.0,
        })
    ensure_dependency = (
        app_web_handlers._ensure_claude_dependency_available_or_start_install
        if cli_agent == "claude"
        else app_web_handlers._ensure_codex_dependency_available_or_start_install
    )
    snapshot = ensure_dependency()
    assert snapshot is not None
    assert snapshot["status"] == "running"
    assert len(created_threads) == 1
    assert created_threads[0].target is getattr(app_web_handlers, install_target)
    assert created_threads[0].args == (True,)
    assert created_threads[0].name == thread_name
    assert created_threads[0].started is True


def test_build_optional_dependency_install_args_repair_mode_uses_force_reinstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common import external_cli_runtime

    monkeypatch.setattr(
        external_cli_runtime,
        "pinned_sdk_requirements",
        lambda _cli_agent: ["claude-agent-sdk==0.2.115"],
    )
    monkeypatch.setattr(app_web_handlers.shutil, "which", lambda _name: None)
    repair_args = app_web_handlers._build_optional_dependency_install_args(
        "openjiuwen[claude]", "claude", force_reinstall=True
    )
    assert "--force-reinstall" in repair_args
    assert "--no-deps" in repair_args
    assert repair_args[-1] == "claude-agent-sdk==0.2.115"
    assert not any(arg.startswith("openjiuwen") for arg in repair_args)
    normal_args = app_web_handlers._build_optional_dependency_install_args("openjiuwen[claude]", "claude")
    assert "--force-reinstall" not in normal_args
    assert "--no-deps" not in normal_args
    assert normal_args[-1] == "claude-agent-sdk==0.2.115"


def test_optional_dependency_install_restates_openjiuwen_url_requirements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common import external_cli_runtime

    monkeypatch.setattr(
        external_cli_runtime,
        "pinned_sdk_requirements",
        lambda _cli_agent: ["claude-agent-sdk==0.2.115"],
    )
    monkeypatch.setattr(app_web_handlers.shutil, "which", lambda _name: None)
    monkeypatch.setattr(
        app_web_handlers.importlib.metadata,
        "requires",
        lambda _name: [
            "pydantic>=2",
            "intelli-router @ git+https://example.invalid/agent-protocol.git@feature/intelliRouter#subdirectory=intelli_router",
            'codex-only @ git+https://example.invalid/codex.git ; extra == "codex"',
            'claude-only @ git+https://example.invalid/claude.git ; extra == "claude"',
        ],
    )
    args = app_web_handlers._build_optional_dependency_install_args("openjiuwen[claude]", "claude")
    assert args[-4:] == [
        "openjiuwen[claude]",
        "intelli-router @ git+https://example.invalid/agent-protocol.git@feature/intelliRouter#subdirectory=intelli_router",
        "claude-only @ git+https://example.invalid/claude.git",
        "claude-agent-sdk==0.2.115",
    ]


def test_optional_dependency_install_times_out_after_one_hour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Process:
        stdout = None

        def __init__(self) -> None:
            self.killed = False
            self.waited = False

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            self.killed = True

        def wait(self) -> int:
            self.waited = True
            return 1

    class _Thread:
        def __init__(self, **_kwargs: object) -> None:
            self.joined = False

        def start(self) -> None:
            return None

        def join(self, *, timeout: int) -> None:
            assert timeout == 1
            self.joined = True

    process = _Process()
    monotonic_values = iter([10.0, 10.0 + app_web_handlers._OPTIONAL_DEPENDENCY_INSTALL_TIMEOUT_SECONDS])
    calling_thread = threading.current_thread()
    real_monotonic = time.monotonic

    def fake_monotonic() -> float:
        if threading.current_thread() is calling_thread:
            return next(monotonic_values)
        return real_monotonic()

    monkeypatch.setattr(app_web_handlers, "_is_frozen_runtime", lambda: False)
    monkeypatch.setattr(
        app_web_handlers,
        "_build_optional_dependency_install_args",
        lambda _package, _cli_agent, **_kwargs: ["installer"],
    )
    monkeypatch.setattr(app_web_handlers.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(app_web_handlers.threading, "Thread", _Thread)
    monkeypatch.setattr(app_web_handlers.time, "monotonic", fake_monotonic)
    with pytest.raises(RuntimeError, match="failed to install codex dependency: timed out"):
        app_web_handlers._install_optional_dependency("codex", "package", "openai_codex")
    assert process.killed is True
    assert process.waited is True


@pytest.mark.asyncio
async def test_external_cli_codex_install_status_returns_snapshot():
    channel = _bind()
    with app_web_handlers._CODEX_DEPENDENCY_INSTALL_LOCK:
        app_web_handlers._CODEX_DEPENDENCY_INSTALL_STATUS.update({
            "status": "running",
            "phase": "downloading",
            "error": "",
            "last_log": "Collecting openjiuwen",
            "log_tail": ["Collecting openjiuwen"],
            "started_at": 1.0,
            "finished_at": 0.0,
            "updated_at": 2.0,
            "downloaded_bytes": 1024,
            "total_bytes": 4096,
            "bytes_per_second": 512.0,
            "eta_seconds": 6.0,
            "artifact_index": 1,
            "artifact_count": 2,
            "current_package": "openai-codex-cli-bin",
            "current_version": "0.144.4",
            "download_attempt": 3,
            "download_max_attempts": 5,
            "switching_source": False,
        })
    await channel.methods["external_cli.codex_install_status"](
        object(), "req-codex-install-status", {}, "sess-codex-install-status"
    )
    payload = channel.responses[-1]["payload"]
    assert channel.responses[-1]["ok"] is True
    assert payload["status"] == "running"
    assert payload["phase"] == "downloading"
    assert payload["log_tail"] == ["Collecting openjiuwen"]
    assert payload["log_tail"] is not app_web_handlers._CODEX_DEPENDENCY_INSTALL_STATUS["log_tail"]
    assert payload["downloaded_bytes"] == 1024
    assert payload["total_bytes"] == 4096
    assert payload["bytes_per_second"] == 512.0
    assert payload["eta_seconds"] == 6.0
    assert payload["download_attempt"] == 3
    assert payload["download_max_attempts"] == 5
    assert payload["switching_source"] is False


@pytest.mark.parametrize("cli_agent", ["claude", "codex"])
def test_external_cli_install_success_clears_download_artifact_state(cli_agent: str) -> None:
    lock = app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS[cli_agent]
    status = app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_STATUSES[cli_agent]
    with lock:
        status.update({
            "status": "running",
            "phase": "downloading",
            "downloaded_bytes": 1024,
            "total_bytes": 4096,
            "bytes_per_second": 512.0,
            "eta_seconds": 6.0,
            "artifact_index": 1,
            "artifact_count": 1,
            "current_package": "claude-agent-sdk",
            "current_version": "0.2.115",
            "download_attempt": 2,
            "download_max_attempts": 5,
            "switching_source": True,
        })
    app_web_handlers._update_external_cli_dependency_install_status(
        cli_agent,
        app_web_handlers._external_cli_dependency_install_succeeded_updates(),
    )
    snapshot = app_web_handlers._snapshot_external_cli_dependency_install_status(cli_agent)
    assert snapshot["status"] == "succeeded"
    assert snapshot["phase"] == "succeeded"
    assert snapshot["downloaded_bytes"] == 0
    assert snapshot["total_bytes"] == 0
    assert snapshot["artifact_index"] == 0


def test_detect_external_cli_agent_rejects_windows_script_path(monkeypatch, tmp_path) -> None:
    script_path = tmp_path / "claude.cmd"
    script_path.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(_gw_config_set_handlers, "is_windows_platform", lambda: True)
    result = _detect_external_cli_agent("claude", str(script_path))
    assert result["status"] == "unsupported"
    assert result["path"] == str(script_path)


def test_resolve_external_cli_path_replaces_windows_script_shim_with_executable(monkeypatch, tmp_path) -> None:
    shim = tmp_path / "npm" / "claude.cmd"
    shim.parent.mkdir()
    shim.write_text("@echo off\n", encoding="utf-8")
    exe = tmp_path / "bin" / "claude.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(
        _gw_config_set_handlers,
        "os",
        SimpleNamespace(name="nt", environ={"PATH": str(exe.parent)}, pathsep=os.pathsep),
    )
    monkeypatch.setattr(
        _gw_config_set_handlers.shutil,
        "which",
        lambda name: str(shim) if name == "claude" else None,
    )
    resolved, error, reason = _gw_config_set_handlers.resolve_external_cli_path("claude", "")
    assert resolved == str(exe)
    assert error == ""
    assert reason == ""


def test_detect_external_cli_agent_reports_windows_script_shim_without_executable(monkeypatch, tmp_path) -> None:
    shim = tmp_path / "npm" / "claude.cmd"
    shim.parent.mkdir()
    shim.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(
        _gw_config_set_handlers,
        "os",
        SimpleNamespace(name="nt", environ={"PATH": str(shim.parent)}, pathsep=os.pathsep),
    )
    monkeypatch.setattr(
        _gw_config_set_handlers.shutil,
        "which",
        lambda name: str(shim) if name == "claude" else None,
    )
    resolved, error, reason = _gw_config_set_handlers.resolve_external_cli_path("claude", "")
    assert resolved == ""
    assert reason == "windows_script"
    result = _detect_external_cli_agent("claude", "")
    assert result["status"] == "unsupported"


@pytest.mark.parametrize("method", [
    pytest.param("group.create", id="group_create"),
    pytest.param("group.delete", id="group_delete"),
    pytest.param("group.get", id="group_get"),
    pytest.param("group.history.get", id="group_history_get"),
    pytest.param("group.list", id="group_list"),
    pytest.param("group.member.add", id="group_member_add"),
    pytest.param("group.update", id="group_update"),
    pytest.param("session.assets.list", id="session_assets_list"),
    pytest.param("session.assets.register", id="session_assets_register"),
    pytest.param("session.assets.rename", id="session_assets_rename"),
    pytest.param("mode.set", id="mode_set"),
    pytest.param("mode.get", id="mode_get"),
])
def test_web_forwards_mainline_group_session_asset_and_mode_methods(method):
    """Mainline group/session asset methods and AgentServer-owned mode methods have no local handler."""
    channel = _bind()
    assert method not in channel.methods
    assert method in app_web_handlers._FORWARD_REQ_METHODS
    assert method in app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS


def test_web_forward_and_no_local_exceptions_keep_external_cli_local():
    from agent_gateway.channel_manager.web.req_method_routing import ROUTE_LOCAL, route_req_method

    forward = app_web_handlers._FORWARD_REQ_METHODS
    no_local = app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS
    assert forward - no_local == {
        "chat.send", "chat.interrupt", "chat.resume", "chat.user_answer", "chat.swarmflow_reply", "history.get",
        "schedule.check_config", "schedule.update_config", "schedule.create", "schedule.run", "schedule.list",
        "schedule.status", "schedule.logs", "schedule.cancel", "schedule.delete",
        "issue.watch_once", "issue.state.list", "issue.matrix", "issue.delete",
    }
    external_cli = {"external_cli.detect", "external_cli.codex_install_status"}
    assert no_local - forward == external_cli
    channel = _bind()
    for method in external_cli:
        assert route_req_method(
            method, forward_methods=forward, local_methods=channel.methods.keys(), forward_unknown=True,
        ) == ROUTE_LOCAL


def test_employee_artifact_list_is_forwarded_to_agent_server():
    method = "jiuwenmate.artifact.list"
    channel = _bind()

    assert ReqMethod(method) is ReqMethod.JIUWENMATE_ARTIFACT_LIST
    assert method not in channel.methods
    assert method in app_web_handlers._FORWARD_REQ_METHODS
    assert method in app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS


def test_web_exposes_graph_methods_and_rejects_legacy_symphony_methods():
    skill_graph_methods = {
        "skills.graph.build",
        "skills.graph.status",
        "skills.graph.get",
        "skills.graph.cancel",
    }
    assert skill_graph_methods.issubset(app_web_handlers._FORWARD_REQ_METHODS)
    legacy_symphony_methods = {
        "symphony.build_score",
        "symphony.pause_build",
        "symphony.score_status",
        "symphony.graph",
        "symphony.plan",
        "symphony.evolution_status",
        "symphony.evolution_record_outcome",
        "symphony.evolution_rebuild",
    }
    assert legacy_symphony_methods.isdisjoint(app_web_handlers._FORWARD_REQ_METHODS)


def test_web_forwards_only_canonical_personal_context_rpc_methods():
    methods = {
        "personal_context.runtime.status",
        "personal_context.runtime.start_collection",
        "personal_context.runtime.stop_collection",
        "personal_context.runtime.start_agent_use",
        "personal_context.runtime.stop_agent_use",
        "personal_context.runtime.get_config",
        "personal_context.runtime.patch_config",
        "personal_context.runtime.select_model",
        "personal_context.runtime.set_master_enabled",
        "personal_context.fetch.list_services",
        "personal_context.fetch.create_service",
        "personal_context.fetch.delete_service",
        "personal_context.fetch.patch_service",
        "personal_context.fetch.start_service",
        "personal_context.fetch.stop_run",
        "personal_context.fetch.stop_service",
        "personal_context.fetch.run_all",
        "personal_context.fetch.run_one",
        "personal_context.fetch.get_run_status",
        "personal_context.fetch.get_authorization_status",
        "personal_context.fetch.authorize_provider",
        "personal_context.context.stream_graph",
        "personal_context.context.stream_tree",
        "personal_context.context.search_pages",
        "personal_context.context.get_node",
        "personal_context.context.get_source",
    }
    forwarded = {
        method for method in app_web_handlers._FORWARD_REQ_METHODS
        if method.startswith("personal_context.")
    }
    no_local = {
        method for method in app_web_handlers._FORWARD_NO_LOCAL_HANDLER_METHODS
        if method.startswith("personal_context.")
    }
    assert forwarded == methods
    assert no_local == methods
    assert len(methods) == 26


def test_normalize_feishu_conf_empty():
    result = _normalize_feishu_conf({})
    assert "apps" in result
    assert len(result["apps"]) == 1
    app = result["apps"][0]
    assert app["name"] == "默认应用"
    assert app["is_default"] is True
    assert app["enabled"] is True
    assert app["allow_from"] == ["0.0.0.0/0"]


def test_normalize_feishu_conf_non_dict():
    assert _normalize_feishu_conf(None) == {"apps": []}
    assert _normalize_feishu_conf("") == {"apps": []}
    assert _normalize_feishu_conf([]) == {"apps": []}


def test_normalize_feishu_conf_flat_to_apps():
    raw = {
        "enabled": True,
        "app_id": "cli_xxx",
        "app_secret": "my_secret",
        "encrypt_key": "enc_key",
        "verification_token": "verify_token",
    }
    result = _normalize_feishu_conf(raw)
    assert "apps" in result
    assert len(result["apps"]) == 1
    app = result["apps"][0]
    assert app["is_default"] is True
    assert app["app_id"] == "cli_xxx"
    assert app["app_secret"] == "my_secret"
    assert app["allow_from"] == ["0.0.0.0/0"]
    assert app["enable_streaming"] is True
    assert app["group_digital_avatar"] is False
    assert result["app_id"] == "cli_xxx"


def test_normalize_feishu_conf_apps_fills_defaults():
    raw = {
        "apps": [
            {
                "name": "默认应用",
                "is_default": True,
                "app_id": "cli_xxx",
                "app_secret": "xxx",
                "encrypt_key": "key",
                "verification_token": "token",
            },
            {
                "name": "业务应用",
                "is_default": False,
                "app_id": "cli_yyy",
                "app_secret": "yyy",
                "encrypt_key": "key2",
                "verification_token": "token2",
            },
        ]
    }
    result = _normalize_feishu_conf(raw)
    assert len(result["apps"]) == 2
    app0 = result["apps"][0]
    assert app0["name"] == "默认应用"
    assert app0["enable_streaming"] is True
    assert app0["group_digital_avatar"] is False
    assert app0["allow_from"] == ["0.0.0.0/0"]
    app1 = result["apps"][1]
    assert app1["name"] == "业务应用"
    assert app1["enable_streaming"] is True


def test_normalize_feishu_conf_apps_empty_list():
    assert _normalize_feishu_conf({"apps": []}) == {"apps": []}


def test_normalize_feishu_conf_apps_preserves_extra_fields():
    raw = {"apps": [{
        "name": "test",
        "is_default": True,
        "app_id": "x",
        "app_secret": "x",
        "encrypt_key": "x",
        "verification_token": "x",
        "custom_tag": "hello",
    }]}
    result = _normalize_feishu_conf(raw)
    assert result["apps"][0]["custom_tag"] == "hello"
    assert result["apps"][0]["enable_streaming"] is True


def test_normalize_xiaoyi_conf_empty():
    result = _normalize_xiaoyi_conf({})
    assert "apps" in result
    assert len(result["apps"]) == 1
    app = result["apps"][0]
    assert app["name"] == "默认应用"
    assert app["is_default"] is True
    assert app["mode"] == "xiaoyi_channel"
    assert app["ws_url1"] == "wss://hag.cloud.huawei.com/openclaw/v1/ws/link"


def test_normalize_xiaoyi_conf_non_dict():
    assert _normalize_xiaoyi_conf(None) == {"apps": []}
    assert _normalize_xiaoyi_conf(42) == {"apps": []}


def test_normalize_xiaoyi_conf_flat_to_apps():
    raw = {
        "enabled": True,
        "ak": "access_key",
        "sk": "secret_key",
        "agent_id": "agent_default",
        "app_id": "app_xxx",
    }
    result = _normalize_xiaoyi_conf(raw)
    assert "apps" in result
    assert len(result["apps"]) == 1
    app = result["apps"][0]
    assert app["is_default"] is True
    assert app["ak"] == "access_key"
    assert app["sk"] == "secret_key"
    assert app["agent_id"] == "agent_default"
    assert app["mode"] == "xiaoyi_channel"
    assert app["phone_tools_enabled"] is False


def test_normalize_xiaoyi_conf_apps_fills_defaults():
    raw = {"apps": [{
        "name": "默认应用",
        "is_default": True,
        "ak": "ak_1",
        "sk": "sk_1",
        "app_id": "app_1",
        "agent_id": "agent_1",
    }]}
    result = _normalize_xiaoyi_conf(raw)
    assert len(result["apps"]) == 1
    app = result["apps"][0]
    assert app["mode"] == "xiaoyi_channel"
    assert app["enable_streaming"] is True
    assert app["phone_tools_enabled"] is False
    assert app["push_id"] == ""
    assert app["ws_url1"] == "wss://hag.cloud.huawei.com/openclaw/v1/ws/link"


def test_normalize_xiaoyi_conf_apps_empty_list():
    assert _normalize_xiaoyi_conf({"apps": []}) == {"apps": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["telegram", "whatsapp", "discord", "slack", "wecom", "wechat"])
async def test_channel_get_conf_reads_registered_platform(platform):
    cm = FakeChannelManager()
    cm.configs[platform] = {"enabled": True}
    channel = _bind(channel_manager=cm)

    await channel.methods[f"channel.{platform}.get_conf"](object(), "req-1", {}, "sess-1")

    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"config": {"enabled": True}}


@pytest.mark.asyncio
async def test_channel_feishu_get_conf_normalizes(monkeypatch):
    cm = FakeChannelManager()
    cm.configs["feishu"] = {"app_id": "old_id", "app_secret": "old_secret"}
    channel = _bind(channel_manager=cm)
    await channel.methods["channel.feishu.get_conf"](object(), "req-1", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    payload = channel.responses[-1]["payload"]
    assert "config" in payload
    assert "apps" in payload["config"]
    assert len(payload["config"]["apps"]) == 1
    app = payload["config"]["apps"][0]
    assert app["app_id"] == "old_id"
    assert app["app_secret"] == "old_secret"
    assert app["allow_from"] == ["0.0.0.0/0"]
    assert app["enable_streaming"] is True
    assert app["is_default"] is True


@pytest.mark.asyncio
async def test_channel_feishu_get_conf_empty_returns_default_apps(monkeypatch):
    channel = _bind(channel_manager=FakeChannelManager())
    await channel.methods["channel.feishu.get_conf"](object(), "req-1", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    payload = channel.responses[-1]["payload"]
    assert "apps" in payload["config"]
    assert len(payload["config"]["apps"]) == 1
    assert payload["config"]["apps"][0]["is_default"] is True


@pytest.mark.asyncio
async def test_channel_xiaoyi_get_conf_normalizes(monkeypatch):
    cm = FakeChannelManager()
    cm.configs["xiaoyi"] = {"ak": "ak_1", "sk": "sk_1", "agent_id": "agent_1"}
    channel = _bind(channel_manager=cm)
    await channel.methods["channel.xiaoyi.get_conf"](object(), "req-1", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    payload = channel.responses[-1]["payload"]
    assert "config" in payload
    assert "apps" in payload["config"]
    app = payload["config"]["apps"][0]
    assert app["ak"] == "ak_1"
    assert app["mode"] == "xiaoyi_channel"


@pytest.mark.asyncio
async def test_channel_xiaoyi_get_conf_empty_returns_default_apps(monkeypatch):
    channel = _bind(channel_manager=FakeChannelManager())
    await channel.methods["channel.xiaoyi.get_conf"](object(), "req-1", {}, "sess-1")
    assert channel.responses[-1]["ok"] is True
    assert len(channel.responses[-1]["payload"]["config"]["apps"]) == 1


@pytest.mark.asyncio
async def test_channel_feishu_set_conf_apps_mode(channel_store):
    cm = FakeChannelManager()
    channel = _bind(channel_manager=cm)
    apps_payload = [
        {
            "name": "应用A", "is_default": True, "app_id": "cli_a",
            "app_secret": "sec_a", "encrypt_key": "key_a", "verification_token": "token_a",
        },
        {
            "name": "应用B", "is_default": False, "app_id": "cli_b",
            "app_secret": "sec_b", "encrypt_key": "key_b", "verification_token": "token_b",
        },
    ]
    await channel.methods["channel.feishu.set_conf"](
        object(), "req-apps", {"apps": apps_payload}, "sess-1"
    )
    written_apps = channel_store["feishu"]["apps"]
    assert len(written_apps) == 2
    assert written_apps[0]["name"] == "应用A"
    assert written_apps[0]["app_id"] == "cli_a"
    assert written_apps[0]["enabled"] is True
    assert written_apps[0]["allow_from"] == ["0.0.0.0/0"]
    assert written_apps[1]["name"] == "应用B"
    assert "apps" in cm.configs.get("feishu", {})
    assert len(cm.configs["feishu"]["apps"]) == 2
    assert channel.responses[-1]["ok"] is True
    config = channel.responses[-1]["payload"]["config"]
    assert len(config["apps"]) == 2
    assert config["apps"][0]["allow_from"] == ["0.0.0.0/0"]
    assert config["apps"][0]["enable_streaming"] is True


@pytest.mark.asyncio
async def test_channel_xiaoyi_set_conf_apps_mode(monkeypatch):
    cm = FakeChannelManager()
    recorded_subsection: list[tuple] = []
    monkeypatch.setattr(
        app_web_handlers,
        "replace_channel_subsection_with_cleanup",
        lambda cid, sub, conf, keep_keys: recorded_subsection.append((cid, sub, conf, keep_keys)),
    )
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", lambda *a, **kw: None)
    channel = _bind(channel_manager=cm)
    apps_payload = [{
        "name": "默认应用", "is_default": True, "ak": "ak_1", "sk": "sk_1",
        "app_id": "app_1", "agent_id": "agent_1",
    }]
    await channel.methods["channel.xiaoyi.set_conf"](
        object(), "req-apps", {"apps": apps_payload}, "sess-1"
    )
    assert len(recorded_subsection) == 1
    assert recorded_subsection[0][0] == "xiaoyi"
    assert recorded_subsection[0][1] == "apps"
    written_apps = recorded_subsection[0][2]
    assert len(written_apps) == 1
    assert written_apps[0]["name"] == "默认应用"
    assert written_apps[0]["ak"] == "ak_1"
    assert written_apps[0]["mode"] == "xiaoyi_channel"
    assert written_apps[0]["phone_tools_enabled"] is False
    assert written_apps[0]["ws_url1"] == "wss://hag.cloud.huawei.com/openclaw/v1/ws/link"
    assert written_apps[0]["enable_streaming"] is True
    assert channel.responses[-1]["ok"] is True
    config = channel.responses[-1]["payload"]["config"]
    assert len(config["apps"]) == 1
    assert config["apps"][0]["mode"] == "xiaoyi_channel"
    assert config["apps"][0]["phone_tools_enabled"] is False


@pytest.mark.asyncio
async def test_channel_feishu_set_conf_apps_empty_list(channel_store):
    cm = FakeChannelManager()
    channel = _bind(channel_manager=cm)
    await channel.methods["channel.feishu.set_conf"](object(), "req-empty", {"apps": []}, "sess-1")
    assert channel_store["feishu"]["apps"] == []
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"]["config"]["apps"] == []


@pytest.mark.asyncio
async def test_channel_set_conf_channel_manager_unavailable(monkeypatch):
    channel = _bind()
    await channel.methods["channel.feishu.set_conf"](object(), "req-1", {"apps": []}, "sess-1")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "SERVICE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_channel_set_conf_invalid_params():
    channel = _bind(channel_manager=FakeChannelManager())
    for invalid in [None, "string", 123, []]:
        channel.responses.clear()
        await channel.methods["channel.feishu.set_conf"](object(), "req-1", invalid, "sess-1")
        assert channel.responses[-1]["ok"] is False
        assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.parametrize(
    "params",
    [
        {"qrcode_poll_interval_sec": -1},
        {"qrcode_poll_interval_sec": 0},
        {"qrcode_poll_interval_sec": 999999999},
        {"long_poll_timeout_sec": 0},
        {"long_poll_timeout_sec": -5},
        {"long_poll_timeout_sec": 45.5},
        {"long_poll_timeout_sec": 10000},
        {"backoff_base_sec": 0},
        {"backoff_base_sec": -2.0},
        {"backoff_max_sec": 0},
        {"backoff_max_sec": 1e12},
        {"backoff_base_sec": 10, "backoff_max_sec": 5},
        {"qrcode_poll_interval_sec": "2"},
        {"qrcode_poll_interval_sec": True},
        {"qrcode_poll_interval_sec": float("inf")},
        {"qrcode_poll_interval_sec": float("nan")},
    ],
)
def test_validate_wechat_numeric_params_rejects_invalid(params):
    assert _validate_wechat_numeric_params(params) is not None


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"qrcode_poll_interval_sec": 2.0},
        {"qrcode_poll_interval_sec": 0.1},
        {"qrcode_poll_interval_sec": 3600},
        {"long_poll_timeout_sec": 1},
        {"long_poll_timeout_sec": 600},
        {"long_poll_timeout_sec": 45.0},
        {"backoff_base_sec": 1.0, "backoff_max_sec": 30.0},
        {"backoff_base_sec": 5, "backoff_max_sec": 5},
    ],
)
def test_validate_wechat_numeric_params_accepts_valid(params):
    assert _validate_wechat_numeric_params(params) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["telegram", "whatsapp", "discord", "slack", "wecom", "wechat"])
async def test_channel_set_conf_updates_registered_platform(monkeypatch, platform):
    cm = FakeChannelManager()
    client = object()
    persist = Mock()
    clear_cache = AsyncMock()
    schedule = Mock()
    monkeypatch.setattr(app_web_handlers, "update_channel_in_config", persist)
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", clear_cache)
    monkeypatch.setattr(app_web_handlers, "schedule_channel_config", schedule)
    channel = _bind(channel_manager=cm, agent_client=client)
    params = {"enabled": True}

    await channel.methods[f"channel.{platform}.set_conf"](object(), "req-1", params, "sess-1")

    assert cm.configs == {platform: params}
    persist.assert_called_once_with(platform, params)
    clear_cache.assert_awaited_once_with(client)
    schedule.assert_called_once_with(client, platform, params)
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"config": params}


@pytest.mark.asyncio
async def test_channel_slack_set_conf_still_schedules_on_persist_failure(monkeypatch, caplog):
    monkeypatch.setattr(app_web_handlers, "update_channel_in_config", Mock(side_effect=OSError("read only")))
    schedule = Mock()
    monkeypatch.setattr(app_web_handlers, "schedule_channel_config", schedule)
    channel = _bind(channel_manager=FakeChannelManager())
    params = {"enabled": True}

    await channel.methods["channel.slack.set_conf"](object(), "req-1", params, "sess-1")

    assert "[channel.slack.set_conf] failed to persist config.yaml: read only" in caplog.messages
    schedule.assert_called_once_with(None, "slack", params)
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [-1, "2.5", pytest.param(10**400, id="integer-overflow")])
async def test_channel_wechat_set_conf_rejects_invalid_numeric(value):
    cm = FakeChannelManager()
    channel = _bind(channel_manager=cm)
    await channel.methods["channel.wechat.set_conf"](
        object(), "req-bad", {"enabled": True, "backoff_base_sec": value}, "sess-1"
    )
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"
    assert "wechat" not in cm.configs


@pytest.mark.asyncio
async def test_channel_wechat_set_conf_accepts_valid_numeric(monkeypatch):
    cm = FakeChannelManager()
    monkeypatch.setattr(app_web_handlers, "update_channel_in_config", lambda channel_id, conf: None)
    monkeypatch.setattr(app_web_handlers, "_clear_agent_config_cache", lambda *a, **kw: None)
    channel = _bind(channel_manager=cm)
    params = {
        "enabled": True,
        "qrcode_poll_interval_sec": 2.0,
        "long_poll_timeout_sec": 45,
        "backoff_base_sec": 1.0,
        "backoff_max_sec": 30.0,
    }
    await channel.methods["channel.wechat.set_conf"](object(), "req-ok", params, "sess-1")
    assert channel.responses[-1]["ok"] is True
    assert cm.configs.get("wechat", {}).get("backoff_max_sec") == 30.0


def test_update_channel_subsection_in_config_persists_to_disk(tmp_path, monkeypatch):
    from agent_gateway.common import config as cfg

    temp_config = tmp_path / "config.yaml"
    initial_data = {"app_version": "1.0.0", "channels": {"web": {"enabled": True}}}
    temp_config.write_text(yaml.safe_dump(initial_data), encoding="utf-8")
    monkeypatch.setattr(cfg, "CONFIG_YAML_PATH", temp_config)
    feishu_apps = [
        {"name": "应用A", "is_default": True, "app_id": "cli_a", "app_secret": "sec_a"},
        {"name": "应用B", "is_default": False, "app_id": "cli_b", "app_secret": "sec_b"},
    ]
    cfg.update_channel_subsection_in_config("feishu", "apps", feishu_apps)
    saved = yaml.safe_load(temp_config.read_text(encoding="utf-8"))
    assert "channels" in saved
    assert "feishu" in saved["channels"]
    assert "apps" in saved["channels"]["feishu"]
    assert len(saved["channels"]["feishu"]["apps"]) == 2
    assert saved["channels"]["feishu"]["apps"][0]["name"] == "应用A"
    assert saved["channels"]["feishu"]["apps"][0]["app_id"] == "cli_a"
    assert saved["channels"]["feishu"]["apps"][1]["name"] == "应用B"
    assert saved["app_version"] == "1.0.0"
    assert saved["channels"]["web"]["enabled"] is True


def test_update_channel_subsection_in_config_creates_missing_sections(tmp_path, monkeypatch):
    from agent_gateway.common import config as cfg

    temp_config = tmp_path / "config.yaml"
    temp_config.write_text(yaml.safe_dump({"app_version": "2.0.0"}), encoding="utf-8")
    monkeypatch.setattr(cfg, "CONFIG_YAML_PATH", temp_config)
    cfg.update_channel_subsection_in_config("xiaoyi", "apps", [{"name": "默认应用", "ak": "ak_1"}])
    saved = yaml.safe_load(temp_config.read_text(encoding="utf-8"))
    assert "channels" in saved
    assert "xiaoyi" in saved["channels"]
    assert "apps" in saved["channels"]["xiaoyi"]
    assert saved["channels"]["xiaoyi"]["apps"][0]["name"] == "默认应用"
    assert saved["app_version"] == "2.0.0"


def test_update_channel_subsection_in_config_overwrites_existing(tmp_path, monkeypatch):
    from agent_gateway.common import config as cfg

    temp_config = tmp_path / "config.yaml"
    initial_data = {"channels": {"feishu": {"apps": [{"name": "旧应用", "app_id": "old_id"}]}}}
    temp_config.write_text(yaml.safe_dump(initial_data), encoding="utf-8")
    monkeypatch.setattr(cfg, "CONFIG_YAML_PATH", temp_config)
    cfg.update_channel_subsection_in_config("feishu", "apps", [{"name": "新应用", "app_id": "new_id"}])
    saved = yaml.safe_load(temp_config.read_text(encoding="utf-8"))
    assert len(saved["channels"]["feishu"]["apps"]) == 1
    assert saved["channels"]["feishu"]["apps"][0]["name"] == "新应用"
    assert saved["channels"]["feishu"]["apps"][0]["app_id"] == "new_id"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "expected_name"),
    [
        ("sample.jpeg", "sample.jpeg"),
        ("sample.jfif", "sample.jfif"),
        ("photo", "photo.jpg"),
        ("notes.txt", "notes.txt.jpg"),
    ],
)
async def test_upload_media_item_via_http_keeps_recognized_image_suffix(
    tmp_path, monkeypatch, filename, expected_name
):
    uploads: list[str] = []

    async def _fake_e2a_upload(content, rel_path, **_kwargs):
        uploads.append(rel_path)
        return True, {"path": rel_path}

    monkeypatch.setattr(
        "agent_gateway.routing.agent_http_bridge.upload_file_bytes_via_e2a",
        _fake_e2a_upload,
    )
    result = await app_web_handlers._upload_media_item_via_http(
        {"type": "image", "mimeType": "image/jpeg", "filename": filename},
        b"jpeg-bytes",
        session_id="sess-1",
        index=0,
        agent_client=None,
        user_id=None,
    )
    assert result is not None
    assert result["filename"] == expected_name
    assert uploads == [f"agent/sessions/sess-1/uploads/{expected_name}"]


@pytest.mark.asyncio
async def test_document_upload_uses_e2a_for_remote_enterprise_client(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    client = object()
    upload = AsyncMock(return_value=(True, {"path": "/tenant/uploads/report.txt"}))
    monkeypatch.setattr("agent_gateway.routing.agent_http_bridge.upload_file_bytes_via_e2a", upload)
    result = await app_web_handlers._upload_document_item_via_http(
        {"filename": "report.txt", "mimeType": "text/plain"},
        b"report",
        session_id="session-a",
        index=0,
        agent_client=client,
        user_id="user-a",
    )
    assert result["path"] == "/tenant/uploads/report.txt"
    assert result["_persisted"] is True
    upload.assert_awaited_once_with(
        b"report",
        "agent/sessions/session-a/uploads/report.txt",
        agent_client=client,
        user_id="user-a",
        channel_id="web",
        session_id="session-a",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [{"filename": "report.txt"}, {"type": None, "name": "report.txt"}])
async def test_document_persist_pre_uploads_oversized_untyped_media(monkeypatch, metadata):
    monkeypatch.setattr("agent_gateway.routing.agent_http_bridge.E2A_PAYLOAD_MAX_BYTES", 5)
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"path": "/uploads/report.txt"}))
    client = _ready_shared_client(send_request)
    channel = _bind(agent_client=client)
    item = {**metadata, "base64Data": base64.b64encode(b"report").decode("ascii")}

    await channel.methods["document.persist"](object(), "save", {"media_items": [item]}, "session")

    requests = [call.args[0] for call in send_request.await_args_list]
    assert [req.method for req in requests] == ["file.upload_chunk", "document.persist"]
    chunk, persist = requests
    assert chunk.params["target_rel_path"] == "agent/sessions/session/uploads/report.txt"
    assert chunk.params["data"] == item["base64Data"]
    saved, = persist.params["media_items"]
    assert saved["_persisted"] is True
    assert saved["path"] == "/uploads/report.txt"
    assert "base64Data" not in saved and "base64_data" not in saved


@pytest.mark.asyncio
async def test_document_pre_upload_budgets_only_supported_untyped_media(monkeypatch):
    # After {} there is room for one byte, consumed by the path-only document.
    monkeypatch.setattr("agent_gateway.routing.agent_http_bridge.E2A_PAYLOAD_MAX_BYTES", 3)
    upload = AsyncMock(return_value={"_persisted": True})
    monkeypatch.setattr(app_web_handlers, "_upload_document_item_via_http", upload)
    media = [
        {"filename": "blocked.EXE ", "name": "allowed.txt", "base64Data": "YQ=="},
        {"type": "image", "filename": "photo.png", "base64Data": "YQ=="},
        {"base64Data": "YQ=="},
        {"path": "folder/report.txt", "base64Data": "YQ=="},
        {"type": "document", "base64Data": "Yg=="},
    ]
    result = await app_web_handlers._pre_persist_large_documents(
        {"media_items": media}, session_id="session", agent_client=None, user_id=None,
    )

    assert result["media_items"] == [*media[:-1], upload.return_value]
    upload.assert_awaited_once_with(media[-1], b"b", index=4, session_id="session", agent_client=None, user_id=None)


@pytest.mark.asyncio
async def test_document_pre_upload_shares_budget_across_lists(monkeypatch):
    # Two bytes for {}, then three inline bytes across documents and media_items.
    monkeypatch.setattr("agent_gateway.routing.agent_http_bridge.E2A_PAYLOAD_MAX_BYTES", 5)
    saved = {"_persisted": True, "path": "saved"}
    upload = AsyncMock(side_effect=[None, saved])
    monkeypatch.setattr(app_web_handlers, "_upload_document_item_via_http", upload)
    documents = [{"base64_data": "data:text/plain;base64,YWI="}, {"base64Data": "Y2Q="}]
    media = [
        None,
        {"type": "image", "base64Data": "Y2Q="},
        {"type": "document", "base64Data": "!YQ=="},
        {"type": "document", "base64Data": "ZQ=="},
        {"type": "document", "base64_data": "Zg=="},
    ]
    params = {"documents": documents, "media_items": media}
    result = await app_web_handlers._pre_persist_large_documents(
        params, session_id="session", agent_client=None, user_id="user",
    )

    assert result is params
    assert result["documents"] == documents
    assert result["documents"][1] is documents[1]
    assert result["media_items"] == [*media[:-1], saved]
    assert result["media_items"] is not media
    assert [(call.args[1], call.kwargs["index"]) for call in upload.await_args_list] == [(b"cd", 1), (b"f", 4)]


@pytest.mark.asyncio
async def test_image_pre_upload_counts_documents_as_overhead(monkeypatch):
    monkeypatch.setattr("agent_gateway.routing.agent_http_bridge.E2A_PAYLOAD_MAX_BYTES", 10)
    upload = AsyncMock(return_value={"_persisted": True})
    monkeypatch.setattr(app_web_handlers, "_upload_media_item_via_http", upload)
    document = {"type": "document", "base64Data": "YQ=="}
    image = {"type": "image", "base64_data": "data:image/png;base64,Yg=="}
    documents = [document]
    params = {"documents": documents, "media_items": [document, image]}
    result = await app_web_handlers._pre_persist_large_media(
        params, session_id="session", agent_client=None, user_id="user",
    )

    assert result is params
    assert result["documents"] is documents
    assert result["media_items"] == [document, upload.return_value]
    upload.assert_awaited_once_with(image, b"b", index=1, session_id="session", agent_client=None, user_id="user")


@pytest.mark.asyncio
@pytest.mark.parametrize("upload_succeeds", [True, False])
async def test_pre_persist_large_media_splits_or_keeps_oversized_images(monkeypatch, upload_succeeds):
    from agent_gateway.routing.agent_http_bridge import E2A_PAYLOAD_MAX_BYTES

    big_b64 = base64.b64encode(b"x" * (E2A_PAYLOAD_MAX_BYTES + 1)).decode("ascii")
    small_b64 = base64.b64encode(b"small-image-bytes").decode("ascii")
    uploaded = {}

    async def fake_upload(item, data, *, session_id, index, agent_client, user_id):
        if not upload_succeeds:
            return None
        uploaded[index] = data
        return {
            "type": "image",
            "filename": "big.png",
            "mime_type": "image/png",
            "path": f"/tmp/uploads/big-{index}.png",
            "size_bytes": len(data),
            "_persisted": True,
        }

    monkeypatch.setattr(app_web_handlers, "_upload_media_item_via_http", fake_upload)
    params = await app_web_handlers._pre_persist_large_media(
        {
            "content": "x",
            "media_items": [
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "filename": "big.png",
                    "base64Data": big_b64,
                },
                {
                    "type": "image",
                    "mimeType": "image/png",
                    "filename": "small.png",
                    "base64Data": small_b64,
                },
            ],
        },
        session_id="sess-1",
        agent_client=None,
        user_id=None,
    )
    items = params["media_items"]
    assert len(items) == 2
    if upload_succeeds:
        assert items[0]["_persisted"] is True
        assert "base64Data" not in items[0] and "base64_data" not in items[0]
        assert items[0]["path"] == "/tmp/uploads/big-0.png"
        assert 0 in uploaded
    else:
        assert items[0]["base64Data"] == big_b64
        assert "_persisted" not in items[0]
        assert 0 not in uploaded
    assert "_persisted" not in items[1]
    assert items[1]["base64Data"] == small_b64
    assert 1 not in uploaded


def test_a4p_gateway_registers_only_configuration_and_authorization():
    channel = _bind(agent_client=None)
    assert {name for name in channel.methods if name.startswith("a4p.")} == {
        "a4p.config.get",
        "a4p.config.update",
        "a4p.authorization.complete",
        "a4p.authorization.pending",
        "a4p.authorization.reject",
        "a4p.authorization.reprepare",
    }


def _use_managed_provider_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    frozen: bool,
    runtime_state: str = "not_installed",
) -> list[SimpleNamespace]:
    from agent_gateway.common import external_cli_runtime

    monkeypatch.setattr(
        app_web_handlers,
        "_EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS",
        dict(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_LOCKS),
    )
    monkeypatch.setattr(
        app_web_handlers,
        "_EXTERNAL_CLI_DEPENDENCY_INSTALL_STATUSES",
        dict(app_web_handlers._EXTERNAL_CLI_DEPENDENCY_INSTALL_STATUSES),
    )
    monkeypatch.setattr(
        external_cli_runtime,
        "external_cli_runtime_names",
        lambda: ("claude", "codex", "acme"),
    )
    monkeypatch.setattr(
        external_cli_runtime,
        "get_external_cli_runtime_status",
        lambda cli_agent: {"runtime_state": runtime_state, "managed": True, "cli_agent": cli_agent},
    )
    monkeypatch.setattr(app_web_handlers, "_is_frozen_runtime", lambda: frozen)
    created_threads: list[SimpleNamespace] = []

    class _Thread:
        def __init__(self, *, target: object, args: tuple[str, ...], name: str, daemon: bool) -> None:
            created_threads.append(SimpleNamespace(target=target, args=args, name=name, daemon=daemon))

        def start(self) -> None:
            return None

    monkeypatch.setattr(app_web_handlers.threading, "Thread", _Thread)
    return created_threads


async def _call_external_cli(method: str, cli_agent: str) -> dict:
    channel = _bind()
    await channel.methods[method](
        object(), f"req-{method}", {"cli_agent": cli_agent}, "sess-external-cli"
    )
    return channel.responses[-1]


@pytest.mark.asyncio
async def test_external_cli_install_starts_managed_provider_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    created_threads = _use_managed_provider_runtime(monkeypatch, frozen=True)
    response = await _call_external_cli("external_cli.install", "acme")
    assert response["ok"] is True
    assert response["payload"]["cli_agent"] == "acme"
    assert response["payload"]["status"] == "running"
    assert response["payload"]["runtime"]["runtime_state"] == "not_installed"
    assert len(created_threads) == 1
    assert created_threads[0].target is app_web_handlers._run_managed_external_cli_runtime_install
    assert created_threads[0].args == ("acme",)


@pytest.mark.asyncio
async def test_external_cli_install_skips_a_current_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    created_threads = _use_managed_provider_runtime(monkeypatch, frozen=True, runtime_state="current")
    response = await _call_external_cli("external_cli.install", "acme")
    assert response["ok"] is True
    assert response["payload"]["status"] == "succeeded"
    assert created_threads == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cli_agent", "frozen", "code"),
    [("missing", True, "BAD_REQUEST"), ("acme", False, "UNSUPPORTED")],
)
async def test_external_cli_install_rejects_unknown_or_unmanaged_runtime(
    monkeypatch: pytest.MonkeyPatch,
    cli_agent: str,
    frozen: bool,
    code: str,
) -> None:
    created_threads = _use_managed_provider_runtime(monkeypatch, frozen=frozen)
    response = await _call_external_cli("external_cli.install", cli_agent)
    assert response["ok"] is False
    assert response["code"] == code
    assert created_threads == []


@pytest.mark.asyncio
async def test_external_cli_install_status_reports_managed_provider_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_managed_provider_runtime(monkeypatch, frozen=True, runtime_state="update_required")
    response = await _call_external_cli("external_cli.install_status", "acme")
    assert response["ok"] is True
    assert response["payload"]["cli_agent"] == "acme"
    assert response["payload"]["status"] == "idle"
    assert response["payload"]["runtime"]["runtime_state"] == "update_required"


@pytest.mark.asyncio
async def test_external_cli_custom_agent_remove_drops_config_before_uninstalling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common import config as config_module
    from agent_gateway.common import custom_agent_runtime

    calls: list[tuple[str, object]] = []
    configured = [{"cli_agent": "claude"}, {"cli_agent": "acme", "cli_path": "/opt/acme"}]
    monkeypatch.setattr(
        custom_agent_runtime,
        "get_custom_agent",
        lambda name: (
            custom_agent_runtime.CustomAgent(name=name, distribution="d", version="1")
            if name == "acme"
            else None
        ),
    )
    monkeypatch.setattr(
        custom_agent_runtime,
        "remove_custom_agent",
        lambda name: calls.append(("remove", name)),
    )
    monkeypatch.setattr(
        app_web_handlers,
        "get_config_raw",
        lambda: {"modes": {"team": {"jiuwen_team": {"external_cli_agents": configured}}}},
    )
    monkeypatch.setattr(
        config_module,
        "update_external_cli_agents_in_config",
        lambda agents, publish_url: calls.append(("config", agents)),
    )
    removed = await _call_external_cli("external_cli.custom_agent.remove", "acme")
    missing = await _call_external_cli("external_cli.custom_agent.remove", "missing")
    assert removed["ok"] is True
    assert calls == [("config", [{"cli_agent": "claude"}]), ("remove", "acme")]
    assert missing["ok"] is False
    assert missing["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_models_get_returns_desensitized_editable_detail(monkeypatch) -> None:
    class FakeCatalog:
        def get_public_model_detail(self, model_id):
            assert model_id == "mdl_a"
            return {
                "model_id": model_id,
                "model_client_config": {"model_name": "a"},
                "write_only_fields": ["model_client_config.api_key"],
            }

    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(app_web_handlers, "ModelCatalog", FakeCatalog)
    channel = _bind()
    await channel.methods["models.get"](object(), "req-model", {"model_id": "mdl_a"}, "sid")
    response = channel.responses[-1]
    assert response["ok"] is True
    assert "api_key" not in response["payload"]["model"]["model_client_config"]


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_busy, gateway_busy", [(True, False), (False, True)])
async def test_session_metadata_retains_agent_runtime_authority(monkeypatch, runtime_busy, gateway_busy):
    channel = FakeWebChannel()
    channel.is_session_busy = lambda _: gateway_busy
    captured = []

    class AgentClient:
        server_ready = True

        async def send_request(self, envelope):
            captured.append(envelope)
            return SimpleNamespace(
                ok=True,
                payload={"session_id": "s1", "is_processing": runtime_busy},
            )

    _bind(channel, agent_client=AgentClient())
    ws = SimpleNamespace(_web_routing={"user_id": "u1", "group_id": "g1", "bot_id": "b1"})
    await channel.methods["session.get_metadata"](ws, "metadata-1", {"session_id": "s1"}, "s1", "u1")
    assert channel.responses[-1]["payload"]["is_processing"] is runtime_busy
    assert captured[-1].channel_context["routing"] == {"group_id": "g1", "bot_id": "b1"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("metadata", "status", "expected"),
    [({"cron_id": "job"}, 200, 200), ({}, 200, 404), ({}, 403, 403)],
)
async def test_cron_live_uses_routed_metadata_for_normal_web_session_ids(monkeypatch, metadata, status, expected):
    lookup = AsyncMock(return_value=JSONResponse({"ok": status == 200, "data": metadata}, status_code=status))
    monkeypatch.setattr(web_http_routes, "_unary", lookup)
    app = FastAPI()
    channel = object()
    web_http_routes.register_web_http_api_routes(app, channel, enterprise=True)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/sessions/{session_id}/live")
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=True))
    response = await endpoint("web_allocated_session", request)
    assert response.status_code == expected
    lookup.assert_awaited_once_with(
        request, channel, "session.get_metadata", {"session_id": "web_allocated_session"}
    )
    if expected == 200:
        assert isinstance(response, StreamingResponse)
        assert [frame async for frame in response.body_iterator] == []


@pytest.mark.asyncio
async def test_run_notification_subscription_works_without_session_and_isolates_tenants(monkeypatch):
    from agent_gateway.common.cron_events import cron_notification_scope
    from agent_gateway.cron.delivery import live_bus

    monkeypatch.setattr(live_bus, "_redis_client", lambda: None)
    bus = live_bus.CronLiveBus()
    monkeypatch.setattr(live_bus, "cron_live_bus", bus)
    monkeypatch.setattr(web_http_routes, "_unary", AsyncMock(return_value=JSONResponse({"ok": True})))
    app = FastAPI()
    web_http_routes.register_web_http_api_routes(app, object(), enterprise=True)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/cron/runs/live")
    request = SimpleNamespace(
        headers={"x-user-id": "owner", "x-group-id": "group", "x-bot-id": "bot", "x-app-id": "app"},
        client=SimpleNamespace(host="127.0.0.1"),
        is_disconnected=AsyncMock(return_value=False),
    )
    response = await endpoint(request)
    stream = response.body_iterator
    assert await anext(stream) == ": connected\n\n"
    try:
        for field in ("user_id", "group_id", "bot_id", "app_id"):
            identity = dict(user_id="owner", group_id="group", bot_id="bot", app_id="app")
            identity[field] = "other"
            bus.publish(cron_notification_scope(**identity), {
                "event": "cron.run.updated", "payload": {"event_id": f"wrong-{field}"},
            })
        scope = cron_notification_scope(user_id="owner", group_id="group", bot_id="bot", app_id="app")
        for revision, phase in [(1, "finished"), (2, "reminder")]:
            bus.publish(scope, {"event": "cron.run.updated", "payload": {
                "event_id": f"run:{revision}",
                "request_id": "cron-run",
                "status": "failed",
                "phase": phase,
                "session_id": None,
            }})
        assert '"phase": "finished"' in await anext(stream)
        assert '"phase": "reminder"' in await anext(stream)
    finally:
        await stream.aclose()
    assert not bus._subscribers.get(scope)


@pytest.mark.asyncio
async def test_run_notification_subscription_applies_access_checks(monkeypatch):
    denied = JSONResponse({"ok": False}, status_code=403)
    monkeypatch.setattr(web_http_routes, "_unary", AsyncMock(return_value=denied))
    app = FastAPI()
    web_http_routes.register_web_http_api_routes(app, object(), enterprise=True)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/cron/runs/live")
    assert await endpoint(SimpleNamespace()) is denied


@pytest.fixture(params=["runs", "session"])
def cron_live_http(request, monkeypatch):
    from agent_gateway.common.cron_events import cron_notification_scope
    from agent_gateway.cron.delivery import live_bus

    bus = live_bus.CronLiveBus()
    monkeypatch.setattr(live_bus, "cron_live_bus", bus)
    monkeypatch.setattr(live_bus, "_redis_client", lambda: None)
    monkeypatch.setattr(bus, "unsubscribe", Mock(wraps=bus.unsubscribe))
    lookup = AsyncMock(return_value=JSONResponse({"ok": True, "data": {"cron_id": "job"}}))
    monkeypatch.setattr(web_http_routes, "_unary", lookup)
    app = FastAPI()
    web_http_routes.register_web_http_api_routes(app, object(), enterprise=True)
    runs = request.param == "runs"
    key = cron_notification_scope(user_id="owner", group_id="group", bot_id="bot", app_id="app") if runs else "s1"
    scope = {
        "type": "http", "asgi": {"spec_version": "2.4"}, "method": "GET", "query_string": b"",
        "path": "/api/v1/cron/runs/live" if runs else "/api/v1/sessions/s1/live",
        "headers": [
            (b"x-user-id", b"owner"), (b"x-group-id", b"group"), (b"x-bot-id", b"bot"), (b"x-app-id", b"app"),
        ],
        "client": ("127.0.0.1", 1234),
    }
    return app, scope, bus, key


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_cron_live_header_interruption_stops_last_bridge(cron_live_http, monkeypatch, error):
    app, scope, bus, key = cron_live_http
    listening = asyncio.Event()
    stopped = asyncio.Event()

    async def subscribe(_channel):
        try:
            listening.set()
            await asyncio.Event().wait()
            yield ""
        finally:
            stopped.set()

    redis = SimpleNamespace(subscribe=subscribe, lrange=AsyncMock(return_value=[]))
    monkeypatch.setattr("agent_gateway.cron.delivery.live_bus._redis_client", lambda: redis)

    async def send(message):
        assert message["type"] == "http.response.start" and message["status"] == 200
        await asyncio.wait_for(listening.wait(), timeout=2)
        raise error("interrupted headers")

    try:
        with pytest.raises(error, match="interrupted headers"):
            await app(scope, asyncio.Event().wait, send)
        bus.unsubscribe.assert_called_once()
        assert key not in bus._subscribers
        await asyncio.wait_for(stopped.wait(), timeout=2)
    finally:
        for queue in list(bus._subscribers.get(key, ())):
            bus.unsubscribe(key, queue)
        if listening.is_set():
            await asyncio.wait_for(stopped.wait(), timeout=2)


@pytest.mark.asyncio
async def test_cron_live_disconnect_while_sending_headers_before_asgi_24(cron_live_http):
    app, scope, bus, key = cron_live_http
    scope["asgi"]["spec_version"] = "2.3"
    sending = asyncio.Event()

    async def send(message):
        assert message["type"] == "http.response.start" and message["status"] == 200
        assert key in bus._subscribers
        sending.set()
        await asyncio.Event().wait()

    async def receive():
        await sending.wait()
        return {"type": "http.disconnect"}

    await asyncio.wait_for(app(scope, receive, send), timeout=2)
    bus.unsubscribe.assert_called_once()
    assert key not in bus._subscribers


@pytest.mark.asyncio
async def test_cron_live_body_send_failure_preserves_other_viewer_and_early_frame(cron_live_http):
    app, scope, bus, key = cron_live_http
    other = bus.subscribe(key, replay=False)
    frame = {"event": "chat.delta", "payload": {"event_id": "early", "content": "first"}}
    bodies = []

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            bus.publish(key, frame)
            return
        bodies.append(message["body"].decode())
        if not bodies[-1].startswith(":"):
            raise OSError("disconnected")

    try:
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(app(scope, asyncio.Event().wait, send), timeout=2)
        bus.unsubscribe.assert_called_once()
        assert bus._subscribers[key] == {other}
        assert other.get_nowait() == frame
        if key == "s1":
            assert bodies[0].startswith("id: s1\nevent: chat.delta\n")
            assert '"live_replay": false' in bodies[0]
        else:
            assert bodies[0] == ": connected\n\n"
            assert bodies[1].startswith("id: early\nevent: cron.run.updated\n")
        bus.publish(key, {"event": "next"})
        assert other.get_nowait() == {"event": "next"}
    finally:
        bus.unsubscribe(key, other)


@pytest.mark.asyncio
async def test_cron_live_normal_completion_unsubscribes_once(cron_live_http):
    app, scope, bus, key = cron_live_http
    send = AsyncMock()
    await asyncio.wait_for(app(scope, AsyncMock(return_value={"type": "http.disconnect"}), send), timeout=2)
    assert send.await_args.args[0] == {"type": "http.response.body", "body": b"", "more_body": False}
    bus.unsubscribe.assert_called_once()
    assert key not in bus._subscribers


@pytest.mark.asyncio
async def test_task_asr_enterprise_local_config_does_not_fetch(monkeypatch):
    from agent_gateway.routing import e2a_proxy

    async def unexpected_fetch(**kwargs):
        pytest.fail("local enterprise ASR must not fetch remote configuration")

    async def transcribe(params, *, environ=None):
        assert environ is None
        return "local transcript"

    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", unexpected_fetch)
    monkeypatch.setattr(app_web_handlers, "transcribe_task_audio", transcribe)
    channel = _bind(agent_client=None)
    await channel.methods["task.asr.transcribe"](object(), "local-asr", {}, "session")
    assert channel.responses[-1]["payload"] == {"text": "local transcript"}


@pytest.mark.asyncio
@pytest.mark.parametrize("config, warns", [
    ({}, True),
    ({"asr_api_base": "", "asr_api_key": "", "asr_model": ""}, False),
])
async def test_task_asr_warns_only_for_missing_config_contract(monkeypatch, config, warns):
    from agent_gateway.routing import e2a_proxy
    from unittest.mock import Mock

    async def fetch(**kwargs):
        return True, config

    async def transcribe(params, *, environ):
        assert environ == {"ASR_API_BASE": "", "ASR_API_KEY": "", "ASR_MODEL_NAME": ""}
        return ""

    warning = Mock()
    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: False)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", fetch)
    monkeypatch.setattr(app_web_handlers, "transcribe_task_audio", transcribe)
    monkeypatch.setattr(app_web_handlers.logger, "warning", warning)
    channel = _bind()
    await channel.methods["task.asr.transcribe"](object(), "missing-asr", {}, "session")
    assert warning.called is warns
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ["invalid", [], 42, {"asr_api_key_decrypted": "true"}])
async def test_task_asr_rejects_invalid_config_protocol(monkeypatch, payload):
    from agent_gateway.routing import e2a_proxy

    async def fetch(**kwargs):
        assert kwargs["params"] == {"_jiuwen_auth_session": "login-session"}
        return True, payload

    async def unexpected_transcribe(*args, **kwargs):
        pytest.fail("invalid protocol must not reach transcription")

    monkeypatch.setattr(app_web_handlers, "_is_enterprise_edition", lambda: False)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", fetch)
    monkeypatch.setattr(app_web_handlers, "transcribe_task_audio", unexpected_transcribe)
    channel = _bind()
    from types import SimpleNamespace
    ws = SimpleNamespace(_jiuwen_auth_session="login-session")
    await channel.methods["task.asr.transcribe"](ws, "invalid-config", {}, "session")
    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "UPSTREAM_PROTOCOL_ERROR"


@pytest.mark.asyncio
async def test_memory_portal_open_forwards_to_agentserver_with_trusted_connection_identity():
    from e2a.constants import E2A_AUTH_SESSION_PARAM_KEY

    payload = {"status": "ready", "mode": "sdk", "url": "http://127.0.0.1:12345/portal/#access=synthetic"}
    send = AsyncMock(return_value=SimpleNamespace(ok=True, payload=payload))
    client = _ready_shared_client(send)
    channel = _bind(agent_client=client)
    ws = SimpleNamespace(_jiuwen_auth_session="authenticated-session")
    await channel.methods["memory.portal.open"](
        ws, "portal-open", {E2A_AUTH_SESSION_PARAM_KEY: "spoofed"}, "settings", "user-42",
    )
    send.assert_awaited_once()
    request = send.call_args.args[0]
    assert request.method == "memory.portal.open"
    assert request.user_id == "user-42"
    assert request.params[E2A_AUTH_SESSION_PARAM_KEY] == "authenticated-session"
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == payload
