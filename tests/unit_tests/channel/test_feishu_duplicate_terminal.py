# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""飞书同一轮的重复终态帧不得再回落成一条可见的「[状态] 已完成」。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_streaming_card import (
    CardKitError,
)


def _channel() -> FeishuChannel:
    return FeishuChannel(
        FeishuConfig(enabled=True, app_id="cli_test", app_secret="secret"),
        MagicMock(spec=RobotMessageRouter),
    )


def _terminal(request_id: str = "req-1", *, rid: str | None = None) -> Message:
    payload = {
        "event_type": "chat.processing_status",
        "request_id": request_id,
        "is_processing": False,
        "is_complete": True,
    }
    if rid is not None:
        payload["rid"] = rid
    return Message(
        id=request_id,
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload=payload,
        metadata={"feishu_chat_id": "oc_chat"},
    )


def _busy(request_id: str = "req-1", *, rid: str | None = None) -> Message:
    message = _terminal(request_id, rid=rid)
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


@pytest.mark.asyncio
async def test_failed_finalize_does_not_consume_terminal_mark() -> None:
    """finalize 失败（无会话）时不能记账，否则后续重试被吞，卡片永远关不掉。"""
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"

    # 首次终态没有卡片会话 → 返回 False，不写标记。
    assert await _dispatch(channel, _terminal()) is False
    assert channel._status_terminals.contains("req-1\0oc_chat\0chat_id") is False

    # 重试终态到达时卡片已建好，必须仍能进入 finalize。
    session = AsyncMock()
    channel._cardkit_sessions[key] = session
    assert await _dispatch(channel, _terminal()) is True
    session.finalize.assert_awaited_once()


@pytest.mark.asyncio
async def test_cardkit_error_does_not_consume_terminal_mark() -> None:
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    failing = AsyncMock()
    failing.finalize.side_effect = CardKitError("boom")
    channel._cardkit_sessions[key] = failing

    assert await _dispatch(channel, _terminal()) is False
    assert channel._status_terminals.contains("req-1\0oc_chat\0chat_id") is False


@pytest.mark.asyncio
async def test_late_busy_frame_does_not_reopen_rendered_terminal(monkeypatch) -> None:
    """终态渲染后到达的同轮迟到 true 帧不能清掉标记，随后重发终态仍被吞。"""
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    session = AsyncMock()
    channel._cardkit_sessions[key] = session
    assert await _dispatch(channel, _terminal()) is True

    # 迟到 true 帧：此时没有卡片可重开，不应撤销终态标记。
    monkeypatch.setattr(channel, "_start_cardkit_session", AsyncMock(return_value=False))
    assert await _dispatch(channel, _busy()) is False

    # 再来的重复终态仍须被吞掉（不回落发送）。
    assert await _dispatch(channel, _terminal()) is True
    session.finalize.assert_awaited_once()


@pytest.mark.asyncio
async def test_late_busy_of_previous_round_does_not_reopen_current_terminal(monkeypatch) -> None:
    """不同轮次 rid 的 true 帧不会撤销当前轮的终态标记。"""
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    channel._cardkit_sessions[key] = AsyncMock()
    assert await _dispatch(channel, _terminal(rid="round-2")) is True

    # 上一轮迟到的 true 帧只会撤销上一轮自己的标记。
    monkeypatch.setattr(channel, "_start_cardkit_session", AsyncMock(return_value=True))
    await _dispatch(channel, _busy(rid="round-1"))

    # 当前轮的重复终态仍然被吞。
    assert await _dispatch(channel, _terminal(rid="round-2")) is True


async def test_write_failure_exits_streaming_without_claiming_terminal_success():
    channel = _channel()
    client = channel._cardkit_client = AsyncMock()
    client.create_card.return_value = "card"
    channel._create_and_send_message = AsyncMock()
    key = "req-1\0oc_chat\0chat_id"
    assert await _dispatch(channel, _busy())
    client.update_content.side_effect = CardKitError("write")
    channel._cardkit_sessions[key].replace("partial")
    assert not await _dispatch(channel, _terminal())
    client.close_card.assert_awaited_once_with("card", "", 2)
    assert not channel._status_terminals.contains(key)
    assert key not in channel._cardkit_sessions
    assert key not in channel._cardkit_buffers


async def test_stop_joins_the_card_after_its_delivery_waiter_was_cancelled():
    channel = _channel()
    client = channel._cardkit_client = AsyncMock()
    client.create_card.return_value = "card"
    channel._create_and_send_message = AsyncMock()
    entered, release = asyncio.Event(), asyncio.Event()

    async def close(*args):
        entered.set()
        await release.wait()

    client.close_card.side_effect = close
    key = "req-1\0oc_chat\0chat_id"
    assert await _dispatch(channel, _busy())
    sender = asyncio.create_task(_dispatch(channel, _terminal()))
    await asyncio.wait_for(entered.wait(), 2)
    sender.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sender, 2)
    assert key not in channel._cardkit_sessions
    assert not channel._status_terminals.contains(key)
    stopping = asyncio.create_task(channel.stop())
    try:
        await asyncio.sleep(0)
        assert not stopping.done()
    finally:
        release.set()
        await asyncio.wait_for(stopping, 2)
    client.close_card.assert_awaited_once_with("card", "", 1)
    assert not channel._cardkit_finalizers


async def test_old_finalizer_cannot_retire_a_replacement_session():
    channel = _channel()
    key = "req-1\0oc_chat\0chat_id"
    previous, replacement = AsyncMock(), AsyncMock()
    channel._cardkit_sessions[key] = previous

    async def replace(_text):
        channel._cardkit_sessions[key] = replacement
        channel._cardkit_buffers[key] = "new"

    previous.finalize.side_effect = replace
    assert await _dispatch(channel, _terminal())
    assert channel._cardkit_sessions[key] is replacement
    assert channel._cardkit_buffers[key] == "new"
    assert not channel._status_terminals.contains(key)
    assert await _dispatch(channel, _terminal())
    replacement.finalize.assert_awaited_once()
