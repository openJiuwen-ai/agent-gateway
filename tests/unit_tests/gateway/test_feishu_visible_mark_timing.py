# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""评审 #208253084 / #208253104 / #208253121：可见输出登记时机、forget 调用点、
退避常量单一来源。

三条意见的共同点都是「登记/清理的时点」与「口径分裂」，因此这里全部用行为断言
钉死，而不是断言实现细节：

1. ``chat.processing_status`` 只有真的落了卡片才算可见输出——team 模式本来不建
   卡片、普通模式 ``_start_cardkit_session`` 失败时也没有卡片，两者都不得重置
   静默窗口，否则心跳在这些场景永远不触发。
2. ``SilentHeartbeatTracker.forget`` 必须在请求结束路径被调用，不能只靠 2h 惰性
   回收。
3. 渠道侧的退避常量不得与心跳模块各自为源。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2a.message import EventType

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu import feishu_connect
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_silent_heartbeat import (
    DEFAULT_RETRY_BASE_SECONDS,
    DEFAULT_RETRY_MAX_SECONDS,
    SilentHeartbeatTracker,
)


def _channel() -> FeishuChannel:
    channel = FeishuChannel(
        FeishuConfig(
            channel_id="feishu",
            app_id="app",
            app_secret="secret",
            enable_streaming=True,
        ),
        RobotMessageRouter(),
    )
    channel._silent_heartbeat = SilentHeartbeatTracker()
    return channel


def _msg(request_id: str = "req-1") -> SimpleNamespace:
    return SimpleNamespace(
        id=request_id,
        payload={},
        event_type=EventType.CHAT_PROCESSING_STATUS,
        metadata={},
    )


def _delivery() -> SimpleNamespace:
    return SimpleNamespace(chat_id="oc_chat", id_type="chat_id")


def _spy_marks(channel: FeishuChannel) -> list[str]:
    marks: list[str] = []
    original = channel._silent_heartbeat.mark_visible

    def _record(key: str) -> None:
        marks.append(key)
        original(key)

    channel._silent_heartbeat.mark_visible = _record  # type: ignore[method-assign]
    return marks


@pytest.mark.asyncio
async def test_team_mode_processing_status_does_not_reset_silence() -> None:
    """team 模式不产卡片：processing_status 不得登记可见输出。"""
    channel = _channel()
    marks = _spy_marks(channel)

    handled = await channel._handle_cardkit_streaming_event(
        _msg(),
        "chat.processing_status",
        {"is_processing": True},
        {"mode": "team"},
        _delivery(),
    )

    assert handled is True
    assert marks == [], "team 模式没有卡片落地，登记可见输出会让心跳永不触发"


@pytest.mark.asyncio
async def test_processing_status_start_failure_does_not_reset_silence() -> None:
    """普通模式但卡片没起来（无 client / 起卡失败）：同样不得登记。"""
    channel = _channel()
    channel._start_cardkit_session = AsyncMock(return_value=False)  # type: ignore[method-assign]
    marks = _spy_marks(channel)

    handled = await channel._handle_cardkit_streaming_event(
        _msg(),
        "chat.processing_status",
        {"is_processing": True},
        {"mode": "agent.work.normal"},
        _delivery(),
    )

    assert handled is False
    assert marks == []


@pytest.mark.asyncio
async def test_processing_status_start_success_still_marks() -> None:
    """卡片真的起来了：仍要登记（防把修复做成漏登记）。"""
    channel = _channel()
    channel._start_cardkit_session = AsyncMock(return_value=True)  # type: ignore[method-assign]
    marks = _spy_marks(channel)

    handled = await channel._handle_cardkit_streaming_event(
        _msg(),
        "chat.processing_status",
        {"is_processing": True},
        {"mode": "agent.work.normal"},
        _delivery(),
    )

    assert handled is True
    assert marks == ["req-1"]


@pytest.mark.asyncio
async def test_finalize_success_forgets_heartbeat_state() -> None:
    """请求收尾必须显式 forget，而不是等 2h 惰性回收。"""
    channel = _channel()
    request_id = "req-1"
    key = f"{request_id}\0oc_chat\0chat_id"
    channel._silent_heartbeat.touch(request_id)
    channel._silent_heartbeat.mark_visible(request_id)
    session = SimpleNamespace(finalize=AsyncMock())

    ok = await channel._finalize_cardkit_session(key, session, "done")

    assert ok is True
    assert request_id not in channel._silent_heartbeat._started
    assert request_id not in channel._silent_heartbeat._last_visible


def test_retry_backoff_constants_have_single_source() -> None:
    """退避常量不得两处各自为源：渠道侧不再自带一份，统一走 tracker 默认路径。"""
    assert not hasattr(feishu_connect, "_HEARTBEAT_RETRY_BACKOFF_SECONDS")
    assert not hasattr(feishu_connect, "_HEARTBEAT_RETRY_MAX_BACKOFF_SECONDS")

    now = {"t": 1000.0}
    tracker = SilentHeartbeatTracker(
        threshold_seconds=0.0, interval_seconds=0.0, clock=lambda: now["t"]
    )
    tracker.touch("k")
    tracker.release("k")
    first = tracker._last_emit["k"] - now["t"]
    tracker.release("k")
    second = tracker._last_emit["k"] - now["t"]
    assert (first, second) == (DEFAULT_RETRY_BASE_SECONDS, DEFAULT_RETRY_BASE_SECONDS * 2)

    for _ in range(10):
        tracker.release("k")
    assert tracker._last_emit["k"] - now["t"] == DEFAULT_RETRY_MAX_SECONDS
