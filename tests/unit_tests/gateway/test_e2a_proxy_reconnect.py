# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Requests through the proxy must recover a dropped AgentServer transport."""

import asyncio
import json

import pytest
from websockets.exceptions import ConnectionClosedError

from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_response_for_wire
from e2a.message import ReqMethod
from agent_gateway.southbound.data.websocket import RequestNotSentError, WebSocketConnection
from agent_gateway.routing.e2a_proxy import fetch_agent_unary, proxy_unary_request


class Channel:
    channel_id = "web"

    def __init__(self):
        self.responses = []

    async def send_response(self, ws, req_id, **response):
        self.responses.append(response)


async def invoke(client, entry, request_id="create", timeout=1):
    if entry == "fetch":
        return await fetch_agent_unary(
            agent_client=client, req_method=ReqMethod.SESSION_CREATE,
            params={}, session_id=None, user_id=None, channel_id="web",
            timeout_seconds=timeout,
        )
    channel = Channel()
    await proxy_unary_request(
        channel=channel, agent_client=client, ws=object(), req_id=request_id,
        params={}, session_id=None, user_id=None,
        req_method=ReqMethod.SESSION_CREATE, timeout_seconds=timeout,
    )
    response = channel.responses[-1]
    return response["ok"], response.get("payload") or response


class Socket:
    def __init__(self, ack_gate=None):
        self.frames = asyncio.Queue()
        self.frames.put_nowait(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }))
        self.ack_gate = ack_gate
        self.reading_ack = asyncio.Event()
        self.reading_data = asyncio.Event()
        self.sent = []
        self.closed = False

    async def recv(self):
        if not self.reading_ack.is_set():
            self.reading_ack.set()
            if self.ack_gate is not None:
                await self.ack_gate.wait()
        else:
            self.reading_data.set()
        frame = await self.frames.get()
        if isinstance(frame, Exception):
            raise frame
        return frame

    async def send(self, raw):
        request = json.loads(raw)
        self.sent.append(request)
        self.frames.put_nowait(json.dumps(encode_agent_response_for_wire(
            AgentResponse(request["request_id"], request["channel"], payload={"created": True}),
            response_id=request["request_id"],
        )))

    async def close(self):
        self.closed = True


class Transport:
    def __init__(self):
        self.calls = []
        self.sockets = []
        self.error = None
        self.ack_gate = None

    async def connect(self, uri, **kwargs):
        self.calls.append((uri, kwargs))
        if self.error:
            raise self.error
        socket = Socket(self.ack_gate)
        self.sockets.append(socket)
        return socket


@pytest.fixture
def transport(monkeypatch):
    value = Transport()
    monkeypatch.setattr("websockets.legacy.client.connect", value.connect)
    return value


async def drop(client, socket):
    socket.frames.put_nowait(ConnectionClosedError(None, None))
    await asyncio.wait_for(client._receiver_task, 1)
    assert not client.server_ready


def _connection_identity(call):
    """Ignore the request trace a reconnect is expected to add."""
    uri, kwargs = call
    headers = {
        name: value
        for name, value in dict(kwargs.get("extra_headers") or []).items()
        if name.lower() not in {"traceparent", "tracestate", "x-trace-id"}
    }
    stable = {key: value for key, value in kwargs.items() if key != "extra_headers"}
    return uri, stable, headers


@pytest.mark.parametrize("entry", ["proxy", "fetch"])
async def test_proxy_recovers_after_disconnect_without_replaying_requests(transport, entry):
    client = WebSocketConnection()
    try:
        await client.connect("ws://agentserver:18092", extra_headers={"Authorization": "Bearer test"})
        assert (await invoke(client, entry))[0]
        await drop(client, transport.sockets[0])
        assert (await invoke(client, entry))[0]
        assert _connection_identity(transport.calls[0]) == _connection_identity(transport.calls[1])
        assert [len(ws.sent) for ws in transport.sockets] == [1, 1]
        assert client.server_ready
    finally:
        await client.disconnect()


@pytest.mark.parametrize("entry", ["proxy", "fetch"])
async def test_real_server_restart_recovers_through_proxy(entry):
    from http import HTTPStatus
    from websockets.legacy.server import serve

    headers, requests = [], []

    async def authenticate(path, received):
        headers.append(received.get("Authorization"))
        if received.get("Authorization") != "Bearer test":
            return HTTPStatus.UNAUTHORIZED, [], b"unauthorized"
        return None

    async def server(ws, path):
        await ws.send(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }))
        async for raw in ws:
            request = json.loads(raw)
            requests.append(request)
            await ws.send(json.dumps(encode_agent_response_for_wire(
                AgentResponse(request["request_id"], request["channel"], payload={"created": True}),
                response_id=request["request_id"],
            )))

    client = WebSocketConnection()
    try:
        async with serve(server, "127.0.0.1", 0, process_request=authenticate) as listener:
            port = listener.sockets[0].getsockname()[1]
            await client.connect(f"ws://127.0.0.1:{port}/agent/ws", extra_headers={
                "Authorization": "Bearer test",
            })
            assert (await invoke(client, entry, "before-restart"))[0]
            receiver = client._receiver_task
        await asyncio.wait_for(receiver, 2)
        assert not client.server_ready
        # Rebind the same endpoint, preserving the Gateway client instance.
        async with serve(server, "127.0.0.1", port, process_request=authenticate):
            assert (await invoke(client, entry, "after-restart"))[0]
            assert client.server_ready
            assert headers == ["Bearer test", "Bearer test"]
            assert len(requests) == 2
    finally:
        await client.disconnect()


async def test_inflight_request_is_not_replayed_after_disconnect(transport):
    client = WebSocketConnection()
    try:
        await client.connect("ws://agentserver:18092")
        socket = transport.sockets[0]

        async def send_then_drop(raw):
            socket.sent.append(json.loads(raw))
            socket.frames.put_nowait(ConnectionClosedError(None, None))

        socket.send = send_then_drop
        ok, payload = await invoke(client, "proxy", "interrupted")
        assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
        assert len(transport.calls) == 1
        assert (await invoke(client, "proxy", "new-request"))[0]
        assert [[request["request_id"] for request in ws.sent] for ws in transport.sockets] == [
            ["interrupted"], ["new-request"],
        ]
    finally:
        await client.disconnect()


@pytest.mark.parametrize("explicit", [False, True])
async def test_late_send_failure_does_not_reset_replacement(transport, explicit):
    client = WebSocketConnection()
    notifications = asyncio.Queue()
    client.set_disconnect_handler(notifications.put)
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_failure(raw):
        started.set()
        await release.wait()
        raise OSError("old send failed")

    await client.connect("ws://agent")
    old = transport.sockets[0]
    old.send = delayed_failure
    request = asyncio.create_task(invoke(client, "proxy", "old", timeout=None))
    try:
        async with asyncio.timeout(2):
            await started.wait()
            if explicit:
                await client.disconnect()
            else:
                await drop(client, old)
                assert isinstance(await notifications.get(), ConnectionClosedError)
            await client.connect("ws://agent")
            release.set()
            ok, payload = await request
            assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
            assert client.socket_connected and client.server_ready
            assert (await invoke(client, "proxy", "new"))[0]
            assert len(transport.calls) == 2
            assert [item["request_id"] for item in transport.sockets[-1].sent] == ["new"]
    finally:
        release.set()
        await asyncio.gather(request, return_exceptions=True)
        await asyncio.wait_for(asyncio.create_task(client.disconnect()), 1)
    assert notifications.empty()


async def test_late_receive_failure_does_not_fail_reconnected_request(transport):
    client = WebSocketConnection()
    notifications = asyncio.Queue()
    client.set_disconnect_handler(notifications.put)
    await client.connect("ws://agent")
    old = transport.sockets[0]
    receiver = client._receiver_task
    error = OSError("old send failed")

    async def fail_send(raw):
        raise error

    async def send_with_late_close(raw):
        old.frames.put_nowait(ConnectionClosedError(None, None))
        await receiver
        await send(raw)

    try:
        async with asyncio.timeout(2):
            await old.reading_data.wait()
            old.send = fail_send
            ok, payload = await invoke(client, "proxy", "old")
            assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
            assert await notifications.get() is error
            assert (await invoke(client, "proxy", "reconnect"))[0]
            replacement = transport.sockets[-1]
            send = replacement.send
            replacement.send = send_with_late_close
            assert (await invoke(client, "proxy", "new"))[0]
            assert [item["request_id"] for item in replacement.sent] == ["reconnect", "new"]
            assert len(transport.calls) == 2
            await drop(client, replacement)
            assert isinstance(await notifications.get(), ConnectionClosedError)
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        await asyncio.wait_for(asyncio.create_task(client.disconnect()), 1)
    assert notifications.empty()


@pytest.mark.parametrize("entry", ["proxy", "fetch"])
async def test_proxy_retries_on_next_request_after_connection_refused(transport, entry):
    client = WebSocketConnection()
    try:
        await client.connect("ws://agentserver:18092")
        await drop(client, transport.sockets[0])
        transport.error = ConnectionRefusedError("backend still restarting")
        ok, payload = await invoke(client, entry)
        assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
        assert len(transport.calls) == 2
        transport.error = None
        assert (await invoke(client, entry))[0]
        assert len(transport.calls) == 3
        assert sum(len(ws.sent) for ws in transport.sockets) == 1
    finally:
        await client.disconnect()


@pytest.mark.parametrize("entry", ["proxy", "fetch"])
async def test_explicit_disconnect_after_transport_loss_disables_reconnect(transport, entry):
    client = WebSocketConnection()
    await client.connect("ws://agentserver:18092")
    await drop(client, transport.sockets[0])
    await client.disconnect()
    ok, payload = await invoke(client, entry)
    assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
    assert len(transport.calls) == 1
    assert not client.can_reconnect


@pytest.mark.parametrize("refused", [False, True])
async def test_disconnect_retires_pending_dial_without_restoring_headers(transport, monkeypatch, refused):
    client = WebSocketConnection()
    await client.connect("ws://old", extra_headers={"Authorization": "Bearer old"})
    await drop(client, transport.sockets[0])
    started, release = asyncio.Event(), asyncio.Event()

    async def dial(uri, **kwargs):
        started.set()
        await release.wait()
        if refused:
            raise ConnectionRefusedError("unavailable")
        return await transport.connect(uri, **kwargs)

    monkeypatch.setattr("websockets.legacy.client.connect", dial)
    request = asyncio.create_task(invoke(client, "proxy", "old"))
    try:
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(client.disconnect(), 1)
        release.set()
        ok, payload = await asyncio.wait_for(request, 2)
        assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
        assert not client.can_reconnect and not client.server_ready and not client.socket_connected
        assert not client._extra_headers
        if not refused:
            assert transport.sockets[-1].closed and not transport.sockets[-1].sent
    finally:
        release.set()
        await asyncio.gather(request, return_exceptions=True)
        await client.disconnect()


@pytest.mark.parametrize("stage", ["dial", "ack"])
async def test_transport_loss_during_reconnect_keeps_next_request_recoverable(transport, monkeypatch, stage):
    client = WebSocketConnection()
    await client.connect("ws://old", extra_headers={"Authorization": "Bearer old"})
    await drop(client, transport.sockets[0])
    started, release = asyncio.Event(), asyncio.Event()

    async def dial(uri, **kwargs):
        if stage == "dial":
            started.set()
            await release.wait()
        return await transport.connect(uri, **kwargs)

    if stage == "ack":
        transport.ack_gate = release
    monkeypatch.setattr("websockets.legacy.client.connect", dial)
    generation = client._connection_generation
    request = asyncio.create_task(invoke(client, "proxy", "retired"))
    try:
        async with asyncio.timeout(3):
            if stage == "dial":
                await started.wait()
            else:
                while len(transport.sockets) < 2:
                    await asyncio.sleep(0)
                await transport.sockets[1].reading_ack.wait()
            await client._stop_receiver_after_fatal_error(ConnectionClosedError(None, None), generation)
            release.set()
            assert not (await request)[0]
            assert transport.sockets[1].closed and not transport.sockets[1].sent
            assert client.can_reconnect
            assert (await invoke(client, "proxy", "retry"))[0]
            assert _connection_identity(transport.calls[0]) == _connection_identity(transport.calls[-1])
    finally:
        release.set()
        await asyncio.gather(request, return_exceptions=True)
        await client.disconnect()


async def test_retired_ack_and_waiter_cannot_use_replacement_connection(transport):
    client = WebSocketConnection()
    await client.connect("ws://old")
    await drop(client, transport.sockets[0])
    gate = transport.ack_gate = asyncio.Event()
    waiting = asyncio.Event()
    snapshots = []
    client.runtime_state_handler = lambda payload, snapshot: snapshots.append(snapshot)

    async def send(rid):
        if rid == "waiter":
            waiting.set()
        await client.send_request(E2AEnvelope(request_id=rid, channel="web", method="session.list"), timeout=1)

    tasks = [asyncio.create_task(send("leader"))]
    replacement_receiver = None
    try:
        async with asyncio.timeout(2):
            while len(transport.sockets) < 2:
                await asyncio.sleep(0)
            old = transport.sockets[-1]
            await old.reading_ack.wait()
            tasks.append(asyncio.create_task(send("waiter")))
            await waiting.wait()
            await client.disconnect()
            transport.ack_gate = None
            await client.connect("ws://new")
            replacement = transport.sockets[-1]
            replacement_receiver = client._receiver_task
            gate.set()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(exc, RequestNotSentError) for exc in outcomes)
            assert old.closed and not old.sent and not replacement.sent
            assert snapshots == [True]
            assert client._receiver_task is replacement_receiver
            assert (await invoke(client, "proxy", "new"))[0]
            assert [item["request_id"] for item in replacement.sent] == ["new"]
    finally:
        gate.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.disconnect()
        if replacement_receiver is not None:
            replacement_receiver.cancel()
            await asyncio.gather(replacement_receiver, return_exceptions=True)


async def test_waiter_can_retry_cancelled_handshake_in_same_generation(transport):
    client = WebSocketConnection()
    await client.connect("ws://agent", extra_headers={"Authorization": "Bearer current"})
    await drop(client, transport.sockets[0])
    transport.ack_gate = asyncio.Event()
    leader = asyncio.create_task(invoke(client, "proxy", "leader", timeout=None))
    try:
        async with asyncio.timeout(2):
            while len(transport.sockets) < 2:
                await asyncio.sleep(0)
            partial = transport.sockets[-1]
            await partial.reading_ack.wait()
            transport.ack_gate = None
            asyncio.get_running_loop().call_soon(leader.cancel)
            response = await client.send_request(E2AEnvelope(
                request_id="waiter", channel="web", method="session.list",
            ), timeout=1)
            assert response.ok and partial.closed and not partial.sent
            assert len(transport.calls) == 3
            assert _connection_identity(transport.calls[0]) == _connection_identity(transport.calls[2])
            assert [item["request_id"] for item in transport.sockets[-1].sent] == ["waiter"]
    finally:
        leader.cancel()
        await asyncio.gather(leader, return_exceptions=True)
        await client.disconnect()


async def test_explicit_disconnect_during_cancel_cleanup_keeps_reconnect_disabled(transport):
    client = WebSocketConnection()
    await client.connect("ws://old", extra_headers={"Authorization": "Bearer old"})
    await drop(client, transport.sockets[0])
    transport.ack_gate = asyncio.Event()
    closing, release = asyncio.Event(), asyncio.Event()

    async def close():
        closing.set()
        await release.wait()

    request = asyncio.create_task(invoke(client, "proxy", timeout=None))
    try:
        async with asyncio.timeout(2):
            while len(transport.sockets) < 2:
                await asyncio.sleep(0)
            partial = transport.sockets[-1]
            await partial.reading_ack.wait()
            partial.close = close
            request.cancel()
            await closing.wait()
            await client.disconnect()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert not client.can_reconnect and not client._extra_headers
            assert not partial.sent
    finally:
        release.set()
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        await client.disconnect()


async def test_concurrent_proxy_requests_wait_for_one_reconnect_handshake(transport):
    client = WebSocketConnection()
    tasks = []
    try:
        await client.connect("ws://agentserver:18092")
        await drop(client, transport.sockets[0])
        gate = transport.ack_gate = asyncio.Event()
        tasks.append(asyncio.create_task(invoke(client, "proxy", "first")))
        async with asyncio.timeout(1):
            while len(transport.sockets) < 2:
                await asyncio.sleep(0)
        socket = transport.sockets[-1]
        await asyncio.wait_for(socket.reading_ack.wait(), 1)
        tasks.extend(asyncio.create_task(invoke(client, "proxy", f"next-{i}")) for i in range(3))
        await asyncio.sleep(0)
        assert not socket.sent
        gate.set()
        results = await asyncio.gather(*tasks)
        assert all(ok for ok, _ in results)
        assert len(transport.calls) == 2
        assert len(socket.sent) == 4
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.disconnect()


@pytest.mark.parametrize("entry", ["proxy", "fetch"])
async def test_reconnect_timeout_closes_partial_socket_and_allows_next_request(transport, entry):
    client = WebSocketConnection()
    try:
        await client.connect("ws://agentserver:18092")
        await drop(client, transport.sockets[0])
        transport.ack_gate = asyncio.Event()
        ok, payload = await invoke(client, entry, timeout=0.05)
        assert not ok and payload["code"] == "AGENT_SERVER_TIMEOUT"
        assert transport.sockets[-1].closed
        assert not transport.sockets[-1].sent
        transport.ack_gate = None
        assert (await invoke(client, entry))[0]
        assert len(transport.calls) == 3
    finally:
        await client.disconnect()


async def test_initial_connect_is_not_duplicated_by_proxy_requests(transport, monkeypatch):
    client = WebSocketConnection()
    connecting = asyncio.Event()
    release = asyncio.Event()
    original_connect = transport.connect

    async def slow_connect(uri, **kwargs):
        connecting.set()
        await release.wait()
        return await original_connect(uri, **kwargs)

    # Exercise the window before a WebSocket has been assigned, not only ACK.
    monkeypatch.setattr("websockets.legacy.client.connect", slow_connect)
    startup = asyncio.create_task(client.connect("ws://agentserver:18092"))
    try:
        await asyncio.wait_for(connecting.wait(), 1)
        for entry in ("proxy", "fetch"):
            ok, payload = await invoke(client, entry, timeout=0.05)
            assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
        release.set()
        await asyncio.wait_for(startup, 1)
        assert (await invoke(client, "proxy"))[0]
        assert len(transport.calls) == 1
    finally:
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        await client.disconnect()


async def test_second_cancellation_during_cleanup_preserves_reconnect(transport):
    client = WebSocketConnection()
    request = None
    try:
        await client.connect("ws://agentserver:18092")
        await drop(client, transport.sockets[0])
        transport.ack_gate = asyncio.Event()
        request = asyncio.create_task(invoke(client, "proxy", timeout=None))
        async with asyncio.timeout(1):
            while len(transport.sockets) < 2:
                await asyncio.sleep(0)
        socket = transport.sockets[-1]
        await asyncio.wait_for(socket.reading_ack.wait(), 1)
        closing = asyncio.Event()

        async def slow_close():
            closing.set()
            await asyncio.Event().wait()

        socket.close = slow_close
        request.cancel()
        await asyncio.wait_for(closing.wait(), 1)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        transport.ack_gate = None
        assert (await invoke(client, "proxy"))[0]
        assert len(transport.calls) == 3
    finally:
        if request is not None:
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        await client.disconnect()


async def test_failed_initial_connect_leaves_retries_to_startup(transport):
    client = WebSocketConnection()
    try:
        transport.error = ConnectionRefusedError("not started")
        with pytest.raises(ConnectionRefusedError):
            await client.connect("ws://agentserver:18092")
        transport.error = None
        ok, payload = await invoke(client, "proxy")
        assert not ok and payload["code"] == "SERVICE_UNAVAILABLE"
        assert len(transport.calls) == 1
        await client.connect("ws://agentserver:18092")
        assert (await invoke(client, "proxy"))[0]
    finally:
        await client.disconnect()
