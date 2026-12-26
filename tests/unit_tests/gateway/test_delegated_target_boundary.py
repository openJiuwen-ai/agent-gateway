# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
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
    client._target_control = SimpleNamespace(
        resolve_target=AsyncMock(return_value=ControlTarget(
            ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", instance_id="pod-1"), "route-id",
            allocation_token="alloc-1",
        )),
        release_target=AsyncMock(),
    )
    return client


async def route(client):
    return await client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot", request_id="request", user_id="user",
    )


async def build_enabled_bus_runtime():
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import business_runtime
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)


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
    {"target": "http://external"},
    {"purpose": "session.delete"},
    {"create": False},
])
async def test_handler_intent_changes_are_ignored_and_host_request_is_resolved(monkeypatch, changes):
    client = make_client()

    async def invoke(name, value, native):
        return await native(replace(value, **changes))

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once_with(TargetRequest(
        session_id="session", group_id="group", bot_id="bot", request_id="request", user_id="user",
    ))
    client._target_control.release_target.assert_not_awaited()


async def test_direct_rejection_never_allocates(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return Rejected("FORBIDDEN", "denied")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="denied"):
        await route(client)
    client._target_control.resolve_target.assert_not_awaited()


async def test_forged_reference_is_ignored_and_falls_back_to_native(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef("forged"))

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_not_awaited()


async def test_registered_result_is_consumed_without_extra_allocation(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_not_awaited()


async def test_result_description_mismatch_falls_back_to_native_result(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        result = await native(value)
        return replace(result, target=TargetSpec(instance_id="other"))

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_not_awaited()


async def test_rejected_after_native_releases_allocation(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        await native(value)
        return Rejected("FORBIDDEN", "denied after allocation")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="denied after allocation"):
        await route(client)
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_awaited_once()
    assert client._target_control.release_target.await_args.args[0].session_id == "session"


async def test_exception_after_native_releases_allocation(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        await native(value)
        raise RuntimeError("handler exploded")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(RuntimeError, match="handler exploded"):
        await route(client)
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_awaited_once()


async def test_cancellation_after_native_releases_allocation(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        await native(value)
        raise asyncio.CancelledError()

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(asyncio.CancelledError):
        await route(client)
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_awaited_once()


async def test_failed_resolution_without_credential_keeps_existing_binding(monkeypatch):
    client = make_client()
    client._target_control.resolve_target = AsyncMock(return_value=ControlTarget(
        ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", instance_id="pod-1"), "route-id",
    ))

    async def invoke(name, value, native):
        await native(value)
        return Rejected("FORBIDDEN", "denied after allocation")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="denied after allocation"):
        await route(client)
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_not_awaited()


async def test_failed_existing_session_does_not_evict_binding(monkeypatch):
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    route_client = SimpleNamespace(
        route=AsyncMock(return_value=RouteResult("http://pod:8766/sse", "pod-1", "request")),
        rebind=AsyncMock(),
    )
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 1
    client._target_control = RuntimeTargetControl(route_client)

    async def invoke(name, value, native):
        await native(value)
        return Rejected("FORBIDDEN", "denied after allocation")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="denied after allocation"):
        await route(client)
    route_client.rebind.assert_not_awaited()


async def test_concurrent_same_session_failure_does_not_evict_binding(monkeypatch):
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    first_allocated = asyncio.Event()
    release_first = asyncio.Event()
    route_requests = []
    events = []

    async def route(**kwargs):
        route_requests.append(kwargs["request_id"])
        events.append(f"route:{kwargs['request_id']}")
        if kwargs["request_id"] == "request":
            return RouteResult("http://pod:8766/sse", "pod-1", "request", allocation_token="alloc-1")
        return RouteResult("http://pod:8766/sse", "pod-1", "request-2")

    async def rebind(**kwargs):
        events.append("rebind")
        return "evicted"

    route_client = SimpleNamespace(
        route=AsyncMock(side_effect=route),
        rebind=AsyncMock(side_effect=rebind),
    )
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 1
    client._target_control = RuntimeTargetControl(route_client)

    async def invoke(name, value, native):
        request_id = value.context.attributes["request_id"]
        result = await native(value)
        if request_id == "request":
            first_allocated.set()
            await release_first.wait()
            return Rejected("FORBIDDEN", "denied after allocation")
        return result

    monkeypatch.setattr(module, "invoke_business", invoke)

    first = asyncio.create_task(client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot",
        request_id="request", user_id="user",
    ))
    await first_allocated.wait()
    second = asyncio.create_task(client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot",
        request_id="request-2", user_id="user",
    ))
    assert await asyncio.wait_for(second, timeout=2) == ("http://pod:8766", "request-2")
    assert route_requests == ["request", "request-2"]
    release_first.set()
    with pytest.raises(FatalRouteError, match="denied after allocation"):
        await first
    assert events == ["route:request", "route:request-2"]
    route_client.rebind.assert_not_awaited()
    assert client._target_control._allocations == {}


async def test_old_request_success_is_not_evicted_by_later_failed_request(monkeypatch):
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    first_allocated = asyncio.Event()
    release_first = asyncio.Event()
    route_requests = []

    async def route(**kwargs):
        route_requests.append(kwargs["request_id"])
        if kwargs["request_id"] == "request":
            return RouteResult("http://pod:8766/sse", "pod-1", "request", allocation_token="alloc-1")
        return RouteResult("http://pod:8766/sse", "pod-1", "request-2", allocation_token="alloc-2")

    route_client = SimpleNamespace(
        route=AsyncMock(side_effect=route),
        rebind=AsyncMock(return_value="evicted"),
    )
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 1
    client._target_control = RuntimeTargetControl(route_client)

    async def invoke(name, value, native):
        request_id = value.context.attributes["request_id"]
        result = await native(value)
        if request_id == "request":
            first_allocated.set()
            await release_first.wait()
            return result
        return Rejected("FORBIDDEN", "new request failed")

    monkeypatch.setattr(module, "invoke_business", invoke)

    first = asyncio.create_task(client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot",
        request_id="request", user_id="user",
    ))
    await first_allocated.wait()
    second = asyncio.create_task(client._route_with_retry(
        session_id="session", group_id="group", bot_id="bot",
        request_id="request-2", user_id="user",
    ))
    with pytest.raises(FatalRouteError, match="new request failed"):
        await asyncio.wait_for(second, timeout=2)
    release_first.set()
    assert await first == ("http://pod:8766", "request")
    assert route_requests == ["request", "request-2"]
    route_client.rebind.assert_not_awaited()
    assert client._target_control._allocations == {}


async def test_runtime_target_release_is_local_bookkeeping_only():
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    route_client = SimpleNamespace(
        route=AsyncMock(return_value=RouteResult(
            "http://pod:8766/sse", "pod-1", "request", allocation_token="alloc-1",
        )),
        rebind=AsyncMock(),
    )
    control = RuntimeTargetControl(route_client)
    request = TargetRequest(
        session_id="session", group_id="group", bot_id="bot", request_id="request",
    )
    resolved = await control.resolve_target(request)
    assert resolved.allocation_token == "alloc-1"
    await control.release_target(request, "stale-token")
    assert control._allocations == {"session": "alloc-1"}
    await control.release_target(request, "alloc-1")
    assert control._allocations == {}
    route_client.rebind.assert_not_awaited()
    await control.resolve_target(request)
    await control.commit_target(request, "alloc-1")
    await control.release_target(request, "alloc-1")
    route_client.rebind.assert_not_awaited()


@pytest.mark.parametrize("result", [
    ResolvedTarget(TargetSpec(instance_id="pod-1"), "forged"),
    ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token=7)),
    ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token="")),
    ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token=[1, 2])),
    ResolvedTarget("http://external", TargetRef("forged")),
    SimpleNamespace(target=TargetSpec(instance_id="pod-1"), reference=TargetRef("forged")),
])
async def test_invalid_handler_result_falls_back_to_native(monkeypatch, result):
    client = make_client()

    async def invoke(name, value, native):
        return result

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_not_awaited()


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
    from openjiuwen.core.events import Event

    runtime = await build_enabled_bus_runtime()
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

    runtime.bus.register_event_handler("gateway.southbound_target", handler, {})
    if takeover:
        with pytest.raises(FatalRouteError, match="bus denied"):
            await route(client)
        client._target_control.resolve_target.assert_not_awaited()
    else:
        assert await route(client) == ("http://pod", "route-id")
        client._target_control.resolve_target.assert_awaited_once()
    assert seen == ["gateway.southbound_target"]


async def test_real_host_bus_reentry_reuses_single_allocation(monkeypatch):
    from openjiuwen.core.events import Event

    runtime = await build_enabled_bus_runtime()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    client = make_client()
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await next_handler(event)
        seen.append((first, second))
        return first

    runtime.bus.register_event_handler("gateway.southbound_target", handler, {})
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    assert seen[0][0] is seen[0][1]
    assert seen[0][0] is not None


async def test_real_host_bus_reentry_after_failure_keeps_native_error(monkeypatch):
    from openjiuwen.core.events import Event

    runtime = await build_enabled_bus_runtime()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    client = make_client()
    error = FatalRouteError("allocation failed", code="VALIDATION")
    client._target_control.resolve_target.side_effect = error

    async def handler(event, ops, next_handler):
        try:
            await next_handler(event)
        except FatalRouteError:
            pass
        try:
            await next_handler(event)
        except FatalRouteError as repeated:
            assert repeated is error
        return Rejected("INTERNAL_ERROR", "masked")

    runtime.bus.register_event_handler("gateway.southbound_target", handler, {})
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value is error
    client._target_control.resolve_target.assert_awaited_once()


async def test_no_handler_bus_route_matches_baseline(monkeypatch):
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    runtime = await build_enabled_bus_runtime()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    route_client = SimpleNamespace(
        route=AsyncMock(return_value=RouteResult(
            "http://pod:8766/sse", "pod-1", "request", allocation_token="alloc-1",
        )),
        rebind=AsyncMock(),
    )
    control = RuntimeTargetControl(route_client)
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 3
    client._target_control = control

    assert await route(client) == ("http://pod:8766", "request")
    route_client.route.assert_awaited_once_with(
        session_id="session", group_id="group", bot_id="bot", request_id="request", user_id="user",
    )
    route_client.rebind.assert_not_awaited()
    assert control._allocations == {}


async def test_no_handler_bus_route_error_matches_baseline(monkeypatch):
    from agent_gateway.southbound.control.runtime import RuntimeTargetControl

    runtime = await build_enabled_bus_runtime()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    route_client = SimpleNamespace(
        route=AsyncMock(side_effect=FatalRouteError("route exploded", code="VALIDATION")),
        rebind=AsyncMock(),
    )
    control = RuntimeTargetControl(route_client)
    client = object.__new__(module.DelegatedRouter)
    client._route_attempts = 3
    client._target_control = control

    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "VALIDATION"
    assert str(raised.value) == "route exploded"
    route_client.route.assert_awaited_once()
    route_client.rebind.assert_not_awaited()
    assert control._allocations == {}
