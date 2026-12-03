# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WeChat consumes transport markers without losing business messages."""

from unittest.mock import AsyncMock

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.im_platforms.wechat.wechat_connect import (
    WechatChannel,
    WechatConfig,
)


def _message(event_type: EventType, payload: dict[str, object]) -> Message:
    return Message(
        id="wechat-completion", type="event", channel_id="wechat", session_id="sess-1",
        params={}, timestamp=0, ok=True,
        event_type=event_type, payload=payload, metadata={"wechat_user_id": "user-1"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"is_complete": True},
    {"is_complete": True, "execution_id": "execution-1"},
])
async def test_wechat_consumes_completion_marker_after_delta(monkeypatch, payload) -> None:
    channel = WechatChannel(WechatConfig(bot_token="test-token"), None)
    channel._http = object()
    send = AsyncMock()
    monkeypatch.setattr(channel, "_send_text_chunks_to_user", send)
    await channel.send(_message(EventType.CHAT_DELTA, {"content": "buffered delta"}))
    assert channel._streaming_sessions == {"user-1"}
    assert channel._delta_leading["sess-1"] == "buffered delta"

    await channel.send(_message(EventType.CHAT_FINAL, payload))

    send.assert_not_awaited()
    assert not channel._streaming_sessions
    assert "sess-1" not in channel._delta_leading
    assert channel._delta_accumulator.flush("sess-1") == ""


@pytest.mark.parametrize("payload", [
    {"is_complete": True, "event_type": "chat.final", "content": "", "execution_id": "execution-1"},
    {"is_complete": True, "content": "available skills", "execution_id": "execution-1"},
    {"is_complete": True, "error": "model failed", "execution_id": "execution-1"},
    {"is_complete": True, "control_data": {"state": "ready"}, "execution_id": "execution-1"},
    {"is_complete": False, "execution_id": "execution-1"},
])
def test_wechat_keeps_business_payloads_out_of_completion_markers(payload) -> None:
    assert not WechatChannel._is_stream_complete_marker(_message(EventType.CHAT_FINAL, payload))


@pytest.mark.asyncio
async def test_wechat_sends_completed_business_notice(monkeypatch) -> None:
    channel = WechatChannel(WechatConfig(bot_token="test-token"), None)
    channel._http = object()
    send = AsyncMock()
    monkeypatch.setattr(channel, "_send_text_chunks_to_user", send)
    monkeypatch.setattr(channel, "_should_skip_due_to_send_limit", AsyncMock(return_value=False))
    message = _message(EventType.CHAT_FINAL, {
        "is_complete": True, "content": "available skills", "execution_id": "execution-1",
    })

    await channel.send(message)

    send.assert_awaited_once_with(message, "available skills")
