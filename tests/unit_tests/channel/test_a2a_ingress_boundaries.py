from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI, Request
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.protocol.a2a import security
from agent_gateway.channel_manager.protocol.a2a.a2a_connect import A2AChannel, A2AChannelConfig
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import AnonymousPrincipal, Rejected, ResolvedPrincipal
from agent_gateway.extensions_v2.business_runtime import register_business_events


SECRET = "a2a-test-secret-123456789"


@pytest.fixture
async def runtime(monkeypatch):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    monkeypatch.setattr(security, "emit_audit_ua", Mock())
    monkeypatch.setattr(security, "emit_audit_evt", Mock())
    return runtime


def app(auth_type="bearer", **changes):
    config = A2AChannelConfig(auth_type=auth_type, credential_hash=security.hash_credential(SECRET))
    config = replace(config, **changes)
    inner = FastAPI()
    seen = []

    @inner.api_route("/{path:path}", methods=["GET", "HEAD", "POST"])
    async def endpoint(request: Request):
        seen.append(request.scope)
        return {"ok": True}

    return security.A2AAuthenticationMiddleware(inner, config=config), seen


async def request(app, path="/a2a", headers=None):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(path, headers=headers)


@pytest.mark.parametrize("headers", [None, {"Authorization": "Bearer wrong"}, [("Authorization", "Bearer " + SECRET), ("Authorization", "Bearer " + SECRET)], {"Authorization": "Basic " + SECRET}])
async def test_invalid_credentials_rejected_before_route(runtime, headers):
    middleware, seen = app()
    response = await request(middleware, headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert not seen
    security.emit_audit_evt.assert_called_once()


@pytest.mark.parametrize("auth_type,headers", [("bearer", {"Authorization": "Bearer " + SECRET}), ("api_key", {"X-API-Key": SECRET})])
async def test_native_identity_is_credential_provider_not_user(runtime, auth_type, headers):
    middleware, seen = app(auth_type)
    assert (await request(middleware, headers=headers)).status_code == 200
    principal = seen[0]["a2a.principal"]
    assert principal.principal_id == "a2a:credential:" + auth_type
    assert principal.provenance == "credential"
    assert principal.attributes == {"provider": auth_type}
    security.emit_audit_ua.assert_called_once()


async def test_identity_verification_service_checks_private_material_once(runtime):
    import inspect as _inspect
    from agent_gateway.extensions_v2.handler_ops import gateway_ops as _gateway_ops
    if "async def identity_verify(" not in _inspect.getsource(_gateway_ops):
        pytest.skip("requires wave 4 gateway ops")
    from agent_gateway.extensions_v2.business_models import VerifiedEvidence
    from agent_gateway.extensions_v2.business_runtime import run_business_handler
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime.bus = bus
    observations = []

    async def handler(event, ops, next_handler):
        observations.append(await ops.gateway.identity_verify("bearer", "foreign"))
        observations.append(await ops.gateway.identity_verify("bearer"))
        observations.append(await ops.gateway.identity_verify("bearer"))
        return await next_handler(event)

    async def guarded(event, ops, next_handler):
        return await run_business_handler(handler, SimpleNamespace(_released=False), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.identity_resolve", guarded, {})
    middleware, seen = app()
    response = await request(middleware, headers={"Authorization": "Bearer " + SECRET})
    assert response.status_code == 200
    assert observations[0].code == "FORBIDDEN"
    assert isinstance(observations[1], VerifiedEvidence)
    assert observations[1].subject == "a2a:credential:bearer"
    assert observations[1] == observations[2]
    assert SECRET not in repr(observations)
    security.emit_audit_ua.assert_called_once()
    assert seen[0]["a2a.principal"].principal_id == observations[1].subject


async def test_none_is_anonymous_and_admission_runs(runtime):
    decisions = []

    async def admit(event, ops, next_handler):
        decisions.append(event.event_input)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    middleware, seen = app("none")
    assert (await request(middleware)).status_code == 200
    assert isinstance(seen[0]["a2a.principal"], AnonymousPrincipal)
    assert decisions[0].context.principal_id is None
    assert decisions[0].context.provenance == "anonymous"


@pytest.mark.parametrize("identity", [ResolvedPrincipal("plugin-service", tenant_id="tenant"), AnonymousPrincipal()])
async def test_plugin_direct_identity_does_not_run_native(runtime, identity):
    admissions = []

    async def resolve(event, ops, next_handler):
        return identity

    async def admit(event, ops, next_handler):
        admissions.append(event.event_input.context)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.identity_resolve", resolve, {})
    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    middleware, seen = app()
    assert (await request(middleware, headers={"Authorization": "bad"})).status_code == 200
    assert seen[0]["a2a.principal"] == identity
    assert admissions[0].principal_id == getattr(identity, "principal_id", None)
    security.emit_audit_evt.assert_not_called()
    security.emit_audit_ua.assert_not_called()


@pytest.mark.parametrize("boundary,code,status", [("identity_resolve", "UNAUTHORIZED", 401), ("identity_resolve", "FORBIDDEN", 403), ("admission_decide", "FORBIDDEN", 403)])
async def test_plugin_rejection_consumed(runtime, boundary, code, status):
    async def reject(event, ops, next_handler):
        return Rejected(code, "blocked")

    runtime.bus.register_event_handler("gateway." + boundary, reject, {})
    middleware, seen = app()
    response = await request(middleware, headers={"Authorization": "Bearer " + SECRET})
    assert response.status_code == status
    assert response.json() == {"error": "blocked"}
    assert not seen


@pytest.mark.parametrize("boundary", ["identity_resolve", "admission_decide"])
async def test_invalid_decision_results_are_rejected(runtime, boundary):
    async def invalid(event, ops, next_handler):
        return object()

    runtime.bus.register_event_handler("gateway." + boundary, invalid, {})
    middleware, seen = app()
    response = await request(middleware, headers={"Authorization": "Bearer " + SECRET})
    assert response.status_code == 403
    assert response.json()["error"]
    assert not seen


@pytest.mark.parametrize("changes,in_place", [
    ({"intent": "a2a.other"}, False),
    ({"attributes": {"role": "changed"}}, False),
    ({"attributes": {"role": "changed"}}, True),
])
async def test_native_admission_rejects_unsupported_input_changes(runtime, changes, in_place):
    results = []

    async def rewrite(event, ops, next_handler):
        value = event.event_input
        if in_place:
            value.attributes.update(changes["attributes"])
        else:
            value = replace(value, **changes)
        result = await next_handler(Event(event.event_type, value))
        results.append(result)
        return result

    runtime.bus.register_event_handler("gateway.admission_decide", rewrite, {})
    downstream = Mock(side_effect=AssertionError("downstream ran"))
    receive = Mock(side_effect=AssertionError("request body read"))
    messages = []

    async def send(message):
        messages.append(message)

    config = A2AChannelConfig(auth_type="bearer", credential_hash=security.hash_credential(SECRET))
    middleware = security.A2AAuthenticationMiddleware(downstream, config=config)
    await middleware({
        "type": "http", "method": "POST", "path": "/a2a",
        "headers": [(b"authorization", ("Bearer " + SECRET).encode("ascii"))],
    }, receive, send)
    assert isinstance(results[0], Rejected)
    assert results[0].code == "NOT_SUPPORTED"
    assert messages[0]["status"] == 403
    security.emit_audit_ua.assert_called_once()
    receive.assert_not_called()
    downstream.assert_not_called()


async def test_equal_admission_input_copy_preserves_native_authentication(runtime):
    async def admit(event, ops, next_handler):
        value = replace(event.event_input, attributes=dict(event.event_input.attributes))
        return await next_handler(Event(event.event_type, value))

    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    middleware, seen = app()
    response = await request(middleware, headers={"Authorization": "Bearer " + SECRET})
    assert response.status_code == 200
    assert seen[0]["a2a.principal"].principal_id == "a2a:credential:bearer"
    security.emit_audit_ua.assert_called_once()


async def test_current_provider_and_hint_drive_private_native(runtime):
    inputs = []

    async def resolve(event, ops, next_handler):
        inputs.append(event.event_input)
        value = replace(event.event_input, provider="api_key", hint={"credential_header": "X-Other"})
        return await next_handler(Event(event.event_type, value))

    async def admit(event, ops, next_handler):
        inputs.append(event.event_input)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.identity_resolve", resolve, {})
    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    middleware, seen = app()
    response = await request(middleware, headers={"X-Other": SECRET, "Cookie": "session=private-cookie"})
    assert response.status_code == 200
    assert seen[0]["a2a.principal"].principal_id == "a2a:credential:api_key"
    serialized = repr(inputs)
    assert SECRET not in serialized
    assert "private-cookie" not in serialized
    assert "headers" not in serialized
    assert "credential_hash" not in serialized
    assert "forged" not in repr(seen[0]["a2a.principal"])


@pytest.mark.parametrize("provider,hint", [
    ("api_key", {"credential_header": "X-Other", "uid": "forged"}),
    ("api_key", {"uid": "forged"}),
    ("bearer", {"credential_header": "X-Other"}),
    ("bearer", {"uid": "forged"}),
    ("none", {"credential_header": "X-Other"}),
    ("none", {"uid": "forged"}),
])
async def test_native_identity_rejects_unconsumed_hints(runtime, provider, hint):
    results = []

    async def resolve(event, ops, next_handler):
        value = replace(event.event_input, provider=provider, hint=hint)
        result = await next_handler(Event(event.event_type, value))
        results.append(result)
        return result

    admissions = []

    async def admit(event, ops, next_handler):
        admissions.append(event.event_input)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.identity_resolve", resolve, {})
    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    middleware, seen = app()
    response = await request(middleware, headers={
        "Authorization": "Bearer " + SECRET, "X-Other": SECRET,
    })
    assert isinstance(results[0], Rejected)
    assert results[0].code == "NOT_SUPPORTED"
    assert response.status_code == 403
    assert response.json() == {"error": results[0].message}
    assert SECRET not in response.text
    assert "forged" not in response.text
    assert not seen
    assert not admissions
    security.emit_audit_ua.assert_not_called()
    security.emit_audit_evt.assert_not_called()


@pytest.mark.parametrize("hint", [{}, {"credential_header": "X-Other"}])
async def test_api_key_supported_hints_preserve_authentication(runtime, hint):
    async def resolve(event, ops, next_handler):
        value = replace(event.event_input, hint=hint)
        return await next_handler(Event(event.event_type, value))

    runtime.bus.register_event_handler("gateway.identity_resolve", resolve, {})
    middleware, seen = app("api_key")
    header = hint.get("credential_header", "X-API-Key")
    assert (await request(middleware, headers={header: SECRET})).status_code == 200
    assert seen[0]["a2a.principal"].principal_id == "a2a:credential:api_key"
    security.emit_audit_ua.assert_called_once()
    assert (await request(middleware, headers={header: "wrong"})).status_code == 401
    security.emit_audit_evt.assert_called_once()


async def test_public_card_bypasses_identity_and_admission(runtime):
    async def reject(event, ops, next_handler):
        return Rejected("FORBIDDEN")

    runtime.bus.register_event_handler("gateway.identity_resolve", reject, {})
    runtime.bus.register_event_handler("gateway.admission_decide", reject, {})
    middleware, seen = app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=middleware), base_url="http://test") as client:
        assert (await client.get("/.well-known/agent-card.json")).status_code == 200
    assert "a2a.principal" not in seen[0]
    protected, _ = app(card_auth_required=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=protected), base_url="http://test") as client:
        assert (await client.get("/.well-known/agent-card.json")).status_code == 403


@pytest.mark.parametrize(
    "identity,boundary,status",
    [
        (None, None, 200),
        (ResolvedPrincipal("plugin-service", tenant_id="tenant", attributes={"role": "service"}), None, 200),
        (AnonymousPrincipal(attributes={"source": "plugin"}), None, 200),
        (ResolvedPrincipal("plugin-service"), "identity_resolve", 403),
        (ResolvedPrincipal("plugin-service"), "admission_decide", 403),
    ],
)
async def test_start_mounts_middleware_on_real_sdk_app(runtime, monkeypatch, identity, boundary, status):
    pytest.importorskip("a2a.types")
    import asyncio
    import uvicorn

    servers = []

    class Server:
        def __init__(self, config):
            self.config = config
            self.should_exit = False
            self.exit = asyncio.Event()
            servers.append(self)

        async def serve(self):
            await self.exit.wait()

    monkeypatch.setattr(uvicorn, "Server", Server)
    channel = A2AChannel(A2AChannelConfig(enabled=True, auth_type="bearer", credential_hash=security.hash_credential(SECRET)), None)
    await channel.start()
    admissions = []

    async def resolve(event, ops, next_handler):
        if boundary == "identity_resolve":
            return Rejected("FORBIDDEN", "identity blocked")
        return identity

    async def admit(event, ops, next_handler):
        admissions.append(event.event_input.context)
        if boundary == "admission_decide":
            return Rejected("FORBIDDEN", "admission blocked")
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.admission_decide", admit, {})
    try:
        actual_app = servers[0].config.app
        assert isinstance(actual_app, security.A2AAuthenticationMiddleware)
        assert isinstance(actual_app.app, FastAPI)
        assert (await request(actual_app)).status_code == 401
        assert not admissions
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=actual_app), base_url="http://test") as client:
            assert (await client.get(channel.config.card_path)).status_code == 200
            assert not admissions
            channel.config.card_auth_required = True
            headers = {"Authorization": "Bearer " + SECRET}
            if identity is not None:
                runtime.bus.register_event_handler("gateway.identity_resolve", resolve, {})
                headers = {"Authorization": "invalid"}
                monkeypatch.setattr(security, "hash_credential", Mock(side_effect=AssertionError("native identity ran")))
            response = await client.get(channel.config.card_path, headers=headers)
            assert response.status_code == status
            if status == 200:
                assert response.json()["name"] == channel.config.app_name
            else:
                assert response.json() == {"error": "identity blocked" if boundary == "identity_resolve" else "admission blocked"}
            if boundary == "identity_resolve":
                assert not admissions
            else:
                context = admissions[0]
                assert context.protocol == "a2a"
                assert context.principal_id == (getattr(identity, "principal_id", None) if identity is not None else "a2a:credential:bearer")
                assert context.tenant_id == getattr(identity, "tenant_id", None)
                if identity is not None:
                    assert context.attributes == identity.attributes
                    security.hash_credential.assert_not_called()
    finally:
        servers[0].exit.set()
        await channel.stop()


@pytest.mark.parametrize("boundary", ["identity_resolve", "admission_decide"])
async def test_rejection_does_not_read_body_or_run_downstream(runtime, boundary):
    async def reject(event, ops, next_handler):
        return Rejected("FORBIDDEN", "blocked")

    runtime.bus.register_event_handler("gateway." + boundary, reject, {})
    downstream = Mock(side_effect=AssertionError("downstream ran"))
    receive = Mock(side_effect=AssertionError("request body read"))
    messages = []

    async def send(message):
        messages.append(message)

    config = A2AChannelConfig(auth_type="none")
    middleware = security.A2AAuthenticationMiddleware(downstream, config=config)
    await middleware({"type": "http", "method": "POST", "path": "/a2a", "headers": []}, receive, send)
    assert messages[0]["status"] == 403
    receive.assert_not_called()
    downstream.assert_not_called()
