# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import dataclass, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import EventStreamResult, Rejected, UnaryResult
from agent_gateway.extensions_v2.business_streams import wrap_stream
from agent_gateway.southbound import client as client_module
from agent_gateway.southbound.orchestration.delegated.router import DelegatedRouter
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter
from agent_gateway.southbound.orchestration.static.client import StaticAgentClient


CLIENTS = (StaticAgentClient, ManagedRouter, DelegatedRouter)


def envelope():
    return E2AEnvelope(method="chat.send", request_id="request", channel="web", session_id="session",
                       params={"text": "before"}, user_id="unverified", agent_ref={"bot_id": "bot"})


def response():
    return AgentResponse(request_id="request", channel_id="web", payload={"text": "taken"})


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_live_relay_stays_private_and_preserves_identity(monkeypatch, client_type):
    client = object.__new__(client_type)
    original = envelope()
    original.method = "ssh.relay"
    relay = SimpleNamespace(done=asyncio.Event())
    original.params["relay_session"] = relay
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, native, **kwargs):
        assert "relay_session" not in value.params
        return await native(value)

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    await client.send_request(original)
    current = client._send_request_native.call_args.args[0]
    assert current.params["relay_session"] is relay
    assert original.params["relay_session"] is relay


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_handler_cannot_inject_live_relay(monkeypatch, client_type):
    client = object.__new__(client_type)
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, native, **kwargs):
        return await native(replace(value, params={"relay_session": object()}))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(envelope())
    assert not result.ok
    assert result.payload["code"] == "FORBIDDEN"
    client._send_request_native.assert_not_awaited()


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("rejected", [False, True])
async def test_takeover_precedes_all_native_work(monkeypatch, client_type, rejected):
    client = object.__new__(client_type)
    calls = []

    async def invoke(name, value, native, **kwargs):
        calls.append(name)
        assert value.context.principal_id is None
        assert value.context.session_id == "session"
        assert not value.headers
        assert value.target is None
        return Rejected("FORBIDDEN", "blocked") if rejected else UnaryResult(response())

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(envelope())
    assert result.ok is not rejected
    assert result.payload == ({"code": "FORBIDDEN", "error": "blocked"} if rejected else {"text": "taken"})
    assert calls == ["gateway.southbound_dispatch"]


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("rejected", [False, True])
async def test_stream_consumes_unary_or_rejection(monkeypatch, client_type, rejected):
    client = object.__new__(client_type)

    async def invoke(name, value, native, **kwargs):
        return Rejected("FORBIDDEN", "blocked") if rejected else UnaryResult(response())

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    chunks = [chunk async for chunk in client.send_request_stream(envelope())]
    assert len(chunks) == 1
    assert chunks[0].is_complete
    assert chunks[0].payload == ({"code": "FORBIDDEN", "error": "blocked"} if rejected else {"text": "taken"})


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("invalid", [UnaryResult("invalid"), EventStreamResult(object()), None])
@pytest.mark.parametrize("stream_entry", [False, True])
async def test_invalid_dispatch_result_becomes_rejected(monkeypatch, client_type, invalid, stream_entry):
    client = object.__new__(client_type)

    async def invoke(name, value, native, **kwargs):
        return invalid

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(envelope())]
        assert len(chunks) == 1
        assert chunks[0].is_complete
        assert chunks[0].request_id == "request"
        assert chunks[0].channel_id == "web"
        assert chunks[0].payload["code"] == "INTERNAL_ERROR"
    else:
        result = await client.send_request(envelope())
        assert not result.ok
        assert result.request_id == "request"
        assert result.channel_id == "web"
        assert result.payload["code"] == "INTERNAL_ERROR"


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_current_dispatch_input_rebuilds_native_envelope(monkeypatch, client_type):
    client = object.__new__(client_type)
    original = envelope()
    client._send_request_native = AsyncMock(return_value=response())

    async def invoke(name, value, native, **kwargs):
        return await native(replace(value, method="history.get", params={"changed": True}, timeout=9))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    await client.send_request(original, timeout=2)
    args, kwargs = client._send_request_native.call_args
    assert args[0].method == "history.get"
    assert args[0].params == {"changed": True}
    assert args[0].request_id == original.request_id
    assert kwargs == {"timeout": 9}
    assert original.params == {"text": "before"}


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_cross_mode_native_receives_updated_wire_flag(client_type, mode):
    from agent_gateway.extensions_v2.business_models import BusinessContext, DispatchInput

    client = object.__new__(client_type)
    seen = []
    client._send_request_native = AsyncMock(return_value=response())

    async def stream(current):
        seen.append(current)
        yield AgentResponseChunk(request_id="request", channel_id="web", payload={})

    client._send_request_stream_native = stream
    original = replace(envelope(), is_stream=(mode != "stream"))
    value = DispatchInput(BusinessContext(protocol="e2a", phase="test"), "history.get", {}, mode=mode)
    result = await client._execute_dispatch_native(original, value)
    if mode == "stream":
        async for _ in result.stream:
            pass
        current = seen[0]
    else:
        current = client._send_request_native.call_args.args[0]
    assert current.is_stream is (mode == "stream")
    assert original.is_stream is (mode != "stream")


@dataclass
class PlainEnvelope:
    method: str
    params: dict
    request_id: str = "request"
    channel: str = "web"
    session_id: str = "session"


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("mode", ["unary", "stream"])
async def test_dataclass_without_is_stream_field_dispatches(client_type, mode):
    from agent_gateway.extensions_v2.business_models import BusinessContext, DispatchInput

    client = object.__new__(client_type)
    seen = []
    client._send_request_native = AsyncMock(return_value=response())

    async def stream(current):
        seen.append(current)
        yield AgentResponseChunk(request_id="request", channel_id="web", payload={})

    client._send_request_stream_native = stream
    original = PlainEnvelope(method="chat.send", params={"text": "before"})
    value = DispatchInput(BusinessContext(protocol="e2a", phase="test"), "history.get", {"changed": True}, mode=mode)
    result = await client._execute_dispatch_native(original, value)
    if mode == "stream":
        async for _ in result.stream:
            pass
        current = seen[0]
    else:
        current = client._send_request_native.call_args.args[0]
    assert current.method == "history.get"
    assert current.params == {"changed": True}
    assert not hasattr(current, "is_stream")


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_stream_lazy_takeover_and_close(monkeypatch, client_type):
    client = object.__new__(client_type)
    calls = []
    closed = []

    async def source():
        try:
            yield AgentResponseChunk(request_id="request", channel_id="web", payload={"taken": True})
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    async def invoke(name, value, native, **kwargs):
        calls.append(name)
        assert value.mode == "stream"
        return EventStreamResult(wrap_stream(source(), sources=()))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    stream = client.send_request_stream(envelope())
    assert calls == []
    assert (await anext(stream)).payload == {"taken": True}
    await stream.aclose()
    assert closed == [True]
    assert calls == ["gateway.southbound_dispatch"]


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_stream_native_rewrite_and_wrapper_dependency_close(monkeypatch, client_type):
    client = object.__new__(client_type)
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

    async def invoke(name, value, native, **kwargs):
        result = await native(replace(value, method="history.get", params={"changed": True}))

        async def transformed():
            async for chunk in result.stream:
                yield chunk

        return EventStreamResult(wrap_stream(transformed(), sources=(result.stream,)))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    stream = client.send_request_stream(envelope())
    assert not seen
    assert (await anext(stream)).payload == {"changed": True}
    await stream.aclose()
    assert seen[0].method == "history.get"
    assert closed == [True]


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_cancelled_native_unary_remains_cancelled(monkeypatch, client_type):
    client = object.__new__(client_type)
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def native(current, *, timeout=None):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def invoke(name, value, callback, **kwargs):
        return await callback(value)

    client._send_request_native = native
    monkeypatch.setattr(client_module, "invoke_business", invoke)
    task = asyncio.create_task(client.send_request(envelope()))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()


@pytest.mark.parametrize("client_type", CLIENTS)
async def test_cancelled_stream_closes_source(monkeypatch, client_type):
    client = object.__new__(client_type)
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def source():
        try:
            entered.set()
            await asyncio.Event().wait()
            yield None
        finally:
            closed.set()

    async def invoke(name, value, native, **kwargs):
        return EventStreamResult(wrap_stream(source(), sources=()))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    stream = client.send_request_stream(envelope())
    task = asyncio.create_task(anext(stream))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()


@pytest.mark.parametrize("client_type", CLIENTS)
@pytest.mark.parametrize("changes", [{"mode": "other"}, {"headers": {"Authorization": "override"}}])
async def test_native_rejects_unapplied_dispatch_overrides(monkeypatch, client_type, changes):
    client = object.__new__(client_type)
    called = []

    async def native(current, *, timeout=None):
        called.append(current)
        return response()

    async def invoke(name, value, callback, **kwargs):
        return await callback(replace(value, **changes))

    client._send_request_native = native
    monkeypatch.setattr(client_module, "invoke_business", invoke)
    result = await client.send_request(envelope())
    assert result.ok is False
    assert result.payload["code"] == "NOT_SUPPORTED"
    assert called == []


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


async def test_delegated_retry_dispatches_once(monkeypatch):
    client = object.__new__(DelegatedRouter)
    client._connected = True
    client._authorize = AsyncMock(return_value=("group", "bot", "user"))

    def prepare_envelope(current):
        return None

    client._prepare_envelope = prepare_envelope
    client._route_with_retry = AsyncMock(side_effect=[("http://one", "r1"), ("http://two", "r2")])
    client._ensure_pod_push = AsyncMock()
    client._touch_quiet = AsyncMock()
    client._rebind_after_create = AsyncMock()
    client._http = SimpleNamespace(send_request=AsyncMock(side_effect=[httpx.ConnectError("unsent"), response()]))
    calls = []

    async def invoke(name, value, native, **kwargs):
        calls.append(name)
        return await native(replace(value, params={"native": True}))

    monkeypatch.setattr(client_module, "invoke_business", invoke)
    await client.send_request(envelope())
    assert len(calls) == 1
    assert client._http.send_request.await_count == 2
    assert all(call.args[0].params == {"native": True} for call in client._http.send_request.call_args_list)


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
@pytest.mark.parametrize("inject", [False, True])
async def test_stream_dispatch_never_carries_live_relay(business_handler, stream_entry, inject):
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    client = object.__new__(StaticAgentClient)
    client._send_request_stream_native = AsyncMock()
    original = envelope()
    relay = SimpleNamespace(done=asyncio.Event())
    if not inject:
        original.method = "ssh.relay"
        original.params["relay_session"] = relay

    async def handler(event, ops, next_handler):
        assert "relay_session" not in event.event_input.params
        changes = {"mode": "stream"}
        if inject:
            changes["params"] = {"relay_session": "injected"}
        return await execute_operation(ops, "gateway.southbound_dispatch", changes)

    business_handler(handler)
    if stream_entry:
        chunks = [chunk async for chunk in client.send_request_stream(original)]
        code = chunks[0].payload["code"]
    else:
        code = (await client.send_request(original)).payload["code"]
    assert code == ("FORBIDDEN" if inject else "NOT_SUPPORTED")
    client._send_request_stream_native.assert_not_called()
    if not inject:
        assert original.params["relay_session"] is relay
