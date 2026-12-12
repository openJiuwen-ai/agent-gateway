# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""飞书卡片必须反映工具执行进度，而不是在长步骤中保持静止。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from e2a.message import EventType, Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_tool_progress import (
    STATUS_SEPARATOR,
    ToolProgressThrottle,
    compose_progress_text,
    extract_tool_name,
    format_tool_progress,
)


class _FakeSession:
    """记录卡片替换内容的流式会话替身。"""

    def __init__(self) -> None:
        self.written: list[str] = []

    def replace(self, text: str) -> None:
        self.written.append(text)


def _make_channel() -> FeishuChannel:
    config = FeishuConfig(
        enabled=True,
        app_id="cli_test_app",
        app_secret="test_app_secret",
        enable_streaming=True,
    )
    channel = FeishuChannel(config, MagicMock(spec=RobotMessageRouter))
    channel._api_client = MagicMock()
    channel._file_service = None
    return channel


def _tool_message(event_name: str, tool_name: str, status: str | None = None) -> Message:
    event_type = {
        "chat.tool_call": EventType.CHAT_TOOL_CALL,
        "chat.tool_result": EventType.CHAT_TOOL_RESULT,
    }[event_name]
    return Message(
        id="req-tool",
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={
            "event_type": event_name,
            "tool_name": tool_name,
            **({"status": status} if status else {}),
        },
        event_type=event_type,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=True,
    )


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"tool_name": "shell"}, "shell"),
        ({"tool_call": {"tool_name": "search"}}, "search"),
        ({"tool_result": {"tool_name": "read_file"}}, "read_file"),
        ({"tool_call": {"name": "shell"}}, "shell"),
        ({"tool_result": {"name": "read_file"}}, "read_file"),
        ({"name": "shell"}, "shell"),
        ({"tool_name": "   "}, None),
        ({}, None),
        (None, None),
    ],
)
def test_extract_tool_name(payload, expected) -> None:
    """扁平与嵌套两种 payload 形态都要取到工具名。"""
    assert extract_tool_name(payload) == expected


def test_format_tool_progress_labels_call_and_result() -> None:
    assert format_tool_progress({"tool_name": "shell"}, "chat.tool_call") == "正在执行：shell"
    # 评审意见 #208194500：缺少状态字段时不得谎报「已完成」，用中性描述
    assert format_tool_progress({"tool_name": "shell"}, "chat.tool_result") == "已返回结果：shell"
    assert format_tool_progress({}, "chat.tool_call") is None


def test_compose_progress_text_keeps_body_when_present() -> None:
    assert compose_progress_text("", "正在执行：shell") == "正在执行：shell"
    assert compose_progress_text("正文", "正在执行：shell") == "正文" + STATUS_SEPARATOR + "正在执行：shell"


def test_throttle_blocks_repeat_within_interval() -> None:
    now = [0.0]
    throttle = ToolProgressThrottle(30.0, clock=lambda: now[0])
    assert throttle.allow("k") is True
    now[0] = 10.0
    assert throttle.allow("k") is False
    now[0] = 30.0
    assert throttle.allow("k") is True


def test_throttle_force_lets_completion_through() -> None:
    """工具结束事件不受同一窗口节流，否则卡片会停在「正在执行」。"""
    now = [0.0]
    throttle = ToolProgressThrottle(30.0, clock=lambda: now[0])
    assert throttle.allow("k") is True
    now[0] = 1.0
    assert throttle.allow("k") is False
    assert throttle.allow("k", force=True) is True
    assert throttle.allow("k") is False


def test_throttle_state_change_bypasses_interval() -> None:
    """AI 检视 12-09 P2：状态变化必放行——「已完成：a」后 1s 的「正在执行：b」
    不得被时间窗压掉（否则卡片停在「已完成」误导用户）；同状态重复仍受窗口约束。"""
    now = [0.0]
    throttle = ToolProgressThrottle(interval_seconds=30.0, clock=lambda: now[0])
    key = "k"
    assert throttle.allow(key, state="正在执行：a") is True
    now[0] = 1.0
    assert throttle.allow(key, state="已完成：a") is True, "状态变化必须放行"
    now[0] = 2.0
    assert throttle.allow(key, state="正在执行：b") is True, "下一步动作必须放行"
    now[0] = 3.0
    assert throttle.allow(key, state="正在执行：b") is False, "同状态重复按窗口抑制"


def test_same_tool_restart_after_finish_is_not_throttled() -> None:
    """AI 检视 12-09 00:35 轮 P2：同名工具连续调用——「已完成：a」落地后 1s 的
    「正在执行：a」必须放行。修复前 force 路径把 _last_state 记成「已完成：a」，
    并发同名调用时开始行可能先被同状态窗口压掉，卡片停在「已完成」上误导用户。
    修复后 force 清空状态快照，下一次开始行必然判为状态变化，不被窗口压掉。"""
    now = [0.0]
    throttle = ToolProgressThrottle(interval_seconds=30.0, clock=lambda: now[0])
    key = "k"
    assert throttle.allow(key, state="正在执行：a") is True
    now[0] = 1.0
    assert throttle.allow(key, force=True, state="已完成：a") is True
    assert throttle._last_state.get(key) is None, "结束事件后不得留状态快照"
    now[0] = 2.0
    assert throttle.allow(key, state="正在执行：a") is True, "同名工具重跑必须放行"
    now[0] = 3.0
    assert throttle.allow(key, state="正在执行：a") is False, "同状态并发重复仍按窗口抑制"


def test_unknown_event_renders_no_status() -> None:
    """AI 检视 12-09 P3：未知事件不得兜底成「正在执行」。"""
    assert format_tool_progress({"tool_name": "read_file"}, "chat.some_future_event") is None


def test_nested_tool_name_wins_over_flat() -> None:
    """AI 检视 12-09 P3：取值优先级对齐 _extract_message_content 的嵌套优先。"""
    payload = {"name": "flat_name", "tool_call": {"name": "nested_name"}}
    assert extract_tool_name(payload) == "nested_name"


def test_stop_clears_throttle_state() -> None:
    """AI 检视 12-09 P3：本 PR 新增的节流状态必须纳入 stop() 清理契约。"""
    import asyncio

    channel = _make_channel()
    channel._api_client = MagicMock()
    channel._tool_progress_throttle.allow("k", state="正在执行：a")
    asyncio.run(channel.stop())
    assert channel._tool_progress_throttle._last_emitted == {}
    assert channel._tool_progress_throttle._last_state == {}


def test_status_line_never_leaks_into_body_or_final() -> None:
    """AI 检视 12-09 P3：状态行只用于卡片快照渲染，不得污染正文缓冲与最终回答。"""

    class _SessionWithFinalize(_FakeSession):
        def __init__(self) -> None:
            super().__init__()
            self.finalized = None

        async def finalize(self, text: str = "") -> None:
            self.finalized = text

    channel = _make_channel()
    session = _SessionWithFinalize()
    key = "req-tool\0oc_chat\0chat_id"
    channel._cardkit_sessions[key] = session
    channel._cardkit_buffers[key] = "正文已有内容"

    asyncio.run(channel.send(_tool_message("chat.tool_call", "shell")))
    assert channel._cardkit_buffers[key] == "正文已有内容", "工具事件不得改写正文缓冲"
    assert "正在执行：shell" in session.written[-1]

    final = Message(
        id="req-tool", type="event", channel_id="feishu", session_id="feishu_session",
        params={}, timestamp=0.0, ok=True,
        payload={"event_type": "chat.final", "content": "正文已有内容加上新的结尾",
                 "is_complete": True},
        event_type=EventType.CHAT_FINAL, metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=True,
    )
    asyncio.run(channel.send(final))
    assert session.finalized is not None, "终帧必须走 finalize"
    assert "正在执行" not in session.finalized and "已完成" not in session.finalized, \
        "最终回答不得混入状态行"


def test_throttle_forget_resets_key() -> None:
    throttle = ToolProgressThrottle(30.0, clock=lambda: 0.0)
    assert throttle.allow("k") is True
    throttle.forget("k")
    assert throttle.allow("k") is True


def test_tool_call_updates_card_status() -> None:
    """卡片存在时，工具调用必须落到状态行。"""
    channel = _make_channel()
    session = _FakeSession()
    key = "req-tool\0oc_chat\0chat_id"
    channel._cardkit_sessions[key] = session
    channel._cardkit_buffers[key] = "已产出的正文"

    asyncio.run(channel.send(_tool_message("chat.tool_call", "shell")))

    assert session.written == ["已产出的正文" + STATUS_SEPARATOR + "正在执行：shell"]


def test_tool_event_without_card_does_not_create_one() -> None:
    """没有正在流式输出的卡片时不得新起卡片。"""
    channel = _make_channel()
    started: list[tuple] = []

    async def _capture_start(*args, **kwargs):
        started.append(args)
        return True

    channel._start_cardkit_session = _capture_start
    asyncio.run(channel.send(_tool_message("chat.tool_call", "shell")))

    assert started == []


def test_tool_result_lands_within_same_window() -> None:
    """开始行和结束行相隔 <30s 时，两条状态都必须写进卡片。"""
    channel = _make_channel()
    session = _FakeSession()
    key = "req-tool\0oc_chat\0chat_id"
    channel._cardkit_sessions[key] = session
    channel._cardkit_buffers[key] = "正文"

    asyncio.run(channel.send(_tool_message("chat.tool_call", "shell")))
    asyncio.run(channel.send(_tool_message("chat.tool_result", "shell", status="success")))

    assert session.written == [
        "正文" + STATUS_SEPARATOR + "正在执行：shell",
        "正文" + STATUS_SEPARATOR + "已完成：shell",
    ]


# ── 评审意见 mingo007 2026-12-09（#208194500）：工具结果状态必须区分成败 ──

@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"tool_name": "shell", "status": "success"}, "已完成：shell"),
        ({"tool_name": "shell", "status": "ok"}, "已完成：shell"),
        ({"tool_name": "shell", "success": True}, "已完成：shell"),
        ({"tool_name": "shell", "status": "error"}, "失败：shell"),
        ({"tool_name": "shell", "status": "failed"}, "失败：shell"),
        ({"tool_name": "shell", "is_error": True}, "失败：shell"),
        ({"tool_name": "shell", "status": "cancelled"}, "已取消：shell"),
        ({"tool_name": "shell", "status": "canceled"}, "已取消：shell"),
        ({"tool_name": "shell", "status": "interrupted"}, "已取消：shell"),
        # 未知状态与缺失状态都用中性描述，不得谎报「已完成」
        ({"tool_name": "shell", "status": "mystery"}, "已返回结果：shell"),
        ({"tool_name": "shell"}, "已返回结果：shell"),
    ],
)
def test_tool_result_status_distinguishes_success_failure_cancel(payload, expected) -> None:
    """评审意见 #208194500：工具结果按 status/success/is_error 区分成功、失败、
    取消；未识别与缺失状态一律中性描述。修复前全部渲染「已完成」＝红。"""
    assert format_tool_progress(payload, "chat.tool_result") == expected


def test_tool_result_nested_status_wins_over_flat() -> None:
    """嵌套 tool_result.status 是生产方主形制，优先于扁平同名字段。"""
    payload = {
        "tool_name": "shell",
        "status": "success",
        "tool_result": {"status": "error"},
    }
    assert format_tool_progress(payload, "chat.tool_result") == "失败：shell"


def test_tool_call_status_not_affected_by_result_rules() -> None:
    """chat.tool_call 仍是「正在执行」，不被结果状态规则污染。"""
    assert (
        format_tool_progress({"tool_name": "shell", "status": "error"}, "chat.tool_call")
        == "正在执行：shell"
    )
