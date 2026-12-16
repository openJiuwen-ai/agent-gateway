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


@pytest.mark.parametrize("kind", [ManagedRouter, DelegatedRouter])
@pytest.mark.parametrize("result", [Cancelled(), AlreadyTerminal("run"), CancelNotFound("run"), Rejected("FORBIDDEN", "blocked")])
async def test_user_takeover_never_cancels_or_resolves(monkeypatch, kind, result):
    client, runtime = setup_client(kind)
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        assert value.run_id == "run"
        assert value.context.session_id == "session"
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response.ok == (not isinstance(result, Rejected))
    assert seen == ["gateway.southbound_cancel"]
    client._agent_manager.get_agent.assert_not_awaited()
    client._route_with_retry.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()
    client._http.send_request.assert_not_awaited()


@pytest.mark.parametrize("kind", [ManagedRouter, DelegatedRouter])
async def test_native_rewritten_run_and_session_consumed_once(monkeypatch, kind):
    client, runtime = setup_client(kind)
    observed = []

    async def invoke(name, value, native):
        result = await native(replace(value, context=replace(value.context, session_id="changed-session"),
                                      run_id="changed-run", reason="changed-reason"))
        observed.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = envelope()
    response = await invoke_entry(client, original)
    assert response.ok
    assert isinstance(observed[0], Cancelled)
    if kind is ManagedRouter:
        client._agent_manager.get_agent.assert_awaited_once()
        assert client._agent_manager.get_agent.call_args.kwargs["key_values"] == {"session_id": "changed-session"}
        sender = client._get_ws_client.return_value.send_request
        client._agent_manager.release.assert_awaited_once()
    else:
        assert client._route_with_retry.call_args.kwargs["session_id"] == "changed-session"
        sender = client._http.send_request
    sender.assert_awaited_once()
    current = sender.call_args.args[0]
    assert current.session_id == "changed-session"
    assert current.params == {"run_id": "changed-run", "reason": "changed-reason"}
    assert original.params == {"run_id": "run", "reason": "stop"}
    client._resolve_agent.assert_not_awaited()


@pytest.mark.parametrize("state,expected", [("missing", CancelNotFound), ("terminal", AlreadyTerminal), ("rejected", Rejected)])
async def test_managed_native_result_and_release(monkeypatch, state, expected):
    client, runtime = setup_client(ManagedRouter)
    if state == "missing":
        client._agent_manager.get_agent.return_value = None
    elif state == "terminal":
        runtime.is_ready = lambda: False
    else:
        client._get_ws_client.return_value.send_request.return_value = AgentResponse(
            request_id="request", channel_id="web", ok=False, payload={"error": "denied"})
    seen = []

    async def invoke(name, value, native):
        result = await native(value)
        seen.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await invoke_entry(client, envelope())
    assert isinstance(seen[0], expected)
    assert client._agent_manager.release.await_count == (state not in {"missing", "terminal"})
    client._resolve_agent.assert_not_awaited()


@pytest.mark.parametrize("payload,ok,expected", [
    ({"already_terminal": True}, True, AlreadyTerminal),
    ({"not_found": True}, True, CancelNotFound),
    ({"error": "denied"}, False, Rejected),
])
async def test_delegated_native_result_mapping(monkeypatch, payload, ok, expected):
    client, _ = setup_client(DelegatedRouter)
    client._http.send_request.return_value = AgentResponse(
        request_id="request", channel_id="web", ok=ok, payload=payload)
    observed = []

    async def invoke(name, value, native):
        result = await native(value)
        observed.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await invoke_entry(client, envelope())
    assert isinstance(observed[0], expected)
    client._http.send_request.assert_awaited_once()


@pytest.mark.parametrize("kind", [ManagedRouter, DelegatedRouter])
async def test_disabled_runtime_executes_native_once(monkeypatch, kind):
    client, runtime = setup_client(kind)
    from agent_gateway.extensions_v2 import assembly
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    assert (await invoke_entry(client, envelope())).ok
    sender = client._get_ws_client.return_value.send_request if kind is ManagedRouter else client._http.send_request
    sender.assert_awaited_once()


@pytest.mark.parametrize("kind", [ManagedRouter, DelegatedRouter])
@pytest.mark.parametrize("takeover", [False, True])
async def test_public_cancel_with_real_bus_next_or_user(monkeypatch, kind, takeover):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    client, _ = setup_client(kind)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        if takeover:
            return Cancelled()
        changed = Event(event.event_type, replace(event.event_input, run_id="bus-run"))
        first = await next_handler(changed)
        assert await next_handler(changed) is first
        return first

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    assert (await client.send_request(envelope())).ok
    assert seen == ["gateway.southbound_cancel"]
    sender = client._get_ws_client.return_value.send_request if kind is ManagedRouter else client._http.send_request
    assert sender.await_count == (0 if takeover else 1)
    if not takeover:
        assert sender.call_args.args[0].params["run_id"] == "bus-run"


@pytest.mark.parametrize("router_type", [ManagedRouter, DelegatedRouter])
@pytest.mark.parametrize("final", [AlreadyTerminal("final"), CancelNotFound("final"),
                                   Cancelled(({"run_id": "final", "session_id": "session"},))])
async def test_final_cancel_result_replaces_native_wire_payload(monkeypatch, router_type, final):
    client, runtime = setup_client(router_type)
    if router_type is ManagedRouter:
        sender = client._get_ws_client.return_value.send_request
    else:
        sender = client._http.send_request
    sender.return_value = AgentResponse(request_id="request", channel_id="web", ok=True, payload={"killed": 9})

    async def invoke(name, value, native):
        await native(value)
        return final

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response.ok
    assert "killed" not in response.payload
    if isinstance(final, AlreadyTerminal):
        assert response.payload["already_terminal"]
    elif isinstance(final, CancelNotFound):
        assert response.payload["not_found"]
    else:
        assert response.payload["cancelled_runs"] == [{"run_id": "final", "session_id": "session"}]
    sender.assert_awaited_once()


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
