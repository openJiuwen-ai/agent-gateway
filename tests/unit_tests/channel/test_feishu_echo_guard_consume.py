"""评审 #208298600 / #208298613：回声守卫的消费条件与降级提示计数口径。

两条意见都在「什么时候算数」上：

- 消费条件 ``is_complete is not False`` 在字段缺失时也消费入站记录，而同函数内
  合并预览与去重预留都把缺失当非终帧。缺失字段的部分帧一旦被拦就吃掉记录，
  后续同文真终帧不再命中守卫，逐字回声可能漏出投递。
- ``_echo_notice_total`` 在解析发送目标之前自增，目标解析失败时提示实际没发出，
  计数却已加一，关停汇总无法与真实发送对账。
"""

from __future__ import annotations

import json
from collections import deque
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from e2a.message import Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)

LONG_TEXT = "这是用户发来的一段足够长的原文，稍后助手逐字重复它作为示例。" * 8


def _channel() -> FeishuChannel:
    config = FeishuConfig(enabled=True, app_id="a", app_secret="b", enable_streaming=False)
    channel = FeishuChannel(config, MagicMock(spec=RobotMessageRouter))
    channel._api_client = MagicMock()
    channel._extract_receive_info = MagicMock(return_value=("oc_x", "chat_id"))
    channel._send_feishu_message = AsyncMock()
    return channel


def _msg(content: str, *, is_complete: bool | None = None) -> Message:
    payload: dict[str, object] = {"content": content, "event_type": "chat.final"}
    if is_complete is not None:
        payload["is_complete"] = is_complete
    return Message(
        id="req_t1",
        type="event",
        channel_id="feishu",
        session_id="sess_x",
        params={},
        timestamp=0,
        ok=True,
        payload=payload,
        event_type=None,
        metadata={},
        app_id="app",
        agent_ref=None,
    )


def _record_input(channel: FeishuChannel, key: str, text: str) -> None:
    bag = channel._recent_user_inputs.setdefault(key, deque((), 8))
    bag.append((text, time.monotonic()))


@pytest.mark.asyncio
async def test_partial_frame_without_is_complete_does_not_consume_record() -> None:
    """缺失 is_complete 的部分帧被拦后，同文真终帧仍必须被拦。"""
    channel = _channel()
    _record_input(channel, "sess_x", LONG_TEXT)

    await channel.send(_msg(LONG_TEXT))  # 缺失 is_complete
    assert channel._echo_blocked_total == 1

    await channel.send(_msg(LONG_TEXT, is_complete=True))
    assert channel._echo_blocked_total == 2, "入站记录被提前消费，同文终帧漏出投递"
    delivered = json.dumps(
        [c.args for c in channel._send_feishu_message.await_args_list], ensure_ascii=False
    )
    assert LONG_TEXT not in delivered, "两次都只应发降级提示，不得回投原文"


@pytest.mark.asyncio
async def test_explicit_terminal_frame_still_consumes_record() -> None:
    """显式终帧命中即消费：同文重投不再重复拦截（防止修成永不消费）。"""
    channel = _channel()
    _record_input(channel, "sess_x", LONG_TEXT)

    await channel.send(_msg(LONG_TEXT, is_complete=True))
    assert channel._echo_blocked_total == 1

    await channel.send(_msg(LONG_TEXT, is_complete=True))
    channel._send_feishu_message.assert_awaited()


@pytest.mark.asyncio
async def test_notice_counter_skips_when_no_target_resolved() -> None:
    """目标解析不到时提示没发出，计数不得自增。"""
    channel = _channel()
    channel._extract_receive_info = MagicMock(return_value=("", ""))
    _record_input(channel, "sess_x", LONG_TEXT)

    await channel.send(_msg(LONG_TEXT))

    assert channel._echo_blocked_total == 1
    assert channel._echo_notice_total == 0, "未发出的降级提示不得计入 echo_notice"
    channel._send_feishu_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_notice_counter_increments_only_when_sent() -> None:
    """能发出去时计数恰好 +1，且提示文案落成卡片。"""
    channel = _channel()
    _record_input(channel, "sess_x", LONG_TEXT)

    await channel.send(_msg(LONG_TEXT))

    assert channel._echo_notice_total == 1
    channel._send_feishu_message.assert_awaited_once()
    delivered = json.dumps([c.args for c in channel._send_feishu_message.await_args_list],
                           ensure_ascii=False)
    assert "已省略重复展示" in delivered
