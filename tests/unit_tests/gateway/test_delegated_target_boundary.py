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
    client._target_control.release_target.assert_not_awaited()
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
    assert raised.value.code == "FORBIDDEN"
    client._target_control.resolve_target.assert_awaited_once()
    client._target_control.release_target.assert_awaited_once()
    assert client._target_control.release_target.await_args.args[0].session_id == "session"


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


async def test_concurrent_same_session_failure_keeps_committed_route(monkeypatch):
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
    await asyncio.sleep(0)
    assert route_requests == ["request"]
    release_first.set()
    with pytest.raises(FatalRouteError, match="denied after allocation"):
        await first
    assert await second == ("http://pod:8766", "request-2")
    assert route_requests == ["request", "request-2"]
    assert events == ["route:request", "rebind", "route:request-2"]
    assert client._target_control._allocations == {}
    assert client._target_control._session_locks == {}


async def test_old_request_success_is_not_evicted_by_later_failed_request(monkeypatch):
    from agent_gateway.southbound.control.runtime import RouteResult, RuntimeTargetControl

    first_allocated = asyncio.Event()
    release_first = asyncio.Event()
    route_requests = []

    async def route(**kwargs):
        route_requests.append(kwargs["request_id"])
        if kwargs["request_id"] == "request":
            return RouteResult("http://pod:8766/sse", "pod-1", "request", allocation_token="alloc-1")
        return RouteResult("http://pod:8766/sse", "pod-1", "request-2")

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
    await asyncio.sleep(0)
    assert route_requests == ["request"]
    release_first.set()
    assert await first == ("http://pod:8766", "request")
    with pytest.raises(FatalRouteError, match="new request failed"):
        await second
    assert route_requests == ["request", "request-2"]
    route_client.rebind.assert_not_awaited()
    assert client._target_control._allocations == {}
    assert client._target_control._session_locks == {}


async def test_runtime_target_release_requires_matching_allocation_token():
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
    route_client.rebind.assert_not_awaited()
    await control.commit_target(request, "alloc-1")
    await control.release_target(request, "alloc-1")
    route_client.rebind.assert_not_awaited()


async def test_non_target_spec_intent_does_not_allocate(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return await native(replace(value, target="http://external"))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "NOT_SUPPORTED"
    client._target_control.resolve_target.assert_not_awaited()


async def test_unhashable_reference_token_never_allocates(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        return ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token=[1, 2]))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "INVALID_ARGUMENT"
    client._target_control.resolve_target.assert_not_awaited()


@pytest.mark.parametrize("result", [
    ResolvedTarget(TargetSpec(instance_id="pod-1"), "forged"),
    ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token=7)),
    ResolvedTarget(TargetSpec(instance_id="pod-1"), TargetRef(token="")),
    ResolvedTarget("http://external", TargetRef("forged")),
    SimpleNamespace(target=TargetSpec(instance_id="pod-1"), reference=TargetRef("forged")),
])
async def test_invalid_nested_result_fields_never_allocate(monkeypatch, result):
    client = make_client()

    async def invoke(name, value, native):
        return result

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value.code == "INVALID_ARGUMENT"
    client._target_control.resolve_target.assert_not_awaited()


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


async def test_real_host_bus_ops_reentry_reuses_single_allocation(monkeypatch):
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
    activation = SimpleNamespace(_released=False)

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_target", {"purpose": "session.route"},
        )
        seen.append((first, second))
        return first

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_target", adapter, {})
    assert await route(client) == ("http://pod", "route-id")
    client._target_control.resolve_target.assert_awaited_once()
    assert seen[0][0] is seen[0][1]


async def test_real_host_bus_ops_reentry_after_failure_keeps_native_error(monkeypatch):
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
    error = FatalRouteError("allocation failed", code="VALIDATION")
    client._target_control.resolve_target.side_effect = error
    activation = SimpleNamespace(_released=False)

    async def handler(event, ops, next_handler):
        try:
            await next_handler(event)
        except FatalRouteError:
            pass
        await business_runtime.execute_operation(
            ops, "gateway.southbound_target", {"purpose": "session.route"},
        )
        return Rejected("INTERNAL_ERROR", "masked")

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_target", adapter, {})
    with pytest.raises(FatalRouteError) as raised:
        await route(client)
    assert raised.value is error
    client._target_control.resolve_target.assert_awaited_once()
