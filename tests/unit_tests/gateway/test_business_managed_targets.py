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


@pytest.mark.parametrize("first", ["registration", "websocket"])
async def test_running_observation_crosses_child_task_and_is_generation_scoped(first):
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(return_value={"status": "running"})
    info = SimpleNamespace(sandbox_id="sandbox", agent_id="generation", user_id="user",
                           agent_type="jiuwenswarm", metadata={})
    second = "websocket" if first == "registration" else "registration"
    await asyncio.create_task(client._consume_running_observation(info, first))
    await client._consume_running_observation(info, second)
    assert client._wait_environment_running.await_count == 1
    await client._consume_running_observation(info, second)
    assert client._wait_environment_running.await_count == 2
    info.agent_id = "next-generation"
    await client._consume_running_observation(info, first)
    assert client._wait_environment_running.await_count == 3


async def test_running_observation_coalesces_concurrent_consumers_and_retries_failure():
    client = object.__new__(ManagedRouter)
    client._running_observations = {}
    client._wait_environment_running = AsyncMock(side_effect=[RuntimeError("not ready"), {"status": "running"}])
    info = SimpleNamespace(sandbox_id="sandbox", agent_id="generation", user_id="user",
                           agent_type="jiuwenswarm", metadata={})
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
    client._agent_manager = SimpleNamespace(release=AsyncMock(), get_agent=AsyncMock(return_value=held))
    client._extract_user_id = Mock(return_value="user")
    client._extract_agent_type = Mock(return_value="jiuwenswarm")
    client._inject_external_cli_agents = AsyncMock()
    client._is_ssh_relay_request = Mock(return_value=False)
    client._is_cancel_method = Mock(return_value=False)
    client._uses_websocket = Mock(return_value=True)
    client._sync_channel_config_for_runtime = AsyncMock()
    client._log_route = Mock()
    client._routing_error_response = Mock(side_effect=lambda envelope, error: error)
    client._routing_error_chunk = Mock(side_effect=lambda envelope, error: error)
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
@pytest.mark.parametrize("decision", ["reject", "forged", "create_false", "next", "takeover"])
async def test_real_bus_target_decisions_precede_creation(monkeypatch, mode, decision):
    import inspect as _inspect
    from agent_gateway.extensions_v2.handler_ops import gateway_ops as _gateway_ops
    if "async def target_resolve(" not in _inspect.getsource(_gateway_ops):
        pytest.skip("requires wave 4 gateway ops")
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    client, held, _, envelope = setup_client()
    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)

    async def handler(event, ops, next_handler):
        client._resolve_agent.assert_not_awaited()
        assert event.event_input.context.principal_id == "user"
        assert event.event_input.context.session_id == "session"
        assert "credential" not in repr(event.event_input.context)
        if decision == "reject":
            return Rejected("FORBIDDEN", "blocked")
        if decision == "forged":
            return ResolvedTarget(TargetSpec(transport="websocket"), TargetRef("foreign"))
        if decision == "takeover":
            first = await ops.gateway.target_resolve(event.event_input.purpose, create=False)
            second = await ops.gateway.target_resolve(event.event_input.purpose, create=False)
            assert first.reference != second.reference
            return second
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
        if decision in {"create_false", "takeover"}:
            client._resolve_agent.assert_not_awaited()
            assert client._agent_manager.get_agent.await_count == (2 if decision == "takeover" else 1)
            client._agent_manager.get_agent.assert_awaited_with(
                "user", "jiuwenswarm", key_values={"session_id": "session"}, acquire=True,
            )
        else:
            client._resolve_agent.assert_awaited_once()
        assert client._agent_manager.release.await_count == (2 if decision == "takeover" else 1)
        client._agent_manager.release.assert_awaited_with("key", expected_agent_id="generation")


@pytest.mark.parametrize("change", [dict(purpose="custom"), dict(target=TargetSpec(service_url="https://foreign")), dict(create="yes")])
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
        assert set(vars(client._agent_manager)) == {"release", "get_agent"}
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
    if ready is None:
        client._agent_manager.release.assert_not_awaited()
    else:
        client._agent_manager.release.assert_awaited_once_with(
            "key", expected_agent_id="generation",
        )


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
async def test_target_handler_runs_repeated_native_file_cancel_ops_then_next(monkeypatch, mode):
    import inspect as _inspect
    from agent_gateway.extensions_v2.handler_ops import gateway_ops as _gateway_ops
    if "async def file(" not in _inspect.getsource(_gateway_ops):
        pytest.skip("requires wave 4 gateway ops")
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.business_models import Cancelled, FileEntries, FileWritten
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler
    from agent_gateway.southbound.contracts import AgentResponse

    client, held, ws, envelope = setup_client()
    client._resolve_file_runtime = AsyncMock(return_value=("sandbox", held))
    client._backend = SimpleNamespace(
        upload_agent_file=AsyncMock(return_value={"path": "/workspace/a.txt"}),
        list_agent_files=AsyncMock(return_value=[{"path": "a.txt"}]),
    )
    ws.send_request.return_value = AgentResponse(request_id="request", channel_id="web", ok=True, payload={"success": True})
    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    crossed = []

    async def unwanted(event, ops, next_handler):
        crossed.append(event.event_type)
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_file", unwanted, {})
    bus.register_event_handler("gateway.southbound_cancel", unwanted, {})

    async def handler(event, ops, next_handler):
        assert isinstance(await ops.gateway.file("upload", "a.txt", b"final", {"dir_prefix": "docs"}), FileWritten)
        assert isinstance(await ops.gateway.file("list", "/home/agentos/docs", options={"recursive": True, "max_depth": 2}), FileEntries)
        for run_id in ("run-a", "run-b"):
            assert isinstance(await ops.gateway.cancel(run_id, "stop " + run_id), Cancelled)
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
    client._backend.upload_agent_file.assert_awaited_once()
    assert client._backend.upload_agent_file.await_args.args[2] == b"final"
    assert "docs" in client._backend.upload_agent_file.await_args.args[1]
    client._backend.list_agent_files.assert_awaited_once_with(
        "sandbox", "/home/agentos/docs", recursive=True, max_depth=2, auth_headers={},
    )
    cancel_calls = ws.send_request.await_args_list[:2]
    assert [call.args[0].method for call in cancel_calls] == ["chat.interrupt", "chat.interrupt"]
    assert [call.args[0].params["run_id"] for call in cancel_calls] == ["run-a", "run-b"]
    assert [call.args[0].params["reason"] for call in cancel_calls] == ["stop run-a", "stop run-b"]
    assert all(call.args[0].session_id == "session" for call in cancel_calls)
    assert client._resolve_file_runtime.await_count == 2
    client._resolve_file_runtime.assert_awaited_with(
        user_id="user", agent_type="jiuwenswarm", session_id="session", instance_id=None, acquire=True,
    )
    client._resolve_agent.assert_not_awaited()
    assert client._agent_manager.get_agent.await_count == 3
    assert client._agent_manager.release.await_count == 5
    assert all(call.kwargs == {"expected_agent_id": "generation"} for call in client._agent_manager.release.await_args_list)


@pytest.mark.parametrize("ready", [None, False])
async def test_native_cancel_missing_or_unready_does_not_cold_start(ready):
    from agent_gateway.extensions_v2.business_models import AlreadyTerminal, BusinessContext, CancelInput, CancelNotFound

    client, held, _, envelope = setup_client()
    if ready is None:
        client._agent_manager.get_agent.return_value = None
    else:
        held.is_ready = lambda: False
    value = CancelInput(BusinessContext(protocol="e2a", phase="southbound_target", session_id="session"), source="managed_router", run_id="run", reason="stop")
    result, response = await client._send_cancel_native(value, envelope)
    assert isinstance(result, CancelNotFound if ready is None else AlreadyTerminal)
    assert response is None
    client._resolve_agent.assert_not_awaited()
    client._get_ws_client.assert_not_awaited()
    if ready is None:
        client._agent_manager.release.assert_not_awaited()
    else:
        client._agent_manager.release.assert_awaited_once_with(
            "key", expected_agent_id="generation",
        )


