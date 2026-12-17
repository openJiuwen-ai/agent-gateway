# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""飞书同一轮的重复终态帧不得再回落成一条可见的「[状态] 已完成」。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)


def _channel() -> FeishuChannel:
    return FeishuChannel(
        FeishuConfig(enabled=True, app_id="cli_test", app_secret="secret"),
        MagicMock(spec=RobotMessageRouter),
    )


def _terminal(request_id: str = "req-1") -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={
            "event_type": "chat.processing_status",
            "request_id": request_id,
            "is_processing": False,
            "is_complete": True,
        },
        metadata={"feishu_chat_id": "oc_chat"},
    )


def _busy(request_id: str = "req-1") -> Message:
    message = _terminal(request_id)
    message.payload = {
        **message.payload,
        "is_processing": True,
        "is_complete": False,
    }
    return message


async def _dispatch(channel: FeishuChannel, message: Message) -> bool:
    return await channel._handle_cardkit_streaming_event(
        message,
        "chat.processing_status",
        message.payload,
        message.metadata,
        None,
    )


@pytest.mark.asyncio
async def test_repeated_terminal_is_swallowed_instead_of_falling_back() -> None:
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    session = AsyncMock()
    channel._cardkit_sessions[key] = session

    # 第一条终态 finalize 掉卡片，会话随之弹掉。
    assert await _dispatch(channel, _terminal()) is True
    session.finalize.assert_awaited_once()
    assert key not in channel._cardkit_sessions

    # 第二条终态：没有任何卡片可 finalize，必须被就地吞掉，
    # 否则 send() 会回落到 "[状态] 已完成" 再发一条消息。
    assert await _dispatch(channel, _terminal()) is True


@pytest.mark.asyncio
async def test_terminal_after_busy_is_not_treated_as_duplicate() -> None:
    """同一 request 重新变忙（补问、续跑）后，新的终态仍然要渲染。"""
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    channel._cardkit_sessions[key] = AsyncMock()

    assert await _dispatch(channel, _terminal()) is True
    assert await _dispatch(channel, _terminal()) is True

    # 重新变忙撤销终态标记；下一张卡片的终态必须放行。
    channel._cardkit_sessions[key] = AsyncMock()
    await _dispatch(channel, _busy())
    session = AsyncMock()
    channel._cardkit_sessions[key] = session
    assert await _dispatch(channel, _terminal()) is True
    session.finalize.assert_awaited_once()


@pytest.mark.asyncio
async def test_terminals_of_different_delivery_targets_are_independent() -> None:
    channel = _channel()
    channel._cardkit_sessions["req-1\0oc_chat\0chat_id"] = AsyncMock()
    other = _terminal()
    other.metadata = {"feishu_chat_id": "oc_other"}
    channel._cardkit_sessions["req-1\0oc_other\0chat_id"] = AsyncMock()

    assert await _dispatch(channel, _terminal()) is True
    assert await _dispatch(channel, other) is True
