# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import Authorized, Rejected
from agent_gateway.extensions_v2 import assembly
from agent_gateway.southbound.control.runtime import FatalRouteError
from agent_gateway.southbound.orchestration.delegated import router as module


def make_client():
    client = object.__new__(module.DelegatedRouter)
    client._connected = True
    client._authorize = AsyncMock(return_value=("authorized-group", "authorized-bot", "authorized-user"))
    client._prepare_envelope = lambda current: None
    client._route_with_retry = AsyncMock(return_value=("http://pod", "route"))
    client._ensure_pod_push = AsyncMock()
    client._touch_quiet = AsyncMock()
    client._rebind_after_create = AsyncMock()
    client._http = SimpleNamespace(send_request=AsyncMock(return_value=AgentResponse(
        request_id="request", channel_id="web", payload={},
    )))

    async def stream(current, **kwargs):
        yield AgentResponseChunk(request_id="request", channel_id="web", payload={})

    client._stream_with_touch = stream
    return client


def envelope():
    return E2AEnvelope(
        method="chat.send", request_id="request", channel="web", session_id="session",
        user_id="trusted-user", channel_context={"routing": {"group_id": "trusted-group", "bot_id": "trusted-bot"}},
        params={"user_id": "spoof-user", "group_id": "spoof-group", "bot_id": "spoof-bot", "nested": {"text": "hello"}},
    )


async def real_bus(monkeypatch):
    """Return a bus wired with the real business runtime and gateway ops."""
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import business_runtime
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus


async def send(client, current, stream):
    if stream:
        return [chunk async for chunk in client._send_request_stream_native(current)]
    return await client._send_request_native(current)


@pytest.mark.parametrize("stream", [False, True])
async def test_native_authorization_tuple_is_consumed_once(monkeypatch, stream):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    current = envelope()
    original = deepcopy(current.params)
    identity = client._authorize.return_value
    original_identity = module.identity_from_envelope
    seen = []

    def consume(value, *, authorized_identity=None):
        seen.append(authorized_identity)
        return original_identity(value, authorized_identity=authorized_identity)

    monkeypatch.setattr(module, "identity_from_envelope", consume)
    await send(client, current, stream)
    client._authorize.assert_awaited_once_with(current)
    assert seen == [identity]
    assert seen[0] is identity
    assert current.params == original
    route = client._route_with_retry.call_args.kwargs
    assert (route["group_id"], route["bot_id"], route["user_id"]) == identity


@pytest.mark.parametrize("stream", [False, True])
async def test_short_circuit_without_native_authorizer_is_rejected(monkeypatch, stream):
    client = make_client()
    current = envelope()
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        assert value.action == current.method
        assert value.resource == {"session_id": current.session_id, "params": current.params}
        assert value.context.protocol == "web"
        assert value.context.principal_id == "trusted-user"
        assert value.context.tenant_id == "trusted-group"
        assert value.context.attributes["routing"]["bot_id"] == "trusted-bot"
        return Authorized()

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await send(client, current, stream)
    assert raised.value.code == "FORBIDDEN"
    client._authorize.assert_not_awaited()
    client._route_with_retry.assert_not_awaited()
    assert seen == ["gateway.authorization_decide"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("error", [FatalRouteError("native denied", code="FORBIDDEN"), RuntimeError("native failure")])
async def test_original_authorizer_exception_propagates(monkeypatch, stream, error):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    client._authorize.side_effect = error
    with pytest.raises(type(error)) as raised:
        await send(client, envelope(), stream)
    assert raised.value is error
    client._authorize.assert_awaited_once()
    client._route_with_retry.assert_not_awaited()


@pytest.mark.parametrize("stream", [False, True])
async def test_business_rejection_uses_legacy_error(monkeypatch, stream):
    client = make_client()

    async def invoke(name, value, native):
        return Rejected("FORBIDDEN", "extension denied")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError, match="extension denied") as raised:
        await send(client, envelope(), stream)
    assert raised.value.code == "FORBIDDEN"
    client._authorize.assert_not_awaited()
    client._route_with_retry.assert_not_awaited()


@pytest.mark.parametrize("changes", [{"action": "session.delete"}, {"resource": {"session_id": "other", "params": {}}}])
async def test_native_rejects_other_action_or_resource(monkeypatch, changes):
    client = make_client()

    async def invoke(name, value, native):
        return await native(replace(value, **changes))

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(envelope())
    assert raised.value.code == "FORBIDDEN"
    client._authorize.assert_not_awaited()


async def test_resource_mutation_cannot_authorize_different_params(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = make_client()
    current = envelope()
    original = deepcopy(current.params)

    async def handler(event, ops, next_handler):
        event.event_input.resource["params"]["nested"]["text"] = "changed"
        return await next_handler(event)

    bus.register_event_handler("gateway.authorization_decide", handler, {})
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(current)
    assert raised.value.code == "FORBIDDEN"
    assert current.params == original
    client._authorize.assert_not_awaited()


async def test_multiple_native_requests_only_authorize_once(monkeypatch):
    client = make_client()

    async def invoke(name, value, native):
        assert isinstance(await native(value), Authorized)
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await client._authorize_business(envelope()) is client._authorize.return_value
    client._authorize.assert_awaited_once()


async def test_real_bus_live_objects_never_enter_authorization_input(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = make_client()
    current = envelope()
    marker = SimpleNamespace(done=asyncio.Event())
    current.params["relay_session"] = marker
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.resource)
        return await next_handler(event)

    bus.register_event_handler("gateway.authorization_decide", handler, {})
    assert await client._authorize_business(current) is client._authorize.return_value
    assert "relay_session" not in seen[0]["params"]
    assert seen[0]["params"]["nested"] == {"text": "hello"}
    assert current.params["relay_session"] is marker
    client._authorize.assert_awaited_once()


async def test_nested_unrepresentable_params_fail_closed_before_authorization(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    current = envelope()
    marker = SimpleNamespace(done=asyncio.Event())
    current.params["nested_live"] = {"value": marker}
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(current)
    assert raised.value.code == "INVALID_ARGUMENT"
    client._authorize.assert_not_awaited()


async def test_real_bus_authorization_preserves_complete_plain_resource(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = make_client()
    current = envelope()
    current.params["values"] = {
        "raw": bytearray(b"bytes"),
        "bytes": b"plain",
        "nan": float("nan"),
        "tuple": (1, "two", [3]),
        "nested": {"flag": True, "count": 2, "ratio": 1.5, "nothing": None},
    }
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.resource)
        return await next_handler(event)

    bus.register_event_handler("gateway.authorization_decide", handler, {})
    assert await client._authorize_business(current) is client._authorize.return_value
    assert seen[0]["params"]["values"] == current.params["values"]
    client._authorize.assert_awaited_once()


@pytest.mark.parametrize("value", [
    SimpleNamespace(done=asyncio.Event()),
    object(),
])
async def test_real_bus_unrepresentable_params_fail_closed(monkeypatch, value):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    current = envelope()
    current.params["host_object"] = value
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(current)
    assert raised.value.code == "INVALID_ARGUMENT"
    client._authorize.assert_not_awaited()


async def test_real_bus_overdeep_params_fail_closed(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    current = envelope()
    deep: dict = {"leaf": "value"}
    for _ in range(24):
        deep = {"nested": deep}
    current.params["deep"] = deep
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(current)
    assert raised.value.code == "INVALID_ARGUMENT"
    client._authorize.assert_not_awaited()


async def test_authorization_uses_params_session_fallback(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    current = envelope()
    current.session_id = None
    current.params["session_id"] = "params-session"
    seen = []

    async def invoke(name, value, native):
        seen.append(value)
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await client._authorize_business(current) is client._authorize.return_value
    assert seen[0].context.session_id == "params-session"
    assert seen[0].resource["session_id"] == "params-session"


async def test_authorization_uses_identity_synthesized_session(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client = make_client()
    client._authorize = AsyncMock(return_value=("trusted-group", "trusted-bot", "trusted-user"))
    current = envelope()
    current.session_id = None
    seen = []

    async def invoke(name, value, native):
        seen.append(value)
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await client._authorize_business(current) is client._authorize.return_value
    expected = "trusted-group:trusted-bot:trusted-user"
    assert seen[0].context.session_id == expected
    assert seen[0].resource["session_id"] == expected


async def test_real_bus_extension_resource_deeper_than_fingerprint_is_rejected(monkeypatch):
    from openjiuwen.core.events import Event

    bus = await real_bus(monkeypatch)
    client = make_client()
    deep = {"leaf": "value"}
    for _ in range(24):
        deep = {"nested": deep}

    async def handler(event, ops, next_handler):
        resource = dict(event.event_input.resource)
        resource["params"] = {"deep": deep}
        return await next_handler(Event(event.event_type, replace(event.event_input, resource=resource)))

    bus.register_event_handler("gateway.authorization_decide", handler, {})
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(envelope())
    assert raised.value.code == "FORBIDDEN"
    client._authorize.assert_not_awaited()


async def test_real_bus_opaque_extension_resource_is_rejected(monkeypatch):
    from openjiuwen.core.events import Event

    class Hostile:
        __slots__ = ()

        def __repr__(self):
            raise RuntimeError("no repr")

    bus = await real_bus(monkeypatch)
    client = make_client()

    async def handler(event, ops, next_handler):
        resource = dict(event.event_input.resource)
        resource["params"] = {"opaque": Hostile(), "plain": object()}
        return await next_handler(Event(event.event_type, replace(event.event_input, resource=resource)))

    bus.register_event_handler("gateway.authorization_decide", handler, {})
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(envelope())
    assert raised.value.code == "FORBIDDEN"
    client._authorize.assert_not_awaited()


async def test_authorization_accepts_envelope_without_channel(monkeypatch):
    client = make_client()
    current = SimpleNamespace(
        method="chat.send",
        session_id="session",
        user_id="trusted-user",
        channel_context={"routing": {"group_id": "trusted-group"}},
        params={"nested": {"text": "hello"}},
    )

    async def invoke(name, value, native):
        assert value.context.protocol == "web"
        return await native(value)

    monkeypatch.setattr(module, "invoke_business", invoke)
    assert await client._authorize_business(current) is client._authorize.return_value


async def test_handler_exception_policy_does_not_swallow_native_error(monkeypatch):
    client = make_client()
    error = FatalRouteError("native denied", code="FORBIDDEN")
    client._authorize.side_effect = error

    async def invoke(name, value, native):
        try:
            return await native(value)
        except Exception:  # noqa: BLE001 - exercise runtime failure mapping
            return Rejected("INTERNAL_ERROR", "business handler failed")

    monkeypatch.setattr(module, "invoke_business", invoke)
    with pytest.raises(FatalRouteError) as raised:
        await client._authorize_business(envelope())
    assert raised.value is error
