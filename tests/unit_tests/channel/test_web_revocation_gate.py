# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation gate wiring of the web entry: handshake, dispatch, teardown.

A recording gate stands in for the ConnectionIndex: these tests check the
wiring, not the index itself (its contract has its own file). The gate is
attached through the same constructor argument the assembly will use.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import (
    WebChannel,
    WebChannelConfig,
)

pytestmark = pytest.mark.usefixtures("native_web_transport")

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"


class _QueueWebSocket:
    """Minimal websockets-like surface for ``WebChannel.handle_connection``."""

    def __init__(self, path: str, inbound: list[Any]) -> None:
        self.path = path
        self.remote_address = ("127.0.0.1", 12345)
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str | None = None
        self.sent: list[dict[str, Any]] = []
        self._inbound = list(inbound)
        self._idx = 0
        # Handshake-verified IAM UUID, as StarletteWsAdapter carries it.
        self.authenticated_user_id: str | None = None

    async def send(self, data: str | bytes) -> None:
        if isinstance(data, bytes):
            data = data.decode("utf-8")
        self.sent.append(json.loads(data))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        self.close_code = code
        self.close_reason = reason

    def __aiter__(self) -> _QueueWebSocket:
        return self

    async def __anext__(self) -> str:
        while self._idx < len(self._inbound):
            item = self._inbound[self._idx]
            self._idx += 1
            # A callable is a mid-stream hook: run it, keep reading. Message
            # handlers run as tasks, so an async hook can first wait for the
            # previous request to be fully served before flipping state.
            if callable(item):
                result = item()
                if inspect.isawaitable(result):
                    await result
                continue
            return item
        raise StopAsyncIteration


class RecordingGate:
    """Stands in for ConnectionIndex: records calls, answers what a test needs."""

    def __init__(self, revoked: set[str] | None = None) -> None:
        self.revoked = set(revoked or ())
        self.registered: list[tuple[str, Any]] = []
        self.unregistered: list[tuple[str, Any]] = []
        self.is_available = True

    def register(self, user_id: str, connection: Any) -> bool:
        self.registered.append((user_id, connection))
        return user_id not in self.revoked

    def unregister(self, user_id: str, connection: Any) -> None:
        self.unregistered.append((user_id, connection))

    def is_revoked(self, user_id: str) -> bool:
        return user_id in self.revoked


def _make_channel(gate: Any = None) -> WebChannel:
    channel = WebChannel(
        WebChannelConfig(enabled=True), RobotMessageRouter(), revocation_gate=gate
    )
    return channel


def _register_echo(channel: WebChannel) -> None:
    channel.on_message(lambda _msg: False)

    async def _echo(ws, req_id, params, session_id):
        await channel.send_response(
            ws, req_id, ok=True, payload={"echo": params.get("content")},
        )

    channel.register_method("test.echo", _echo)


def _request(req_id: str, content: str) -> str:
    return json.dumps(
        {"type": "req", "id": req_id, "method": "test.echo", "params": {"content": content}}
    )


async def _wait_for_response(ws: _QueueWebSocket, req_id: str) -> dict[str, Any]:
    # Writer may flush asynchronously after handler returns; give it ticks.
    await asyncio.sleep(0)
    for _ in range(20):
        for frame in ws.sent:
            if frame.get("type") == "res" and frame.get("id") == req_id:
                return frame
        await asyncio.sleep(0.01)
    raise AssertionError(f"no response {req_id} in {ws.sent!r}")


# ── Handshake registration ────────────────────────────────────────────────────


async def test_a_live_account_registers_by_the_handshake_uuid() -> None:
    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    assert gate.registered == [(ALICE, ws)]
    assert gate.unregistered == [(ALICE, ws)]  # Teardown releases the reference.


@pytest.mark.parametrize("stage", ["policy", "welcome", "connect_hook"])
async def test_cancellation_before_the_message_loop_releases_the_connection(
    monkeypatch: pytest.MonkeyPatch, stage: str,
) -> None:
    from agent_gateway import extensions_v2
    from agent_gateway.extensions_v2.models import GatewayConnectOutput

    gate = RecordingGate()
    channel = _make_channel(gate)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE
    events = []
    channel.set_channel_event_reporter(lambda event, *args, **kwargs: events.append(event))
    disconnected = AsyncMock()
    channel.on_disconnect(disconnected)
    entered = asyncio.Event()

    async def block(_ws: Any, **kwargs: Any) -> None:
        entered.set()
        await asyncio.Future()

    verdict = GatewayConnectOutput(welcome={"event": "hello"} if stage == "welcome" else None)
    policy = block if stage == "policy" else AsyncMock(return_value=verdict)
    monkeypatch.setattr(extensions_v2, "apply_gateway_connect", policy)
    if stage == "welcome":
        monkeypatch.setattr(extensions_v2, "intercept_gateway_response", block)
    elif stage == "connect_hook":
        channel.on_connect(block)

    connection = asyncio.create_task(channel.handle_connection(ws, path=ws.path))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        ws_id = ws._jiuwen_ws_id
        writer = channel._writers[ws_id]
        assert channel.ws_by_id(ws_id) is ws and channel.routing_keys_for(ws)
        connection.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connection

        assert channel.ws_by_id(ws_id) is None
        assert not channel.routing_keys_for(ws)
        assert writer.done() and ws_id not in channel._writers and ws_id not in channel._send_queues
        assert gate.registered == gate.unregistered == ([] if stage == "policy" else [(ALICE, ws)])
        if stage == "connect_hook":
            assert events == ["connected", "disconnected"]
            disconnected.assert_awaited_once_with(ws, set())
        else:
            assert events == []
            disconnected.assert_not_awaited()
    finally:
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)
        if channel.routing_keys_for(ws):
            await channel.unregister_ws(ws)


async def test_connect_report_failure_releases_resources_without_reporting_disconnect() -> None:
    gate = RecordingGate()
    channel = _make_channel(gate)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE
    reporter = MagicMock(side_effect=RuntimeError("report failed"))
    channel.set_channel_event_reporter(reporter)

    try:
        with pytest.raises(RuntimeError, match="report failed"):
            await channel.handle_connection(ws, path=ws.path)
        reporter.assert_called_once()
        assert gate.unregistered == [(ALICE, ws)]
        assert channel.ws_by_id(ws._jiuwen_ws_id) is None
        assert not channel.routing_keys_for(ws)
    finally:
        if channel.routing_keys_for(ws):
            await channel.unregister_ws(ws)


async def test_a_revoked_account_is_refused_with_1008() -> None:
    gate = RecordingGate(revoked={ALICE})
    channel = _make_channel(gate)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [_request("r1", "hi")])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    assert ws.closed and ws.close_code == 1008
    assert gate.registered == [(ALICE, ws)]
    assert gate.unregistered == []  # register() itself released the reference.
    assert ws.sent == []  # No request of the deleted account was served.


async def test_no_gate_leaves_the_handshake_untouched() -> None:
    channel = _make_channel(None)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [_request("r1", "hi")])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    assert not ws.closed
    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True


async def test_an_unauthenticated_connection_is_not_registered() -> None:
    # Personal deployments without IAM carry no UUID; the gate never sees them.
    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = None

    await channel.handle_connection(ws, path=ws.path)

    assert gate.registered == []


# ── Dispatch barrier ──────────────────────────────────────────────────────────


async def test_a_request_from_a_revoked_account_is_denied() -> None:
    # The handshake predates the deletion: the mark is published mid-connection
    # (between two requests) and the second request must be denied at dispatch.
    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)

    async def _flip() -> None:
        # Wait for the first request to be served before publishing the mark,
        # otherwise both dispatches may already be past the barrier check.
        await _wait_for_response(ws, "r1")
        gate.revoked.add(ALICE)

    ws = _QueueWebSocket(
        "/ws?user_id=alice",
        [_request("r1", "hi"), _flip, _request("r2", "again")],
    )
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True
    assert first["payload"]["echo"] == "hi"

    denial = await _wait_for_response(ws, "r2")
    assert denial["ok"] is False
    assert "revoked" in str(denial.get("error", ""))
    assert denial.get("code") == "FORBIDDEN"
    assert not any(frame.get("payload", {}).get("echo") == "again" for frame in ws.sent)


async def test_a_request_from_a_live_account_flows_through() -> None:
    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [_request("r1", "hi")])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True
    assert first["payload"]["echo"] == "hi"


# ── Review fixes ──────────────────────────────────────────────────────────────


async def test_a_connection_denied_by_gateway_connect_is_not_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # gateway.connect may reject a connection after register_ws; the gate
    # registration must not leak a reference for a connection that never
    # enters the message loop (review: reference leak on the deny path).
    from agent_gateway import extensions_v2
    from agent_gateway.extensions_v2.models import GatewayConnectOutput

    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)

    async def _deny(_ws: Any, **_kwargs: Any) -> GatewayConnectOutput:
        return GatewayConnectOutput(decision="deny", close_code=4003)

    monkeypatch.setattr(extensions_v2, "apply_gateway_connect", _deny)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE
    reporter = MagicMock()
    channel.set_channel_event_reporter(reporter)
    unregister = AsyncMock(wraps=channel.unregister_ws)
    monkeypatch.setattr(channel, "unregister_ws", unregister)
    close = ws.close

    async def close_after_unregister(code: int, reason: str) -> None:
        assert channel.ws_by_id(ws._jiuwen_ws_id) is None
        assert not channel.routing_keys_for(ws)
        await close(code, reason)

    monkeypatch.setattr(ws, "close", close_after_unregister)

    await channel.handle_connection(ws, path=ws.path)

    assert ws.closed and ws.close_code == 4003 and ws.close_reason == "connection rejected"
    unregister.assert_awaited_once_with(ws)
    reporter.assert_not_called()
    assert gate.registered == []  # registration happens after the verdict.
    assert gate.unregistered == []


async def test_a_request_denied_before_extension_interception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # gateway.request extensions can answer a frame before native dispatch;
    # the revocation re-check must sit in front of that interception, exactly
    # like the enterprise write guard (review: extension bypass).
    from agent_gateway import extensions_v2

    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)
    intercepted: list[tuple[str, str]] = []

    async def _fake_intercept(ws, req_id, method, params, **_kwargs: Any):
        intercepted.append((req_id, method))
        return False, dict(params)

    monkeypatch.setattr(extensions_v2, "intercept_gateway_frame", _fake_intercept)

    async def _flip() -> None:
        await _wait_for_response(ws, "r1")
        gate.revoked.add(ALICE)

    ws = _QueueWebSocket(
        "/ws?user_id=alice",
        [_request("r1", "hi"), _flip, _request("r2", "again")],
    )
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True
    denial = await _wait_for_response(ws, "r2")
    assert denial["ok"] is False
    assert denial.get("code") == "FORBIDDEN"
    # The revoked request never reaches the extension runtime.
    assert intercepted == [("r1", "test.echo")]


async def test_the_dispatch_recheck_works_with_a_real_connection_index() -> None:
    # The gate the assembly will inject is ConnectionIndex itself; its
    # is_revoked must exist and answer, so the dispatch path cannot raise
    # once PR9 wires the real index in (review: contract gap).
    from agent_gateway.extensions.agentos.auth_revocation.connections import (
        ConnectionIndex,
    )

    class _Subscription:
        """Only what the index consults: reference counts and revocation."""

        def __init__(self) -> None:
            self.revoked: set[str] = set()
            self.references: dict[str, int] = {}

        def retain_user(self, user_id: str) -> None:
            self.references[user_id] = self.references.get(user_id, 0) + 1

        def release_user(self, user_id: str) -> None:
            remaining = self.references.get(user_id, 0) - 1
            if remaining > 0:
                self.references[user_id] = remaining
            else:
                self.references.pop(user_id, None)

        def is_revoked(self, user_id: str) -> bool:
            return str(user_id).strip().lower() in self.revoked

    subscription = _Subscription()
    gate = ConnectionIndex(subscription)  # type: ignore[arg-type]
    channel = _make_channel(gate)
    _register_echo(channel)

    async def _flip() -> None:
        await _wait_for_response(ws, "r1")
        subscription.revoked.add(ALICE)

    ws = _QueueWebSocket(
        "/ws?user_id=alice",
        [_request("r1", "hi"), _flip, _request("r2", "again")],
    )
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True
    denial = await _wait_for_response(ws, "r2")
    assert denial["ok"] is False
    assert denial.get("code") == "FORBIDDEN"
    # Teardown released the registration's reference.
    assert subscription.references == {}


# ── While the subscription has been paused for too long ──────────────────────


def _unavailable_websocket() -> Any:
    from starlette.datastructures import Headers

    websocket = MagicMock()
    websocket.headers = Headers({"authorization": "Bearer access-token"})
    websocket.url.path = "/ws"
    websocket.url.query = ""
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()
    return websocket


async def test_a_handshake_is_denied_with_503_while_the_gate_is_unavailable() -> None:
    # The pause outlasted its tolerance, so the process no longer knows which
    # accounts are deleted. Through the FastAPI app a new handshake then ends
    # before accept with an HTTP 503: the client keeps its credentials and
    # retries later.
    from agent_gateway.channel_manager.web.web_channel_app import (
        _serve_channel_websocket,
    )

    gate = RecordingGate()
    gate.is_available = False
    channel = _make_channel(gate)
    channel.handle_connection = AsyncMock()
    websocket = _unavailable_websocket()

    await _serve_channel_websocket(channel, websocket)

    websocket.send_denial_response.assert_awaited_once()
    assert websocket.send_denial_response.await_args.args[0].status_code == 503
    websocket.accept.assert_not_awaited()
    channel.handle_connection.assert_not_awaited()


async def test_a_direct_handshake_is_closed_with_1013_while_the_gate_is_unavailable() -> None:
    # An entry that hands over an already accepted socket gets the same
    # answer as a close: 1013, "try again later", not 1008.
    gate = RecordingGate()
    gate.is_available = False
    channel = _make_channel(gate)
    _register_echo(channel)
    ws = _QueueWebSocket("/ws?user_id=alice", [_request("r1", "hi")])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    assert ws.closed and ws.close_code == 1013
    assert ws.close_reason == "account status unavailable"
    assert gate.registered == []  # Nothing is registered while the gate is unavailable.
    assert ws.sent == []


async def test_a_request_is_denied_while_the_gate_is_unavailable() -> None:
    # The close of an existing connection may not have reached it yet. A
    # request that arrives before it is refused, whether or not the
    # connection carries an identity: the reason has nothing to do with the account.
    gate = RecordingGate()
    channel = _make_channel(gate)
    _register_echo(channel)

    async def _flip() -> None:
        await _wait_for_response(ws, "r1")
        gate.is_available = False

    ws = _QueueWebSocket(
        "/ws?user_id=alice",
        [_request("r1", "hi"), _flip, _request("r2", "again")],
    )
    ws.authenticated_user_id = None

    await channel.handle_connection(ws, path=ws.path)

    first = await _wait_for_response(ws, "r1")
    assert first["ok"] is True
    denial = await _wait_for_response(ws, "r2")
    assert denial["ok"] is False
    assert denial.get("code") == "SERVICE_UNAVAILABLE"
    assert not any(frame.get("payload", {}).get("echo") == "again" for frame in ws.sent)


async def test_an_http_request_is_denied_while_the_gate_is_unavailable() -> None:
    # HTTP requests share the dispatch entry with WebSocket messages. The
    # reply goes back the way the HTTP side asked for it: as a response
    # object, through ``send_response``.
    from agent_gateway.channel_manager.web.invoke import dispatch_web_request

    gate = RecordingGate()
    gate.is_available = False
    channel = _make_channel(gate)
    served: list[str] = []

    async def _handler(ws: Any, req_id: str, params: dict[str, Any], session_id: str) -> None:
        served.append(req_id)

    channel.register_method("test.echo", _handler)
    channel.send_response = AsyncMock()

    await dispatch_web_request(
        channel, method="test.echo", params={"content": "hi"}, request_id="h1",
        outbound=MagicMock(), session_id="s", user_message=None,
    )

    assert served == []  # The request was not handed to its handler.
    channel.send_response.assert_awaited_once()
    reply = channel.send_response.await_args.kwargs
    assert reply["ok"] is False and reply["code"] == "SERVICE_UNAVAILABLE"
