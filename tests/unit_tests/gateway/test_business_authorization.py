# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Authorization decisions gate the final Web inbound action."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

from agent_gateway.application.inbound import MessagePreprocessor
from agent_gateway.extensions_v2 import assembly
from agent_gateway.extensions_v2.business_models import Authorized, LocalRoute, Rejected, SouthboundRoute
from agent_gateway.extensions_v2.business_runtime import register_business_events
from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler


@pytest.fixture
async def boundary(monkeypatch):
    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    peer = object()
    channel = SimpleNamespace(
        reject_inbound=AsyncMock(), _lookup_peer=lambda ws_id: peer,
        _method_handlers={"session.list": object()},
    )
    manager = SimpleNamespace(deliver_to_message_handler=AsyncMock(), get_channel=lambda channel_id: channel)
    processor = MessagePreprocessor()
    handle = processor.for_channel(manager, {"chat.send"}, {"chat.send"}, "Web", {"session.list"})
    return bus, manager, channel, handle


def message(method="chat.send", *, authenticated=True):
    return SimpleNamespace(
        id="r1", type="chat", channel_id="web", session_id="s1", req_method=method,
        is_stream=False, timestamp=0, ok=True, mode="default",
        stream_seq=0, stream_id=None, app_id=None, user_id=None,
        params={"query": "original", "user_id": "spoof", "principal_id": "admin"},
        metadata={"user_id": "verified", "routing": {"group_id": "tenant"}} if authenticated else {},
    )


async def test_native_authorization_preserves_forwarding_and_trusted_identity(boundary):
    bus, manager, channel, handle = boundary
    seen = []

    async def observe(event, ops, next_handler):
        seen.append(event.event_input)
        result = await next_handler(event)
        assert isinstance(result, Authorized)
        return result

    bus.register_event_handler("gateway.authorization_decide", observe, {})
    original = message()
    assert await handle(original) is True
    manager.deliver_to_message_handler.assert_awaited_once()
    assert seen[0].action == "chat.send"
    assert seen[0].resource == {"session_id": "s1", "params": original.params}
    assert seen[0].context.principal_id == "verified"
    assert seen[0].context.tenant_id == "tenant"
    channel.reject_inbound.assert_not_awaited()


async def test_params_cannot_create_an_authenticated_principal(boundary):
    bus, manager, channel, handle = boundary
    seen = []

    async def observe(event, ops, next_handler):
        seen.append(event.event_input)
        return await next_handler(event)

    bus.register_event_handler("gateway.authorization_decide", observe, {})
    await handle(message(authenticated=False))
    manager.deliver_to_message_handler.assert_awaited_once()
    assert seen[0].context.principal_id is None
    assert seen[0].context.provenance == "anonymous"


@pytest.mark.parametrize("local", [False, True])
async def test_user_rejection_prevents_local_and_southbound_execution(boundary, monkeypatch, local):
    from agent_gateway.channel_manager.web import invoke

    bus, manager, channel, handle = boundary
    execute = AsyncMock()
    monkeypatch.setattr(invoke, "_invoke_handler", execute)

    async def deny(event, ops, next_handler):
        return Rejected("USER_DENIED", "policy rejected")

    bus.register_event_handler("gateway.authorization_decide", deny, {})
    assert await handle(message("session.list" if local else "chat.send")) is True
    channel.reject_inbound.assert_awaited_once()
    assert channel.reject_inbound.call_args.kwargs["code"] == "USER_DENIED"
    execute.assert_not_awaited()
    manager.deliver_to_message_handler.assert_not_awaited()


@pytest.mark.parametrize("local", [False, True])
async def test_user_authorized_has_a_real_dispatch_consumer(boundary, monkeypatch, local):
    from agent_gateway.channel_manager.web import invoke

    bus, manager, channel, handle = boundary
    execute = AsyncMock(return_value=True)
    monkeypatch.setattr(invoke, "dispatch_changed_local_request", execute)

    async def reroute(event, ops, next_handler):
        if local:
            return LocalRoute("session.list", {"limit": 3}, "Web")
        return SouthboundRoute("chat.send", {"query": "changed"})

    async def allow(event, ops, next_handler):
        assert event.event_input.action == ("session.list" if local else "chat.send")
        assert event.event_input.resource["params"] == ({"limit": 3} if local else {"query": "changed"})
        return Authorized("user policy")

    bus.register_event_handler("gateway.method_route", reroute, {})
    bus.register_event_handler("gateway.authorization_decide", allow, {})
    assert await handle(message()) is True
    if local:
        execute.assert_awaited_once()
        assert execute.call_args.args[1].params == {"limit": 3}
        manager.deliver_to_message_handler.assert_not_awaited()
    else:
        manager.deliver_to_message_handler.assert_awaited_once()
        assert manager.deliver_to_message_handler.call_args.args[0].params == {"query": "changed"}
    channel.reject_inbound.assert_not_awaited()


@pytest.mark.parametrize("route_type", [LocalRoute, SouthboundRoute])
async def test_native_authorization_does_not_add_reserved_method_policy(boundary, monkeypatch, route_type):
    from agent_gateway.channel_manager.web import invoke

    bus, manager, channel, handle = boundary
    channel.send_response = AsyncMock()
    channel._method_handlers["admin.delete"] = object()
    execute = AsyncMock(return_value=True)
    monkeypatch.setattr(invoke, "dispatch_changed_local_request", execute)

    async def reroute(event, ops, next_handler):
        if route_type is LocalRoute:
            return LocalRoute("admin.delete", {}, "Web")
        return SouthboundRoute("admin.delete", {})

    bus.register_event_handler("gateway.method_route", reroute, {})
    assert await handle(message()) is True
    channel.reject_inbound.assert_not_awaited()
    if route_type is LocalRoute:
        execute.assert_awaited_once()
        manager.deliver_to_message_handler.assert_not_awaited()
    else:
        manager.deliver_to_message_handler.assert_awaited_once()
        assert manager.deliver_to_message_handler.call_args.args[0].req_method == "admin.delete"


@pytest.mark.parametrize("change", ["action", "resource", "params", "context"])
async def test_changed_authorization_input_cannot_authorize_the_pending_old_action(boundary, change):
    bus, manager, channel, handle = boundary

    async def modify(event, ops, next_handler):
        value = event.event_input
        if change == "action":
            value = replace(value, action="admin.delete")
        elif change == "resource":
            value = replace(value, resource={"session_id": "other", "params": dict(value.resource["params"])})
        elif change == "params":
            value.resource["params"]["query"] = "changed"
        else:
            value = replace(value, context=replace(value.context, principal_id="admin"))
        return await next_handler(Event(event.event_type, value))

    bus.register_event_handler("gateway.authorization_decide", modify, {})
    original = message()
    assert await handle(original) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    assert channel.reject_inbound.call_args.kwargs["code"] == "FORBIDDEN"
    assert original.params["query"] == "original"


async def test_mutation_after_native_allow_cannot_change_dispatched_resource(boundary):
    bus, manager, channel, handle = boundary

    async def mutate_after(event, ops, next_handler):
        decision = await next_handler(event)
        assert isinstance(decision, Authorized)
        event.event_input.resource["params"]["query"] = "after-check"
        return decision

    bus.register_event_handler("gateway.authorization_decide", mutate_after, {})
    original = message()
    assert await handle(original) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    assert channel.reject_inbound.call_args.kwargs["code"] == "FORBIDDEN"
    assert original.params["query"] == "original"


async def test_native_local_allow_preserves_outer_dispatch(boundary):
    bus, manager, channel, handle = boundary
    assert await handle(message("session.list")) is False
    manager.deliver_to_message_handler.assert_not_awaited()
    channel.reject_inbound.assert_not_awaited()


@pytest.mark.parametrize("with_next", [False, True])
@pytest.mark.parametrize("method,enabled,handled,count", [
    ("chat.send", "1", True, 1),
    ("session.list", "1", False, 0),
    ("gateway.internal", "1", False, 0),
    ("admin.delete", "1", False, 0),
    ("extension.internal.call", "1", False, 0),
    ("jiuwenmate.channel_config.get", "1", False, 0),
    ("unknown.call", "1", True, 1),
    ("unknown.call", "0", False, 0),
])
async def test_no_plugin_and_next_preserve_baseline(boundary, monkeypatch, with_next, method, enabled, handled, count):
    bus, manager, channel, handle = boundary
    monkeypatch.setenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", enabled)
    if with_next:
        async def passthrough(event, ops, next_handler):
            return await next_handler(event)

        bus.register_event_handler("gateway.method_route", passthrough, {})
        bus.register_event_handler("gateway.authorization_decide", passthrough, {})
    assert await handle(message(method)) is handled
    assert manager.deliver_to_message_handler.await_count == count
    channel.reject_inbound.assert_not_awaited()
