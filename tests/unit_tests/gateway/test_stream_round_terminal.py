"""EOF must settle the latest round of a persistent team stream exactly once."""

import asyncio

import pytest
from e2a.agent_models import AgentResponseChunk
from e2a.wire_codec import encode_agent_chunk_for_wire

from tests.unit_tests.gateway.test_issue_5448_zombie_stream_terminal_frame import (
    SESSION_ID,
    _start_stream,
    gateway,  # noqa: F401 - shared pytest fixture
)


def _status(rid: str, revision: int, busy: bool) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=rid,
        channel_id="web",
        payload={
            "event_type": "chat.processing_status",
            "request_id": rid,
            "session_id": SESSION_ID,
            "runtime_state_revision": revision,
            "is_processing": busy,
            "is_complete": not busy,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("last_false_revision", "expected_terminal_revision"),
    [
        pytest.param(None, None, id="eof-after-reopen"),
        pytest.param(2, None, id="stale-false-does-not-suppress-fallback"),
        pytest.param(4, 4, id="second-terminal-suppresses-fallback"),
    ],
)
async def test_stream_eof_settles_reopened_round(gateway, last_false_revision, expected_terminal_revision):
    handler, client = gateway
    rid = "persistent-team-request"
    client.scripts[rid] = [_status(rid, 1, True), _status(rid, 2, False), _status(rid, 3, True)]
    if last_false_revision is not None:
        client.scripts[rid].append(_status(rid, last_false_revision, False))

    await _start_stream(handler, rid)
    task = handler._stream_tasks[rid]
    client.release.set()
    await asyncio.wait_for(task, timeout=2)

    statuses = []
    while (msg := await handler.consume_robot_messages(timeout=0)) is not None:
        payload = msg.payload or {}
        if payload.get("event_type") == "chat.processing_status":
            assert payload["request_id"] == rid
            statuses.append((payload["is_processing"], payload.get("runtime_state_revision")))

    assert statuses == [
        (True, None),  # Gateway announces the request before consuming the stream.
        (True, 1),
        (False, 2),
        (True, 3),
        (False, expected_terminal_revision),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("push_first", [True, False])
@pytest.mark.parametrize("last_revision", [2, 4])
async def test_push_and_stream_share_round_boundary(gateway, push_first, last_revision):
    handler, client = gateway
    rid = "mixed-team-request"
    initial = [_status(rid, 1, True), _status(rid, 2, False)]
    client.scripts[rid] = initial[:1] if push_first else initial
    await _start_stream(handler, rid)
    task = handler._stream_tasks[rid]
    assert await asyncio.wait_for(client.started.get(), timeout=2) == rid

    async def push(chunk):
        wire = encode_agent_chunk_for_wire(chunk, response_id=rid, sequence=0)
        await handler._handle_agent_server_push(wire)

    if push_first:
        await push(initial[1])
        assert rid in handler._push_terminal_streams
        await handler.publish_stream_chunk(_status(rid, 3, True), session_id=SESSION_ID)
    else:
        await push(_status(rid, 3, True))
    await push(_status(rid, last_revision, False))
    client.release.set()
    await asyncio.wait_for(task, timeout=2)
    terminals = []
    while True:
        msg = await handler.consume_robot_messages(timeout=0)
        if msg is None:
            break
        payload = msg.payload or {}
        if payload.get("event_type") == "chat.processing_status" and payload.get("is_processing") is False:
            terminals.append(payload.get("runtime_state_revision"))
    assert terminals == [2, 4 if last_revision == 4 else None]
    assert rid not in handler._owner_terminal_streams
    assert rid not in handler._push_terminal_streams


@pytest.mark.asyncio
async def test_web_stream_round_notice_before_committed_push(gateway) -> None:
    handler, client = gateway
    rid = "team-slash-request"
    notice = _status(rid, 3, False)
    # The Team adapter only identifies the request on the stream envelope.
    notice.payload.pop("request_id")
    notice.payload.pop("runtime_state_revision")
    client.scripts[rid] = [_status(rid, 3, True), notice]
    await _start_stream(handler, rid)
    task = handler._stream_tasks[rid]
    # Wait until the notice is actually published before delivering the push.
    while (msg := await handler.consume_robot_messages(timeout=2)) is not None:
        if (msg.payload or {}).get("is_processing") is False:
            break
    assert msg is not None
    assert msg.payload["request_id"] == rid
    assert msg.payload.get("runtime_state_revision") is None

    wire = encode_agent_chunk_for_wire(_status(rid, 4, False), response_id=rid, sequence=0)
    await handler._handle_agent_server_push(wire)
    client.release.set()
    await asyncio.wait_for(task, timeout=2)

    terminals = []
    while (msg := await handler.consume_robot_messages(timeout=0)) is not None:
        payload = msg.payload or {}
        if payload.get("event_type") == "chat.processing_status" and payload.get("is_processing") is False:
            terminals.append((payload.get("request_id"), payload.get("runtime_state_revision")))
    assert terminals == [(rid, 4)]
