# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.extensions.agentos.agentos_router.backend import AgentApiError
from agent_gateway.extensions_v2 import assembly, business_runtime
from agent_gateway.extensions_v2.business_models import (
    AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
)
from agent_gateway.southbound.orchestration.managed.router import (
    ManagedRouter,
    _CancelOperationContext,
)


def setup_client():
    client = object.__new__(ManagedRouter)
    client._is_ssh_relay_request = Mock(return_value=False)
    client._inject_external_cli_agents = AsyncMock()
    client._prepare_envelope = Mock()
    client._envelope_preparer = AsyncMock()
    client._ensure_connected = Mock()
    client._authorize = AsyncMock(return_value=None)
    client._resolve_agent = AsyncMock(side_effect=AssertionError("cold start"))
    runtime = SimpleNamespace(is_ready=lambda: True, attach_to_envelope=Mock(), key="key",
                              info=SimpleNamespace(agent_type="jiuwenswarm", agent_id="agent"))
    client._agent_manager = SimpleNamespace(get_agent=AsyncMock(return_value=runtime), release=AsyncMock(),
                                            key_fields=())
    client._uses_websocket = Mock(return_value=True)
    client._sync_channel_config_for_runtime = AsyncMock()
    client._log_route = Mock()
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})
    client._get_ws_client = AsyncMock(return_value=SimpleNamespace(send_request=AsyncMock(return_value=response)))
    client._cleanup_agent_on_network_failure = AsyncMock()
    client._cleanup_agent_on_instance_unavailable = AsyncMock()
    return client, runtime


def envelope():
    return E2AEnvelope(method="chat.interrupt", request_id="request", channel="web", user_id="user",
                       session_id="session", params={"run_id": "run", "reason": "stop"}, agent_ref={"bot_id": "bot"})


async def invoke_entry(client, value):
    return await client._send_request_native(value)


def native_only(monkeypatch):
    async def invoke(name, value, native):
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)


async def real_bus():
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus, Event


def enable_bus(monkeypatch, bus):
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.parametrize("result", [Cancelled(), AlreadyTerminal("run"), CancelNotFound("run"),
                                     Rejected("FORBIDDEN", "blocked")])
async def test_user_takeover_never_cancels_or_resolves(monkeypatch, result):
    client, runtime = setup_client()
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        assert value.run_id == "run"
        assert value.context.session_id == "session"
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response.ok == (not isinstance(result, Rejected))
    assert seen == ["gateway.southbound_cancel"]
    if isinstance(result, Rejected):
        assert response.payload == {"code": "FORBIDDEN", "error": "blocked"}
    client._agent_manager.get_agent.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()


async def test_rewritten_run_and_reason_reach_native_once(monkeypatch):
    client, runtime = setup_client()
    observed = []

    async def invoke(name, value, native):
        result = await native(replace(value, run_id="changed-run", reason="changed-reason"))
        observed.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    original = envelope()
    response = await invoke_entry(client, original)
    assert response.ok
    assert isinstance(observed[0], Cancelled)
    client._agent_manager.get_agent.assert_awaited_once()
    assert client._agent_manager.get_agent.call_args.kwargs["key_values"] == {"session_id": "session"}
    sender = client._get_ws_client.return_value.send_request
    client._agent_manager.release.assert_awaited_once()
    sender.assert_awaited_once()
    current = sender.call_args.args[0]
    assert current.session_id == "session"
    assert current.params == {"run_id": "changed-run", "reason": "changed-reason"}
    assert original.params == {"run_id": "run", "reason": "stop"}
    client._resolve_agent.assert_not_awaited()


async def test_context_rewrite_is_rejected_on_real_bus(monkeypatch):
    bus, event_cls = await real_bus()
    client, _ = setup_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        context = replace(event.event_input.context, session_id="changed-session")
        return await next_handler(event_cls(event.event_type, replace(event.event_input, context=context)))

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    enable_bus(monkeypatch, bus)
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert seen == ["gateway.southbound_cancel"]
    client._agent_manager.get_agent.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()


async def test_disabled_runtime_executes_native_once(monkeypatch):
    client, runtime = setup_client()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    assert (await invoke_entry(client, envelope())).ok
    client._get_ws_client.return_value.send_request.assert_awaited_once()


@pytest.mark.parametrize("takeover", [False, True])
async def test_public_cancel_with_real_bus_next_or_user(monkeypatch, takeover):
    bus, event_cls = await real_bus()
    client, _ = setup_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        if takeover:
            return Cancelled()
        changed = event_cls(event.event_type, replace(event.event_input, run_id="bus-run"))
        first = await next_handler(changed)
        assert await next_handler(changed) is first
        return first

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    enable_bus(monkeypatch, bus)
    assert (await client.send_request(envelope())).ok
    assert seen == ["gateway.southbound_cancel"]
    sender = client._get_ws_client.return_value.send_request
    assert sender.await_count == (0 if takeover else 1)
    if not takeover:
        assert sender.call_args.args[0].params["run_id"] == "bus-run"


@pytest.mark.parametrize("final", [AlreadyTerminal("final"), CancelNotFound("final"),
                                   Cancelled(({"run_id": "final", "session_id": "session"},)),
                                   Rejected("FORBIDDEN", "blocked after next")])
async def test_post_native_result_cannot_mask_applied_cancel(monkeypatch, final):
    client, runtime = setup_client()
    sender = client._get_ws_client.return_value.send_request
    sender.return_value = AgentResponse(request_id="request", channel_id="web", ok=True, payload={"killed": 9})

    async def invoke(name, value, native):
        await native(value)
        return final

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response.ok
    assert response.payload == {"killed": 9}
    sender.assert_awaited_once()


@pytest.mark.parametrize("state,expected", [("missing", CancelNotFound), ("creating", Rejected),
                                            ("failed", Rejected), ("rejected", Rejected)])
async def test_managed_native_result_and_release(monkeypatch, state, expected):
    client, runtime = setup_client()
    if state == "missing":
        client._agent_manager.get_agent.return_value = None
    elif state in ("creating", "failed"):
        runtime.is_ready = lambda: False
        runtime.is_creating = lambda: state == "creating"
        runtime.is_failed = lambda: state == "failed"
    else:
        client._get_ws_client.return_value.send_request.return_value = AgentResponse(
            request_id="request", channel_id="web", ok=False, payload={"error": "denied"})
    seen = []

    async def invoke(name, value, native):
        result = await native(value)
        seen.append(result)
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert isinstance(seen[0], expected)
    client._agent_manager.get_agent.assert_awaited_once()
    assert client._agent_manager.get_agent.await_args.kwargs["acquire"] is True
    if state == "rejected":
        assert response.ok is False
        assert response.payload == {"error": "denied"}
        client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="agent")
    else:
        # 没有就绪实例 / 实例未就绪：原生路径没有可发出的请求，保持 no-op 成功响应，
        # 且未就绪 runtime 从未被 acquire，不得 release。
        assert response.ok
        assert response.payload["event_type"] == "chat.interrupt_result"
        client._agent_manager.release.assert_not_awaited()
        if state in ("creating", "failed"):
            # 创建中 / 失败实例不可用，绝不能报告为运行已终结。
            assert seen[0].code == "CANCEL_UNAVAILABLE"
            assert not isinstance(seen[0], AlreadyTerminal)
    client._resolve_agent.assert_not_awaited()


@pytest.mark.parametrize("params", [{"run_id": "run"}, None])
async def test_zero_extension_preserves_original_params(monkeypatch, params):
    client, runtime = setup_client()
    native_only(monkeypatch)
    current = replace(envelope(), params=params)
    response = await invoke_entry(client, current)
    assert response.ok
    sender = client._get_ws_client.return_value.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == params


async def test_connection_cleanup_not_ready_runtime_stays_noop():
    client, runtime = setup_client()
    runtime.is_ready = lambda: False
    cleanup = E2AEnvelope(
        method="webui.connection.closed", request_id="request", channel="web",
        user_id="user", session_id="session", params={}, agent_ref={"bot_id": "bot"},
    )
    response = await invoke_entry(client, cleanup)
    assert response.ok
    assert response.payload == {"status": "closed"}
    client._agent_manager.get_agent.assert_awaited_once()
    assert client._agent_manager.get_agent.await_args.kwargs["acquire"] is True
    client._agent_manager.release.assert_not_awaited()


async def test_ws_client_value_error_returns_error_response(monkeypatch):
    client, runtime = setup_client()
    client._get_ws_client = AsyncMock(
        side_effect=ValueError("agent has no agent_port metadata for ws connect"))
    route_errors = []
    client._log_route = Mock(side_effect=lambda event, *args, **kwargs: route_errors.append((event, args)))
    native_only(monkeypatch)
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload == {"error": "agent has no agent_port metadata for ws connect"}
    assert any(event == "route.error" and runtime in args for event, args in route_errors)
    client._agent_manager.release.assert_awaited_once()


async def test_non_websocket_agent_keeps_base_error_message(monkeypatch):
    client, runtime = setup_client()
    client._uses_websocket = Mock(return_value=False)
    native_only(monkeypatch)
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload == {
        "error": "agent_type=jiuwenswarm does not use websocket; use 3rdagent.switch / SSH"}
    client._agent_manager.release.assert_awaited_once()


async def test_instance_unavailable_keeps_prefix_and_cleans_up(monkeypatch):
    client, runtime = setup_client()
    client._get_ws_client = AsyncMock(side_effect=AgentApiError("sandbox stopped"))
    native_only(monkeypatch)
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload == {"error": "agent instance unavailable: sandbox stopped"}
    client._cleanup_agent_on_instance_unavailable.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()


async def test_request_failure_keeps_prefix_and_cleans_up(monkeypatch):
    client, runtime = setup_client()
    client._get_ws_client.return_value.send_request = AsyncMock(side_effect=ConnectionError("ws closed"))
    native_only(monkeypatch)
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload == {"error": "agent server request failed: ws closed"}
    client._cleanup_agent_on_network_failure.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()


@pytest.mark.parametrize("change,expected_params", [
    ({"run_id": 7}, {"run_id": 7, "reason": "stop"}),
    ({"run_id": None}, {"reason": "stop"}),
    ({"reason": {"text": "stop"}}, {"run_id": "run", "reason": {"text": "stop"}}),
    ({"reason": 7}, {"run_id": "run", "reason": 7}),
])
async def test_rewritten_cancel_arguments_pass_through(monkeypatch, change, expected_params):
    client, runtime = setup_client()

    async def invoke(name, value, native):
        return await native(replace(value, **change))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response.ok is True
    client._agent_manager.get_agent.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()
    sender = client._get_ws_client.return_value.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == expected_params


@pytest.mark.parametrize("targets", ["runs", (1,), None])
@pytest.mark.parametrize("call_native", [True, False])
async def test_invalid_cancelled_targets_ignored_falls_back_to_native(monkeypatch, targets, call_native):
    client, runtime = setup_client()
    sender = client._get_ws_client.return_value.send_request
    baseline = sender.return_value

    async def invoke(name, value, native):
        if call_native:
            await native(value)
        return Cancelled(targets)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, envelope())
    assert response is baseline
    assert response.ok is True
    client._agent_manager.get_agent.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == {"run_id": "run", "reason": "stop"}


async def test_invalid_cancelled_targets_after_swallowed_native_error_reraises(monkeypatch):
    client, runtime = setup_client()
    sender = client._get_ws_client.return_value.send_request
    sender.side_effect = RuntimeError("network down")

    async def invoke(name, value, native):
        try:
            await native(value)
        except RuntimeError:
            pass
        return Cancelled("runs")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with pytest.raises(RuntimeError, match="network down"):
        await invoke_entry(client, envelope())
    sender.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()


async def test_cancel_prepares_outbound_envelope_before_send(monkeypatch):
    client, runtime = setup_client()
    events = []
    baseline = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})

    async def prepare(current):
        events.append(("prepare", current))

    async def send(current, timeout=None):
        events.append(("send", current))
        return baseline

    client._envelope_preparer = prepare
    sender = AsyncMock(side_effect=send)
    client._get_ws_client.return_value.send_request = sender
    native_only(monkeypatch)
    response = await invoke_entry(client, envelope())
    assert response is baseline
    assert [event for event, _ in events] == ["prepare", "send"]
    assert events[0][1] is events[1][1]


async def test_no_handler_managed_cancel_matches_baseline(monkeypatch):
    bus, _ = await real_bus()
    enable_bus(monkeypatch, bus)
    client, runtime = setup_client()
    sender = client._get_ws_client.return_value.send_request
    baseline = sender.return_value
    response = await invoke_entry(client, envelope())
    assert response is baseline
    assert response.ok is True
    sender.assert_awaited_once()
    sent = sender.call_args.args[0]
    assert sent.params == {"run_id": "run", "reason": "stop"}
    client._envelope_preparer.assert_awaited_once_with(sent)
    client._agent_manager.release.assert_awaited_once()


async def test_no_handler_cancel_cancellation_propagates_to_native(monkeypatch):
    client, runtime = setup_client()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    started = asyncio.Event()
    release = asyncio.Event()
    sender = client._get_ws_client.return_value.send_request

    async def slow_send(*args, **kwargs):
        started.set()
        await release.wait()
        return AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})

    sender.side_effect = slow_send
    task = asyncio.create_task(invoke_entry(client, envelope()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    sender.assert_awaited_once()
    client._envelope_preparer.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()


async def test_no_handler_managed_cancel_error_matches_baseline(monkeypatch):
    bus, _ = await real_bus()
    enable_bus(monkeypatch, bus)
    client, runtime = setup_client()
    error = RuntimeError("duplicate request")
    sender = client._get_ws_client.return_value.send_request
    sender.side_effect = error
    route_errors = []
    client._log_route = Mock(side_effect=lambda event, *args, **kwargs: route_errors.append((event, args, kwargs)))
    with pytest.raises(RuntimeError) as raised:
        await invoke_entry(client, envelope())
    assert raised.value is error
    sender.assert_awaited_once()
    client._envelope_preparer.assert_awaited_once()
    client._agent_manager.release.assert_awaited_once()
    assert any(event == "route.error" for event, _, _ in route_errors)


async def test_unknown_cancel_exception_is_reraised_and_logged(monkeypatch):
    client, runtime = setup_client()
    client._get_ws_client.return_value.send_request = AsyncMock(side_effect=RuntimeError("duplicate request"))
    route_errors = []
    client._log_route = Mock(side_effect=lambda event, *args, **kwargs: route_errors.append((event, kwargs)))
    native_only(monkeypatch)
    with pytest.raises(RuntimeError, match="duplicate request"):
        await invoke_entry(client, envelope())
    assert any(event == "route.error" for event, _ in route_errors)
    client._agent_manager.release.assert_awaited_once()


def bind_ops(bus, event_type, handler):
    """Register ``handler`` the way the runtime does, so ``ops`` bindings exist."""
    activation = SimpleNamespace(_released=False)

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler(event_type, adapter, {})


async def test_real_bus_ops_cancel_reentry_sends_one_cancel(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_cancel", {"run_id": "other-run"},
        )
        seen.append((first, second))
        return first

    bind_ops(bus, "gateway.southbound_cancel", handler)
    response = await invoke_entry(client, envelope())
    assert response.ok
    sender = client._get_ws_client.return_value.send_request
    assert sender.await_count == 1
    assert sender.call_args.args[0].params["run_id"] == "run"
    assert client._agent_manager.get_agent.await_count == 1
    assert client._agent_manager.release.await_count == 1
    assert seen[0][0] is seen[0][1]
    assert isinstance(seen[0][1], Cancelled)


async def test_real_bus_concurrent_next_and_ops_cancel_share_one_native(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    started = asyncio.Event()
    release = asyncio.Event()
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})
    sender = client._get_ws_client.return_value.send_request

    async def slow_send(*args, **kwargs):
        started.set()
        await release.wait()
        return response

    sender.side_effect = slow_send
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        async def concurrent_cancel():
            await started.wait()
            cancel_task = asyncio.ensure_future(execute_operation(
                ops, "gateway.southbound_cancel", {"run_id": "other-run"},
            ))
            await asyncio.sleep(0)
            release.set()
            return await cancel_task

        concurrent = asyncio.ensure_future(concurrent_cancel())
        first = await next_handler(event)
        second = await concurrent
        seen.append((first, second))
        return first

    bind_ops(bus, "gateway.southbound_cancel", handler)
    result = await invoke_entry(client, envelope())
    assert result.ok
    assert len(seen) == 1
    assert seen[0][0] is seen[0][1]
    assert isinstance(seen[0][0], Cancelled)
    assert sender.await_count == 1
    assert sender.call_args.args[0].params["run_id"] == "run"
    assert client._agent_manager.get_agent.await_count == 1
    assert client._agent_manager.release.await_count == 1


async def test_real_bus_cancelled_reentry_waiter_does_not_cancel_shared_native(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    started = asyncio.Event()
    release = asyncio.Event()
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})
    sender = client._get_ws_client.return_value.send_request

    async def slow_send(*args, **kwargs):
        started.set()
        await release.wait()
        return response

    sender.side_effect = slow_send
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        async def cancel_waiter():
            await started.wait()
            waiter = asyncio.ensure_future(execute_operation(
                ops, "gateway.southbound_cancel", {"run_id": "other-run"},
            ))
            await asyncio.sleep(0)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            release.set()
            return "cancelled"

        concurrent_waiter = asyncio.ensure_future(cancel_waiter())
        first = await next_handler(event)
        second = await concurrent_waiter
        seen.append((first, second))
        return first

    bind_ops(bus, "gateway.southbound_cancel", handler)
    result = await invoke_entry(client, envelope())
    assert result.ok
    assert len(seen) == 1
    assert isinstance(seen[0][0], Cancelled)
    assert seen[0][1] == "cancelled"
    assert sender.await_count == 1
    assert client._agent_manager.get_agent.await_count == 1
    assert client._agent_manager.release.await_count == 1


async def test_real_bus_rewritten_cancel_reaches_native_once(monkeypatch):
    bus, event_cls = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    observed = []

    async def handler(event, ops, next_handler):
        rewritten = event_cls(event.event_type, replace(event.event_input, run_id="bus-run", reason="bus-reason"))
        result = await next_handler(rewritten)
        observed.append(result)
        return result

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await invoke_entry(client, envelope())
    assert response.ok
    sender = client._get_ws_client.return_value.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == {"run_id": "bus-run", "reason": "bus-reason"}
    assert isinstance(observed[0], Cancelled)
    assert observed[0].targets[0]["run_id"] == "bus-run"


async def test_real_bus_ops_cancel_reentry_reraises_same_native_error(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    error = RuntimeError("duplicate request")
    sender = client._get_ws_client.return_value.send_request
    sender.side_effect = error
    seen = []

    async def handler(event, ops, next_handler):
        try:
            await next_handler(event)
        except Exception as exc:
            seen.append(exc)
        try:
            await business_runtime.execute_operation(
                ops, "gateway.southbound_cancel", {"run_id": "other-run"},
            )
        except Exception as exc:
            seen.append(exc)
        return Cancelled(({"session_id": "session", "run_id": "run"},))

    bind_ops(bus, "gateway.southbound_cancel", handler)
    response = await invoke_entry(client, envelope())
    assert len(seen) == 2
    assert seen[0] is error
    assert seen[1] is error
    assert sender.await_count == 1
    assert client._agent_manager.release.await_count == 1
    assert response.ok


@pytest.mark.parametrize("params", [
    {"run_id": "run", "reason": "stop", "intent": "pause"},
    {"run_id": "run", "reason": "stop", "intent": "resume"},
    {"run_id": "run", "reason": "stop", "intent": "supplement"},
    {"run_id": "run", "reason": "stop", "organization_stop": True},
    {"run_id": "run", "reason": "stop", "organization_owner_stop": True},
])
async def test_non_cancel_intents_never_enter_cancel_boundary(monkeypatch, params):
    client, _ = setup_client()
    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        return await native(value)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    response = await invoke_entry(client, replace(envelope(), params=params))
    assert response.ok
    assert seen == []
    sender = client._get_ws_client.return_value.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == params


@pytest.mark.parametrize("intent", ["pause", "resume"])
async def test_real_bus_pause_and_resume_never_become_cancel_events(monkeypatch, intent):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {"run_id": "run", "reason": "stop", "intent": intent, "mode": "team"}
    assert (await invoke_entry(client, replace(envelope(), params=params))).ok
    assert seen == []
    sender = client._get_ws_client.return_value.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == params


async def test_real_bus_target_request_id_stays_visible_to_handler(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {"run_id": "run", "reason": "stop", "intent": "cancel",
              "target_request_id": "req-7", "wait_for_stop": True}
    assert (await invoke_entry(client, replace(envelope(), params=params))).ok
    assert len(seen) == 1
    attributes = seen[0].context.attributes
    assert attributes["intent"] == "cancel"
    assert attributes["target_request_id"] == "req-7"
    assert attributes["wait_for_stop"] is True
    assert isinstance(attributes["cancel_operation"], _CancelOperationContext)
    sender = client._get_ws_client.return_value.send_request
    assert sender.call_args.args[0].params == params


async def test_real_bus_cron_cancel_context_is_typed_and_envelope_unchanged(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.context.attributes)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {
        "intent": "cancel", "mode": "team", "work_mode": "code",
        "run_id": "run", "reason": "timeout",
        "expected_execution_id": "exec-1",
        "target_request_id": "cron-req-1", "request_id": "cron-req-1",
        "wait_for_stop": True,
        "project_id": "project-1", "project_dir": "/workspace/project-1",
        "cron": {"job_id": "job-1", "run_id": "cron-run-1"},
    }
    original = replace(envelope(), params=params)
    response = await invoke_entry(client, original)
    assert response.ok
    assert len(seen) == 1
    operation = seen[0]["cancel_operation"]
    assert isinstance(operation, _CancelOperationContext)
    assert operation.intent == "cancel"
    assert operation.mode == "team"
    assert operation.work_mode == "code"
    assert operation.expected_execution_id == "exec-1"
    assert operation.target_request_id == "cron-req-1"
    assert operation.request_id == "cron-req-1"
    assert operation.wait_for_stop is True
    assert operation.project_id == "project-1"
    assert operation.project_dir == "/workspace/project-1"
    assert operation.cron_job_id == "job-1"
    assert operation.cron_run_id == "cron-run-1"
    assert seen[0]["expected_execution_id"] == "exec-1"
    assert seen[0]["cron_job_id"] == "job-1"
    assert seen[0]["cron_run_id"] == "cron-run-1"
    with pytest.raises(FrozenInstanceError):
        operation.project_id = "changed"
    sender = client._get_ws_client.return_value.send_request
    assert sender.call_args.args[0].params == params
    assert original.params == params


async def test_real_bus_project_and_work_mode_cancel_context_visible(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.context.attributes["cancel_operation"])
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    params = {
        "intent": "cancel", "mode": "agent", "work_mode": "code",
        "run_id": "run", "reason": "stop",
        "project_id": "project-9", "project_dir": "D:/workspace/project-9",
    }
    assert (await invoke_entry(client, replace(envelope(), params=params))).ok
    assert len(seen) == 1
    assert seen[0].work_mode == "code"
    assert seen[0].project_id == "project-9"
    assert seen[0].project_dir == "D:/workspace/project-9"
    sender = client._get_ws_client.return_value.send_request
    assert sender.call_args.args[0].params == params


async def test_real_bus_handler_observes_envelope_principal(monkeypatch):
    bus, _ = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.context)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    assert (await invoke_entry(client, envelope())).ok
    assert seen[0].principal_id == "user"
    assert seen[0].session_id == "session"


async def test_real_bus_forged_principal_is_rejected(monkeypatch):
    bus, event_cls = await real_bus()
    client, _ = setup_client()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        context = replace(event.event_input.context, principal_id="victim")
        return await next_handler(event_cls(event.event_type, replace(event.event_input, context=context)))

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert seen == ["gateway.southbound_cancel"]
    client._agent_manager.get_agent.assert_not_awaited()
