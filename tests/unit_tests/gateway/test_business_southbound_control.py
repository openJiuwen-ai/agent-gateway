# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import EventStreamResult, Rejected, UnaryResult
from agent_gateway.extensions_v2.business_streams import wrap_stream
from agent_gateway.southbound.orchestration import client as client_module
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter
from agent_gateway.southbound.orchestration.delegated.router import DelegatedRouter


CLIENTS = (StaticAgentClient, ManagedRouter, DelegatedRouter)


def envelope():
    return E2AEnvelope(method="chat.send", request_id="request", channel="web", session_id="session",
                       params={"text": "before"}, user_id="unverified", agent_ref={"bot_id": "bot"})


def response():
    return AgentResponse(request_id="request", channel_id="web", payload={"text": "taken"})

@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("takeover", [False, True])
async def test_browser_restart_control_consumes_current_params(monkeypatch, client_type, takeover):
    from agent_gateway.extensions_v2.business_models import ControlApplied

    client = object.__new__(client_type)
    calls = []
    boundaries = []

    async def native(current, *, timeout=None):
        calls.append(current)
        return response()

    async def invoke(name, value, callback, **kwargs):
        boundaries.append(name)
        if name == "gateway.southbound_control":
            if takeover:
                return ControlApplied({"ok": True, "payload": {"from": "plugin"}})
            return await callback(replace(value, args={"force": True}))
        return await callback(value)

    client._send_request_native = native
    monkeypatch.setattr(client_module, "invoke_business", invoke)
    original = replace(envelope(), method="browser.runtime_restart")
    result = await client.send_request(original)
    assert result.ok
    assert boundaries == ["gateway.southbound_dispatch", "gateway.southbound_control"]
    if takeover:
        assert calls == []
        assert result.payload == {"from": "plugin"}
    else:
        assert len(calls) == 1
        assert calls[0].params == {"force": True}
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
async def test_dispatch_binds_real_control_operation(business_handler, stream_entry):
    from agent_gateway.extensions_v2.business_models import ControlApplied
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    actual = AgentResponse(request_id="request", channel_id="web", ok=False,
                           payload={"reason": "native refused"}, metadata={"source": "native"})
    client._send_request_native = AsyncMock(return_value=actual)
    calls = []

    async def handler(event, ops, next_handler):
        calls.append(event.event_type)
        result = await execute_operation(ops, "gateway.southbound_control", {"args": {"force": True}})
        assert isinstance(result, ControlApplied)
        assert result.state == {"ok": False, "payload": actual.payload, "metadata": actual.metadata}
        return UnaryResult(actual)

    business_handler(handler)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(envelope())]
        assert chunks[0].payload == actual.payload
    else:
        assert await client.send_request(envelope(), timeout=7) is actual
    assert calls == ["gateway.southbound_dispatch"]
    client._send_request_native.assert_awaited_once()
    args, kwargs = client._send_request_native.call_args
    assert args[0].method == "browser.runtime_restart"
    assert args[0].params == {"force": True}
    assert args[0].session_id == "session"
    assert args[0].request_id == "request"
    assert kwargs == {"timeout": None if stream_entry else 7}
@pytest.mark.parametrize("stream_entry", [False, True])
@pytest.mark.parametrize("changes, code", [
    ({"operation": "runtime.create"}, "NOT_SUPPORTED"),
    ({"target": object()}, "NOT_SUPPORTED"),
    ({"args": {"relay_session": "injected"}}, "FORBIDDEN"),
])
async def test_bound_control_rejects_unavailable_capabilities(business_handler, stream_entry, changes, code):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    client._send_request_native = AsyncMock(return_value=response())

    async def handler(event, ops, next_handler):
        result = await execute_operation(ops, "gateway.southbound_control", changes)
        assert isinstance(result, Rejected)
        assert result.code == code
        return result

    business_handler(handler)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(envelope())]
        assert chunks[0].payload["code"] == code
    else:
        assert (await client.send_request(envelope())).payload["code"] == code
    client._send_request_native.assert_not_awaited()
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
