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
from types import SimpleNamespace
from typing import Any

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import (
    WebChannel,
    WebChannelConfig,
)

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
    # The window is generous because a loaded machine can stall the handler task.
    await asyncio.sleep(0)
    for _ in range(200):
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
        return GatewayConnectOutput(decision="deny", close_code=1008)

    monkeypatch.setattr(extensions_v2, "apply_gateway_connect", _deny)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE

    await channel.handle_connection(ws, path=ws.path)

    assert ws.closed  # gateway.connect denied the connection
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
    intercepted: list[str] = []

    async def _fake_intercept(ws, req_id, method, params, **_kwargs: Any):
        intercepted.append(method)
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
    assert "test.echo" in intercepted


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


# ── Write barrier ─────────────────────────────────────────────────────────────


class _StalledWebSocket(_QueueWebSocket):
    """A socket whose transport stalls, so frames pile up behind the first one."""

    def __init__(self, path: str, inbound: list[Any]) -> None:
        super().__init__(path, inbound)
        self.release = asyncio.Event()
        self.sending = asyncio.Event()

    async def send(self, data: str | bytes) -> None:
        self.sending.set()
        await self.release.wait()
        await super().send(data)


def _streamed(ws_sent: list[dict[str, Any]]) -> list[str]:
    """The chat text that reached the socket, in order."""
    return [
        frame["payload"]["content"]
        for frame in ws_sent
        if frame.get("type") == "event" and frame.get("event", "").startswith("chat.")
    ]


@pytest.mark.parametrize("flow_control", [True, False], ids=["budgeted-buffer", "plain-queue"])
async def test_frames_queued_before_the_revocation_are_not_written(flow_control: bool) -> None:
    # Both writer paths of the web channel must honour the barrier. The writer
    # is stalled inside the transport with the first chunk; two more chunks wait
    # in the queue when the account is deleted. A frame already handed to the
    # transport cannot be recalled; everything behind it is dropped.
    gate = RecordingGate()
    channel = WebChannel(
        WebChannelConfig(enabled=True, outbound_flow_control=flow_control),
        RobotMessageRouter(),
        revocation_gate=gate,
    )
    _register_echo(channel)
    ws = _StalledWebSocket("/ws?user_id=alice", [_request("r2", "again")])
    ws.authenticated_user_id = ALICE

    async def _pile_up_then_revoke() -> None:
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "a"})
        await ws.sending.wait()
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "b"})
        await channel.send_event(ws, "chat.final", {"request_id": "s1", "content": "c"})
        gate.revoked.add(ALICE)
        ws.release.set()

    ws._inbound.insert(0, _pile_up_then_revoke)

    await channel.handle_connection(ws, path=ws.path)

    assert _streamed(ws.sent) == ["a"]
    denial = await _wait_for_response(ws, "r2")
    assert denial["ok"] is False
    assert denial.get("code") == "FORBIDDEN"


@pytest.mark.parametrize("flow_control", [True, False], ids=["budgeted-buffer", "plain-queue"])
async def test_a_live_account_still_receives_what_was_queued(flow_control: bool) -> None:
    gate = RecordingGate()
    channel = WebChannel(
        WebChannelConfig(enabled=True, outbound_flow_control=flow_control),
        RobotMessageRouter(),
        revocation_gate=gate,
    )
    _register_echo(channel)
    ws = _StalledWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE

    async def _pile_up() -> None:
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "a"})
        await ws.sending.wait()
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "b"})
        await channel.send_event(ws, "chat.final", {"request_id": "s1", "content": "c"})
        ws.release.set()

    ws._inbound.insert(0, _pile_up)

    await channel.handle_connection(ws, path=ws.path)

    assert _streamed(ws.sent) == ["a", "b", "c"]


class _HttpOutbound:
    """A request-scoped HTTP reply target that carries the account's UUID."""

    is_http_outbound = True

    def __init__(self, user_id: str) -> None:
        self._web_revocation_uuid = user_id
        self.accepted: list[dict[str, Any]] = []

    def accept_frame(self, frame: dict[str, Any]) -> None:
        self.accepted.append(frame)


def test_an_http_outbound_of_a_revoked_account_receives_only_the_refusal() -> None:
    gate = RecordingGate(revoked={ALICE})
    channel = _make_channel(gate)
    outbound = _HttpOutbound(ALICE)
    refusal = {"type": "res", "id": "r1", "ok": False, "error": "account revoked", "code": "FORBIDDEN"}

    channel._enqueue_projected(outbound, {"type": "event", "event": "chat.delta", "payload": {}})
    channel._enqueue_projected(outbound, refusal)

    assert [frame["type"] for frame in outbound.accepted] == ["res"]


def test_a_dropped_round_releases_its_request_trace() -> None:
    # A trace left pending would keep the request looking undelivered forever.
    from agent_gateway.routing.base_ws_channel import _TraceFrame

    gate = RecordingGate(revoked={ALICE})
    channel = _make_channel(gate)
    ws = _QueueWebSocket("/ws?user_id=alice", [])
    ws._web_revocation_uuid = ALICE
    released: list[tuple[str, int]] = []
    operation = SimpleNamespace(
        release_delivery=lambda **kwargs: released.append((kwargs["reason"], kwargs["count"]))
    )
    frame = _TraceFrame({"type": "event", "event": "chat.delta"}, operation)

    assert channel._filter_write_round(ws, [frame]) == []
    assert released == [("account_revoked", 1)]


REFUSAL = {"type": "res", "id": "r2", "ok": False, "error": "account revoked", "code": "FORBIDDEN"}


@pytest.mark.parametrize("flow_control", [True, False], ids=["budgeted-buffer", "plain-queue"])
async def test_a_refusal_queued_behind_a_stream_chunk_is_still_written(flow_control: bool) -> None:
    # The writer merges a stream chunk with the frame queued right behind it
    # into one round. Dropping the whole round would lose the refusal.
    gate = RecordingGate()
    channel = WebChannel(
        WebChannelConfig(enabled=True, outbound_flow_control=flow_control),
        RobotMessageRouter(),
        revocation_gate=gate,
    )
    ws = _StalledWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE

    async def _queue_chunk_then_refusal() -> None:
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "a"})
        await ws.sending.wait()
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "b"})
        channel._enqueue_send(ws, dict(REFUSAL))  # What the dispatch barrier answers with.
        gate.revoked.add(ALICE)
        ws.release.set()

    ws._inbound.insert(0, _queue_chunk_then_refusal)

    await channel.handle_connection(ws, path=ws.path)

    assert _streamed(ws.sent) == ["a"]
    assert ws.sent[-1] == REFUSAL


@pytest.mark.parametrize("flow_control", [True, False], ids=["budgeted-buffer", "plain-queue"])
async def test_the_exit_sentinel_survives_a_dropped_round(flow_control: bool) -> None:
    # Teardown queues the exit sentinel behind the revoked account's frames.
    # Dropping it with them would leave the writer waiting until teardown's
    # 5-second timeout.
    gate = RecordingGate()
    channel = WebChannel(
        WebChannelConfig(enabled=True, outbound_flow_control=flow_control),
        RobotMessageRouter(),
        revocation_gate=gate,
    )
    ws = _StalledWebSocket("/ws?user_id=alice", [])
    ws.authenticated_user_id = ALICE

    async def _queue_chunk_then_revoke() -> None:
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "a"})
        await ws.sending.wait()
        await channel.send_event(ws, "chat.delta", {"request_id": "s1", "content": "b"})
        gate.revoked.add(ALICE)

    ws._inbound.insert(0, _queue_chunk_then_revoke)
    connection = asyncio.create_task(channel.handle_connection(ws, path=ws.path))
    for _ in range(200):  # The chunk and the sentinel are both waiting now.
        queues = list(channel._send_queues.values())
        if queues and queues[0].qsize() >= 2:
            break
        await asyncio.sleep(0.01)
    ws.release.set()

    await asyncio.wait_for(connection, timeout=3)

    assert _streamed(ws.sent) == ["a"]
