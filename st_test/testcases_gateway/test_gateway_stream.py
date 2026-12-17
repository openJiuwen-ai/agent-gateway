# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""gateway /ws 流式转发契约：AgentServer 分片经 gateway 转成事件帧。"""

from __future__ import annotations

import time

from tests._support.contract_snapshot import assert_contract_baseline


def test_chat_send_stream_relays_terminal_event(gateway_ws, stub_agent_server) -> None:
    before = len(stub_agent_server.requests)

    frames = gateway_ws.request(
        "chat.send",
        {"content": "stub-hello", "session_id": "st-session"},
        rid="st-stream",
        is_stream=True,
        timeout=20.0,
    )
    events = [frame.get("event") for frame in frames if frame.get("type") == "event"]

    assert "chat.processing_status" not in events
    assert "chat.delta" in events
    assert "chat.final" in events

    envelope = next(
        item for item in stub_agent_server.requests[before:]
        if item.get("request_id") == "st-stream"
    )
    assert envelope["method"] == "chat.send"
    assert envelope["is_stream"] is True
    assert_contract_baseline("ws_chat_stream", {"frames": frames, "e2a": envelope})


def test_chat_send_relays_agent_status_after_final(gateway_ws, stub_agent_server, monkeypatch) -> None:
    rid = "st-stream-revisions"
    session_id = "st-session-revisions"
    monkeypatch.setitem(stub_agent_server.stream_payloads, rid, (
        {"event_type": "chat.processing_status", "is_processing": True, "runtime_state_revision": 7},
        {"event_type": "chat.delta", "content": "hello"},
        {"event_type": "chat.final", "content": "hello"},
        {"event_type": "chat.processing_status", "is_processing": False, "runtime_state_revision": 11},
    ))
    _assert_status_after_final(gateway_ws, rid, session_id)


def _assert_status_after_final(gateway_ws, rid: str, session_id: str) -> None:
    frames = gateway_ws.request(
        "chat.send", {"content": "hello", "session_id": session_id}, rid=rid, is_stream=True,
    )
    assert frames[-1].get("event") == "chat.final"
    # request() stops at the final text. Session state can commit later.
    deadline = time.monotonic() + 5
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "No committed status received after chat.final"
        frame = gateway_ws.recv_frame(timeout=remaining)
        if frame.get("event") == "chat.processing_status":
            frames.append(frame)
            break

    states = [frame["payload"] for frame in frames if frame.get("event") == "chat.processing_status"]
    assert [(state["is_processing"], state["runtime_state_revision"]) for state in states] == [
        (True, 7), (False, 11),
    ]
    assert all(state["session_id"] == session_id and state["request_id"] == rid for state in states)


def test_missing_web_terminal_recovers_agent_revision(gateway_ws, stub_agent_server, monkeypatch) -> None:
    from testcases_gateway import stub_agent_server as agent

    rid, sid = "st-stream-lost", "st-session-lost"
    monkeypatch.setitem(stub_agent_server.stream_payloads, rid, (
        {"event_type": "chat.processing_status", "is_processing": True, "runtime_state_revision": 7},
        {"event_type": "chat.final", "content": "done"},
    ))
    monkeypatch.setitem(agent._UNARY_PAYLOADS, "session.get_metadata", {
        "session_id": sid, "runtime": {"revision": 11, "is_processing": False},
    })
    _assert_status_after_final(gateway_ws, rid, sid)
    [query] = [
        req for req in stub_agent_server.requests
        if req.get("method") == "session.get_metadata" and req.get("session_id") == sid
    ]
    assert query["request_id"] != rid and not query["is_stream"]
