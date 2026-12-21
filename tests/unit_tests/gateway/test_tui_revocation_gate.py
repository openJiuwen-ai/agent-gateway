# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation gate wiring of the TUI entry: handshake, dispatch, writes, teardown.

The TUI runtime keeps the IAM UUID its handshake authenticated, registers the
connection with the gate, refuses a deleted account's requests and stops
writing to its socket. A recording gate stands in for the ConnectionIndex, as
in the web entry's tests; the real index has its own file.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from e2a.message import Message

from agent_gateway.app_gateway import RouteConfig
from agent_gateway.routing.outbound_resolution import (
    OutboundOutcome,
    OutboundResolution,
    TargetLevel,
)
from agent_gateway.routing.protocol_runtime import (
    ProtocolRuntime,
    ProtocolRuntimeConfig,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"


class _Socket:
    """A TUI connection: queued inbound frames, everything sent is recorded."""

    def __init__(self) -> None:
        self.path = "/tui"
        self.request_headers = {"X-User-Id": "alice"}
        self.remote_address = ("127.0.0.1", 54321)
        self.closed = False
        self.close_code: int | None = None
        self.close_reason: str | None = None
        self.sent: list[dict[str, Any]] = []
        self.incoming: asyncio.Queue[str | None] = asyncio.Queue()

    def __aiter__(self) -> _Socket:
        return self

    async def __anext__(self) -> str:
        frame = await self.incoming.get()
        if frame is None:
            raise StopAsyncIteration
        return frame

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = True
        self.close_code = code
        self.close_reason = reason


class _TuiChannel:
    """The route's channel: only the handshake answer matters here."""

    channel_id = "tui"

    def __init__(self, user_id: str | None) -> None:
        self._user_id = user_id

    async def authenticate_handshake(self, **_kwargs: Any) -> Any:
        extensions = {"username": "alice"}
        return SimpleNamespace(success=True, user_id=self._user_id or "", extensions=extensions)

    @staticmethod
    def unauthorized_handshake_response(_args: Any) -> Any:
        return 401, [], b"unauthorized"

    async def register_ws(self, ws: Any) -> None:
        return None

    async def unregister_ws(self, ws: Any) -> None:
        return None


class RecordingGate:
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


def _runtime(gate: Any, user_id: str | None = ALICE) -> ProtocolRuntime:
    route = RouteConfig(path="/tui", channel_id="tui", ws_channel=_TuiChannel(user_id))
    return ProtocolRuntime(ProtocolRuntimeConfig(routes={"/tui": route}), SimpleNamespace(), revocation_gate=gate)


def _request(req_id: str, method: str = "test.echo") -> str:
    return json.dumps({"type": "req", "id": req_id, "method": method, "params": {}})


async def _connect(runtime: ProtocolRuntime, ws: _Socket) -> asyncio.Task[None]:
    """Run the handshake step the listener runs, then the connection loop."""
    assert await runtime._process_request("/tui", ws.request_headers, connection=ws) is None
    return asyncio.create_task(runtime._connection_handler(ws, path=ws.path))


async def _serve(
    runtime: ProtocolRuntime, ws: _Socket, frames: list[str],
    connection: asyncio.Task[None] | None = None,
) -> None:
    """Feed *frames*, then end the connection and wait for its teardown."""
    for frame in frames:
        ws.incoming.put_nowait(frame)
    ws.incoming.put_nowait(None)  # End of connection: teardown runs.
    if connection is None:
        connection = await _connect(runtime, ws)
    await asyncio.wait_for(connection, timeout=5)


async def _await_ack(ws: _Socket, timeout: float = 2.0) -> None:
    """Wait until the connection acknowledgement has been written.

    Tests clear ``ws.sent`` afterwards and assert on exactly what comes
    next, so a fixed sleep would make them flaky on a loaded machine.
    """
    deadline = time.monotonic() + timeout
    while not any(frame.get("event") == "connection.ack" for frame in ws.sent):
        if time.monotonic() > deadline:
            raise AssertionError(f"no connection.ack within {timeout}s")
        await asyncio.sleep(0.005)


async def _reply(runtime: ProtocolRuntime, ws: _Socket, req_id: str) -> None:
    """Deliver a reply to *ws* the way the router does, bypassing request lookup."""
    runtime._tui_request_outbound = lambda _msg: (ws, _msg)  # type: ignore[method-assign]
    await runtime.send(
        Message(
            id=req_id, session_id="", channel_id="tui", type="res", ok=True, params={},
            payload={"secret": "result"}, timestamp=0.0,
        )
    )


# ── Handshake ─────────────────────────────────────────────────────────────────


async def test_the_handshake_keeps_the_authenticated_uuid_on_the_connection() -> None:
    runtime = _runtime(None)
    ws = _Socket()

    await runtime._process_request("/tui", ws.request_headers, connection=ws)

    assert ws._gateway_iam_user_id == ALICE
    assert ws._gateway_iam_username == "alice"


async def test_a_connection_without_an_authenticated_uuid_keeps_none() -> None:
    # Without IAM the handshake answer carries no UUID; nothing must be invented.
    runtime = _runtime(None, user_id=None)
    ws = _Socket()

    await runtime._process_request("/tui", ws.request_headers, connection=ws)

    assert not hasattr(ws, "_gateway_iam_user_id")


async def test_a_live_account_registers_and_teardown_releases_it() -> None:
    gate = RecordingGate()
    runtime = _runtime(gate)
    ws = _Socket()

    await _serve(runtime, ws, [])

    assert gate.registered == [(ALICE, ws)]
    assert gate.unregistered == [(ALICE, ws)]
    assert not ws.closed


async def test_a_revoked_account_is_refused_with_1008() -> None:
    gate = RecordingGate(revoked={ALICE})
    runtime = _runtime(gate)
    ws = _Socket()

    await _serve(runtime, ws, [_request("r1")])

    assert ws.close_code == 1008
    assert ws.close_reason == "account revoked"
    assert gate.registered == [(ALICE, ws)]
    assert gate.unregistered == []  # register() itself released the reference.
    assert ws.sent == []  # Not even connection.ack reaches a deleted account.


async def test_no_gate_leaves_the_handshake_untouched() -> None:
    runtime = _runtime(None)
    ws = _Socket()

    await _serve(runtime, ws, [])

    assert not ws.closed
    assert any(frame.get("event") == "connection.ack" for frame in ws.sent)


# ── Dispatch barrier ──────────────────────────────────────────────────────────


async def test_a_request_from_a_revoked_account_is_denied_before_any_handler() -> None:
    # The handshake predates the deletion; the next request must be refused.
    gate = RecordingGate()
    runtime = _runtime(gate)
    handled: list[str] = []

    async def _handler(ws: Any, req_id: str, *_args: Any) -> None:
        handled.append(req_id)
        await runtime.send_response(ws, req_id, ok=True, payload={})

    runtime.register_local_handler("/tui", "test.echo", _handler)
    ws = _Socket()
    connection = await _connect(runtime, ws)
    await _await_ack(ws)
    ws.sent.clear()
    gate.revoked.add(ALICE)

    await _serve(runtime, ws, [_request("r1")], connection)

    assert handled == []  # The deleted account's request is never executed.
    assert len(ws.sent) == 1
    denial = ws.sent[0]
    assert denial["type"] == "res" and denial["id"] == "r1"
    assert denial["ok"] is False
    assert denial["error"] == "account revoked"
    assert denial["code"] == "FORBIDDEN"


async def test_a_request_from_a_live_account_reaches_its_handler() -> None:
    gate = RecordingGate()
    runtime = _runtime(gate)
    handled: list[str] = []

    async def _handler(ws: Any, req_id: str, *_args: Any) -> None:
        handled.append(req_id)
        await runtime.send_response(ws, req_id, ok=True, payload={})

    runtime.register_local_handler("/tui", "test.echo", _handler)
    ws = _Socket()

    await _serve(runtime, ws, [_request("r1")])

    assert handled == ["r1"]
    replies = [frame for frame in ws.sent if frame.get("type") == "res"]
    assert [frame["ok"] for frame in replies] == [True]


# ── Write barrier ─────────────────────────────────────────────────────────────


async def test_nothing_more_is_written_to_a_revoked_account() -> None:
    # The account is deleted while its request is running: the result that
    # arrives afterwards is dropped instead of being written to the socket.
    gate = RecordingGate()
    runtime = _runtime(gate)
    ws = _Socket()
    connection = await _connect(runtime, ws)
    await _await_ack(ws)
    ws.sent.clear()
    gate.revoked.add(ALICE)

    await _reply(runtime, ws, "r1")
    await runtime.send_response(ws, "r2", ok=True, payload={"secret": "local"})
    await runtime.send_event(ws, "chat.delta", {"content": "stream"})

    assert ws.sent == []
    ws.incoming.put_nowait(None)
    await asyncio.wait_for(connection, timeout=5)


async def test_the_refusal_itself_is_written_to_a_revoked_account() -> None:
    # Without it the client would only see its connection fall silent.
    gate = RecordingGate(revoked={ALICE})
    runtime = _runtime(gate)
    ws = _Socket()

    await runtime.send_response(
        ws, "r1", ok=False, error="account revoked", code="FORBIDDEN",
    )

    assert [frame["code"] for frame in ws.sent] == ["FORBIDDEN"]


async def test_a_live_account_still_receives_results_and_events() -> None:
    gate = RecordingGate()
    runtime = _runtime(gate)
    ws = _Socket()
    connection = await _connect(runtime, ws)
    await _await_ack(ws)
    ws.sent.clear()

    await _reply(runtime, ws, "r1")
    await runtime.send_event(ws, "chat.delta", {"content": "stream"})

    assert [frame.get("type") for frame in ws.sent] == ["res", "event"]
    ws.incoming.put_nowait(None)
    await asyncio.wait_for(connection, timeout=5)


@pytest.mark.parametrize("gate", [None, RecordingGate(revoked={ALICE})])
async def test_an_unauthenticated_connection_is_never_blocked(gate: Any) -> None:
    # Personal deployments without IAM carry no UUID: no registration, no barrier.
    runtime = _runtime(gate, user_id=None)
    ws = _Socket()
    connection = await _connect(runtime, ws)
    await _await_ack(ws)
    ws.sent.clear()

    await _reply(runtime, ws, "r1")

    assert [frame.get("type") for frame in ws.sent] == ["res"]
    ws.incoming.put_nowait(None)
    await asyncio.wait_for(connection, timeout=5)
    if gate is not None:
        assert gate.registered == []


# ── Direct writes that bypass the queue ───────────────────────────────────────


async def test_a_malformed_frame_from_a_revoked_account_gets_no_reply() -> None:
    gate = RecordingGate()
    runtime = _runtime(gate)
    ws = _Socket()
    connection = await _connect(runtime, ws)
    await _await_ack(ws)
    ws.sent.clear()
    gate.revoked.add(ALICE)

    await _serve(runtime, ws, ["not json", json.dumps({"type": "event", "id": "x"})], connection)

    # Neither the "invalid json" nor the "invalid request" hint is written.
    assert [frame.get("code") for frame in ws.sent] == ["FORBIDDEN"]
    assert ws.sent[0]["id"] == "x"


async def test_a_session_routed_message_to_a_revoked_connection_is_dropped() -> None:
    # send() writes session-routed messages straight to the socket, without
    # going through the check at the end of send().
    gate = RecordingGate(revoked={ALICE})
    runtime = _runtime(gate)
    ws = _Socket()
    ws._gateway_iam_user_id = ALICE  # As the handshake leaves it.

    def _lookup(table, *_args, **_kwargs):
        # Only the session table resolves; nothing is pending for this reply.
        found = ws if table is runtime._session_to_client else None
        resolution = OutboundResolution(OutboundOutcome.DELIVERED, TargetLevel.SESSION, "tui", "")
        return found, resolution

    runtime._lookup_client_resolution = _lookup  # type: ignore[method-assign]
    runtime._extract_routing_session_id = lambda _msg, **_kwargs: "s1"  # type: ignore[method-assign]

    await runtime.send(
        Message(id="m1", session_id="", channel_id="tui", type="res", ok=True, params={},
                payload={"session_id": "s1", "secret": "result"}, timestamp=0.0)
    )

    assert ws.sent == []


async def test_a_broadcast_skips_the_connections_of_a_revoked_account() -> None:
    gate = RecordingGate(revoked={ALICE})
    runtime = _runtime(gate)
    deleted = _Socket()
    deleted._gateway_iam_user_id = ALICE
    other = _Socket()
    other._gateway_iam_user_id = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0c"
    runtime._find_channel_clients = lambda _channel: [deleted, other]  # type: ignore[method-assign]

    cron_push = Message(
        id="cron-push-1", session_id="", channel_id="tui", type="event", ok=True, params={},
        payload={"cron": {"job_id": "j1"}}, timestamp=0.0,
    )
    await runtime.send(cron_push)

    assert deleted.sent == []
    assert len(other.sent) == 1


async def test_no_connection_ack_is_sent_once_the_account_is_deleted() -> None:
    # The account is deleted between the registration and the acknowledgement.
    gate = RecordingGate()
    runtime = _runtime(gate)
    ws = _Socket()
    runtime.config.routes["/tui"].ws_channel.report_connect = lambda _ws: gate.revoked.add(ALICE)

    connection = await _connect(runtime, ws)
    # The hook that deletes the account runs right before the acknowledgement,
    # and nothing yields in between: once the account is revoked the decision
    # whether to acknowledge has been taken.
    for _ in range(200):
        if ALICE in gate.revoked:
            break
        await asyncio.sleep(0.005)
    await asyncio.sleep(0)

    assert not any(frame.get("event") == "connection.ack" for frame in ws.sent)
    ws.incoming.put_nowait(None)
    await asyncio.wait_for(connection, timeout=5)
