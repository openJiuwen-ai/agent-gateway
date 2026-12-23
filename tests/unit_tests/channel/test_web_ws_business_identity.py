# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WS business identity and admission run before connection registration."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.web import web_channel_app as app
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import AnonymousPrincipal, Rejected, ResolvedPrincipal
from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler
from tests.unit_tests.channel.test_web_handshake_user_plane import _channel, _websocket, _hook_result


@pytest.fixture
def entry(monkeypatch):
    channel = _channel()
    channel.authenticate_handshake = AsyncMock(return_value=_hook_result("native-user"))
    monkeypatch.setattr(app, "_gateway_handshake_decision", AsyncMock(return_value=None))
    monkeypatch.setattr(app, "_reject_disallowed_origin", AsyncMock(return_value=False))
    monkeypatch.setattr(app, "user_plane_enabled", lambda: False)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    return channel, _websocket(query="user_id=old&bot_id=bot")


async def install(monkeypatch, handlers):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    for name, handler in handlers.items():
        def wrap(callback):
            async def guarded(event, ops, next_handler):
                return await run_business_handler(callback, SimpleNamespace(_released=False), event, ops, next_handler)
            return guarded
        bus.register_event_handler(name, wrap(handler), {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


async def test_identity_verification_service_reuses_handshake_and_returns_public_evidence(monkeypatch, entry):
    import inspect as _inspect
    from agent_gateway.extensions_v2.handler_ops import gateway_ops as _gateway_ops
    if "async def identity_verify(" not in _inspect.getsource(_gateway_ops):
        pytest.skip("requires wave 4 gateway ops")
    from agent_gateway.extensions_v2.business_models import VerifiedEvidence
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    channel, ws = entry
    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    observations = []

    async def identity(event, ops, next_handler):
        provider = event.event_input.provider
        observations.append(await ops.gateway.identity_verify(provider, "foreign"))
        observations.append(await ops.gateway.identity_verify(provider))
        observations.append(await ops.gateway.identity_verify(provider))
        return await next_handler(event)

    async def guarded(event, ops, next_handler):
        return await run_business_handler(identity, SimpleNamespace(_released=False), event, ops, next_handler)

    bus.register_event_handler("gateway.identity_resolve", guarded, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    await app._serve_channel_websocket(channel, ws)
    assert observations[0].code == "FORBIDDEN"
    assert isinstance(observations[1], VerifiedEvidence)
    assert observations[1].subject == "native-user"
    assert observations[1] == observations[2]
    channel.authenticate_handshake.assert_awaited_once()
    assert channel.handle_connection.await_args.args[0].verified_user_id == "native-user"


@pytest.mark.parametrize("outcome", ["authenticated", "anonymous", "unauthorized"])
async def test_concurrent_identity_verify_and_resolve_run_native_auth_once(monkeypatch, entry, outcome):
    from agent_gateway.extensions_v2.business_models import VerifiedEvidence
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    channel, ws = entry
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_auth(**kwargs):
        started.set()
        await release.wait()
        if outcome == "authenticated":
            return _hook_result("native-user")
        if outcome == "unauthorized":
            return SimpleNamespace(success=False, user_id="", extensions={})
        return None

    channel.authenticate_handshake = AsyncMock(side_effect=slow_auth)
    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    observations = []

    async def identity(event, ops, next_handler):
        provider = event.event_input.provider
        verify_task = asyncio.ensure_future(ops.gateway.identity_verify(provider))

        async def release_when_waiting():
            await started.wait()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            release.set()
            return await verify_task

        watcher = asyncio.ensure_future(release_when_waiting())
        resolved = await next_handler(event)
        verified = await watcher
        observations.extend([verified, resolved])
        return resolved

    async def guarded(event, ops, next_handler):
        return await run_business_handler(identity, SimpleNamespace(_released=False), event, ops, next_handler)

    bus.register_event_handler("gateway.identity_resolve", guarded, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    await app._serve_channel_websocket(channel, ws)
    channel.authenticate_handshake.assert_awaited_once()
    if outcome == "authenticated":
        assert isinstance(observations[0], VerifiedEvidence)
        assert observations[0].subject == "native-user"
        assert observations[1] == ResolvedPrincipal("native-user", provenance="native")
    elif outcome == "anonymous":
        assert observations[0] == Rejected("UNAUTHENTICATED", "current request has no verified identity")
        assert observations[1] == AnonymousPrincipal()
    else:
        assert observations[0] == observations[1] == Rejected("UNAUTHORIZED", "Unauthorized")


async def test_next_native_once_and_admission_before_accept(monkeypatch, entry):
    channel, ws = entry
    order = []

    async def identity(event, ops, next_handler):
        order.append("identity")
        assert "Bearer" not in repr(event.event_input)
        return await next_handler(event)

    async def admission(event, ops, next_handler):
        order.append("admission")
        assert event.event_input.context.principal_id == "native-user"
        assert event.event_input.intent == "connection"
        ws.accept.assert_not_awaited()
        channel.handle_connection.assert_not_awaited()
        return await next_handler(event)

    await install(monkeypatch, {"gateway.identity_resolve": identity, "gateway.admission_decide": admission})
    await app._serve_channel_websocket(channel, ws)
    assert order == ["identity", "admission"]
    channel.authenticate_handshake.assert_awaited_once()
    adapter = channel.handle_connection.await_args.args[0]
    assert adapter.authenticated_user_id == adapter.verified_user_id == "native-user"


@pytest.mark.parametrize("anonymous", [False, True])
async def test_takeover_replaces_subject_without_native_auth(monkeypatch, entry, anonymous):
    channel, ws = entry
    monkeypatch.setattr(app, "user_plane_enabled", lambda: True)
    plane = AsyncMock(side_effect=AssertionError("must not authenticate again"))
    monkeypatch.setattr(app, "_decide_user_plane_handshake", plane)

    async def identity(event, ops, next_handler):
        return AnonymousPrincipal() if anonymous else ResolvedPrincipal("replacement")

    async def admission(event, ops, next_handler):
        assert event.event_input.context.principal_id == (None if anonymous else "replacement")
        return await next_handler(event)

    await install(monkeypatch, {"gateway.identity_resolve": identity, "gateway.admission_decide": admission})
    await app._serve_channel_websocket(channel, ws)
    adapter = channel.handle_connection.await_args.args[0]
    assert adapter.authenticated_user_id == (None if anonymous else "replacement")
    assert adapter.verified_user_id is None
    assert adapter.business_principal == (AnonymousPrincipal() if anonymous else ResolvedPrincipal("replacement"))
    assert adapter.user_plane_identity is None
    channel.authenticate_handshake.assert_not_awaited()
    plane.assert_not_awaited()


@pytest.mark.parametrize("boundary", ["gateway.identity_resolve", "gateway.admission_decide"])
@pytest.mark.parametrize("failure", ["reject", "exception", "invalid"])
async def test_failure_denies_before_connection(monkeypatch, entry, boundary, failure):
    channel, ws = entry

    async def deny(event, ops, next_handler):
        if failure == "exception":
            raise RuntimeError("failed")
        return Rejected("FORBIDDEN") if failure == "reject" else object()

    await install(monkeypatch, {boundary: deny})
    await app._serve_channel_websocket(channel, ws)
    ws.send_denial_response.assert_awaited_once()
    ws.accept.assert_not_awaited()
    channel.handle_connection.assert_not_awaited()


async def test_user_plane_runs_inside_identity_and_admission_observes_it(monkeypatch, entry):
    channel, ws = entry
    channel.authenticate_handshake.return_value = None
    plane_identity = SimpleNamespace(user_id="plane-user")
    plane = AsyncMock(return_value=(None, plane_identity))
    monkeypatch.setattr(app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(app, "_decide_user_plane_handshake", plane)

    async def admission(event, ops, next_handler):
        assert event.event_input.context.principal_id == "plane-user"
        plane.assert_awaited_once()
        return await next_handler(event)

    await install(monkeypatch, {"gateway.admission_decide": admission})
    await app._serve_channel_websocket(channel, ws)
    plane.assert_awaited_once()
    assert channel.handle_connection.await_args.args[0].user_plane_identity is plane_identity
    assert channel.handle_connection.await_args.args[0].authenticated_user_id == "plane-user"


async def test_copy_of_native_identity_keeps_verification(monkeypatch, entry):
    from dataclasses import replace

    channel, ws = entry

    async def identity(event, ops, next_handler):
        return replace(await next_handler(event))

    await install(monkeypatch, {"gateway.identity_resolve": identity})
    await app._serve_channel_websocket(channel, ws)
    adapter = channel.handle_connection.await_args.args[0]
    assert adapter.verified_user_id == "native-user"
    assert adapter.business_principal.provenance == "native"


async def test_rewrite_after_user_plane_does_not_reuse_old_binding(monkeypatch, entry):
    channel, ws = entry
    channel.authenticate_handshake.return_value = None
    monkeypatch.setattr(app, "user_plane_enabled", lambda: True)
    plane = AsyncMock(return_value=(None, SimpleNamespace(user_id="old-plane")))
    monkeypatch.setattr(app, "_decide_user_plane_handshake", plane)

    async def identity(event, ops, next_handler):
        assert (await next_handler(event)).principal_id == "old-plane"
        return ResolvedPrincipal("new-user")

    await install(monkeypatch, {"gateway.identity_resolve": identity})
    await app._serve_channel_websocket(channel, ws)
    adapter = channel.handle_connection.await_args.args[0]
    assert adapter.authenticated_user_id == "new-user"
    assert adapter.verified_user_id is None
    assert adapter.user_plane_identity is None
    assert adapter.business_principal.provenance == "extension"
    plane.assert_awaited_once()


@pytest.mark.parametrize("subject", ["replacement", None])
async def test_real_connection_registration_consumes_business_identity(monkeypatch, entry, subject):
    from agent_gateway.channel_manager.web.web_connect import WebChannel

    channel, ws = entry
    channel.handle_connection = WebChannel.handle_connection.__get__(channel, WebChannel)
    registered = []

    class Registered(Exception):
        pass

    async def register(adapter, key):
        registered.append((adapter, key))
        raise Registered()

    channel.register_ws = register

    async def identity(event, ops, next_handler):
        return ResolvedPrincipal(subject) if subject else AnonymousPrincipal()

    await install(monkeypatch, {"gateway.identity_resolve": identity})
    await app._serve_channel_websocket(channel, ws)
    adapter, key = registered[0]
    assert WebChannel.connection_user_id(adapter) == subject
    assert key.user_id == (subject or str(adapter.remote_address))
    assert adapter.connection_identity.user_id == subject
    assert adapter.connection_identity.identity_source == ("extension" if subject else None)
    assert adapter.connection_identity.auth_method == ""
    assert adapter.business_principal == (ResolvedPrincipal(subject) if subject else AnonymousPrincipal())
    assert adapter.verified_user_id is None


@pytest.mark.parametrize("unverified", [False, True])
async def test_native_anonymous_or_unverified_keeps_original_verification(monkeypatch, entry, unverified):
    channel, ws = entry
    channel.authenticate_handshake.return_value = (
        SimpleNamespace(success=True, user_id="declared", extensions={}) if unverified else None
    )
    await app._serve_channel_websocket(channel, ws)
    adapter = channel.handle_connection.await_args.args[0]
    assert adapter.authenticated_user_id == ("declared" if unverified else None)
    assert adapter.verified_user_id is None
    ws.accept.assert_awaited_once()
