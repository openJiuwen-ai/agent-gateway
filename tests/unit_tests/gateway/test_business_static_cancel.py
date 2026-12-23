# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2 import business_runtime
from agent_gateway.extensions_v2.business_models import (
    AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
)


def envelope():
    return E2AEnvelope(method="chat.interrupt", request_id="request", channel="web", user_id="user",
                       session_id="session", params={"run_id": "run", "reason": "stop"}, agent_ref={"bot_id": "bot"})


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


async def test_static_cancel_override_keeps_native_verdict(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True,
        payload={"killed": 9, "intent": "pause", "target_request_id": "target",
                 "stop_confirmed": True, "work_stopped": True, "outcome": "stopped"},
    ))

    async def invoke(name, value, native):
        await native(replace(value, run_id="rewritten", reason="changed"))
        return CancelNotFound("rewritten")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = envelope()
    response = await client._send_request_native(original)
    assert response.payload["not_found"]
    assert response.payload["intent"] == "pause"
    assert response.payload["target_request_id"] == "target"
    assert response.payload["stop_confirmed"] is True
    assert response.payload["work_stopped"] is True
    assert response.payload["outcome"] == "stopped"
    assert "killed" not in response.payload
    client._send_fixed_request.assert_awaited_once()
    sent = client._send_fixed_request.call_args.args[0]
    assert sent.params == {"run_id": "rewritten", "reason": "changed"}
    assert original.params == {"run_id": "run", "reason": "stop"}


async def test_static_takeover_backfills_target_request_id(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(side_effect=AssertionError("native cancel"))

    async def invoke(name, value, native):
        return CancelNotFound("run")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    current = replace(envelope(), params={
        "run_id": "run", "reason": "stop", "target_request_id": "req-7",
    })
    response = await client._send_request_native(current)
    assert response.ok
    assert response.payload["not_found"] is True
    assert response.payload["target_request_id"] == "req-7"


async def test_static_rewritten_cancel_preserves_cancelled_tools(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True,
        payload={"success": True, "cancelled_tools": [{"tool_call_id": "tool-1"}]},
    ))

    async def invoke(name, value, native):
        await native(value)
        return Cancelled(({"session_id": "session", "run_id": "run"},))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert response.ok
    assert response.payload["cancelled_tools"] == [{"tool_call_id": "tool-1"}]


@pytest.mark.parametrize("payload, expected", [
    ({"already_terminal": True}, AlreadyTerminal),
    ({"not_found": True}, CancelNotFound),
    ({"success": False, "code": "BUSY", "error": "busy"}, Rejected),
])
async def test_static_cancel_classifies_native_response(monkeypatch, payload, expected):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True, payload=payload,
    ))
    seen = []

    async def invoke(name, value, native):
        result = await native(value)
        seen.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert isinstance(seen[0], expected)
    if expected is Rejected:
        assert seen[0].code == "BUSY"
    assert response.ok


async def test_static_cancel_rejects_failed_response(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=False, payload={"code": "DOWN", "error": "down"},
    ))
    seen = []

    async def invoke(name, value, native):
        result = await native(value)
        seen.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert isinstance(seen[0], Rejected)
    assert seen[0].code == "DOWN"
    assert response.ok is False


async def test_static_cancel_exposes_queued_and_unconfirmed_stop(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True,
        payload={"success": True, "queued": True, "stop_confirmed": False, "outcome": "already_idle"},
    ))
    seen = []

    async def invoke(name, value, native):
        result = await native(value)
        seen.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert isinstance(seen[0], Cancelled)
    assert seen[0].targets[0]["queued"] is True
    assert seen[0].targets[0]["stop_confirmed"] is False
    assert seen[0].targets[0]["outcome"] == "already_idle"
    assert response.ok


@pytest.mark.parametrize("changes", [{"run_id": object()}, {"reason": object()}])
async def test_static_cancel_rejects_non_text_overrides(monkeypatch, changes):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(side_effect=AssertionError("native cancel"))

    async def invoke(name, value, native):
        return await native(replace(value, **changes))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert response.ok is False
    assert response.payload["code"] == "INVALID_ARGUMENT"
    client._send_fixed_request.assert_not_awaited()


async def test_static_cancel_rejects_invalid_targets(monkeypatch):
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(side_effect=AssertionError("native cancel"))

    async def invoke(name, value, native):
        return Cancelled(("not-a-mapping",))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(envelope())
    assert response.ok is False
    assert response.payload["code"] == "INVALID_ARGUMENT"
    client._send_fixed_request.assert_not_awaited()


async def real_bus(monkeypatch):
    """Return a bus wired with the real business runtime and gateway ops."""
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus, Event


def bind_ops(bus, event_type, handler):
    """Register ``handler`` the way the runtime does, so ``ops`` bindings exist."""
    activation = SimpleNamespace(_released=False)

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler(event_type, adapter, {})


def static_client():
    from agent_gateway.southbound.orchestration.static import client as client_module

    client = object.__new__(client_module.StaticAgentClient)
    client._send_fixed_request = AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", ok=True, payload={"success": True},
    ))
    return client


async def test_static_real_bus_ops_cancel_reentry_sends_one_request(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = static_client()
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_cancel", {"run_id": "other-run"},
        )
        seen.append((first, second))
        return first

    bind_ops(bus, "gateway.southbound_cancel", handler)
    response = await client._send_request_native(envelope())
    assert response.ok
    assert client._send_fixed_request.await_count == 1
    assert client._send_fixed_request.call_args.args[0].params["run_id"] == "run"
    assert seen[0][0] is seen[0][1]
    assert isinstance(seen[0][1], Cancelled)


async def test_static_real_bus_rewritten_cancel_reaches_native_once(monkeypatch):
    bus, event_cls = await real_bus(monkeypatch)
    client = static_client()
    observed = []

    async def handler(event, ops, next_handler):
        rewritten = event_cls(event.event_type, replace(event.event_input, run_id="chosen", reason="bus-reason"))
        result = await next_handler(rewritten)
        observed.append(result)
        return result

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await client._send_request_native(envelope())
    assert response.ok
    client._send_fixed_request.assert_awaited_once()
    assert client._send_fixed_request.call_args.args[0].params == {"run_id": "chosen", "reason": "bus-reason"}
    assert isinstance(observed[0], Cancelled)
    assert observed[0].targets[0]["run_id"] == "chosen"


async def test_static_real_bus_ops_cancel_reentry_reraises_same_native_error(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = static_client()
    error = RuntimeError("transport closed")
    client._send_fixed_request = AsyncMock(side_effect=error)
    seen = []

    async def handler(event, ops, next_handler):
        try:
            await next_handler(event)
        except Exception as exc:
            seen.append(exc)
        try:
            await business_runtime.execute_operation(
                ops, "gateway.southbound_cancel", {"run_id": "other-run"},
            )
        except Exception as exc:
            seen.append(exc)
        return Cancelled(({"session_id": "session", "run_id": "run"},))

    bind_ops(bus, "gateway.southbound_cancel", handler)
    response = await client._send_request_native(envelope())
    assert len(seen) == 2
    assert seen[0] is error
    assert seen[1] is error
    assert client._send_fixed_request.await_count == 1
    assert response.ok


@pytest.mark.parametrize("params", [
    {"run_id": "run", "reason": "stop", "intent": "pause"},
    {"run_id": "run", "reason": "stop", "intent": "resume"},
    {"run_id": "run", "reason": "stop", "intent": "supplement"},
    {"run_id": "run", "reason": "stop", "organization_stop": True},
    {"run_id": "run", "reason": "stop", "organization_owner_stop": True},
])
async def test_static_non_cancel_intents_never_enter_cancel_boundary(monkeypatch, params):
    client = static_client()
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(replace(envelope(), params=params))
    assert response.ok
    assert seen == []
    client._send_fixed_request.assert_awaited_once()
    assert client._send_fixed_request.call_args.args[0].params == params


@pytest.mark.parametrize("params", [
    {"run_id": "run", "reason": "stop"},
    {"run_id": "run", "reason": "stop", "intent": "cancel"},
    {"run_id": "run", "reason": "stop", "intent": " CANCEL "},
])
async def test_static_cancel_intents_enter_cancel_boundary(monkeypatch, params):
    client = static_client()
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await client._send_request_native(replace(envelope(), params=params))
    assert response.ok
    assert seen == ["gateway.southbound_cancel"]
    client._send_fixed_request.assert_awaited_once()


@pytest.mark.parametrize("intent", ["pause", "resume"])
async def test_static_real_bus_pause_and_resume_never_become_cancel_events(monkeypatch, intent):
    bus, _ = await real_bus(monkeypatch)
    client = static_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {"run_id": "run", "reason": "stop", "intent": intent, "mode": "team"}
    assert (await client._send_request_native(replace(envelope(), params=params))).ok
    assert seen == []
    client._send_fixed_request.assert_awaited_once()
    assert client._send_fixed_request.call_args.args[0].params == params


async def test_static_real_bus_operation_params_stay_visible_to_handler(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = static_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {"run_id": "run", "reason": "stop", "intent": "cancel",
              "target_request_id": "req-7", "wait_for_stop": True}
    assert (await client._send_request_native(replace(envelope(), params=params))).ok
    assert len(seen) == 1
    assert seen[0].context.attributes == {
        "intent": "cancel", "target_request_id": "req-7", "wait_for_stop": True,
    }
    client._send_fixed_request.assert_awaited_once()
    assert client._send_fixed_request.call_args.args[0].params == params


@pytest.mark.parametrize("user_id, expected", [("user", "user"), ("  ", None), (None, None)])
async def test_static_real_bus_handler_observes_envelope_principal(monkeypatch, user_id, expected):
    bus, _ = await real_bus(monkeypatch)
    client = static_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.context)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    assert (await client._send_request_native(replace(envelope(), user_id=user_id))).ok
    assert len(seen) == 1
    assert seen[0].principal_id == expected
    assert seen[0].session_id == "session"


async def test_static_real_bus_forged_principal_is_rejected(monkeypatch):
    bus, event_cls = await real_bus(monkeypatch)
    client = static_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        context = replace(event.event_input.context, principal_id="victim")
        return await next_handler(event_cls(event.event_type, replace(event.event_input, context=context)))

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await client._send_request_native(envelope())
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert seen == ["gateway.southbound_cancel"]
    client._send_fixed_request.assert_not_awaited()
