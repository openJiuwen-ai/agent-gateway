# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from contextlib import aclosing
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from e2a.models import E2AEnvelope

from agent_gateway.southbound.contracts import ConnectionTarget, DeliveryState, TransportError, TransportKind
from agent_gateway.southbound.data.connection_pool import ConnectionPool
from agent_gateway.southbound.data.http_sse import HttpSseConnection
from agent_gateway.southbound.data.push_hub import EndpointPushPool, sourced_push_handler
from agent_gateway.southbound.data.rest_map import HttpMethodNotHandled, RestAssemblyError
from agent_gateway.southbound.data.transport import AgentDataTransport


@pytest.mark.asyncio
async def test_pool_coalesces_connect_but_not_different_generations():
    first = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent", "id", "1")
    second = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent", "id", "2")
    factory = AsyncMock(side_effect=lambda _: object())
    close = AsyncMock()
    pool = ConnectionPool(factory, close)
    await pool.start()
    a, b, c = await asyncio.gather(pool.get(first), pool.get(first), pool.get(second))
    assert a is b and a is not c
    assert factory.await_count == 2
    await pool.close()
    await pool.close()
    assert close.await_count == 2
    with pytest.raises(RuntimeError):
        await pool.get(first)


@pytest.mark.asyncio
async def test_cancelled_pool_waiter_does_not_cancel_other_waiter():
    target = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent")
    started, release = asyncio.Event(), asyncio.Event()
    async def factory(_):
        started.set()
        await release.wait()
        return object()
    close = AsyncMock()
    pool = ConnectionPool(factory, close)
    await pool.start()
    first = asyncio.create_task(pool.get(target))
    await started.wait()
    second = asyncio.create_task(pool.get(target))
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await second is pool.peek(target)
    await pool.close()
    close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("whole_pool", [False, True])
async def test_cancelled_retirement_fences_reuse_until_disconnect_finishes(whole_pool):
    target = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent")
    entered, release = asyncio.Event(), asyncio.Event()
    events = []

    async def connect(_):
        events.append("open")
        return object()

    async def disconnect(_):
        entered.set()
        await release.wait()
        events.append("closed")

    pool = ConnectionPool(connect, disconnect)
    await pool.start()
    old = await pool.get(target)
    retiring = asyncio.create_task(pool.close() if whole_pool else pool.disconnect(target))
    await asyncio.wait_for(entered.wait(), 2)
    retiring.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(retiring, 2)
    assert pool.peek(target) is None

    async def reopen():
        if whole_pool:
            await pool.start()
            events.append("start")
        return await pool.get(target)

    try:
        queued = asyncio.create_task(pool.close())
        await asyncio.sleep(0)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(queued, 2)
        opening = asyncio.create_task(reopen())
        await asyncio.sleep(0)
        assert events == ["open"]
    finally:
        release.set()
    assert await asyncio.wait_for(opening, 2) is not old
    assert events == (["open", "closed", "start", "open"] if whole_pool else ["open", "closed", "open"])
    await pool.close()


@pytest.mark.asyncio
async def test_cancelled_retirement_leaves_setup_rollback_with_the_factory(monkeypatch):
    target = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent")
    entered, rollback, release = (asyncio.Event() for _ in range(3))
    cleaned = asyncio.Event()

    async def connect(_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            rollback.set()
            await release.wait()
            cleaned.set()

    transport = AgentDataTransport()
    monkeypatch.setattr(transport._pool, "_connect", connect)
    await transport.start()
    sending = asyncio.create_task(transport.send_request(target, E2AEnvelope(method="session.list", request_id="r")))
    await asyncio.wait_for(entered.wait(), 2)
    retiring = asyncio.create_task(transport.disconnect(target))
    try:
        await asyncio.wait_for(rollback.wait(), 2)
        retiring.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(retiring, 2)
    finally:
        release.set()
        await asyncio.wait_for(transport.close(), 2)
    with pytest.raises(TransportError) as caught:
        await asyncio.wait_for(sending, 2)
    assert caught.value.delivery is DeliveryState.NOT_SENT
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_retirement_drains_all_targets_before_reporting_first_error():
    first = ConnectionTarget(TransportKind.WEBSOCKET, "ws://one")
    second = ConnectionTarget(TransportKind.WEBSOCKET, "ws://two")
    started, release = asyncio.Event(), asyncio.Event()
    failures = {first: OSError("first"), second: OSError("second")}

    async def disconnect(target):
        if target == first:
            await release.wait()
        else:
            started.set()
        raise failures[target]

    pool = ConnectionPool(AsyncMock(side_effect=lambda target: target), disconnect)
    await pool.start()
    await pool.get(first)
    await pool.get(second)
    stopping = asyncio.create_task(pool.close())
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not stopping.done()
    finally:
        release.set()
    with pytest.raises(OSError) as caught:
        await asyncio.wait_for(stopping, 2)
    assert caught.value is failures[first]
    await pool.close()


@pytest.mark.asyncio
async def test_cancelled_retirement_reports_late_failure_without_leaking_details(caplog):
    target = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent")
    entered, release = asyncio.Event(), asyncio.Event()

    async def disconnect(_):
        entered.set()
        await release.wait()
        raise OSError("private detail")

    pool = ConnectionPool(AsyncMock(return_value=object()), disconnect)
    await pool.start()
    await pool.get(target)
    retiring = asyncio.create_task(pool.disconnect(target))
    await asyncio.wait_for(entered.wait(), 2)
    retiring.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(retiring, 2)
    finally:
        release.set()
        await asyncio.wait_for(pool.close(), 2)
    assert "OSError" in caplog.text
    assert "private detail" not in caplog.text


@pytest.mark.asyncio
async def test_http_transport_unary_and_stream_preserve_wire_and_source(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "ab" * 32)
    spoofed = HttpSseConnection(extra_headers={"x-AGENT-rpc-Token": "spoof"})
    assert spoofed._request_headers() == {"X-Agent-RPC-Token": "ab" * 32}
    profile = Mock()
    profile.headers.return_value = {"binding": "test"}
    assert HttpSseConnection(link_profile=profile)._request_headers() == {"binding": "test"}
    target = ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", "pod")
    async def respond(request):
        assert request.headers.get_list("x-agent-rpc-token") == ["ab" * 32]
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"ok": True})
        if request.method == "GET":
            return httpx.Response(200, json={"ok": True, "data": {"value": 1}})
        return httpx.Response(200, text='data: {"ok": true, "request_id": "r", "payload": {"value": 2}}\n\n')
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        connection = HttpSseConnection(http_client=http)
        await connection.connect(target.endpoint)
        transport = AgentDataTransport()
        monkeypatch.setattr(transport._pool, "_connect", AsyncMock(return_value=connection))
        await transport.start()
        result = await transport.send_request(target, E2AEnvelope(method="session.list", request_id="r"))
        assert result.payload.payload == {"value": 1}
        assert result.source.target is target
        async with aclosing(transport.send_request_stream(target, E2AEnvelope(
            method="chat.send", request_id="r", session_id="s",
        ))) as stream:
            chunk = await anext(stream)
            assert chunk.payload.payload == {"value": 2}
            assert chunk.source.target is target
        await transport.close()
        assert not http.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", ["retry", "disconnect"])
async def test_old_expiry_cannot_clear_reused_stream_id(monkeypatch, reset):
    loop = asyncio.get_running_loop()
    now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)

    async def advance(seconds):
        nonlocal now
        await asyncio.sleep(0)
        now += seconds
        # Run all earlier deadlines before probing the stream again.
        reached = asyncio.Event()
        loop.call_at(now, reached.set)
        await reached.wait()

    async def respond(request):
        if request.url.host == "unavailable":
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(200, text=(
            'data: {"ok": true, "request_id": "shared"}\n\n'
            'data: {"ok": true, "request_id": "other"}\n\n'
        ))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = HttpSseConnection(http_client=http)

        async def read(rid, url="http://pod"):
            envelope = E2AEnvelope(method="chat.send", request_id=rid, session_id="s")
            return [chunk.request_id async for chunk in client.send_request_stream(envelope, base_url=url)]

        try:
            with pytest.raises(httpx.ConnectError):
                await read("shared", "http://unavailable")
            if reset == "retry":
                await client.clear_stream_cancelled("shared")
            else:
                await client.disconnect()
            await advance(1)
            assert await read("shared") == ["shared", "other"]
            await advance(1.5)
            assert await read("peer") == ["other"]
            await advance(1)
            assert await read("next") == ["shared", "other"]
        finally:
            await client.disconnect()
        assert not http.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "expected_code"),
    [
        (HttpMethodNotHandled("unsupported method"), "HTTP_METHOD_NOT_HANDLED"),
        (RestAssemblyError("missing path param"), "BAD_REQUEST"),
    ],
)
async def test_http_sse_rest_preparation_errors_map_consistently_for_unary_and_stream(
    raised, expected_code, monkeypatch,
):
    connection = HttpSseConnection()
    monkeypatch.setattr(connection, "_resolve_api_root", lambda _base=None: "http://pod/api/v1")
    monkeypatch.setattr(connection, "_assemble_request", AsyncMock(side_effect=raised))

    unary_resp = await connection.send_request(E2AEnvelope(method="custom.op", request_id="req-u", channel="web"))
    assert unary_resp.ok is False
    assert unary_resp.payload["code"] == expected_code

    stream = connection.send_request_stream(E2AEnvelope(method="custom.op", request_id="req-s", channel="web"))
    chunks = [chunk async for chunk in stream]
    assert len(chunks) == 1
    assert chunks[0].is_complete is True
    assert chunks[0].payload["code"] == expected_code


@pytest.mark.asyncio
async def test_connection_failure_not_sent_and_push_origin_preserved(monkeypatch):
    target = ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", "pod")
    transport = AgentDataTransport()
    monkeypatch.setattr(transport._pool, "_connect", AsyncMock(side_effect=OSError("unavailable")))
    await transport.start()
    with pytest.raises(TransportError) as caught:
        await transport.send_request(target, E2AEnvelope(method="session.list", request_id="r"))
    assert caught.value.delivery is DeliveryState.NOT_SENT
    assert isinstance(caught.value.__cause__, OSError)
    await transport.close()
    handler = AsyncMock()
    wire = {"request_id": "rpc", "session_id": "s"}
    await sourced_push_handler(target, handler)(wire)
    pushed = handler.await_args.args[0]
    assert pushed.payload is wire
    assert pushed.source.target is target
    assert pushed.source.request_id == "rpc"


@pytest.mark.asyncio
async def test_runtime_push_pool_drops_only_matching_connection():
    first, second = AsyncMock(), AsyncMock()
    first._running = second._running = True
    clients = iter((first, second))
    pool = EndpointPushPool(lambda: next(clients))
    pool.start()
    handler = AsyncMock()
    await asyncio.gather(pool.ensure("http://pod", handler), pool.ensure("http://pod", handler))
    first.connect.assert_awaited_once()
    first._running = False
    await pool.ensure("http://pod", handler)
    await pool._drop("http://pod", first)
    assert pool.clients["http://pod"] is second
    first.disconnect.assert_awaited_once()
    await pool.close()
    second.disconnect.assert_awaited_once()
    assert await pool.endpoints() == []


@pytest.mark.parametrize("stop_first", [True, False])
async def test_runtime_shutdown_waits_for_rollback_without_cancelling_it_twice(stop_first):
    waiting, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def ready():
        waiting.set()
        if stop_first:
            await asyncio.Event().wait()
        raise OSError("subscription failed")

    async def disconnect():
        cleaning.set()
        await release.wait()

    push = Mock(connect=AsyncMock(), wait_push_ready=ready, disconnect=AsyncMock(side_effect=disconnect))
    pool = EndpointPushPool(lambda: push)
    pool.start()
    request = asyncio.create_task(pool.ensure("http://pod", AsyncMock()))
    closing = []
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        closing.append(asyncio.create_task(pool.close()))
        await asyncio.wait_for(cleaning.wait(), 2)
        closing.append(asyncio.create_task(pool.close()))
        await asyncio.sleep(0)
        closing[0].cancel()
        await asyncio.gather(closing[0], return_exceptions=True)
        assert not request.done()
        assert not closing[1].done()
        release.set()
        with pytest.raises(asyncio.CancelledError if stop_first else OSError):
            await request
        await closing[1]
        push.disconnect.assert_awaited_once()
        assert await pool.endpoints() == []
        with pytest.raises(RuntimeError, match="not connected"):
            await pool.ensure("http://pod", AsyncMock())
    finally:
        release.set()
        await asyncio.gather(request, *closing, return_exceptions=True)


async def test_runtime_shutdown_during_stale_cleanup_does_not_admit_the_send():
    cleaning, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def disconnect():
        cleaning.set()
        await release.wait()
        cleaned.set()

    stale = Mock(_running=False, disconnect=disconnect)
    fresh = Mock(connect=AsyncMock(), wait_push_ready=AsyncMock(), disconnect=AsyncMock())
    pool = EndpointPushPool(lambda: fresh)
    pool.start()
    pool.clients["http://pod"] = stale
    request = asyncio.create_task(pool.ensure("http://pod", AsyncMock()))
    try:
        await asyncio.wait_for(cleaning.wait(), 2)
        stopping = asyncio.create_task(pool.close())
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(RuntimeError, match="client not connected"):
        await request
    await stopping
    assert not request.cancelled()
    assert cleaned.is_set()
    fresh.disconnect.assert_awaited_once()
    pool.start()
    await pool.ensure("http://pod", AsyncMock())
    await pool.close()
    assert fresh.disconnect.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("stream", [False, True])
async def test_http_target_status_preserves_transport_failure(status, stream, monkeypatch):
    target = ConnectionTarget(TransportKind.HTTP_SSE, "http://pod", "pod")

    async def respond(request):
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(status, json={"ok": False})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        connection = HttpSseConnection(http_client=http)
        await connection.connect(target.endpoint)
        transport = AgentDataTransport()
        monkeypatch.setattr(transport._pool, "_connect", AsyncMock(return_value=connection))
        await transport.start()
        envelope = E2AEnvelope(method="chat.send" if stream else "session.list", request_id="r", session_id="s")
        with pytest.raises(TransportError) as caught:
            if stream:
                async for _ in transport.send_request_stream(target, envelope):
                    pass
            else:
                await transport.send_request(target, envelope)
        assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)
        assert caught.value.__cause__.response.status_code == status
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", [False, True])
async def test_pool_retirement_reports_not_sent_to_waiter(retire, monkeypatch):
    target = ConnectionTarget(TransportKind.WEBSOCKET, "ws://agent")
    started = asyncio.Event()

    async def connect(_):
        started.set()
        await asyncio.Event().wait()

    transport = AgentDataTransport()
    monkeypatch.setattr(transport._pool, "_connect", connect)
    await transport.start()
    task = asyncio.create_task(transport.send_request(target, E2AEnvelope(method="session.list", request_id="r")))
    await asyncio.wait_for(started.wait(), timeout=2)
    if retire:
        await transport.disconnect(target)
    else:
        await transport.close()
    with pytest.raises(TransportError) as caught:
        await asyncio.wait_for(task, timeout=2)
    assert caught.value.delivery is DeliveryState.NOT_SENT
    await transport.close()
