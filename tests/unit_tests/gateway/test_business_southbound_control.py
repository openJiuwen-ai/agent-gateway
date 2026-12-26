# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import ControlApplied, EventStreamResult, Rejected, UnaryResult
from agent_gateway.southbound import client as client_module
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient


def envelope():
    return E2AEnvelope(method="chat.send", request_id="request", channel="web", session_id="session",
                       params={"text": "before"}, user_id="unverified", agent_ref={"bot_id": "bot"})


def response():
    return AgentResponse(request_id="request", channel_id="web", payload={"text": "taken"})


@pytest.fixture
def business_handler(monkeypatch):
    from agent_gateway.extensions_v2.business_runtime import invoke_business, run_business_handler

    def install(handler):
        activation = SimpleNamespace(_released=False)
        ops = object()

        async def trigger(event, context, *, trigger_context):
            return await run_business_handler(handler, activation, event, ops, None)

        runtime = SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True,
                                  bus=SimpleNamespace(trigger=trigger))

        async def invoke(name, value, native, **kwargs):
            return await invoke_business(name, value, native, runtime=runtime, **kwargs)

        monkeypatch.setattr(client_module, "invoke_business", invoke)

    return install
@pytest.mark.parametrize("stream_entry", [False, True])
async def test_dispatch_does_not_bind_control_operation(business_handler, stream_entry):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    calls = []

    async def handler(event, ops, next_handler):
        calls.append(event.event_type)
        result = await execute_operation(ops, "gateway.southbound_control", {"args": {"force": True}})
        assert isinstance(result, Rejected)
        assert result.code == "NOT_SUPPORTED"
        return result

    business_handler(handler)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(envelope())]
        assert chunks[0].payload["code"] == "NOT_SUPPORTED"
    else:
        assert (await client.send_request(envelope(), timeout=7)).payload["code"] == "NOT_SUPPORTED"
    assert calls == ["gateway.southbound_dispatch"]
    client._send_request_native.assert_not_awaited()


@pytest.mark.parametrize("changes, code", [
    ({"operation": "runtime.create"}, "NOT_SUPPORTED"),
    ({"target": object()}, "NOT_SUPPORTED"),
    ({"args": {"relay_session": "injected"}}, "FORBIDDEN"),
    ({"args": object()}, "INVALID_ARGUMENT"),
])
async def test_control_boundary_rejects_unavailable_capabilities(business_handler, changes, code):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    calls = []

    async def handler(event, ops, next_handler):
        calls.append(event.event_type)
        result = await execute_operation(ops, "gateway.southbound_control", changes)
        assert isinstance(result, Rejected)
        assert result.code == code
        return result

    business_handler(handler)
    original = replace(envelope(), method="browser.runtime_restart")
    result = await client._execute_unary_business(original, timeout=None)
    assert result.ok is False
    assert result.payload["code"] == code
    assert calls == ["gateway.southbound_control"]
    client._send_request_native.assert_not_awaited()


async def test_control_value_is_unwrapped(monkeypatch):
    from agent_gateway.extensions_v2.business_models import ControlValue

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, callback, **kwargs):
        if name == "gateway.southbound_control":
            return ControlValue({"ok": False, "payload": {"code": "PLUGIN"}})
        return await callback(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(replace(envelope(), method="browser.runtime_restart"))
    assert result.ok is False
    assert result.payload == {"code": "PLUGIN"}
    client._send_request_native.assert_not_awaited()


async def test_streaming_control_operation_rejected(monkeypatch):
    client = object.__new__(StaticAgentClient)
    client._send_request_stream_native = AsyncMock()

    async def invoke(name, value, callback, **kwargs):
        return await callback(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    chunks = [
        chunk async for chunk in client.send_request_stream(
            replace(envelope(), method="browser.runtime_restart")
        )
    ]
    assert chunks[0].payload["code"] == "NOT_SUPPORTED"
    client._send_request_stream_native.assert_not_awaited()


async def test_control_accepts_legacy_non_dataclass_envelope(monkeypatch):
    calls = []

    async def native(current, *, timeout=None):
        calls.append(current)
        return response()

    async def invoke(name, value, callback, **kwargs):
        return await callback(value)

    client = object.__new__(StaticAgentClient)
    client._send_request_native = native
    monkeypatch.setattr(client_module, "invoke_business", invoke)
    legacy = SimpleNamespace(
        method="browser.runtime_restart", request_id="request", channel="web",
        session_id="session", params={"text": "before"}, agent_ref=None,
    )
    result = await client.send_request(legacy)
    assert result.ok
    assert calls[0].method == "browser.runtime_restart"
    assert calls[0].params == {"text": "before"}


async def test_control_applied_state_must_be_mapping(monkeypatch):
    from agent_gateway.extensions_v2.business_models import ControlApplied

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, callback, **kwargs):
        if name == "gateway.southbound_control":
            return ControlApplied("not-a-mapping")
        return await callback(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(replace(envelope(), method="browser.runtime_restart"))
    assert result.ok is False
    assert result.payload["code"] == "INVALID_ARGUMENT"
    client._send_request_native.assert_not_awaited()


async def test_control_applied_without_ok_is_not_success(monkeypatch):
    from agent_gateway.extensions_v2.business_models import ControlApplied

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, callback, **kwargs):
        if name == "gateway.southbound_control":
            return ControlApplied({"payload": {"from": "plugin"}})
        return await callback(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(replace(envelope(), method="browser.runtime_restart"))
    assert result.ok is False
    client._send_request_native.assert_not_awaited()


async def test_control_keeps_envelope_relay_private(monkeypatch):
    client = object.__new__(StaticAgentClient)
    calls = []

    async def native(current, *, timeout=None):
        calls.append(current)
        return response()

    async def invoke(name, value, callback, **kwargs):
        if name == "gateway.southbound_control":
            assert "relay_session" not in value.args
        return await callback(value)

    client._send_request_native = native
    monkeypatch.setattr(client_module, "invoke_business", invoke)
    relay = SimpleNamespace(done=asyncio.Event())
    original = replace(envelope(), method="browser.runtime_restart",
                       params={"text": "before", "relay_session": relay})
    result = await client.send_request(original)
    assert result.ok
    assert len(calls) == 1
    assert calls[0].params == {"text": "before"}
    assert original.params["relay_session"] is relay


async def test_control_normalizes_missing_channel_and_owns_its_phase(monkeypatch):
    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    contexts = []

    async def invoke(name, value, callback, **kwargs):
        if name == "gateway.southbound_control":
            contexts.append(value.context)
        return await callback(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(replace(envelope(), method="browser.runtime_restart", channel=None))
    assert result.ok
    assert result.request_id == "request"
    assert result.channel_id == "web"
    assert contexts[0].phase == "southbound_control"
    assert contexts[0].protocol == "e2a"


@pytest.mark.parametrize("stream_entry", [False, True])
async def test_same_boundary_operation_supports_opposite_mode(business_handler, stream_entry):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    seen = []
    closed = []

    async def source(current):
        seen.append(current)
        try:
            yield AgentResponseChunk(request_id="request", channel_id="web", payload=current.params)
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    client._send_request_stream_native = source

    async def handler(event, ops, next_handler):
        result = await execute_operation(ops, "gateway.southbound_dispatch", {
            "mode": "unary" if stream_entry else "stream",
            "method": "history.get", "params": {"changed": True},
        })
        if stream_entry:
            assert isinstance(result, UnaryResult)
            assert result.value.payload == {"text": "taken"}
            return result
        assert isinstance(result, EventStreamResult)
        iterator = aiter(result.stream)
        assert (await anext(iterator)).payload == {"changed": True}
        return UnaryResult(response())

    business_handler(handler)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(envelope())]
        assert chunks[0].payload == {"text": "taken"}
        assert client._send_request_native.call_args.args[0].method == "history.get"
    else:
        assert (await client.send_request(envelope())).ok
        assert seen[0].method == "history.get"
        assert closed == [True]
        client._send_request_native.assert_not_awaited()
@pytest.mark.parametrize("stream_entry", [False, True])
async def test_operation_stream_transfers_to_consumer_and_closes(business_handler, stream_entry):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    closed = []

    async def source(current):
        try:
            yield AgentResponseChunk(request_id="request", channel_id="web", payload={"native": True})
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    client._send_request_stream_native = source
    results = []

    async def handler(event, ops, next_handler):
        result = await execute_operation(ops, "gateway.southbound_dispatch", {"mode": "stream"})
        results.append(result)
        return result

    business_handler(handler)
    if not stream_entry:
        result = await client.send_request(envelope())
        assert result.payload["code"] == "INTERNAL_ERROR"
        with pytest.raises(RuntimeError, match="stream is closed"):
            aiter(results[0].stream)
        assert closed == []
        return
    stream = client.send_request_stream(envelope())
    assert (await anext(stream)).payload == {"native": True}
    assert closed == []
    await stream.aclose()
    assert closed == [True]


async def real_bus(monkeypatch):
    """Return a bus wired with the real business runtime and gateway ops."""
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import assembly, business_runtime
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus, Event


def bind_ops(bus, event_type, handler):
    """Register ``handler`` the way the runtime does, so ``ops`` bindings exist."""
    from agent_gateway.extensions_v2 import business_runtime

    activation = SimpleNamespace(_released=False)

    async def adapter(event, ops, next_handler):
        return await business_runtime.run_business_handler(handler, activation, event, ops, next_handler)

    bus.register_event_handler(event_type, adapter, {})


async def test_real_bus_ops_control_reentry_executes_once(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        first = await next_handler(event)
        second = await execute_operation(
            ops, "gateway.southbound_control",
            {"operation": "browser.runtime_restart", "args": {"force": True}},
        )
        seen.append((first, second))
        return first

    bind_ops(bus, "gateway.southbound_control", handler)
    result = await client._execute_unary_business(replace(envelope(), method="browser.runtime_restart"), timeout=None)
    assert result.ok
    assert client._send_request_native.await_count == 1
    assert seen[0][0] is seen[0][1]
    assert isinstance(seen[0][1], ControlApplied)


async def test_real_bus_rewritten_control_reaches_native_once(monkeypatch):
    bus, event_cls = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())
    observed = []

    async def handler(event, ops, next_handler):
        rewritten = event_cls(event.event_type, replace(event.event_input, args={"force": True}))
        result = await next_handler(rewritten)
        observed.append(result)
        return result

    bus.register_event_handler("gateway.southbound_control", handler, {})
    result = await client._execute_unary_business(replace(envelope(), method="browser.runtime_restart"), timeout=None)
    assert result.ok
    client._send_request_native.assert_awaited_once()
    assert client._send_request_native.call_args.args[0].params == {"force": True}
    assert isinstance(observed[0], ControlApplied)


async def test_real_bus_ops_control_reentry_reraises_same_native_error(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    error = RuntimeError("control channel down")
    client._send_request_native = AsyncMock(side_effect=error)
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        try:
            await next_handler(event)
        except Exception as exc:
            seen.append(exc)
        try:
            await execute_operation(
                ops, "gateway.southbound_control",
                {"operation": "browser.runtime_restart", "args": {"force": True}},
            )
        except Exception as exc:
            seen.append(exc)
        return ControlApplied({"ok": True, "payload": {"from": "handler"}})

    bind_ops(bus, "gateway.southbound_control", handler)
    result = await client._execute_unary_business(replace(envelope(), method="browser.runtime_restart"), timeout=None)
    assert len(seen) == 2
    assert seen[0] is error
    assert seen[1] is error
    assert client._send_request_native.await_count == 1
    assert result.payload == {"from": "handler"}


async def test_real_bus_concurrent_control_reentry_shares_native_result(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_response(current, **kwargs):
        started.set()
        await release.wait()
        return response()

    client._send_request_native = AsyncMock(side_effect=slow_response)
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        payload = {"operation": "browser.runtime_restart", "args": {"force": True}}
        first = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await started.wait()
        second = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await asyncio.sleep(0)
        release.set()
        values = await asyncio.gather(first, second)
        seen.extend(values)
        return values[0]

    bind_ops(bus, "gateway.southbound_control", handler)
    result = await client._execute_unary_business(
        replace(envelope(), method="browser.runtime_restart"), timeout=None,
    )
    assert result.ok
    assert client._send_request_native.await_count == 1
    assert seen[0] is seen[1]
    assert isinstance(seen[0], ControlApplied)


async def test_real_bus_concurrent_control_reentry_shares_native_error(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    started = asyncio.Event()
    release = asyncio.Event()
    error = RuntimeError("control channel down")

    async def slow_failure(current, **kwargs):
        started.set()
        await release.wait()
        raise error

    client._send_request_native = AsyncMock(side_effect=slow_failure)
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        payload = {"operation": "browser.runtime_restart", "args": {"force": True}}
        first = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await started.wait()
        second = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await asyncio.sleep(0)
        release.set()
        seen.extend(await asyncio.gather(first, second, return_exceptions=True))
        return ControlApplied({"ok": True, "payload": {"from": "handler"}})

    bind_ops(bus, "gateway.southbound_control", handler)
    result = await client._execute_unary_business(
        replace(envelope(), method="browser.runtime_restart"), timeout=None,
    )
    assert len(seen) == 2
    assert seen[0] is error
    assert seen[1] is error
    assert client._send_request_native.await_count == 1
    assert result.payload == {"from": "handler"}


async def test_real_bus_cancelled_control_waiter_keeps_shared_result(monkeypatch):
    bus, _ = await real_bus(monkeypatch)
    client = object.__new__(StaticAgentClient)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_response(current, **kwargs):
        started.set()
        await release.wait()
        return response()

    client._send_request_native = AsyncMock(side_effect=slow_response)
    seen = []

    async def handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        payload = {"operation": "browser.runtime_restart", "args": {"force": True}}
        first = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await started.wait()
        second = asyncio.ensure_future(execute_operation(ops, "gateway.southbound_control", payload))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        seen.append(await second)
        return seen[0]

    bind_ops(bus, "gateway.southbound_control", handler)
    result = await client._execute_unary_business(
        replace(envelope(), method="browser.runtime_restart"), timeout=None,
    )
    assert result.ok
    assert client._send_request_native.await_count == 1
    assert len(seen) == 1
    assert isinstance(seen[0], ControlApplied)
