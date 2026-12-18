# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2 import business_runtime
from agent_gateway.extensions_v2.business_models import (
    AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
)
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter
from agent_gateway.southbound.orchestration.delegated.router import DelegatedRouter


def setup_client(kind):
    client = object.__new__(kind)
    client._is_ssh_relay_request = Mock(return_value=False)
    client._inject_external_cli_agents = AsyncMock()
    client._prepare_envelope = Mock()
    client._ensure_connected = Mock()
    client._authorize = AsyncMock(return_value=None)
    client._resolve_agent = AsyncMock(side_effect=AssertionError("cold start"))
    runtime = SimpleNamespace(is_ready=lambda: True, attach_to_envelope=Mock(), key="key",
                              info=SimpleNamespace(agent_type="jiuwenswarm", agent_id="agent"))
    client._agent_manager = SimpleNamespace(get_agent=AsyncMock(return_value=runtime), release=AsyncMock())
    client._uses_websocket = Mock(return_value=True)
    client._sync_channel_config_for_runtime = AsyncMock()
    client._log_route = Mock()
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})
    client._get_ws_client = AsyncMock(return_value=SimpleNamespace(send_request=AsyncMock(return_value=response)))
    client._route_with_retry = AsyncMock(return_value=("http://pod", "route"))
    client._interrupt_target_bases = AsyncMock(return_value=["http://pod"])
    client._ensure_pod_push = AsyncMock()
    client._http = SimpleNamespace(send_request=AsyncMock(return_value=response))
    client._touch_quiet = AsyncMock()
    client._cleanup_agent_on_network_failure = AsyncMock()
    return client, runtime


def envelope():
    return E2AEnvelope(method="chat.interrupt", request_id="request", channel="web", user_id="user",
                       session_id="session", params={"run_id": "run", "reason": "stop"}, agent_ref={"bot_id": "bot"})


async def invoke_entry(client, value):
    return await client._send_request_native(value)


@pytest.mark.parametrize("result", [Cancelled(), AlreadyTerminal("run"), CancelNotFound("run"),
                                   Rejected("FORBIDDEN", "blocked")])
async def test_static_cancel_takeover_never_resolves_or_sends(monkeypatch, result):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(side_effect=AssertionError("native cancel"))

    async def invoke(name, value, native):
        assert name == "gateway.southbound_cancel"
        assert value.run_id == "run"
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert response.ok == (not isinstance(result, Rejected))
    client._send_fixed_request.assert_not_awaited()
    if isinstance(result, AlreadyTerminal):
        assert response.payload["already_terminal"]
    if isinstance(result, CancelNotFound):
        assert response.payload["not_found"]


@pytest.mark.parametrize("takeover", [False, True])
async def test_static_cancel_real_bus_rewrites_or_takes_over(monkeypatch, takeover):
    from agent_gateway.extensions_v2.business_runtime import run_business_handler
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
    from agent_gateway.southbound.orchestration.static import client as client_module
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True, payload={"killed": 1},
    ))

    async def handler(event, ops, next_handler):
        if takeover:
            return CancelNotFound("owned")
        changed = Event(event.event_type, replace(event.event_input, run_id="chosen"))
        first = await next_handler(changed)
        assert await next_handler(changed) is first
        return first

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_cancel", wrapped, {})
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    response = await client._send_request_native(envelope())
    assert response.ok
    assert client._send_fixed_request.await_count == (0 if takeover else 1)
    if takeover:
        assert response.payload["not_found"]
    else:
        assert client._send_fixed_request.call_args.args[0].params["run_id"] == "chosen"


@pytest.mark.parametrize("params", [{"run_id": "run"}, None])
async def test_static_zero_extension_preserves_original_params(monkeypatch, params):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True, payload={"success": True},
    ))

    async def invoke(name, value, native):
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = replace(envelope(), params=params)
    response = await client._send_request_native(original)
    assert response.ok
    sent = client._send_fixed_request.call_args.args[0]
    assert sent.params == params
    assert sent.session_id == "session"


async def test_static_cancel_final_result_replaces_native_response(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True, payload={"killed": 9},
    ))

    async def invoke(name, value, native):
        await native(replace(value, run_id="rewritten", reason="changed"))
        return CancelNotFound("rewritten")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = envelope()
    response = await client._send_request_native(original)
    assert response.payload["not_found"]
    assert "killed" not in response.payload
    client._send_fixed_request.assert_awaited_once()
    sent = client._send_fixed_request.call_args.args[0]
    assert sent.params == {"run_id": "rewritten", "reason": "changed"}
    assert original.params == {"run_id": "run", "reason": "stop"}
