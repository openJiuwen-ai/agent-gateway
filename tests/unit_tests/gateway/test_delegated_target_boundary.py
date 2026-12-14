# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import Rejected, ResolvedTarget, TargetRef, TargetSpec
from agent_gateway.southbound.contracts import ConnectionTarget, TransportKind
from agent_gateway.southbound.control.interfaces import ResolvedTarget as ControlTarget, TargetRequest
from agent_gateway.southbound.control.runtime import FatalRouteError
from agent_gateway.southbound.orchestration.delegated import router as module


def make_client():
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 3
    client._target_control = SimpleNamespace(resolve_target=AsyncMock(return_value=ControlTarget(
        ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", instance_id="pod-1"), "route-id",
    )))
    return client


async def route(client):
    return await client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot", request_id="request", user_id="user",
    )


async def test_native_runtime_target_is_consumed(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once_with(TargetRequest(
        session_id="session", group_id="group", bot_id="bot", request_id="request", user_id="user",
    ))


async def test_next_consumes_current_target_intent(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        assert name == "gateway.southbound_target"
        assert value.context.session_id == "session"
        assert value.context.attributes == {"bot_id": "bot", "request_id": "request"}
        return await native(replace(value, target=TargetSpec(transport="http_sse")))

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()


@pytest.mark.parametrize("changes", [
    {"target": TargetSpec(service_url="http://external")},
    {"target": TargetSpec(credential_ref="secret")},
    {"target": TargetSpec(instance_id="other")},
    {"target": TargetSpec(transport="websocket")},
    {"target": TargetSpec(attributes={"service": "other"})},
    {"purpose": "session.delete"},
    {"create": False},
])
async def test_unsupported_intents_do_not_allocate(monkeypatch, changes):
    client = make_client()

    async def invoke(name, value, native):
        return await native(replace(value, **changes))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "NOT_SUPPORTED"
    client._target_control.resolve_target.assert_not_awaited()


async def test_direct_rejection_never_allocates(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return Rejected("FORBIDDEN", "denied")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="denied"):
        await route(client)
    client._target_control.resolve_target.assert_not_awaited()


async def test_forged_reference_never_allocates(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef("forged"))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "FORBIDDEN"
    client._target_control.resolve_target.assert_not_awaited()


async def test_registered_result_is_consumed_without_extra_allocation_and_expires(monkeypatch):
    client = make_client()
    captured = []

    async def invoke(name, value, native):
        if not captured:
            result = await native(value)
            captured.extend((result, native, value))
        return captured[0]

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    expired = await captured[1](captured[2])
    assert isinstance(expired, Rejected)
    assert expired.code == "FORBIDDEN"
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "FORBIDDEN"
    client._target_control.resolve_target.assert_awaited_once()


async def test_result_description_cannot_relabel_registered_target(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        result = await native(value)
        return replace(result, target=TargetSpec(instance_id="other"))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "NOT_SUPPORTED"
    client._target_control.resolve_target.assert_awaited_once()


async def test_native_exception_cannot_be_masked(monkeypatch):
    client = make_client()
    error = FatalRouteError("allocation failed", code="VALIDATION")
    client._target_control.resolve_target.side_effect = error

    async def invoke(name, value, native):
        try:
            return await native(value)
        except FatalRouteError:
            return Rejected("INTERNAL_ERROR", "masked")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value is error


@pytest.mark.parametrize("takeover", [False, True])
async def test_real_host_bus_consumes_current_input_or_direct_rejection(monkeypatch, takeover):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import business_runtime
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    client = make_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        if takeover:
            return Rejected("FORBIDDEN", "bus denied")
        current = Event(event.event_type, replace(event.event_input, target=TargetSpec(transport="http_sse")))
        result = await next_handler(current)
        assert await next_handler(current) is result
        return result

    bus.register_event_handler("gateway.southbound_target", handler, {})
    if takeover:
        with pytest.raises(FatalRouteError, match="bus denied"):
            await route(client)
        client._target_control.resolve_target.assert_not_awaited()
    else:
        assert await route(client) == ("http://pod", "route-id")
        client._target_control.resolve_target.assert_awaited_once()
    assert seen == ["gateway.southbound_target"]
