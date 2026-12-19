# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Steer 中途输入必须在飞书渠道得到可见回执。"""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_steer_ack import (
    STEER_ACK_TEXT,
    build_steer_ack_card,
    is_steer_ack,
)


def _make_channel() -> FeishuChannel:
    config = FeishuConfig(
        enabled=True,
        app_id="cli_test_app",
        app_secret="test_app_secret",
        enable_streaming=False,
    )
    channel = FeishuChannel(config, MagicMock(spec=RobotMessageRouter))
    channel._api_client = MagicMock()
    channel._file_service = None
    return channel


def _accepted_message(payload_extra: dict | None = None) -> Message:
    payload: dict = {"event_type": "runtime.accepted", "request_id": "req-1"}
    if payload_extra:
        payload.update(payload_extra)
    return Message(
        id="req-1",
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload=payload,
        event_type=None,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=False,
    )


@pytest.mark.parametrize(
    ("event_name", "payload", "expected"),
    [
        ("runtime.accepted", {"input_boundary": "stream"}, True),
        ("runtime.accepted", {"input_boundary": "queue"}, False),
        ("runtime.accepted", {}, False),
        ("runtime.accepted", None, False),
        ("chat.final", {"input_boundary": "stream"}, False),
        # 契约容错（AI 检视 12-09 00:20 轮 verify 项）：上游大小写/空白口径差异
        # 不得让回执静默失效；未知边界仍按非 steer 处理，不误发回执。
        ("runtime.accepted", {"input_boundary": " Stream "}, True),
        ("runtime.accepted", {"input_boundary": "STREAM"}, True),
        ("runtime.accepted", {"input_boundary": "turn"}, False),
        ("runtime.accepted", {"input_boundary": None}, False),
        ("runtime.accepted", {"input_boundary": 1}, False),
    ],
)
def test_is_steer_ack(event_name: str, payload, expected: bool) -> None:
    """只有带 stream 边界的 accepted 才算 steer 回执。"""
    assert is_steer_ack(event_name, payload) is expected


def test_build_steer_ack_card_is_valid_interactive_json() -> None:
    card = json.loads(build_steer_ack_card())
    assert card["elements"][0]["text"]["content"] == STEER_ACK_TEXT


def test_steer_ack_is_sent_to_user() -> None:
    """带 stream 边界的 accepted 必须落成一条可见消息。"""
    channel = _make_channel()
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    asyncio.run(channel.send(_accepted_message({"input_boundary": "stream"})))

    assert len(sent) == 1
    content = json.loads(sent[0][2])
    assert content["elements"][0]["text"]["content"] == STEER_ACK_TEXT


def test_plain_accepted_stays_silent() -> None:
    """普通请求的 accepted 不带边界标记，不得新增用户可见消息。"""
    channel = _make_channel()
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    asyncio.run(channel.send(_accepted_message()))

    assert sent == []


def test_unknown_boundary_logs_warning(caplog) -> None:
    """未知边界必须留痕：契约漂移可见，且不误发回执。"""
    import logging

    with caplog.at_level(logging.WARNING):
        assert is_steer_ack("runtime.accepted", {"input_boundary": "parallel"}) is False
    assert any("unknown input_boundary" in r.getMessage() for r in caplog.records)
