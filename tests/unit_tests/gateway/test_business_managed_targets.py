# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2 import assembly, business_runtime
from agent_gateway.extensions_v2.business_models import Rejected, ResolvedTarget, TargetRef, TargetSpec
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter


def observation_info():
    return SimpleNamespace(sandbox_id="sandbox", agent_id="generation", user_id="user",
                           agent_type="jiuwenswarm", metadata={})


async def test_running_observation_reuse_is_registration_to_websocket_only():
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(return_value={"status": "running"})
    info = observation_info()
    await asyncio.create_task(client._consume_running_observation(info, "registration"))
    await client._consume_running_observation(info, "websocket")
    assert client._wait_environment_running.await_count == 1
    await client._consume_running_observation(info, "websocket")
    assert client._wait_environment_running.await_count == 2
    # Registration must never inherit a websocket observation: it PATCHes the
    # registry placement from this dict.
    await client._consume_running_observation(info, "registration")
    assert client._wait_environment_running.await_count == 3
    info.agent_id = "next-generation"
    await client._consume_running_observation(info, "websocket")
    assert client._wait_environment_running.await_count == 4


async def test_running_observation_websocket_first_never_feeds_registration():
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(return_value={"status": "running"})
    info = observation_info()
    await client._consume_running_observation(info, "websocket")
    result = await client._consume_running_observation(info, "registration")
    assert result == {"status": "running"}
    assert client._wait_environment_running.await_count == 2


async def test_running_observation_returns_copy_of_cached_info():
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(return_value={"status": "running"})
    info = observation_info()
    first = await client._consume_running_observation(info, "registration")
    first["node_ip"] = "10.0.0.9"
    second = await client._consume_running_observation(info, "websocket")
    assert second == {"status": "running"}
    assert client._wait_environment_running.await_count == 1


async def test_running_observation_coalesces_concurrent_consumers_and_retries_failure():
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(side_effect=[RuntimeError("not ready"), {"status": "running"}])
    info = observation_info()
    with pytest.raises(RuntimeError, match="not ready"):
        await client._consume_running_observation(info, "registration")
    results = await asyncio.gather(
        client._consume_running_observation(info, "registration"),
        client._consume_running_observation(info, "websocket"),
    )
    assert results == [{"status": "running"}, {"status": "running"}]
    assert client._wait_environment_running.await_count == 2


def setup_client():
    client = object.__new__(ManagedRouter)
    held = SimpleNamespace(key="key", info=SimpleNamespace(agent_id="generation", sandbox_id="sandbox", agent_type="jiuwenswarm"),
                           attach_to_envelope=Mock(), is_ready=lambda: True)
    client._resolve_agent = AsyncMock(return_value=held)
    client._agent_manager = SimpleNamespace(release=AsyncMock(), get_agent=AsyncMock(return_value=held),
                                            key_fields=("user_id", "agent_type", "session_id"))
    client._extract_user_id = Mock(return_value="user")
    client._extract_agent_type = Mock(return_value="jiuwenswarm")
    client._inject_external_cli_agents = AsyncMock()
    client._is_ssh_relay_request = Mock(return_value=False)
    client._is_cancel_method = Mock(return_value=False)
    client._uses_websocket = Mock(return_value=True)
    client._sync_channel_config_for_runtime = AsyncMock()
    client._log_route = Mock()
    client._routing_error_response = Mock(side_effect=lambda envelope, error, code=None: f"{code}: {error}")
    client._routing_error_chunk = Mock(side_effect=lambda envelope, error, code=None: f"{code}: {error}")
    ws = SimpleNamespace(send_request=AsyncMock(return_value="response"))

    async def stream(envelope):
        yield "chunk"

    ws.send_request_stream = stream
    client._get_ws_client = AsyncMock(return_value=ws)
    envelope = E2AEnvelope(request_id="request", method="chat.send", user_id="user", session_id="session", channel="web")
    return client, held, ws, envelope


async def entry(client, envelope, mode):
    if mode == "unary":
        return await client._send_request_native(envelope)
    return [chunk async for chunk in client._send_request_stream_native(envelope)]


async def real_bus():
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus


def enable_bus(monkeypatch, bus):
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_disabled_target_boundary_preserves_acquire_and_generation_release(monkeypatch, mode):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, held, _, envelope = setup_client()
    result = await entry(client, envelope, mode)
    assert result == ("response" if mode == "unary" else ["chunk"])
    client._resolve_agent.assert_awaited_once_with(envelope, acquire=True, ws_ready=True)
    client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="generation")
    held.attach_to_envelope.assert_called_once_with(envelope)


@pytest.mark.parametrize("mode", ["unary", "stream"])
@pytest.mark.parametrize("decision", ["reject", "forged", "create_false", "next"])
async def test_real_bus_target_decisions_precede_creation(monkeypatch, mode, decision):
    bus = await real_bus()
    client, held, _, envelope = setup_client()
    enable_bus(monkeypatch, bus)

    async def handler(event, ops, next_handler):
        client._resolve_agent.assert_not_awaited()
        assert event.event_input.context.principal_id == "user"
        assert event.event_input.context.session_id == "session"
        assert "credential" not in repr(event.event_input.context)
        if decision == "reject":
            return Rejected("FORBIDDEN", "blocked")
        if decision == "forged":
            return ResolvedTarget(TargetSpec(transport="websocket"), TargetRef("foreign"))
        if decision == "create_false":
            event = replace(event, event_input=replace(event.event_input, create=False))
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_target", wrapped, {})
    result = await entry(client, envelope, mode)
    if decision in {"reject", "forged"}:
        assert "FORBIDDEN" in str(result)
        client._resolve_agent.assert_not_awaited()
        client._get_ws_client.assert_not_awaited()
        client._agent_manager.release.assert_not_awaited()
    else:
        assert result == ("response" if mode == "unary" else ["chunk"])
        if decision == "create_false":
            client._resolve_agent.assert_not_awaited()
            client._agent_manager.get_agent.assert_awaited_once_with(
                "user", "jiuwenswarm", key_values={"session_id": "session"}, acquire=True,
            )
        else:
            client._resolve_agent.assert_awaited_once()
        client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="generation")


@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_real_bus_target_takeover_uses_bound_ops(monkeypatch, mode):
    bus = await real_bus()
    client, held, _, envelope = setup_client()
    enable_bus(monkeypatch, bus)

    async def handler(event, ops, next_handler):
        first = await business_runtime.execute_operation(
            ops, "gateway.southbound_target", {"purpose": event.event_input.purpose, "create": False},
        )
        second = await business_runtime.execute_operation(
            ops, "gateway.southbound_target", {"purpose": event.event_input.purpose, "create": False},
        )
        assert first.reference != second.reference
        return second

    async def wrapped(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_target", wrapped, {})
    result = await entry(client, envelope, mode)
    assert result == ("response" if mode == "unary" else ["chunk"])
    client._resolve_agent.assert_not_awaited()
    assert client._agent_manager.get_agent.await_count == 2
    client._agent_manager.get_agent.assert_awaited_with(
        "user", "jiuwenswarm", key_values={"session_id": "session"}, acquire=True,
    )
    assert client._agent_manager.release.await_count == 2
    client._agent_manager.release.assert_awaited_with("key", expected_agent_id="generation")


@pytest.mark.parametrize("change", [dict(purpose="custom"), dict(target=TargetSpec(service_url="https://foreign")),
                                    dict(target="foreign"), dict(create="yes")])
async def test_unsupported_intent_rejects_before_native(monkeypatch, change):
    client, _, _, envelope = setup_client()

    async def invoke(name, value, native, **kwargs):
        return await native(replace(value, **change))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    result = await entry(client, envelope, "unary")
    assert "NOT_SUPPORTED" in result or "INVALID_ARGUMENT" in result
    client._resolve_agent.assert_not_awaited()
    client._agent_manager.release.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["reject", "forge", "raise", "cancel", "mismatch"])
async def test_resolution_cleanup_after_native_acquire(monkeypatch, outcome):
    client, _, _, envelope = setup_client()

    async def invoke(name, value, native, **kwargs):
        resolved = await native(value)
        if outcome == "reject":
            return Rejected("FORBIDDEN", "blocked after next")
        if outcome == "forge":
            return replace(resolved, reference=TargetRef("foreign"))
        if outcome == "mismatch":
            return replace(resolved, target=TargetSpec(instance_id="other"))
        if outcome == "cancel":
            raise asyncio.CancelledError()
        raise RuntimeError("handler failure")

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    if outcome in {"raise", "cancel"}:
        with pytest.raises(RuntimeError if outcome == "raise" else asyncio.CancelledError):
            await entry(client, envelope, "unary")
    else:
        result = await entry(client, envelope, "unary")
        assert "FORBIDDEN" in result or "NOT_SUPPORTED" in result
    client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="generation")
    client._get_ws_client.assert_not_awaited()


async def test_target_resolve_takeover_uses_private_bound_runtime(monkeypatch):
    client, _, _, envelope = setup_client()

    async def invoke(name, value, native, **kwargs):
        result = await native(replace(value, create=False))
        assert isinstance(result.reference, TargetRef)
        assert client._agent_manager.get_agent.await_count == 1
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await entry(client, envelope, "unary") == "response"
    client._resolve_agent.assert_not_awaited()
    client._agent_manager.release.assert_awaited_once()


@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_transport_exception_releases_target(monkeypatch, mode):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, _, ws, envelope = setup_client()
    ws.send_request.side_effect = RuntimeError("business error")

    async def stream(envelope):
        for _ in ():
            yield
        raise RuntimeError("business error")

    ws.send_request_stream = stream
    with pytest.raises(RuntimeError, match="business error"):
        await entry(client, envelope, mode)
    client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="generation")


@pytest.mark.parametrize("ready", [False, None])
async def test_create_false_missing_or_unready_does_not_create(monkeypatch, ready):
    client, held, _, envelope = setup_client()
    held.is_ready = lambda: ready
    if ready is None:
        client._agent_manager.get_agent.return_value = None

    async def invoke(name, value, native, **kwargs):
        return await native(replace(value, create=False))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert "NOT_FOUND" in await entry(client, envelope, "unary")
    client._resolve_agent.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()
    # An unready runtime is never acquired by get_agent, so it must not be released.
    client._agent_manager.release.assert_not_awaited()


async def test_stream_close_releases_generation(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, _, _, envelope = setup_client()
    stream = client._send_request_stream_native(envelope)
    assert await anext(stream) == "chunk"
    client._agent_manager.release.assert_not_awaited()
    await stream.aclose()
    client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="generation")


async def test_cancel_does_not_enter_target_boundary(monkeypatch):
    client, _, _, envelope = setup_client()
    client._is_cancel_method.return_value = True
    client._send_cancel_business = AsyncMock(return_value="cancelled")
    client._resolve_business_target = AsyncMock()
    assert await entry(client, envelope, "unary") == "cancelled"
    client._resolve_business_target.assert_not_awaited()
    client._resolve_agent.assert_not_awaited()


@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_target_handler_runs_repeated_cancel_ops_and_rejects_file_ops(monkeypatch, mode):
    from agent_gateway.extensions_v2.business_models import Cancelled
    from agent_gateway.southbound.contracts import AgentResponse

    client, held, ws, envelope = setup_client()
    client._resolve_file_runtime = AsyncMock(return_value=("sandbox", held))
    client._backend = SimpleNamespace(
        upload_agent_file=AsyncMock(return_value={"path": "/workspace/a.txt"}),
        list_agent_files=AsyncMock(return_value=[{"path": "a.txt"}]),
    )
    ws.send_request.return_value = AgentResponse(request_id="request", channel_id="web", ok=True, payload={"success": True})
    bus = await real_bus()
    enable_bus(monkeypatch, bus)
    crossed = []

    async def unwanted(event, ops, next_handler):
        crossed.append(event.event_type)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_file", unwanted, {})
    bus.register_event_handler("gateway.southbound_cancel", unwanted, {})

    async def handler(event, ops, next_handler):
        for run_id in ("run-a", "run-b"):
            assert isinstance(await business_runtime.execute_operation(
                ops, "gateway.southbound_cancel", {"run_id": run_id, "reason": "stop " + run_id},
            ), Cancelled)
        # Container file ops are not bound at this boundary: they need the HTTP
        # route's upload admission and auth headers.
        rejected = await business_runtime.execute_operation(
            ops, "gateway.southbound_file",
            {"operation": "upload", "path": "a.txt", "content": b"final", "options": {"dir_prefix": "docs"}},
        )
        assert isinstance(rejected, Rejected) and rejected.code == "NOT_SUPPORTED"
        client._resolve_agent.assert_not_awaited()
        return await next_handler(replace(event, event_input=replace(event.event_input, create=False)))

    errors = []

    async def checked_handler(event, ops, next_handler):
        try:
            return await handler(event, ops, next_handler)
        except Exception as exc:
            errors.append(repr(exc))
            raise

    async def wrapped(event, ops, next_handler):
        return await business_runtime.run_business_handler(checked_handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_target", wrapped, {})
    result = await entry(client, envelope, mode)
    assert errors == []
    assert result == (ws.send_request.return_value if mode == "unary" else ["chunk"])
    assert crossed == []
    cancel_calls = ws.send_request.await_args_list[:2]
    assert [call.args[0].method for call in cancel_calls] == ["chat.interrupt", "chat.interrupt"]
    assert [call.args[0].params["run_id"] for call in cancel_calls] == ["run-a", "run-b"]
    assert [call.args[0].params["reason"] for call in cancel_calls] == ["stop run-a", "stop run-b"]
    assert all(call.args[0].session_id == "session" for call in cancel_calls)
    client._resolve_file_runtime.assert_not_awaited()
    client._backend.upload_agent_file.assert_not_awaited()
    client._backend.list_agent_files.assert_not_awaited()
    client._resolve_agent.assert_not_awaited()
    assert client._agent_manager.get_agent.await_count == 3
    assert client._agent_manager.release.await_count == 3
    assert all(call.kwargs == {"expected_agent_id": "generation"} for call in client._agent_manager.release.await_args_list)


@pytest.mark.parametrize("ready", [None, False])
async def test_native_cancel_missing_or_unready_does_not_cold_start(ready):
    from agent_gateway.extensions_v2.business_models import BusinessContext, CancelInput, CancelNotFound, Rejected

    client, held, _, envelope = setup_client()
    if ready is None:
        client._agent_manager.get_agent.return_value = None
    else:
        held.is_ready = lambda: False
    value = CancelInput(BusinessContext(protocol="e2a", phase="southbound_target", session_id="session"),
                        source="managed_router", run_id="run", reason="stop")
    result, response = await client._send_cancel_native(value, envelope)
    assert isinstance(result, CancelNotFound if ready is None else Rejected)
    if ready is not None:
        # An unready instance cannot serve the cancel, but its run is not terminal.
        assert result.code == "CANCEL_UNAVAILABLE"
    assert response is None
    client._resolve_agent.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()
    # An unready runtime is never acquired by get_agent, so it must not be released.
    client._agent_manager.release.assert_not_awaited()


def cancel_envelope():
    return E2AEnvelope(method="chat.interrupt", request_id="request", channel="web",
                       user_id="user", session_id="session",
                       params={"run_id": "run", "reason": "stop"})


async def test_real_bus_cancel_handler_observes_envelope_principal(monkeypatch):
    from agent_gateway.southbound.contracts import AgentResponse

    client, held, ws, _ = setup_client()
    client._is_cancel_method.return_value = True
    ws.send_request.return_value = AgentResponse(request_id="request", channel_id="web", ok=True,
                                                  payload={"success": True})
    bus = await real_bus()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_input.context)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await entry(client, cancel_envelope(), "unary")
    assert response.ok
    assert seen[0].principal_id == "user"
    assert seen[0].session_id == "session"
    client._resolve_agent.assert_not_awaited()


async def test_real_bus_forged_cancel_principal_is_rejected(monkeypatch):
    from openjiuwen.core.events import Event
    from agent_gateway.southbound.contracts import AgentResponse

    client, held, ws, _ = setup_client()
    client._is_cancel_method.return_value = True
    ws.send_request.return_value = AgentResponse(request_id="request", channel_id="web", ok=True,
                                                  payload={"success": True})
    bus = await real_bus()
    enable_bus(monkeypatch, bus)
    seen = []

    async def handler(event, ops, next_handler):
        seen.append(event.event_type)
        context = replace(event.event_input.context, principal_id="victim")
        return await next_handler(Event(event.event_type, replace(event.event_input, context=context)))

    bus.register_event_handler("gateway.southbound_cancel", handler, {})
    response = await entry(client, cancel_envelope(), "unary")
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert seen == ["gateway.southbound_cancel"]
    client._agent_manager.get_agent.assert_not_awaited()
