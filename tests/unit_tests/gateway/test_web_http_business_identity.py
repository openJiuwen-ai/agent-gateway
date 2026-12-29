# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP identity and admission execute before session envelope shaping."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_http_dispatch as dispatch
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import UserPlaneVerdict
from agent_gateway.extensions.auth.identity import IdentityContract
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import (
    AnonymousPrincipal,
    Rejected,
    ResolvedPrincipal,
    VerifiedEvidence,
)
from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler
from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler


@pytest.fixture
def entry(monkeypatch):
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    forward = AsyncMock()

    async def intercept(**kwargs):
        return False, kwargs["params"], None

    monkeypatch.setattr(dispatch, "invoke_web_request", forward)
    monkeypatch.setattr(dispatch, "_intercept_http_dispatch", intercept)
    monkeypatch.setattr(dispatch, "is_enterprise", lambda: False)
    monkeypatch.setattr(dispatch, "user_plane_gates_method", lambda method: True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    return channel, forward


async def install(monkeypatch, handlers):
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    for name, handler in handlers.items():
        bus.register_event_handler(name, handler, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


async def test_identity_verify_uses_current_private_material_and_reuses_native(monkeypatch, entry):
    import inspect as _inspect
    from agent_gateway.extensions_v2.handler_ops import gateway_ops as _gateway_ops
    if "async def identity_verify(" not in _inspect.getsource(_gateway_ops):
        pytest.skip("requires wave 4 gateway ops")
    channel, forward = entry
    gate = AsyncMock(return_value=UserPlaneVerdict(
        allowed=True, identity=IdentityContract(user_id="verified-user", identity_source="verified"),
    ))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    evidence = []

    async def handler(event, ops, next_handler):
        evidence.append(await ops.gateway.identity_verify("other-provider"))
        evidence.append(await ops.gateway.identity_verify("web-http", "foreign-ref"))
        evidence.append(await ops.gateway.identity_verify("web-http"))
        evidence.append(await ops.gateway.identity_verify("web-http"))
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.identity_resolve", wrapped, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    outbound, _, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={},
        headers={"Authorization": "Bearer private-token"},
    )
    assert evidence[0].code == "NOT_SUPPORTED"
    assert evidence[1].code == "FORBIDDEN"
    assert isinstance(evidence[2], VerifiedEvidence)
    assert evidence[2].subject == "verified-user"
    assert evidence[2] == evidence[3]
    assert "private-token" not in repr(evidence)
    gate.assert_awaited_once()
    assert forward.call_args.kwargs["user_message"].user_id == "verified-user"
    await channel.unregister_request_outbound(outbound)


async def test_identity_takeover_drives_scope_and_agent_before_bind(monkeypatch, entry):
    channel, forward = entry
    gate = AsyncMock(side_effect=AssertionError("native identity must not run"))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    order = []

    async def identity(event, ops, next_handler):
        order.append("identity")
        assert "secret" not in repr(event.event_input)
        return ResolvedPrincipal("new-user", tenant_id="new-tenant", attributes={
            "scope": {"user_id": "new-user", "group_id": "new-group", "bot_id": "new-bot"},
            "agent_identity": {"runtime_template_id": "new-agent"},
        })

    async def admission(event, ops, next_handler):
        order.append("admission")
        assert event.event_input.context.principal_id == "new-user"
        assert event.event_input.context.tenant_id == "new-tenant"
        assert "secret" not in repr(event.event_input)
        return await next_handler(event)

    async def binding(event, ops, next_handler):
        order.append("bind")
        assert event.event_input.context.principal_id == "new-user"
        assert "secret" not in repr(event.event_input)
        return await next_handler(event)

    await install(monkeypatch, {"gateway.identity_resolve": identity,
                               "gateway.admission_decide": admission,
                               "gateway.session_bind_decide": binding})
    outbound, _, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={"api_key": "secret-body"},
        headers={"Authorization": "Bearer secret-token", "Cookie": "auth_session=secret-cookie",
                 "X-User-Id": "old", "X-Group-Id": "old-group", "X-Agent-Identity-Id": "old-agent"},
        user_plane_identity=IdentityContract(user_id="prevalidated-old"),
    )
    gate.assert_not_awaited()
    assert order == ["identity", "admission", "bind"]
    message = forward.call_args.kwargs["user_message"]
    assert message.user_id == message.metadata["user_id"] == "new-user"
    assert message.metadata["routing"] == {"group_id": "new-group", "bot_id": "new-bot"}
    assert message.metadata["query"]["group_id"] == ["new-group"]
    assert message.metadata["agent_identity"] == {"runtime_template_id": "new-agent"}
    await channel.unregister_request_outbound(outbound)


async def test_anonymous_takeover_does_not_reuse_prevalidated_identity(monkeypatch, entry):
    channel, forward = entry
    gate = AsyncMock(side_effect=AssertionError("native identity must not run"))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)

    async def identity(event, ops, next_handler):
        return AnonymousPrincipal()

    await install(monkeypatch, {"gateway.identity_resolve": identity})
    outbound, _, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={}, headers={"X-User-Id": "old"},
        user_plane_identity=IdentityContract(user_id="old", scope={"group_id": "old"}),
    )
    message = forward.call_args.kwargs["user_message"]
    assert not message.user_id
    assert "user_id" not in message.metadata
    assert not message.metadata.get("routing")
    assert not message.metadata["query"]
    assert "agent_identity" not in message.metadata
    gate.assert_not_awaited()
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize("boundary", ["gateway.identity_resolve", "gateway.admission_decide"])
@pytest.mark.parametrize("use_sse", [False, True])
async def test_rejected_never_binds_or_forwards(monkeypatch, entry, boundary, use_sse):
    channel, forward = entry
    bind = Mock(side_effect=AssertionError("must reject before bind"))
    monkeypatch.setattr(dispatch, "bind_http_session", bind)
    monkeypatch.setattr(dispatch, "decide_user_plane_http", AsyncMock(return_value=None))

    async def deny(event, ops, next_handler):
        return Rejected("FORBIDDEN", "business denied")

    await install(monkeypatch, {boundary: deny})
    outbound, rid, sid = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={"session_id": "requested"}, use_sse=use_sse,
    )
    frame = await outbound._frames.get()
    assert (frame["id"], frame["code"], frame["error"]) == (rid, "FORBIDDEN", "business denied")
    assert sid == "requested"
    assert outbound.closed is use_sse
    bind.assert_not_called()
    forward.assert_not_awaited()
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize("verdict", [
    UserPlaneVerdict(allowed=False, status=401, code="UNAUTHORIZED", message="not authenticated"),
    UserPlaneVerdict(allowed=False, status=403, code="INSTANCE_NOT_ADMITTED", message="not admitted"),
    UserPlaneVerdict.unavailable(),
])
@pytest.mark.parametrize("use_sse", [False, True])
async def test_native_verdict_preserves_error_frame_before_bind(monkeypatch, entry, verdict, use_sse):
    channel, forward = entry
    gate = AsyncMock(return_value=verdict)
    bind = Mock(side_effect=AssertionError("must reject before bind"))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    monkeypatch.setattr(dispatch, "bind_http_session", bind)
    outbound, rid, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={}, request_id="request", use_sse=use_sse,
    )
    assert await outbound._frames.get() == verdict.frame(rid)
    assert outbound.closed is use_sse
    gate.assert_awaited_once()
    bind.assert_not_called()
    forward.assert_not_awaited()
    await channel.unregister_request_outbound(outbound)


async def test_native_gate_runs_once_and_identity_replacement_is_authoritative(monkeypatch, entry):
    channel, forward = entry
    gate = AsyncMock(return_value=UserPlaneVerdict(allowed=True, identity=IdentityContract(
        user_id="native", scope={"group_id": "native-group"},
        extensions={"trusted": True, "agent_identity": {}, "credentials": "secret"},
    )))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)

    async def identity(event, ops, next_handler):
        result = await next_handler(event)
        assert await next_handler(event) is result
        assert "secret" not in repr(result)
        return replace(result, principal_id="replaced", attributes={
            "scope": {"group_id": "replaced-group"},
        })

    await install(monkeypatch, {"gateway.identity_resolve": identity})
    outbound, _, _ = await dispatch.dispatch_http_request(channel, method="chat.send", params={})
    gate.assert_awaited_once()
    message = forward.call_args.kwargs["user_message"]
    assert message.user_id == "replaced"
    assert message.metadata["routing"] == {"group_id": "replaced-group"}
    assert message.metadata["query"]["group_id"] == ["replaced-group"]
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize("client_host, expected_user", [("localhost", "header-user"), ("remote.example", None)])
async def test_native_trusted_header_and_anonymous_paths(monkeypatch, entry, client_host, expected_user):
    channel, forward = entry
    monkeypatch.delenv("GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS", raising=False)
    gate = AsyncMock(return_value=None)
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    outbound, _, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={}, client_host=client_host,
        headers={"X-User-Id": "header-user", "X-Group-Id": "header-group"},
    )
    message = forward.call_args.kwargs["user_message"]
    assert (message.user_id or None) == expected_user
    assert message.metadata["query"] == (
        {"user_id": ["header-user"], "group_id": ["header-group"]} if expected_user else {}
    )
    gate.assert_awaited_once()
    await channel.unregister_request_outbound(outbound)


@pytest.mark.parametrize("boundary, changes, in_place", [
    ("gateway.identity_resolve", {"provider": "other-provider"}, False),
    ("gateway.identity_resolve", {"hint": {"user_id": "changed"}}, False),
    ("gateway.identity_resolve", {"hint": {"user_id": "changed"}}, True),
    ("gateway.admission_decide", {"intent": "session.delete"}, False),
    ("gateway.admission_decide", {"attributes": {"role": "changed"}}, False),
    ("gateway.admission_decide", {"attributes": {"role": "changed"}}, True),
])
@pytest.mark.parametrize("use_sse", [False, True])
async def test_native_rejects_unsupported_input_changes(
    monkeypatch, entry, boundary, changes, in_place, use_sse,
):
    channel, forward = entry
    gate = AsyncMock(return_value=UserPlaneVerdict(
        allowed=True, identity=IdentityContract(user_id="native"),
    ))
    bind = Mock(side_effect=AssertionError("must reject before bind"))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    monkeypatch.setattr(dispatch, "bind_http_session", bind)
    results = []

    async def rewrite(event, ops, next_handler):
        value = event.event_input
        if in_place:
            for key, items in changes.items():
                getattr(value, key).update(items)
        else:
            value = replace(value, **changes)
        result = await next_handler(Event(event.event_type, value))
        results.append(result)
        return result

    await install(monkeypatch, {boundary: rewrite})
    outbound, rid, sid = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={"session_id": "requested"}, use_sse=use_sse,
    )
    assert isinstance(results[0], Rejected)
    assert results[0].code == "NOT_SUPPORTED"
    frame = await outbound._frames.get()
    assert (frame["id"], frame["code"]) == (rid, "FORBIDDEN" if in_place else "NOT_SUPPORTED")
    assert sid == "requested"
    assert outbound.closed is use_sse
    if boundary == "gateway.identity_resolve":
        gate.assert_not_awaited()
    else:
        gate.assert_awaited_once()
    bind.assert_not_called()
    forward.assert_not_awaited()
    await channel.unregister_request_outbound(outbound)


async def test_equal_input_copies_preserve_native_authentication(monkeypatch, entry):
    channel, forward = entry
    gate = AsyncMock(return_value=UserPlaneVerdict(
        allowed=True, identity=IdentityContract(user_id="native"),
    ))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)

    async def identity(event, ops, next_handler):
        value = replace(event.event_input, hint=dict(event.event_input.hint))
        return await next_handler(Event(event.event_type, value))

    async def admission(event, ops, next_handler):
        value = replace(event.event_input, attributes=dict(event.event_input.attributes))
        return await next_handler(Event(event.event_type, value))

    await install(monkeypatch, {
        "gateway.identity_resolve": identity, "gateway.admission_decide": admission,
    })
    outbound, _, _ = await dispatch.dispatch_http_request(channel, method="chat.send", params={})
    gate.assert_awaited_once()
    assert forward.call_args.kwargs["user_message"].user_id == "native"
    await channel.unregister_request_outbound(outbound)


async def test_prevalidated_identity_skips_native_validation(monkeypatch, entry):
    channel, forward = entry
    gate = AsyncMock(side_effect=AssertionError("must not validate twice"))
    monkeypatch.setattr(dispatch, "decide_user_plane_http", gate)
    outbound, _, _ = await dispatch.dispatch_http_request(
        channel, method="chat.send", params={},
        user_plane_identity=IdentityContract(
            user_id="validated", scope={"group_id": "validated-group"},
            extensions={"agent_identity": {"runtime_template_id": "validated-agent"}},
        ),
    )
    message = forward.call_args.kwargs["user_message"]
    assert message.user_id == "validated"
    assert message.metadata["agent_identity"] == {"runtime_template_id": "validated-agent"}
    gate.assert_not_awaited()
    await channel.unregister_request_outbound(outbound)
