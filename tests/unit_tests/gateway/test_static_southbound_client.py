# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import json
from contextlib import aclosing
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.message import ReqMethod
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_chunk_for_wire, encode_agent_response_for_wire
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosedError, InvalidHandshake, InvalidStatus
from websockets.http11 import Response

from agent_gateway.routing.e2a_proxy import (
    _agent_unavailable,
    fetch_agent_unary,
    is_legacy_shared_directory_client,
)
from agent_gateway.southbound.contracts import (
    ConnectionTarget,
    DeliveryState,
    Source,
    TransportError,
    TransportKind,
)
from agent_gateway.southbound.data.websocket import (
    AgentServerUnaryTimeout,
    DuplicateRequestIdError,
)
from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.orchestration.static.client import (
    StaticAgentClient,
    build_static_client,
)
from agent_gateway.southbound.orchestration.static.router import (
    RouteRequest,
    StaticRouter,
)

URL = "ws://agentserver:18092"


class Socket:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.frames.put_nowait(json.dumps({
            "type": "event", "event": "connection.ack",
            "payload": {"status": "ready", "readiness": "AGENT_READY"},
        }))
        self.sent = []
        self.closed = False

    async def recv(self):
        frame = await self.frames.get()
        if isinstance(frame, Exception):
            raise frame
        return frame

    async def send(self, raw):
        request = json.loads(raw)
        self.sent.append(request)
        rid = request["request_id"]
        if request["is_stream"]:
            response = AgentResponseChunk(request_id=rid, channel_id="web", payload={"value": 2})
            wire = encode_agent_chunk_for_wire(response, response_id=rid, sequence=0)
        else:
            response = AgentResponse(request_id=rid, channel_id="web", payload={"value": 1})
            wire = encode_agent_response_for_wire(response, response_id=rid)
        self.frames.put_nowait(json.dumps(wire))

    async def close(self):
        self.closed = True


@pytest.fixture
def sockets(monkeypatch):
    created = []

    async def connect(uri, **kwargs):
        assert uri == URL
        assert kwargs["ping_interval"] == 20.0
        assert kwargs["ping_timeout"] == 600.0
        socket = Socket()
        created.append(socket)
        return socket

    monkeypatch.setattr("websockets.legacy.client.connect", connect)
    return created


@pytest.mark.parametrize("instance_id", [None, "old"])
async def test_terminal_failure_recovers_without_replaying_requests(sockets, instance_id, monkeypatch):
    from websockets.legacy import client as ws_client
    accepted = asyncio.Event()
    finish_restart = asyncio.Event()

    async def restart(instance_id):
        accepted.set()
        await finish_restart.wait()
        sockets[0].frames.put_nowait(ConnectionClosedError(None, None))

    original_connect = ws_client.connect
    transient_errors = iter([TimeoutError("opening timed out"), InvalidHandshake("still starting")])

    async def connect_with_identity(uri, **kwargs):
        if sockets:
            error = next(transient_errors, None)
            if error is not None:
                raise error
        socket = await original_connect(uri, **kwargs)
        if instance_id is not None:
            ack = json.loads(socket.frames.get_nowait())
            ack["payload"]["agentserver_instance_id"] = "old" if len(sockets) == 1 else "new"
            socket.frames.put_nowait(json.dumps(ack))
        return socket

    monkeypatch.setattr("websockets.legacy.client.connect", connect_with_identity)
    restart_adapter = AsyncMock(side_effect=restart)
    client = build_static_client(URL, restart_agentserver=restart_adapter)
    try:
        await client.connect(URL)
        frame = json.dumps({"event": "runtime.state", "payload": {
            "instance_state": "terminal_failed",
        }})
        sockets[0].frames.put_nowait(frame)
        sockets[0].frames.put_nowait(frame)
        await asyncio.wait_for(accepted.wait(), timeout=2)
        assert client.lifecycle_status()["recovery_state"] == "restarting"
        assert not client.agent_ready
        request = E2AEnvelope(method="chat.send", request_id="during", channel="web")
        with pytest.raises(RuntimeError, match="unavailable during lifecycle recovery"):
            await client.send_request(request)
        finish_restart.set()
        async with asyncio.timeout(3):
            while not client.agent_ready:
                await asyncio.sleep(0.01)
        restart_adapter.assert_awaited_once_with(instance_id)
        assert client.lifecycle_status()["runtime_ready"] is True
        assert len(sockets) == 2
        assert all(not socket.sent for socket in sockets)
        await client.send_request(request)
        assert len(sockets[1].sent) == 1
    finally:
        await client.disconnect()


async def test_worker_failure_does_not_restart_and_adapter_failure_is_visible(sockets):
    restart = AsyncMock(side_effect=OSError("control unavailable"))
    client = build_static_client(URL, restart_agentserver=restart)
    try:
        await client.connect(URL)
        sockets[0].frames.put_nowait(json.dumps({
            "event": "runtime.state", "payload": {"runtime_state": "failed"},
        }))
        await asyncio.sleep(0)
        assert client.lifecycle_status()["runtime_state"] == "failed"
        assert not client.agent_ready
        restart.assert_not_awaited()

        sockets[0].frames.put_nowait(json.dumps({
            "event": "runtime.state", "payload": {"instance_state": "terminal_failed"},
        }))
        async with asyncio.timeout(2):
            while client.lifecycle_status()["recovery_state"] != "recovery_failed":
                await asyncio.sleep(0.01)
        restart.assert_awaited_once_with(None)
        assert not client.agent_ready
        sockets[0].frames.put_nowait(ConnectionClosedError(None, None))
        async with asyncio.timeout(3):
            while not client.agent_ready:
                await asyncio.sleep(0.01)
        assert client.lifecycle_status()["recovery_state"] == "ready"
        restart.assert_awaited_once_with(None)
    finally:
        await client.disconnect()


class LegacyHandshakeStatus(InvalidHandshake):
    status_code = 401


@pytest.mark.parametrize("error", ["legacy-401", "modern-401", "unexpected"])
async def test_recovery_keeps_reconnecting_after_handshake_rejection(sockets, monkeypatch, error):
    from websockets.legacy import client as ws_client

    original_connect = ws_client.connect
    failures = iter({
        "legacy-401": [LegacyHandshakeStatus("Unauthorized")] * 2,
        "modern-401": [InvalidStatus(Response(401, "Unauthorized", Headers()))] * 2,
        "unexpected": [RuntimeError("Connection setup unavailable")] * 2,
    }[error])

    async def restart(_instance_id):
        sockets[0].frames.put_nowait(ConnectionClosedError(None, None))

    async def connect(uri, **kwargs):
        if sockets:
            failure = next(failures, None)
            if failure is not None:
                raise failure
        return await original_connect(uri, **kwargs)

    monkeypatch.setattr("websockets.legacy.client.connect", connect)
    restart_adapter = AsyncMock(side_effect=restart)
    client = build_static_client(URL, restart_agentserver=restart_adapter)
    try:
        await client.connect(URL)
        sockets[0].frames.put_nowait(json.dumps({
            "event": "runtime.state", "payload": {"instance_state": "terminal_failed"},
        }))
        async with asyncio.timeout(2):
            while client.lifecycle_status()["recovery_state"] != "recovery_failed":
                await asyncio.sleep(0.01)
        assert not client.agent_ready
        async with asyncio.timeout(5):
            while not client.agent_ready:
                await asyncio.sleep(0.01)
        restart_adapter.assert_awaited_once_with(None)
        assert client.lifecycle_status()["recovery_state"] == "ready"
        assert len(sockets) == 2
    finally:
        await client.disconnect()


@pytest.mark.parametrize("enterprise", [False, True])
async def test_static_client_preserves_unary_stream_push_and_reconnect(sockets, enterprise, monkeypatch):
    from agent_gateway.southbound.orchestration.assembly import assemble_client
    from agent_gateway.startup.deployment_profile import DeploymentProfile

    profile = DeploymentProfile(
        edition="enterprise" if enterprise else "personal", runtime_profile="",
        client_mode="websocket", agent_client_type="websocket",
    )
    # Fixed assembly selects the hook from the profile, even if the environment has changed.
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal" if enterprise else "enterprise")
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr("agent_gateway.enterprise.capabilities.experts.bound_packages.packages_for_bot", lookup)
    client = assemble_client(None, profile=profile, uri=URL)
    pushed = asyncio.Event()
    received = []

    async def handle(wire):
        received.append(wire)
        pushed.set()

    try:
        assert isinstance(client, SouthboundAgentClient)
        assert is_legacy_shared_directory_client(client) is not enterprise
        assert _agent_unavailable(client)
        await client.connect(URL)
        assert client.server_ready and client.agent_ready
        client.set_server_push_handler(handle)
        response = await client.send_request(E2AEnvelope(method="session.list", request_id="r", channel="web"), timeout=1)
        assert response.payload == {"value": 1}
        async with aclosing(client.send_request_stream(E2AEnvelope(method="chat.send", request_id="s", channel="web"))) as stream:
            assert (await anext(stream)).payload == {"value": 2}
        assert not client._transport._connection._message_queues
        push = {"request_id": "push", "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True}}
        sockets[0].frames.put_nowait(json.dumps(push))
        await asyncio.wait_for(pushed.wait(), 1)
        assert received == [push]
        sockets[0].frames.put_nowait(ConnectionClosedError(None, None))
        await asyncio.wait_for(client._transport._connection._receiver_task, 1)
        assert not client.server_ready and client.can_reconnect
        assert not _agent_unavailable(client)
        ok, payload = await fetch_agent_unary(agent_client=client, req_method=ReqMethod.SESSION_LIST,
                                             params={}, session_id=None, user_id=None, channel_id="web",
                                             timeout_seconds=1)
        assert ok and payload == {"value": 1}
        assert len(sockets) == 2
        assert [wire["request_id"] for wire in sockets[0].sent] == ["r", "s"]
        assert len(sockets[1].sent) == 1
        assert lookup.await_count == (3 if enterprise else 0)
        pushed.clear()
        sockets[1].frames.put_nowait(json.dumps(push))
        await asyncio.wait_for(pushed.wait(), 1)
        assert received == [push, push]
    finally:
        await client.disconnect()
    assert sockets[-1].closed
    assert _agent_unavailable(client)
    with pytest.raises(RuntimeError):
        await client.send_request(E2AEnvelope(method="session.list", request_id="closed"))


def test_shared_directory_layout_is_explicit_for_static_client():
    assert not is_legacy_shared_directory_client(build_static_client(URL))
    assert not is_legacy_shared_directory_client(build_static_client(URL, shared_directory_layout=False))
    assert is_legacy_shared_directory_client(build_static_client(URL, shared_directory_layout=True))


async def test_connect_retry_after_failed_handshake(monkeypatch, sockets):
    from websockets.legacy import client as websocket_client

    client = build_static_client(URL)
    connect = websocket_client.connect
    failed = AsyncMock(side_effect=OSError("unavailable"))
    monkeypatch.setattr("websockets.legacy.client.connect", failed)
    with pytest.raises(OSError, match="unavailable"):
        await client.connect(URL)
    assert not client.server_ready and not client.can_reconnect
    monkeypatch.setattr("websockets.legacy.client.connect", connect)
    await client.connect(URL)
    assert client.server_ready
    await client.disconnect()


async def test_cancelled_disconnect_still_drains_push_and_closes_the_static_socket(sockets):
    entered, draining, release, drained = (asyncio.Event() for _ in range(4))

    async def handle(_wire):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            draining.set()
            await release.wait()
            drained.set()

    client = build_static_client(URL)
    client.set_server_push_handler(handle)
    await client.connect(URL)
    socket = sockets[0]
    socket.frames.put_nowait(json.dumps({
        "request_id": "push", "metadata": {E2A_WIRE_SERVER_PUSH_KEY: True},
    }))
    await asyncio.wait_for(entered.wait(), 2)
    stopping = asyncio.create_task(client.disconnect())
    try:
        await asyncio.wait_for(draining.wait(), 2)
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stopping, 2)
        again = asyncio.create_task(client.disconnect())
        await asyncio.sleep(0)
        assert not again.done()
    finally:
        release.set()
    await asyncio.wait_for(again, 2)
    assert drained.is_set() and socket.closed
    assert not client.server_ready and not client.agent_ready


async def test_static_route_returns_original_snapshot():
    target = ConnectionTarget(TransportKind.WEBSOCKET, URL)
    request = RouteRequest(E2AEnvelope(method="session.list"), allow_create=False)
    async with StaticRouter(target).resolve(request) as selection:
        assert selection.targets[0] is target


async def test_static_route_preserves_origin_and_never_allocates():
    target = ConnectionTarget(TransportKind.WEBSOCKET, URL)
    router = StaticRouter(target)
    envelope = E2AEnvelope(method="session.list", session_id="session")
    async with router.resolve(RouteRequest(envelope, allow_create=False, origin=Source(target))) as selection:
        assert selection.targets == (target,)
        assert selection.session_id == "session"
    other = ConnectionTarget(TransportKind.WEBSOCKET, "ws://other")
    with pytest.raises(ValueError, match="origin"):
        async with router.resolve(RouteRequest(envelope, allow_create=True, origin=Source(other))):
            pytest.fail("different origin accepted")


async def test_request_errors_cancellation_and_shutdown_are_compatible(sockets):
    client = build_static_client(URL)
    await client.connect(URL)
    socket = sockets[0]
    sent = asyncio.Event()

    async def send(raw):
        socket.sent.append(json.loads(raw))
        sent.set()

    socket.send = send
    connection = client._transport._connection
    first = asyncio.create_task(client.send_request(E2AEnvelope(method="session.list", request_id="pending")))
    try:
        await asyncio.wait_for(sent.wait(), 1)
        with pytest.raises(DuplicateRequestIdError):
            await client.send_request(E2AEnvelope(method="session.list", request_id="pending"))
        assert len(socket.sent) == 1
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not connection._message_queues
        with pytest.raises(AgentServerUnaryTimeout) as timeout:
            await client.send_request(E2AEnvelope(method="session.list", request_id="timeout"), timeout=0.01)
        assert isinstance(timeout.value.__cause__, TimeoutError)
        sent.clear()
        pending = asyncio.create_task(client.send_request(E2AEnvelope(method="session.list", request_id="shutdown")))
        await asyncio.wait_for(sent.wait(), 1)
        await client.disconnect()
        with pytest.raises(RuntimeError, match="connection closed"):
            await asyncio.wait_for(pending, 1)
        assert not connection._message_queues
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await client.disconnect()


@pytest.mark.parametrize("with_cause", [True, False])
async def test_static_client_unwraps_transport_error_for_unary_and_stream(with_cause: bool):
    target = ConnectionTarget(TransportKind.WEBSOCKET, URL)
    router = StaticRouter(target)
    envelope = E2AEnvelope(method="chat.send", request_id="err", channel="web")

    def build_error() -> TransportError:
        err = TransportError(
            "request transport failed",
            delivery=DeliveryState.NOT_SENT,
            source=Source(target, "err", None),
        )
        if with_cause:
            err.__cause__ = ValueError("underlying cause")
        return err

    class FailingTransport:
        server_ready = True
        agent_ready = True
        can_reconnect = False

        async def send_request(self, _target, _envelope, *, timeout=None):
            _ = timeout
            raise build_error()

        async def send_request_stream(self, _target, _envelope):
            if False:
                yield None
            raise build_error()

    client = StaticAgentClient(router, FailingTransport())  # type: ignore[arg-type]
    expected_exc = ValueError if with_cause else TransportError
    expected_match = "underlying cause" if with_cause else "request transport failed"

    with pytest.raises(expected_exc, match=expected_match):
        await client.send_request(envelope)

    with pytest.raises(expected_exc, match=expected_match):
        async with aclosing(client.send_request_stream(envelope)) as stream:
            await anext(stream)
