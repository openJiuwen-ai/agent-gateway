# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import Rejected, ResolvedTarget, TargetRef, TargetSpec
from agent_gateway.southbound.contracts import ConnectionTarget, Source, Sourced, TransportKind
from agent_gateway.southbound.control.interfaces import ResolvedTarget as ControlTarget
from agent_gateway.southbound.orchestration.static import router as router_module
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient
from agent_gateway.southbound.orchestration.static.router import RouteRequest, StaticRouter, TargetResolutionError


@pytest.fixture
def control():
    target = ConnectionTarget(
        TransportKind.WEBSOCKET, "wss://user:password@private/secret", instance_id="registered",
        headers=(("Authorization", "secret-token"),),
    )
    return SimpleNamespace(
        get_target=lambda: target,
        resolve_target=AsyncMock(return_value=ControlTarget(target, "route-request")),
    )


def request():
    return RouteRequest(E2AEnvelope(method="session.list", channel="web", session_id="session"), False)


async def test_native_reference_is_consumed_and_resources_remain_private(monkeypatch, control):
    async def invoke(name, value, native):
        assert name == "gateway.southbound_target"
        assert value.context.session_id == "session"
        assert value.create is False
        assert value.target.instance_id == "registered"
        assert value.target.transport == "websocket"
        assert value.target.credential_ref
        assert "Bearer" not in repr(value)
        assert "private" not in repr(asdict(value))
        assert "secret" not in repr(asdict(value))
        result = await native(value)
        assert isinstance(result, ResolvedTarget)
        assert "secret" not in repr(asdict(result))
        return result

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    async with StaticRouter(control).resolve(request()) as selected:
        assert selected.targets == (control.get_target(),)
        assert selected.route_request_id == "route-request"
    control.resolve_target.assert_awaited_once()


async def test_user_takeover_drives_real_transport_without_native_lookup(monkeypatch, control):
    async def invoke(name, value, native):
        return ResolvedTarget(value.target, value.context.attributes["target_reference"])

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    response = AgentResponse(request_id="request", channel_id="web", payload={"selected": True})
    transport = SimpleNamespace(send_request=AsyncMock(return_value=Sourced(response, Source(control.get_target()))))
    client = StaticAgentClient(control, StaticRouter(control), transport)
    result = await client._send_request_native(request().envelope)
    assert result is response
    assert transport.send_request.call_args.args[0] is control.get_target()
    control.resolve_target.assert_not_awaited()


@pytest.mark.parametrize("takeover", [False, True])
async def test_registered_instance_id_selection_is_consumed(monkeypatch, control, takeover):
    async def invoke(name, value, native):
        spec = TargetSpec(instance_id="registered")
        if takeover:
            return ResolvedTarget(spec, value.context.attributes["target_reference"])
        return await native(replace(value, target=spec))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    async with StaticRouter(control).resolve(request()) as selected:
        assert selected.targets == (control.get_target(),)
    assert control.resolve_target.await_count == (0 if takeover else 1)


@pytest.mark.parametrize("spec", [
    TargetSpec(instance_id="other"),
    TargetSpec(service_url="https://custom"),
    TargetSpec(credential_ref="custom"),
    TargetSpec(transport="ssh"),
    TargetSpec(attributes={"custom": True}),
])
async def test_custom_native_targets_explicitly_not_supported(monkeypatch, control, spec):
    async def invoke(name, value, native):
        return await native(replace(value, target=spec))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError) as error:
        async with StaticRouter(control).resolve(request()):
            pytest.fail("custom target accepted")
    assert error.value.code == ("FORBIDDEN" if spec.credential_ref is not None else "NOT_SUPPORTED")
    control.resolve_target.assert_not_awaited()


async def test_custom_takeover_target_cannot_reuse_registered_reference(monkeypatch, control):
    async def invoke(name, value, native):
        return ResolvedTarget(TargetSpec(service_url="https://custom"), value.context.attributes["target_reference"])

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="NOT_SUPPORTED"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("custom target accepted")
    control.resolve_target.assert_not_awaited()


async def test_rejection_prevents_lookup_and_selection(monkeypatch, control):
    async def invoke(name, value, native):
        return Rejected("FORBIDDEN", "blocked")

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("rejected target accepted")
    control.resolve_target.assert_not_awaited()


@pytest.mark.parametrize("concurrent", [False, True])
async def test_reference_cannot_cross_invocations(monkeypatch, control, concurrent):
    references = []
    first_ready = asyncio.Event()
    second_ready = asyncio.Event()

    async def invoke(name, value, native):
        references.append(value.context.attributes["target_reference"])
        if len(references) == 1:
            first_ready.set()
            if concurrent:
                await second_ready.wait()
            return ResolvedTarget(value.target, references[0])
        second_ready.set()
        return ResolvedTarget(value.target, references[0])

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    router = StaticRouter(control)

    async def first():
        async with router.resolve(request()) as selected:
            assert selected.targets == (control.get_target(),)

    if concurrent:
        task = asyncio.create_task(first())
        await first_ready.wait()
    else:
        await first()
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with router.resolve(request()):
            pytest.fail("foreign reference accepted")
    if concurrent:
        await task
    assert references[0] != references[1]
    control.resolve_target.assert_not_awaited()


async def test_forged_reference_is_rejected(monkeypatch, control):
    async def invoke(name, value, native):
        return ResolvedTarget(value.target, TargetRef("forged"))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("forged reference accepted")


async def test_takeover_still_enforces_origin(monkeypatch, control):
    async def invoke(name, value, native):
        return ResolvedTarget(value.target, value.context.attributes["target_reference"])

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    origin = Source(ConnectionTarget(TransportKind.WEBSOCKET, "ws://other"))
    with pytest.raises(ValueError, match="origin"):
        async with StaticRouter(control).resolve(replace(request(), origin=origin)):
            pytest.fail("origin ignored")
    control.resolve_target.assert_not_awaited()


async def test_real_business_bus_takeover_and_next_use_registered_consumer(monkeypatch, control):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

    from agent_gateway.extensions_v2.business_runtime import invoke_business, register_business_events
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    mode = "takeover"

    async def handler(event, ops, next_handler):
        value = event.event_input
        if mode == "takeover":
            return ResolvedTarget(value.target, value.context.attributes["target_reference"])
        return await next_handler(Event(event.event_type, value))

    bus.register_event_handler("gateway.southbound_target", handler, {})

    async def invoke(name, value, native):
        return await invoke_business(name, value, native, runtime=runtime)

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    router = StaticRouter(control)
    async with router.resolve(request()) as selected:
        assert selected.targets == (control.get_target(),)
    control.resolve_target.assert_not_awaited()
    mode = "next"
    async with router.resolve(request()) as selected:
        assert selected.targets == (control.get_target(),)
        assert selected.route_request_id == "route-request"
    control.resolve_target.assert_awaited_once()


async def test_control_failure_is_not_silently_replaced(monkeypatch, control):
    control.resolve_target.side_effect = OSError("lookup unavailable")

    async def invoke(name, value, native):
        return await native(value)

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(OSError, match="lookup unavailable"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("lookup failure ignored")


@pytest.mark.parametrize("url", ["ws://custom.example/agent?tenant=one", "wss://custom.example/agent"])
async def test_custom_target_consumes_endpoint_without_configured_secrets(monkeypatch, control, url):
    spec = TargetSpec(service_url=url, transport="websocket", instance_id="custom")

    async def invoke(name, value, native):
        return await native(replace(value, target=spec))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    async with StaticRouter(control).resolve(request()) as selected:
        target = selected.targets[0]
        assert target.endpoint == url
        assert target.transport is TransportKind.WEBSOCKET
        assert target.instance_id == "custom"
        assert target.headers == ()
        assert target.binding is None
    control.resolve_target.assert_not_awaited()


@pytest.mark.parametrize("url", [
    "https://custom", "ws://user:secret@custom", "ws://custom/#fragment", "ws://custom/#",
    "ws:///nohost", "ws://custom:invalid", "ws://custom/with space",
])
async def test_invalid_custom_endpoint_is_rejected(monkeypatch, control, url):
    async def invoke(name, value, native):
        return await native(replace(value, target=TargetSpec(service_url=url)))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="NOT_SUPPORTED"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("invalid endpoint accepted")


async def test_configured_credential_ref_is_opaque_and_invocation_scoped(monkeypatch, control):
    configured = ConnectionTarget(
        TransportKind.WEBSOCKET, "ws://configured", headers=(("Authorization", "Bearer private"),),
    )
    control.get_target = lambda: configured
    control.resolve_target.return_value = ControlTarget(configured, "route-request")
    references = []

    async def invoke(name, value, native):
        assert value.target.credential_ref
        assert "private" not in repr(value)
        references.append(value.target.credential_ref)
        return await native(value)

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    router = StaticRouter(control)
    async with router.resolve(request()) as selected:
        assert selected.targets[0].headers == configured.headers
    async with router.resolve(request()) as selected:
        assert selected.targets[0].headers == configured.headers
    assert references[0] != references[1]

    async def stale(name, value, native):
        return await native(replace(value, target=replace(value.target, credential_ref=references[0])))

    monkeypatch.setattr(router_module, "invoke_business", stale)
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with router.resolve(request()):
            pytest.fail("stale credential accepted")


async def test_configured_credential_ref_cannot_be_sent_to_custom_target(monkeypatch, control):
    configured = ConnectionTarget(
        TransportKind.WEBSOCKET, "ws://configured", headers=(("Authorization", "Bearer private"),),
    )
    control.get_target = lambda: configured

    async def invoke(name, value, native):
        return await native(replace(value, target=replace(value.target, service_url="ws://other")))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("credentials transferred to custom target")
    control.resolve_target.assert_not_awaited()


async def test_custom_native_reference_cannot_be_relabeled(monkeypatch, control):
    async def invoke(name, value, native):
        result = await native(replace(value, target=TargetSpec(service_url="ws://first")))
        return replace(result, target=TargetSpec(service_url="ws://second"))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="FORBIDDEN"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("relabeled reference accepted")


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel", "stream_close"])
async def test_custom_dispatch_owns_transport_and_closes_it(monkeypatch, control, outcome):
    from agent_gateway.extensions_v2.business_models import DispatchInput, BusinessContext
    from agent_gateway.southbound.orchestration.static import client as client_module

    async def invoke(name, value, native):
        assert value.target.service_url == "ws://dispatch-target/agent"
        return await native(value)

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    fixed = SimpleNamespace(send_request=AsyncMock())
    response = AgentResponse(request_id="request", channel_id="web", payload={"custom": True})
    closed_stream = []
    seen = []

    async def send(target, envelope, *, timeout=None):
        seen.append((target, envelope))
        if outcome == "failure":
            raise OSError("send failed")
        if outcome == "cancel":
            raise asyncio.CancelledError()
        return Sourced(response, Source(target))

    async def stream(target, envelope):
        seen.append((target, envelope))
        try:
            yield Sourced(response, Source(target))
            await asyncio.Event().wait()
        finally:
            closed_stream.append(True)

    transport = SimpleNamespace(start=AsyncMock(), close=AsyncMock(), send_request=send, send_request_stream=stream)
    monkeypatch.setattr(client_module, "AgentDataTransport", lambda: transport)
    client = StaticAgentClient(control, StaticRouter(control), fixed)
    mode = "stream" if outcome == "stream_close" else "unary"
    value = DispatchInput(BusinessContext(protocol="e2a", phase="test"), "session.list", {}, mode=mode,
                          target=TargetSpec(service_url="ws://dispatch-target/agent"))
    envelope = replace(request().envelope, is_stream=(mode != "stream"))
    if outcome in ("failure", "cancel"):
        with pytest.raises(OSError if outcome == "failure" else asyncio.CancelledError):
            await client._execute_dispatch_native(envelope, value)
    else:
        result = await client._execute_dispatch_native(envelope, value)
        if mode == "stream":
            iterator = result.stream.__aiter__()
            assert await anext(iterator) is response
            await result.stream._finish()
            assert closed_stream == [True]
        else:
            assert result.value is response
    transport.start.assert_awaited_once()
    transport.close.assert_awaited_once()
    fixed.send_request.assert_not_awaited()
    target, actual = seen[0]
    assert target.endpoint == "ws://dispatch-target/agent"
    assert target.headers == ()
    assert target.binding is None
    assert actual.is_stream is (mode == "stream")


@pytest.mark.parametrize("url", ["http://custom.example/agent", "https://custom.example/agent"])
async def test_http_sse_custom_target_keeps_credentials_private(monkeypatch, control, url):
    async def invoke(name, value, native):
        return await native(replace(value, target=TargetSpec(service_url=url, transport="http_sse")))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    async with StaticRouter(control).resolve(request()) as selected:
        target = selected.targets[0]
        assert target.transport is TransportKind.HTTP_SSE
        assert target.endpoint == url
        assert target.headers == ()
        assert target.binding is None
    control.resolve_target.assert_not_awaited()


@pytest.mark.parametrize("spec", [
    TargetSpec(service_url="ws://custom/agent", transport="http_sse"),
    TargetSpec(service_url="https://custom/agent", transport="websocket"),
    TargetSpec(transport="http_sse"),
])
async def test_transport_mismatch_is_not_silently_reinterpreted(monkeypatch, control, spec):
    async def invoke(name, value, native):
        return await native(replace(value, target=spec))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    with pytest.raises(TargetResolutionError, match="NOT_SUPPORTED"):
        async with StaticRouter(control).resolve(request()):
            pytest.fail("mismatched transport accepted")
    control.resolve_target.assert_not_awaited()


async def test_custom_target_reaches_real_data_transport_connection(monkeypatch, control):
    from agent_gateway.southbound.data import transport as transport_module
    from agent_gateway.southbound.orchestration.static import client as client_module

    calls = []
    response = AgentResponse(request_id="request", channel_id="web", payload={"endpoint": True})

    class Connection:
        async def connect(self, endpoint, *, extra_headers):
            calls.append(("connect", endpoint, extra_headers))

        async def disconnect(self):
            calls.append(("disconnect",))

        async def send_request(self, envelope, *, timeout=None):
            calls.append(("request", envelope.method))
            return response

    monkeypatch.setattr(transport_module, "WebSocketConnection", Connection)
    monkeypatch.setattr(client_module, "AgentDataTransport", lambda: transport_module.AgentDataTransport(websocket_factory=Connection))

    async def invoke(name, value, native):
        return await native(replace(value, target=TargetSpec(service_url="ws://final-endpoint/agent")))

    monkeypatch.setattr(router_module, "invoke_business", invoke)
    fixed = SimpleNamespace(send_request=AsyncMock())
    client = StaticAgentClient(control, StaticRouter(control), fixed)
    assert await client._send_request_native(request().envelope) is response
    assert calls == [("connect", "ws://final-endpoint/agent", {}), ("request", "session.list"), ("disconnect",)]
    fixed.send_request.assert_not_awaited()


