# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""!623 可达性断言：心跳依赖的 keepalive 帧必须真能到达飞书通道。

`publish_stream_chunk` 原先把 keepalive 一律丢弃，飞书的长静默心跳分支因此
永远不可达；此处锁定「按通道能力转发」的语义：
- 声明了 WANTS_STREAM_KEEPALIVE 的通道（飞书）收到该帧；
- 未声明的通道维持「不投递」语义；
- 返回值仍是 False（不进入正常业务投递链路）。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.agent_models import AgentResponseChunk

from agent_gateway.channel_manager.base import BaseChannel
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_silent_heartbeat import (
    SilentHeartbeatTracker,
)
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.message_handler.message_handler import MessageHandler
from agent_gateway.routing.keys import ChannelKey


def _keepalive_chunk(channel_id: str) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id="req-keepalive",
        channel_id=channel_id,
        is_complete=False,
        payload={"event_type": "keepalive"},
    )


def _handler_for(channel_id_wanted: str) -> tuple[MessageHandler, list[object]]:
    handler = object.__new__(MessageHandler)
    handler._stream_app_ids = {}
    handler._stream_metadata = {}
    handler._channel_manager = SimpleNamespace(
        channel_wants_stream_keepalive=lambda cid: cid == channel_id_wanted,
    )
    published: list[object] = []

    async def _capture(msg: object) -> None:
        published.append(msg)

    handler.publish_robot_messages = _capture
    return handler, published


@pytest.mark.asyncio
async def test_feishu_channel_opts_in_and_others_default_off() -> None:
    assert FeishuChannel.WANTS_STREAM_KEEPALIVE is True
    assert BaseChannel.WANTS_STREAM_KEEPALIVE is False


@pytest.mark.asyncio
async def test_keepalive_reaches_interested_channel() -> None:
    handler, published = _handler_for("feishu")
    forwarded = await handler.publish_stream_chunk(
        _keepalive_chunk("feishu"), session_id="s1", request_metadata=None,
    )
    assert forwarded is False, "keepalive 不得进入正常业务投递链路"
    assert len(published) == 1, "声明了能力的通道必须收到保活帧"
    assert published[0].payload["event_type"] == "keepalive"
    assert published[0].channel_id == "feishu"


@pytest.mark.asyncio
async def test_keepalive_not_delivered_to_other_channels() -> None:
    handler, published = _handler_for("feishu")
    forwarded = await handler.publish_stream_chunk(
        _keepalive_chunk("wecom"), session_id="s1", request_metadata=None,
    )
    assert forwarded is False
    assert published == [], "未声明的通道维持不投递语义"


@pytest.mark.asyncio
async def test_keepalive_without_channel_manager_is_dropped() -> None:
    handler, published = _handler_for("feishu")
    handler._channel_manager = None
    forwarded = await handler.publish_stream_chunk(
        _keepalive_chunk("feishu"), session_id="s1", request_metadata=None,
    )
    assert forwarded is False
    assert published == []


# ── AI 检视 2026-12-09 两条 Medium（208180423 / 208180424）──


def _real_manager(feishu: FeishuChannel) -> tuple[MessageHandler, object]:
    """真实 ChannelManager 装配（非 lambda 替身）：能力判定必须由注册通道的
    类属性 WANTS_STREAM_KEEPALIVE 决定。"""
    from agent_gateway.channel_manager.channel_manager import ChannelManager

    handler = object.__new__(MessageHandler)
    handler._stream_app_ids = {}
    handler._stream_metadata = {}
    handler.publish_robot_messages = AsyncMock()
    manager = ChannelManager(handler)
    manager.register_channel(feishu)
    handler._channel_manager = manager
    return handler, manager


@pytest.mark.asyncio
async def test_channel_manager_keepalive_gate_reads_registered_channel_capability() -> None:
    """评审意见 #208180424（一）：能力判定不得被 lambda 替身化——真实
    ChannelManager + 已注册 FeishuChannel 时 gate 必须为 True，未注册/非飞书
    通道为 False（按 app_id 误匹配或读不到类属性都会让本用例红）。"""
    feishu = FeishuChannel(
        FeishuConfig(channel_id="feishu", app_id="app", app_secret="secret"),
        RobotMessageRouter(),
    )
    handler, manager = _real_manager(feishu)
    assert manager.channel_wants_stream_keepalive("feishu") is True
    assert manager.channel_wants_stream_keepalive("wecom") is False
    assert manager.channel_wants_stream_keepalive("") is False
    # 注册一个不声明能力的通道：同样按类属性拒绝，而非按 channel_id 白名单
    silent = MagicMock()
    silent.WANTS_STREAM_KEEPALIVE = False
    manager.register_channel_by_key(ChannelKey("wecom", "app"), silent)
    assert manager.channel_wants_stream_keepalive("wecom") is False
    # 端到端：真实 manager 下 keepalive 仍按转发语义到达 publish_robot_messages
    forwarded = await handler.publish_stream_chunk(
        _keepalive_chunk("feishu"), session_id="s1", request_metadata=None,
    )
    assert forwarded is False
    handler.publish_robot_messages.assert_awaited_once()


@pytest.mark.asyncio
async def test_forwarded_keepalive_carries_feishu_route_and_emits_visible_heartbeat() -> None:
    """评审意见 #208180424（二）：转发消息必须带飞书路由所需 metadata 与
    request_id；把转发结果直接喂给真实 FeishuChannel.send，须落成一条可见心跳
    ——形成端到端闭合（缺 metadata 时 _extract_receive_info 取不到接收方＝红）。"""
    handler, published = _handler_for("feishu")
    forwarded = await handler.publish_stream_chunk(
        _keepalive_chunk("feishu"),
        session_id="s1",
        request_metadata={"feishu_chat_id": "oc_chat", "feishu_chat_type": "group"},
    )
    assert forwarded is False
    assert len(published) == 1
    msg = published[0]
    assert msg.id == "req-keepalive", "request_id 必须原样透传（心跳按请求记账）"
    assert msg.metadata.get("feishu_chat_id") == "oc_chat"
    assert msg.metadata.get("feishu_chat_type") == "group"

    channel = FeishuChannel(
        FeishuConfig(channel_id="feishu", app_id="app", app_secret="secret", enable_streaming=False),
        RobotMessageRouter(),
    )
    channel._api_client = MagicMock()
    channel._send_feishu_message = AsyncMock()
    # 注入时钟：请求已静默 10 分钟（越过 180s 阈值），确定性触发可见心跳，
    # 不依赖真实 sleep，也不用替身绕过 tracker 判定。
    now = {"t": 1000.0}
    tracker = SilentHeartbeatTracker(
        threshold_seconds=180.0, interval_seconds=60.0, clock=lambda: now["t"]
    )
    tracker.touch("req-keepalive")
    now["t"] += 600.0
    channel._silent_heartbeat = tracker
    await channel.send(msg)
    channel._send_feishu_message.assert_awaited_once()
    assert channel._send_feishu_message.await_args.args[0] == "oc_chat"
