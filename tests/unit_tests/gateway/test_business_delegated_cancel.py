# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2 import assembly, business_runtime
from agent_gateway.extensions_v2.business_models import (
    AlreadyTerminal, Cancelled, CancelNotFound, Rejected,
)
from agent_gateway.southbound.orchestration.delegated import router as module


def setup_client():
    client = object.__new__(module.DelegatedRouter)
    client._is_ssh_relay_request = Mock(return_value=False)
    client._inject_external_cli_agents = AsyncMock()
    client._prepare_envelope = Mock()
    client._ensure_connected = Mock()
    client._authorize = AsyncMock(return_value=None)
    client._resolve_agent = AsyncMock(side_effect=AssertionError("cold start"))
    runtime = SimpleNamespace(is_ready=lambda: True, attach_to_envelope=Mock(), key="key",
                              info=SimpleNamespace(agent_type="jiuwenswarm", agent_id="agent"))
    client._agent_manager = SimpleNamespace(get_agent=AsyncMock(return_value=runtime), release=AsyncMock())
    client._uses_websocket = Mock(return_value=True)
    client._sync_channel_config_for_runtime = AsyncMock()
    client._log_route = Mock()
    response = AgentResponse(request_id="request", channel_id="web", ok=True,
                             payload={"success": True, "killed": 1})
    client._get_ws_client = AsyncMock(return_value=SimpleNamespace(send_request=AsyncMock(return_value=response)))
    client._route_with_retry = AsyncMock(return_value=("http://pod", "route"))
    client._interrupt_target_bases = AsyncMock(return_value=["http://pod"])
    client._ensure_pod_push = AsyncMock()
    client._http = SimpleNamespace(send_request=AsyncMock(return_value=response))
    client._touch_quiet = AsyncMock()
    client._cleanup_agent_on_network_failure = AsyncMock()
    return client


def envelope():
    return E2AEnvelope(method="chat.interrupt", request_id="request", channel="web", user_id="user",
                       session_id="session", params={"run_id": "run", "reason": "stop"}, agent_ref={"bot_id": "bot"})


async def invoke_entry(client, value):
    return await client._send_request_native(value)


def patch_cancel(monkeypatch, handler):
    """Intercept only the cancel boundary; the authorization boundary stays native."""

    seen = []

    async def invoke(name, value, native):
        seen.append(name)
        if name != "gateway.southbound_cancel":
            return await native(value)
        return await handler(value, native)

    monkeypatch.setattr(module, "invoke_business", invoke)
    return seen


async def real_bus(monkeypatch):
    """Return a bus wired with the real business runtime and gateway ops."""
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus


def register_business_handler(bus, event_type, handler):
    """Register ``handler`` the way the runtime does, so ``ops`` bindings exist."""
    activation = SimpleNamespace(_released=False)

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler(event_type, adapter, {})


@pytest.mark.parametrize("result", [Cancelled(), AlreadyTerminal("run"), CancelNotFound("run"), Rejected("FORBIDDEN", "blocked")])
async def test_user_takeover_never_cancels_or_resolves(monkeypatch, result):
    client = setup_client()
    observed = []

    async def handler(value, native):
        observed.append(value)
        assert value.run_id == "run"
        assert value.context.session_id == "session"
        return result

    seen = patch_cancel(monkeypatch, handler)
    response = await invoke_entry(client, envelope())
    assert response.ok == (not isinstance(result, Rejected))
    assert seen == ["gateway.southbound_cancel"]
    assert len(observed) == 1
    client._agent_manager.get_agent.assert_not_awaited()
    client._route_with_retry.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()
    client._http.send_request.assert_not_awaited()


async def test_native_rewritten_run_and_reason_consumed_once(monkeypatch):
    client = setup_client()
    observed = []

    async def handler(value, native):
        result = await native(replace(value, run_id="changed-run", reason="changed-reason"))
        observed.append(result)
        return result

    patch_cancel(monkeypatch, handler)
    original = envelope()
    response = await invoke_entry(client, original)
    assert response.ok
    assert isinstance(observed[0], Cancelled)
    assert client._route_with_retry.call_args.kwargs["session_id"] == "session"
    sender = client._http.send_request
    sender.assert_awaited_once()
    current = sender.call_args.args[0]
    assert current.session_id == "session"
    assert current.params == {"run_id": "changed-run", "reason": "changed-reason"}
    assert original.params == {"run_id": "run", "reason": "stop"}
    client._resolve_agent.assert_not_awaited()


async def test_real_bus_context_rewrite_is_rejected(monkeypatch):
    from openjiuwen.core.events import Event

    bus = await real_bus(monkeypatch)
    client = setup_client()

    async def handler(event, ops, next_handler):
        context = replace(event.event_input.context, session_id="changed-session")
        return await next_handler(Event(event.event_type, replace(event.event_input, context=context)))

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await invoke_entry(client, envelope())
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    client._route_with_retry.assert_not_awaited()
    client._http.send_request.assert_not_awaited()


@pytest.mark.parametrize("changes,expected_params", [
    ({"run_id": 7}, {"run_id": 7, "reason": "stop"}),
    ({"reason": {"text": "stop"}}, {"run_id": "run", "reason": {"text": "stop"}}),
    ({"run_id": None}, {"reason": "stop"}),
])
async def test_extension_can_retype_or_widen_cancel(monkeypatch, changes, expected_params):
    client = setup_client()

    async def handler(value, native):
        return await native(replace(value, **changes))

    patch_cancel(monkeypatch, handler)
    response = await invoke_entry(client, envelope())
    assert response.ok is True
    client._route_with_retry.assert_awaited_once()
    sender = client._http.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == expected_params


@pytest.mark.parametrize("source", [{"run_id": "run"}, None])
async def test_zero_extension_preserves_original_params(monkeypatch, source):
    client = setup_client()
    observed = []

    async def handler(value, native):
        result = await native(value)
        observed.append(result)
        return result

    patch_cancel(monkeypatch, handler)
    current = replace(envelope(), params=source)
    response = await invoke_entry(client, current)
    assert response.ok
    sender = client._http.send_request
    sender.assert_awaited_once()
    sent = sender.call_args.args[0]
    assert sent.params == source
    assert sent.session_id == "session"


async def test_native_cancel_exception_propagates_and_logs(monkeypatch, caplog):
    client = setup_client()
    error = RuntimeError("network down")
    client._http.send_request = AsyncMock(side_effect=error)

    async def handler(value, native):
        return await native(value)

    patch_cancel(monkeypatch, handler)
    with pytest.raises(RuntimeError, match="network down"):
        await invoke_entry(client, envelope())
    assert "interrupt failed" in caplog.text


async def test_disabled_runtime_executes_native_once(monkeypatch):
    client = setup_client()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    assert (await invoke_entry(client, envelope())).ok
    client._http.send_request.assert_awaited_once()


async def test_cancelled_targets_use_routing_session(monkeypatch):
    client = setup_client()

    async def handler(value, native):
        result = await native(value)
        return Cancelled(result.targets)

    patch_cancel(monkeypatch, handler)
    current = replace(envelope(), session_id=None)
    response = await invoke_entry(client, current)
    routed_session = client._route_with_retry.call_args.kwargs["session_id"]
    assert routed_session
    assert response.ok
    assert response.payload["session_id"] == routed_session
    assert response.payload["cancelled_runs"] == [{"session_id": routed_session, "run_id": "run"}]
    # The envelope keeps its original value; only the routing key is synthesized.
    assert client._http.send_request.call_args.args[0].session_id is None
    client._http.send_request.assert_awaited_once()


@pytest.mark.parametrize("takeover", [False, True])
async def test_public_cancel_with_real_bus_next_or_user(monkeypatch, takeover):
    from openjiuwen.core.events import Event

    bus = await real_bus(monkeypatch)
    client = setup_client()
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        if takeover:
            return Cancelled()
        changed = Event(event.event_type, replace(event.event_input, run_id="bus-run"))
        first = await next_handler(changed)
        assert await next_handler(changed) is first
        return first

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    assert (await client.send_request(envelope())).ok
    assert seen == ["gateway.southbound_cancel"]
    sender = client._http.send_request
    assert sender.await_count == (0 if takeover else 1)
    if not takeover:
        assert sender.call_args.args[0].params["run_id"] == "bus-run"


async def test_real_bus_ops_cancel_reentry_does_not_rebroadcast(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_cancel", {},
        )
        seen.append((first, second))
        return first

    register_business_handler(bus, "gateway.southbound_cancel", handler)
    response = await invoke_entry(client, envelope())
    assert response.ok
    assert client._http.send_request.await_count == 1
    assert seen[0][0] is seen[0][1]


async def test_real_bus_ops_cancel_different_target_runs_independently(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_cancel", {"run_id": "other-run"},
        )
        seen.extend([first, second])
        return second

    register_business_handler(bus, "gateway.southbound_cancel", handler)
    response = await invoke_entry(client, envelope())
    assert response.ok
    sender = client._http.send_request
    assert sender.await_count == 2
    assert [call.args[0].params["run_id"] for call in sender.await_args_list] == ["run", "other-run"]
    assert seen[0] is not seen[1]
    assert isinstance(seen[0], Cancelled)
    assert seen[0].targets[0]["run_id"] == "run"
    assert isinstance(seen[1], Cancelled)
    assert seen[1].targets[0]["run_id"] == "other-run"


async def test_real_bus_concurrent_cancel_reentry_shares_native_fanout(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    started = asyncio.Event()
    release = asyncio.Event()
    wire_response = AgentResponse(request_id="request", channel_id="web", ok=True,
                                  payload={"success": True, "killed": 1})

    async def slow_send(*args, **kwargs):
        started.set()
        await release.wait()
        return wire_response

    client._http.send_request = AsyncMock(side_effect=slow_send)
    seen = []

    async def handler(event, ops, next_handler):
        payload = {"run_id": "other-run"}
        first = asyncio.ensure_future(
            business_runtime.execute_operation(ops, "gateway.southbound_cancel", payload),
        )
        await started.wait()
        second = asyncio.ensure_future(
            business_runtime.execute_operation(ops, "gateway.southbound_cancel", payload),
        )
        await asyncio.sleep(0)
        release.set()
        values = await asyncio.gather(first, second)
        seen.extend(values)
        return values[0]

    register_business_handler(bus, "gateway.southbound_cancel", handler)
    result = await invoke_entry(client, envelope())
    assert result.ok
    assert client._http.send_request.await_count == 1
    assert seen[0] is seen[1]
    assert isinstance(seen[0], Cancelled)


async def test_real_bus_cancelled_reentry_waiter_does_not_cancel_shared_fanout(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    started = asyncio.Event()
    release = asyncio.Event()
    wire_response = AgentResponse(request_id="request", channel_id="web", ok=True,
                                  payload={"success": True, "killed": 1})

    async def slow_send(*args, **kwargs):
        started.set()
        await release.wait()
        return wire_response

    client._http.send_request = AsyncMock(side_effect=slow_send)
    seen = []

    async def handler(event, ops, next_handler):
        payload = {"run_id": "other-run"}
        first = asyncio.ensure_future(
            business_runtime.execute_operation(ops, "gateway.southbound_cancel", payload),
        )
        await started.wait()
        second = asyncio.ensure_future(
            business_runtime.execute_operation(ops, "gateway.southbound_cancel", payload),
        )
        await asyncio.sleep(0)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        release.set()
        result = await first
        seen.append(result)
        return result

    register_business_handler(bus, "gateway.southbound_cancel", handler)
    result = await invoke_entry(client, envelope())
    assert result.ok
    assert client._http.send_request.await_count == 1
    assert len(seen) == 1
    assert isinstance(seen[0], Cancelled)


async def test_real_bus_swallowed_native_error_is_not_masked_by_ops_cancel(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    error = RuntimeError("network down")
    client._http.send_request = AsyncMock(side_effect=error)
    seen = []

    async def handler(event, ops, next_handler):
        first = await next_handler(event)
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_cancel", {},
        )
        seen.append((first, second))
        return first

    register_business_handler(bus, "gateway.southbound_cancel", handler)
    with pytest.raises(RuntimeError, match="network down"):
        await invoke_entry(client, envelope())
    assert client._http.send_request.await_count == 1
    assert seen[0][0] is seen[0][1]


@pytest.mark.parametrize("final", [AlreadyTerminal("final"), CancelNotFound("final"),
                                   Cancelled(({"run_id": "final", "session_id": "session"},))])
async def test_final_cancel_result_keeps_native_wire_payload_fields(monkeypatch, final):
    client = setup_client()
    sender = client._http.send_request
    sender.return_value = AgentResponse(
        request_id="request", channel_id="web", ok=True,
        payload={"killed": 9, "verdict_detail": "kept", "success": True},
    )

    async def handler(value, native):
        await native(value)
        return final

    patch_cancel(monkeypatch, handler)
    response = await invoke_entry(client, envelope())
    assert response.ok
    assert response.payload["killed"] == 9
    assert response.payload["verdict_detail"] == "kept"
    if isinstance(final, AlreadyTerminal):
        assert response.payload["already_terminal"]
    elif isinstance(final, CancelNotFound):
        assert response.payload["not_found"]
    else:
        assert response.payload["cancelled_runs"] == [{"run_id": "final", "session_id": "session"}]
    sender.assert_awaited_once()


@pytest.mark.parametrize("payload,ok,expected", [
    ({"already_terminal": True}, True, AlreadyTerminal),
    ({"not_found": True}, True, CancelNotFound),
    ({"error": "denied"}, False, Rejected),
])
async def test_delegated_native_result_mapping(monkeypatch, payload, ok, expected):
    client = setup_client()
    client._http.send_request.return_value = AgentResponse(
        request_id="request", channel_id="web", ok=ok, payload=payload)
    observed = []

    async def handler(value, native):
        result = await native(value)
        observed.append(result)
        return result

    patch_cancel(monkeypatch, handler)
    response = await invoke_entry(client, envelope())
    assert isinstance(observed[0], expected)
    assert response.ok is ok
    assert response.payload == payload
    client._http.send_request.assert_awaited_once()


@pytest.mark.parametrize("params", [
    {"run_id": "run", "intent": "pause"},
    {"run_id": "run", "intent": "resume"},
    {"run_id": "run", "intent": "supplement"},
    {"run_id": "run", "organization_owner_stop": True},
    {"run_id": "run", "organization_stop": True},
])
async def test_non_cancel_interrupt_intents_skip_cancel_business_event(monkeypatch, params):
    client = setup_client()

    async def handler(value, native):
        raise AssertionError("non-cancel interrupt must not enter the cancel event")

    seen = patch_cancel(monkeypatch, handler)
    current = replace(envelope(), params=params)
    response = await invoke_entry(client, current)
    assert response.ok
    assert "gateway.southbound_cancel" not in seen
    client._http.send_request.assert_awaited_once()
    assert client._http.send_request.call_args.args[0].params == params


@pytest.mark.parametrize("params", [
    {"run_id": 7, "reason": "stop"},
    {"run_id": "run", "reason": {"text": "stop"}},
    {"run_id": "run", "reason": 7},
    {"run_id": "run", "reason": ["stop"]},
])
async def test_invalid_raw_cancel_params_pass_through_without_handler(monkeypatch, params):
    client = setup_client()
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    baseline = client._http.send_request.return_value
    current = replace(envelope(), params=params)
    response = await invoke_entry(client, current)
    assert response is baseline
    assert response.ok is True
    client._http.send_request.assert_awaited_once()
    assert client._http.send_request.call_args.args[0].params == params


@pytest.mark.parametrize("targets", ["not-a-list", [{"run_id": "run"}, "bad"], None])
@pytest.mark.parametrize("call_native", [True, False])
async def test_invalid_handler_cancel_targets_ignored_falls_back_to_native(monkeypatch, targets, call_native):
    client = setup_client()
    baseline = client._http.send_request.return_value

    async def handler(value, native):
        if call_native:
            await native(value)
        return Cancelled(targets)

    patch_cancel(monkeypatch, handler)
    response = await invoke_entry(client, envelope())
    assert response is baseline
    assert response.ok is True
    client._route_with_retry.assert_awaited_once()
    client._http.send_request.assert_awaited_once()


async def test_no_handler_cancel_matches_baseline(monkeypatch):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    baseline = client._http.send_request.return_value
    response = await invoke_entry(client, envelope())
    assert response is baseline
    assert response.ok is True
    sender = client._http.send_request
    sender.assert_awaited_once()
    assert sender.call_args.args[0].params == {"run_id": "run", "reason": "stop"}


async def test_no_handler_cancel_error_matches_baseline(monkeypatch, caplog):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    error = RuntimeError("network down")
    client._http.send_request = AsyncMock(side_effect=error)
    with pytest.raises(RuntimeError, match="network down"):
        await invoke_entry(client, envelope())
    client._http.send_request.assert_awaited_once()
    assert "interrupt failed" in caplog.text


async def test_cancel_context_carries_trusted_identity_and_operation_params(monkeypatch):
    client = setup_client()
    observed = []

    async def handler(value, native):
        observed.append(value)
        return await native(value)

    patch_cancel(monkeypatch, handler)
    params = {
        "intent": "cancel", "mode": "targeted", "work_mode": "cron",
        "target_request_id": "req-9", "target_team_id": "team-1", "wait_for_stop": False,
        "expected_execution_id": "exec-7", "project_id": "proj-1", "project_dir": "/work/proj-1",
        "request_id": "params-request", "run_id": "run",
        "cron": {"job_id": "job-1", "run_id": "cron-run-1"},
    }
    current = replace(
        envelope(), params=params,
        channel_context={"group_id": "trusted-group", "bot_id": "trusted-bot", "user_id": "trusted-user"},
    )
    response = await invoke_entry(client, current)
    assert response.ok
    context = observed[0].context
    assert context.protocol == "web"
    assert context.principal_id == "user"
    assert context.tenant_id == "trusted-group"
    assert context.provenance == "transport"
    attributes = dict(context.attributes)
    operation = attributes.pop("cancel_operation")
    assert isinstance(operation, module._CancelOperationContext)
    assert attributes == {
        "intent": "cancel", "mode": "targeted", "work_mode": "cron",
        "target_request_id": "req-9", "target_team_id": "team-1", "wait_for_stop": False,
        "expected_execution_id": "exec-7", "project_id": "proj-1", "project_dir": "/work/proj-1",
        "request_id": "params-request", "cron_job_id": "job-1", "cron_run_id": "cron-run-1",
    }
    assert operation.cron_job_id == "job-1"
    assert operation.cron_run_id == "cron-run-1"
    with pytest.raises(FrozenInstanceError):
        operation.mode = "changed"


@pytest.mark.parametrize("params,expected", [
    (
        {
            "intent": "cancel", "mode": "targeted", "work_mode": "cron",
            "expected_execution_id": "exec-1", "project_id": "proj-1",
            "project_dir": "/work/proj-1", "request_id": "params-req-1", "run_id": "run",
            "cron": {"job_id": "job-1", "run_id": "cron-run-1"},
        },
        {"cron_job_id": "job-1", "cron_run_id": "cron-run-1"},
    ),
    (
        {
            "intent": "cancel", "mode": "targeted", "work_mode": "project",
            "expected_execution_id": "exec-2", "project_id": "proj-2",
            "project_dir": "/work/proj-2", "request_id": "params-req-2", "run_id": "run",
        },
        {"cron_job_id": None, "cron_run_id": None},
    ),
])
async def test_real_bus_cancel_context_exposes_cron_and_project_fields(monkeypatch, params, expected):
    bus = await real_bus(monkeypatch)
    client = setup_client()
    observed = []

    async def handler(event, ops, next_handler):
        observed.append(event.event_input)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await invoke_entry(client, replace(envelope(), params=params))
    assert response.ok
    context = observed[0].context
    operation = context.attributes["cancel_operation"]
    assert isinstance(operation, module._CancelOperationContext)
    assert context.attributes["work_mode"] == params["work_mode"]
    assert operation.expected_execution_id == params["expected_execution_id"]
    assert operation.project_id == params["project_id"]
    assert operation.project_dir == params["project_dir"]
    assert operation.request_id == params["request_id"]
    assert operation.cron_job_id == expected["cron_job_id"]
    assert operation.cron_run_id == expected["cron_run_id"]
    if expected["cron_job_id"] is None:
        assert "cron_job_id" not in context.attributes
    sent = client._http.send_request.call_args.args[0]
    assert sent.params == params
