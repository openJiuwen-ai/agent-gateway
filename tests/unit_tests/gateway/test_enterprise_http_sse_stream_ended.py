# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Enterprise HTTP SSE stream-end marker: publish, intercept, and release order."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from e2a.agent_models import AgentResponseChunk
from e2a.message import EventType, Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.outbound import (
    HTTP_SSE_STREAM_ENDED_KEY,
    HttpSseOutbound,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.message_handler.message_handler import MessageHandler
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.fixture(autouse=True)
def _reset_message_handler_singleton():
    MessageHandler._instance = None
    yield
    MessageHandler._instance = None


def _handler(client: object | None = None) -> MessageHandler:
    return MessageHandler(
        client if client is not None else SimpleNamespace(),
        session_login_bindings=NullSessionLoginBindings(),
    )


async def _drain_robot_messages(handler: MessageHandler) -> list[Message]:
    messages: list[Message] = []
    while True:
        msg = await handler.consume_robot_messages(timeout=0.01)
        if msg is None:
            return messages
        messages.append(msg)


def _event_message(
    *,
    request_id: str,
    session_id: str,
    event_type: EventType,
    payload: dict[str, Any],
    ws_id: str,
) -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="web",
        session_id=session_id,
        params={},
        timestamp=0.0,
        ok=True,
        event_type=event_type,
        payload=payload,
        metadata={"ws_id": ws_id, "transport": "web-http"},
    )


def _marker_message(*, request_id: str, session_id: str, ws_id: str) -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="web",
        session_id=session_id,
        params={},
        timestamp=0.0,
        ok=True,
        event_type=EventType.CHAT_PROCESSING_STATUS,
        payload={
            "event_type": "gateway.http_sse_stream_ended",
            "request_id": request_id,
            "session_id": session_id,
        },
        metadata={
            "ws_id": ws_id,
            "transport": "web-http",
            HTTP_SSE_STREAM_ENDED_KEY: True,
        },
    )


async def _collect_sse(peer: HttpSseOutbound, request_id: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    async for frame in peer.iter_sse_frames(request_id, timeout=2):
        events.append(frame)
    return events


def _event_names(frames: list[dict[str, Any]]) -> list[str]:
    return [str(frame.get("event") or "") for frame in frames if frame.get("type") == "event"]


@pytest.mark.asyncio
async def test_notify_publishes_marker_only_for_enterprise_web_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    handler = _handler()
    published: list[Message] = []

    async def _capture(msg: Message) -> bool:
        published.append(msg)
        return True

    handler.publish_robot_messages = _capture  # type: ignore[method-assign]
    metadata = {
        "transport": "web-http",
        "ws_id": "ws-9263",
        "app_id": "default",
        "method": "chat.send",
    }

    await handler._notify_http_sse_request_stream_ended(
        "chat-9263", "sess-9263", "web", metadata,
    )
    assert len(published) == 1
    marker = published[0]
    assert marker.metadata[HTTP_SSE_STREAM_ENDED_KEY] is True
    assert marker.metadata["ws_id"] == "ws-9263"
    assert marker.payload["event_type"] == "gateway.http_sse_stream_ended"
    assert marker.payload["request_id"] == "chat-9263"

    published.clear()
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    await handler._notify_http_sse_request_stream_ended(
        "chat-9263", "sess-9263", "web", metadata,
    )
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    await handler._notify_http_sse_request_stream_ended(
        "chat-9263", "sess-9263", "tui", metadata,
    )
    await handler._notify_http_sse_request_stream_ended(
        "chat-9263", "sess-9263", "web", {**metadata, "transport": "web"},
    )
    await handler._notify_http_sse_request_stream_ended(
        "chat-9263", "sess-9263", "web", {**metadata, "ws_id": ""},
    )
    await handler._notify_http_sse_request_stream_ended(
        "", "sess-9263", "web", metadata,
    )
    assert published == []


@pytest.mark.asyncio
async def test_process_stream_publishes_marker_after_chat_final(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    request_id = "chat-9263-stream"

    class _Client:
        async def send_request_stream(self, env: object):
            yield AgentResponseChunk(
                request_id=request_id,
                channel_id="web",
                payload={"event_type": "chat.delta", "content": "你好"},
            )
            yield AgentResponseChunk(
                request_id=request_id,
                channel_id="web",
                payload={
                    "event_type": "chat.processing_status",
                    "is_processing": False,
                    "request_id": request_id,
                },
            )
            yield AgentResponseChunk(
                request_id=request_id,
                channel_id="web",
                payload={"event_type": "chat.final", "content": "你好"},
            )

    handler = _handler(_Client())
    handler._broadcast_task_global_running = AsyncMock()
    env = SimpleNamespace(
        request_id=request_id,
        channel="web",
        params={"content": "hello", "mode": "agent"},
    )
    await handler.process_stream(
        env,
        session_id="sess-9263-stream",
        request_metadata={
            "transport": "web-http",
            "ws_id": "ws-9263-stream",
            "method": "chat.send",
            "app_id": "default",
        },
    )

    outputs = await _drain_robot_messages(handler)
    event_types = [
        str((msg.payload or {}).get("event_type") or "")
        for msg in outputs
        if isinstance(msg.payload, dict)
    ]
    assert "chat.final" in event_types
    assert "gateway.http_sse_stream_ended" in event_types
    assert event_types.index("chat.final") < event_types.index("gateway.http_sse_stream_ended")
    marker = next(
        msg for msg in outputs
        if isinstance(msg.payload, dict)
        and msg.payload.get("event_type") == "gateway.http_sse_stream_ended"
    )
    assert marker.metadata[HTTP_SSE_STREAM_ENDED_KEY] is True
    assert marker.metadata["ws_id"] == "ws-9263-stream"
    assert outputs[-1] is marker


@pytest.mark.asyncio
async def test_web_channel_marker_releases_held_status_and_is_not_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    peer = HttpSseOutbound(session_id="sess-pause")
    ws_id = channel.register_request_outbound(peer)
    request_id = "chat-pause"
    try:
        peer.accept_frame({
            "type": "res", "id": request_id, "ok": True, "payload": {"accepted": True},
        })
        peer.accept_frame({
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "partial", "request_id": request_id},
        })
        peer.accept_frame({
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False, "request_id": request_id},
        })
        assert peer._held_processing_status is not None

        await channel.send(_marker_message(
            request_id=request_id, session_id="sess-pause", ws_id=ws_id,
        ))
        frames = await asyncio.wait_for(_collect_sse(peer, request_id), timeout=2)
        names = _event_names(frames)
        assert names == ["chat.delta", "chat.processing_status"]
        assert all(
            (frame.get("payload") or {}).get("event_type") != "gateway.http_sse_stream_ended"
            for frame in frames
        )
        assert peer._held_processing_status is None
        assert peer._request_stream_ended is True
    finally:
        await channel.unregister_request_outbound(peer)


@pytest.mark.asyncio
async def test_marker_after_chat_final_keeps_success_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    peer = HttpSseOutbound(session_id="sess-success")
    ws_id = channel.register_request_outbound(peer)
    request_id = "chat-success"
    try:
        peer.accept_frame({
            "type": "res", "id": request_id, "ok": True, "payload": {"accepted": True},
        })
        await channel.send(_event_message(
            request_id=request_id,
            session_id="sess-success",
            event_type=EventType.CHAT_DELTA,
            payload={"event_type": "chat.delta", "content": "你好", "request_id": request_id},
            ws_id=ws_id,
        ))
        await channel.send(_event_message(
            request_id=request_id,
            session_id="sess-success",
            event_type=EventType.CHAT_PROCESSING_STATUS,
            payload={
                "event_type": "chat.processing_status",
                "is_processing": False,
                "request_id": request_id,
            },
            ws_id=ws_id,
        ))
        await channel.send(_event_message(
            request_id=request_id,
            session_id="sess-success",
            event_type=EventType.CHAT_FINAL,
            payload={"event_type": "chat.final", "content": "你好", "request_id": request_id},
            ws_id=ws_id,
        ))
        await channel.send(_marker_message(
            request_id=request_id, session_id="sess-success", ws_id=ws_id,
        ))
        frames = await asyncio.wait_for(_collect_sse(peer, request_id), timeout=2)
        assert _event_names(frames) == ["chat.delta", "chat.final", "chat.processing_status"]
        assert all(
            (frame.get("payload") or {}).get("event_type") != "gateway.http_sse_stream_ended"
            for frame in frames
        )
    finally:
        await channel.unregister_request_outbound(peer)


@pytest.mark.asyncio
async def test_session_live_outbound_ignores_stream_end_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    peer = HttpSseOutbound(session_id="sess-live")
    peer.session_live = True
    ws_id = channel.register_request_outbound(peer)
    try:
        await channel.send(_marker_message(
            request_id="chat-live", session_id="sess-live", ws_id=ws_id,
        ))
        assert peer._request_stream_ended is False
        assert peer._frames.empty()
    finally:
        await channel.unregister_request_outbound(peer)
