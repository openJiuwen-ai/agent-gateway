"""Method routing consumes business decisions before dispatching inbound messages."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.application.inbound import MessagePreprocessor
from agent_gateway.extensions_v2 import business_runtime
from agent_gateway.extensions_v2.business_models import DirectValue, LocalRoute, Rejected, SouthboundRoute


@pytest.fixture
def setup_route(monkeypatch):
    monkeypatch.delenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", raising=False)
    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        return await native(value)
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    manager = SimpleNamespace(deliver_to_message_handler=AsyncMock())
    processor = MessagePreprocessor()
    handle = processor.for_channel(manager, {"chat.send", "session.create"}, {"chat.send"}, "Web", {"session.list"})
    return manager, handle


def message(method="chat.send"):
    return SimpleNamespace(id="r1", type="chat", channel_id="web", session_id="s1", req_method=method,
                           params={"content": "old", "uid": "spoof"}, is_stream=False,
                           timestamp=0, ok=True, mode="default", stream_seq=0, stream_id=None,
                           app_id=None, user_id=None,
                           metadata={"user_id": "verified", "ws_id": "ws1", "routing": {"group_id": "tenant"}})


@pytest.mark.asyncio
async def test_method_route_binds_independent_authorization_service(monkeypatch):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.business_models import Authorized
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    seen = []

    async def handler(event, ops, next_handler):
        for _ in range(2):
            result = await ops.gateway.authorization_check()
            assert isinstance(result, Authorized)
            seen.append(result)
        denied = await ops.gateway.authorize("other.call", {})
        assert denied.code == "FORBIDDEN"
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.method_route", wrapped, {})
    from agent_gateway.extensions_v2 import assembly
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    manager = SimpleNamespace(deliver_to_message_handler=AsyncMock())
    processor = MessagePreprocessor()
    handle = processor.for_channel(manager, {"chat.send"}, {"chat.send"}, "Web", set())
    assert await handle(message()) is True
    assert len(seen) == 2
    manager.deliver_to_message_handler.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,handled,count", [("chat.send", True, 1), ("session.create", False, 1),
                                                  ("new.method", True, 1), ("session.list", False, 0)])
async def test_native_preserves_default_routes(setup_route, method, handled, count):
    manager, handle = setup_route
    msg = message(method)
    assert await handle(msg) is handled
    assert manager.deliver_to_message_handler.await_count == count
    if count:
        sent = manager.deliver_to_message_handler.call_args.args[0]
        assert sent is not msg
        assert sent.req_method == method
        # The post-classification pipeline adds normalization fields; routing
        # itself must keep every original parameter intact.
        expected = {**msg.params, "query": "old"}
        if method == "session.create":
            expected.update({
                "project_id": "default", "project_dir": "", "work_mode": "work",
                "_work_mode_explicit": False,
            })
        assert sent.params == expected


@pytest.mark.asyncio
async def test_native_reclassifies_current_input(setup_route, monkeypatch):
    from agent_gateway.channel_manager.web import invoke as web_invoke

    manager, handle = setup_route
    handler = object()
    channel = SimpleNamespace(_lookup_peer=lambda ws_id: object(), _method_handlers={"session.list": handler})
    manager.get_channel = lambda channel_id: channel
    local_handler = AsyncMock()
    monkeypatch.setattr(web_invoke, "_invoke_handler", local_handler)

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        assert value.context.principal_id == "verified"
        assert value.context.tenant_id == "tenant"
        result = await native(replace(value, method="session.list", params={"new": True}))
        assert isinstance(result, LocalRoute)
        assert result.params == {"new": True}
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    local_handler.assert_awaited_once()
    assert local_handler.call_args.kwargs["method"] == "session.list"
    assert local_handler.call_args.kwargs["params"] == {"new": True}
    assert local_handler.call_args.kwargs["handler"] is handler


@pytest.mark.asyncio
async def test_changed_method_params_reach_southbound(setup_route, monkeypatch):
    manager, handle = setup_route
    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        return SouthboundRoute("replacement.call", {"query": "changed"})
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = message()
    assert await handle(original) is True
    sent = manager.deliver_to_message_handler.call_args.args[0]
    assert sent.req_method == "replacement.call"
    assert sent.params == {"query": "changed"}
    assert original.req_method == "chat.send"
    assert original.params["content"] == "old"


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [Rejected("FORBIDDEN", "denied"), DirectValue({"ok": True})])
async def test_rejected_and_direct_value_without_peer_never_dispatch(setup_route, monkeypatch, result):
    manager, handle = setup_route
    channel = SimpleNamespace(reject_inbound=AsyncMock(return_value=True))
    manager.get_channel = lambda channel_id: channel
    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        return result
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    channel.reject_inbound.assert_awaited_once()
    assert channel.reject_inbound.call_args.kwargs["code"] == ("FORBIDDEN" if isinstance(result, Rejected) else "NOT_SUPPORTED")


@pytest.mark.asyncio
async def test_direct_value_replies_once_without_dispatch(setup_route, monkeypatch):
    manager, handle = setup_route
    peer = object()
    channel = SimpleNamespace(_lookup_peer=lambda ws_id: peer, send_response=AsyncMock())
    manager.get_channel = lambda channel_id: channel
    direct = DirectValue({"answer": "extension"})
    assert business_runtime.validate_result("gateway.method_route", direct)

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        return direct

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    channel.send_response.assert_awaited_once_with(peer, "r1", ok=True, payload={"answer": "extension"})
    manager.deliver_to_message_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_local_request_uses_enum_method_wire_name(monkeypatch):
    from e2a.message import ReqMethod
    from agent_gateway.channel_manager.web import invoke as web_invoke

    peer = object()
    channel = SimpleNamespace(_lookup_peer=lambda ws_id: peer)
    captured = {}

    async def fake_dispatch(channel, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(web_invoke, "dispatch_web_request", fake_dispatch)
    original = message("chat.send")
    original.req_method = ReqMethod.CHAT_SEND
    assert await web_invoke.dispatch_changed_local_request(channel, original) is True
    assert captured["method"] == "chat.send"
    assert captured["handler_before_called"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["gateway.internal", "admin.delete", "extension.internal.call", "jiuwenmate.channel_config.get"])
async def test_native_denied_continues_outer_dispatch(setup_route, method):
    manager, handle = setup_route
    assert await handle(message(method)) is False
    manager.deliver_to_message_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_changed_local_route_executes_final_method_params(setup_route, monkeypatch):
    from agent_gateway.channel_manager.web import invoke as web_invoke
    manager, handle = setup_route
    peer = object()
    handler = object()
    channel = SimpleNamespace(_lookup_peer=lambda ws_id: peer, _method_handlers={"session.list": handler})
    manager.get_channel = lambda channel_id: channel
    invoke_handler = AsyncMock()
    monkeypatch.setattr(web_invoke, "_invoke_handler", invoke_handler)
    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        assert event_type == "gateway.method_route"
        return LocalRoute("session.list", {"limit": 3}, "Web")
    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    assert invoke_handler.call_args.kwargs["method"] == "session.list"
    assert invoke_handler.call_args.kwargs["params"] == {"limit": 3}
    assert invoke_handler.call_args.kwargs["handler"] is handler


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", ["0", "false", "no", "off", "1"])
async def test_unknown_method_environment_switch(setup_route, monkeypatch, enabled):
    manager, handle = setup_route
    monkeypatch.setenv("AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS", enabled)
    assert await handle(message("unknown.call")) is (enabled == "1")
    assert manager.deliver_to_message_handler.await_count == int(enabled == "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["write", "upload", "allow", "missing"])
async def test_changed_local_route_reuses_dispatch_guards_and_transport(setup_route, monkeypatch, guard):
    from agent_gateway.channel_manager.web import invoke as web_invoke

    manager, handle = setup_route
    outbound = object()
    handler = object()
    method = "config.set" if guard == "write" else "skills.import_upload"
    channel = SimpleNamespace(
        _method_handlers={} if guard == "missing" else {method: handler},
        _on_message_cb=handle, send_response=AsyncMock(),
    )
    manager.get_channel = lambda channel_id: channel
    execute = AsyncMock()
    async def check_upload(**kwargs):
        if guard == "upload" and kwargs["method"] == method:
            return "upload denied", "UPLOAD_DENIED"
        return None

    upload_guard = AsyncMock(side_effect=check_upload)
    monkeypatch.setattr(web_invoke, "enterprise_skill_upload_denial", upload_guard)
    monkeypatch.setattr(web_invoke, "is_enterprise_write_forbidden", lambda current: guard == "write" and current == method)
    monkeypatch.setattr(web_invoke, "_invoke_handler", execute)
    calls = []

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        calls.append(value.method)
        return LocalRoute(method, {"changed": True}, "Web")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = message("session.list")
    await web_invoke.dispatch_web_request(
        channel, method=original.req_method, params=original.params, request_id=original.id,
        outbound=outbound, session_id=original.session_id, user_message=original,
        authorization="transport-token", cluster_id="cluster",
    )
    assert calls == ["session.list"]
    checked = upload_guard.call_args.kwargs
    assert checked["method"] == method
    assert checked["params"] == {"changed": True}
    assert checked["authorization"] == "transport-token"
    assert checked["cluster_id"] == "cluster"
    manager.deliver_to_message_handler.assert_not_awaited()
    if guard == "allow":
        execute.assert_awaited_once()
        assert execute.call_args.kwargs["outbound"] is outbound
        channel.send_response.assert_not_awaited()
    else:
        execute.assert_not_awaited()
        assert channel.send_response.call_args.kwargs["code"] == {
            "write": "FORBIDDEN", "upload": "UPLOAD_DENIED", "missing": "METHOD_NOT_FOUND",
        }[guard]


@pytest.mark.asyncio
@pytest.mark.parametrize("original_method", ["chat.send", "session.list"])
async def test_changed_local_route_runs_chat_handler_before_once(setup_route, monkeypatch, original_method):
    from agent_gateway.channel_manager.web import invoke as web_invoke
    from agent_gateway.channel_manager.web.web_connect import WebChannel

    manager, handle = setup_route
    outbound = object()
    channel = SimpleNamespace(_on_message_cb=handle, send_response=AsyncMock())
    channel.invoke_method_handler = lambda invocation: WebChannel.invoke_method_handler(channel, invocation)
    manager.get_channel = lambda channel_id: channel
    sequence = []

    async def chat_handler(peer, request_id, params, session_id):
        sequence.append(("handler", params.copy()))
        await channel.send_response(peer, request_id, ok=True, payload={"accepted": True, "session_id": session_id})

    channel._method_handlers = {"chat.send": chat_handler}
    upload_guard = AsyncMock(return_value=None)
    monkeypatch.setattr(web_invoke, "enterprise_skill_upload_denial", upload_guard)
    monkeypatch.setattr(web_invoke, "is_enterprise_write_forbidden", lambda method: False)

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        sequence.append(("route", value.method))
        return LocalRoute("chat.send", {"content": "changed"}, "Web")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = message(original_method)
    assert web_invoke._dispatch_context.get() is None
    await web_invoke.dispatch_web_request(
        channel, method=original.req_method, params=original.params, request_id=original.id,
        outbound=outbound, session_id=original.session_id, user_message=original,
        authorization="transport-token", cluster_id="cluster",
    )
    assert web_invoke._dispatch_context.get() is None
    channel.send_response.assert_awaited_once_with(
        outbound, "r1", ok=True, payload={"accepted": True, "session_id": "s1"},
    )
    expected_params = original.params if original_method == "chat.send" else {"content": "changed"}
    handler_event = ("handler", expected_params)
    route_event = ("route", original_method)
    assert sequence == ([handler_event, route_event] if original_method == "chat.send" else [route_event, handler_event])
    assert upload_guard.await_count == 2
    manager.deliver_to_message_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_mapping_params_rejected_before_routing(setup_route):
    manager, handle = setup_route
    channel = SimpleNamespace(reject_inbound=AsyncMock(return_value=True))
    manager.get_channel = lambda channel_id: channel
    original = message()
    original.params = ["bad"]
    assert await handle(original) is True
    manager.deliver_to_message_handler.assert_not_awaited()
    channel.reject_inbound.assert_awaited_once()
    assert channel.reject_inbound.call_args.kwargs["code"] == "INVALID_PARAMS"


@pytest.mark.asyncio
async def test_non_mapping_routing_is_ignored(setup_route):
    manager, handle = setup_route
    original = message()
    original.metadata["routing"] = "not-a-dict"
    assert await handle(original) is True
    manager.deliver_to_message_handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_method_route_failure_rejects_internal_error(setup_route, monkeypatch, caplog):
    manager, handle = setup_route
    channel = SimpleNamespace(reject_inbound=AsyncMock(return_value=True))
    manager.get_channel = lambda channel_id: channel

    async def boom(*args, **kwargs):
        raise RuntimeError("route broken")

    monkeypatch.setattr(business_runtime, "invoke_business", boom)
    with caplog.at_level("ERROR"):
        assert await handle(message()) is True
    channel.reject_inbound.assert_awaited_once()
    assert channel.reject_inbound.call_args.kwargs["code"] == "INTERNAL_ERROR"
    assert "method route failed" in caplog.text


@pytest.mark.asyncio
async def test_route_authorization_rejects_context_mismatch(setup_route, monkeypatch):
    manager, handle = setup_route
    channel = SimpleNamespace(reject_inbound=AsyncMock(return_value=True))
    manager.get_channel = lambda channel_id: channel
    seen = []

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        auth_input, auth_handler = kwargs["operations"]["gateway.authorization_decide"]
        rejected = await auth_handler(replace(auth_input, context=replace(auth_input.context, principal_id="spoof")))
        seen.append(rejected)
        return Rejected("FORBIDDEN", "stop after auth check")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    assert len(seen) == 1
    assert isinstance(seen[0], Rejected) and seen[0].code == "FORBIDDEN"
    channel.reject_inbound.assert_awaited_once()


@pytest.mark.asyncio
async def test_direct_value_peer_lookup_failure_rejects(setup_route, monkeypatch, caplog):
    manager, handle = setup_route
    reject = AsyncMock(return_value=True)

    def boom(ws_id):
        raise RuntimeError("ws gone")

    channel = SimpleNamespace(_lookup_peer=boom, send_response=AsyncMock(), reject_inbound=reject)
    manager.get_channel = lambda channel_id: channel

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        return DirectValue({"answer": "extension"})

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with caplog.at_level("WARNING"):
        assert await handle(message()) is True
    channel.send_response.assert_not_awaited()
    reject.assert_awaited_once()
    assert reject.call_args.kwargs["code"] == "NOT_SUPPORTED"
    assert "peer lookup failed" in caplog.text


@pytest.mark.asyncio
async def test_continue_local_after_southbound_delivery_does_not_reject(setup_route, monkeypatch):
    manager, handle = setup_route
    reject = AsyncMock(return_value=True)
    channel = SimpleNamespace(reject_inbound=reject)
    manager.get_channel = lambda channel_id: channel

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        return SouthboundRoute("session.list", {"changed": True}, continue_local=True)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await handle(message()) is True
    manager.deliver_to_message_handler.assert_awaited_once()
    reject.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_without_channel_logs_warning(setup_route, monkeypatch, caplog):
    manager, handle = setup_route
    manager.get_channel = lambda channel_id: None

    async def invoke(event_type, value, native, **kwargs):
        if event_type == "gateway.authorization_decide":
            return await native(value)
        return Rejected("FORBIDDEN", "denied")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with caplog.at_level("WARNING"):
        assert await handle(message()) is True
    assert "method route rejected" in caplog.text
    assert "FORBIDDEN" in caplog.text


@pytest.mark.asyncio
async def test_changed_local_request_recovers_transport_credentials(monkeypatch, caplog):
    from agent_gateway.channel_manager.web import invoke as web_invoke

    peer = SimpleNamespace(request_headers={"authorization": "Bearer fallback", "cookie": "cluster_id=cl9"})
    channel = SimpleNamespace(_lookup_peer=lambda ws_id: peer)
    captured = {}

    async def fake_dispatch(channel, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(web_invoke, "dispatch_web_request", fake_dispatch)
    original = message()
    with caplog.at_level("WARNING"):
        assert await web_invoke.dispatch_changed_local_request(channel, original) is True
    assert captured["authorization"] == "Bearer fallback"
    assert captured["cluster_id"] == "cl9"
    assert "outside dispatch callback" in caplog.text


@pytest.mark.asyncio
async def test_changed_local_request_peer_lookup_failure_returns_false(monkeypatch, caplog):
    from agent_gateway.channel_manager.web import invoke as web_invoke

    def boom(ws_id):
        raise RuntimeError("peer gone")

    channel = SimpleNamespace(_lookup_peer=boom)
    with caplog.at_level("WARNING"):
        assert await web_invoke.dispatch_changed_local_request(channel, message()) is False
    assert "peer lookup failed" in caplog.text


@pytest.mark.asyncio
async def test_changed_local_request_rejects_stale_context_task(monkeypatch, caplog):
    from agent_gateway.channel_manager.web import invoke as web_invoke

    channel = SimpleNamespace(send_response=AsyncMock(), _lookup_peer=lambda ws_id: object())
    child_done = asyncio.Event()
    release = asyncio.Event()
    results = []

    async def callback(original):
        async def late():
            await release.wait()
            results.append(await web_invoke.dispatch_changed_local_request(channel, original))
            child_done.set()

        asyncio.create_task(late())
        return True

    channel._on_message_cb = callback
    original = message()
    with caplog.at_level("WARNING"):
        await web_invoke.dispatch_web_request(
            channel, method=original.req_method, params=original.params, request_id=original.id,
            outbound=object(), session_id=original.session_id, user_message=original,
        )
        release.set()
        await child_done.wait()
    assert results == [False]
    assert "stale dispatch context" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("raise_callback", [False, True])
async def test_dispatch_context_is_request_scoped_and_reset(monkeypatch, raise_callback):
    from agent_gateway.channel_manager.web import invoke as web_invoke
    from agent_gateway.channel_manager.web.web_connect import WebChannel

    outer_peer, inner_peer = object(), object()
    channel = SimpleNamespace(send_response=AsyncMock(), _lookup_peer=lambda ws_id: inner_peer)
    channel.invoke_method_handler = lambda invocation: WebChannel.invoke_method_handler(channel, invocation)

    async def chat_handler(peer, request_id, params, session_id):
        await channel.send_response(peer, request_id, ok=True, payload={"accepted": True})

    channel._method_handlers = {"chat.send": chat_handler}
    monkeypatch.setattr(web_invoke, "enterprise_skill_upload_denial", AsyncMock(return_value=None))
    monkeypatch.setattr(web_invoke, "is_enterprise_write_forbidden", lambda method: False)

    async def callback(original):
        nested = message()
        nested.id = "r2"
        assert await web_invoke.dispatch_changed_local_request(channel, nested) is True
        if raise_callback:
            raise RuntimeError("callback failed")
        return True

    channel._on_message_cb = callback
    original = message()
    dispatch = web_invoke.dispatch_web_request(
        channel, method=original.req_method, params=original.params, request_id=original.id,
        outbound=outer_peer, session_id=original.session_id, user_message=original,
    )
    if raise_callback:
        with pytest.raises(RuntimeError, match="callback failed"):
            await dispatch
    else:
        await dispatch
    assert web_invoke._dispatch_context.get() is None
    assert [(call.args[0], call.args[1]) for call in channel.send_response.await_args_list] == [
        (outer_peer, "r1"), (inner_peer, "r2"),
    ]
