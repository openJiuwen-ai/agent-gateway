# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""飞书渠道长时间静默时必须给出可见心跳。"""

import asyncio

import pytest
import json
from unittest.mock import MagicMock

from e2a.message import EventType, Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_silent_heartbeat import (
    HEARTBEAT_TEXT_TEMPLATE,
    SilentHeartbeatTracker,
    build_heartbeat_card,
)


def _make_channel(clock) -> FeishuChannel:
    config = FeishuConfig(
        enabled=True,
        app_id="cli_test_app",
        app_secret="test_app_secret",
        enable_streaming=False,
    )
    channel = FeishuChannel(config, MagicMock(spec=RobotMessageRouter))
    channel._api_client = MagicMock()
    channel._file_service = None
    channel._silent_heartbeat = SilentHeartbeatTracker(
        threshold_seconds=180.0,
        interval_seconds=180.0,
        clock=clock,
    )
    return channel


def _keepalive(request_id: str = "feishu:om_1") -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"event_type": "keepalive"},
        event_type=None,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=False,
    )


def test_heartbeat_card_contains_elapsed_minutes() -> None:
    card = json.loads(build_heartbeat_card(7))
    assert card["elements"][0]["text"]["content"] == HEARTBEAT_TEXT_TEMPLATE.format(minutes=7)


def test_no_emit_before_threshold() -> None:
    now = [0.0]
    tracker = SilentHeartbeatTracker(threshold_seconds=180.0, clock=lambda: now[0])
    tracker.touch("k")
    now[0] = 60.0
    assert tracker.should_emit("k") is False


def test_emit_once_after_threshold_then_throttled() -> None:
    now = [0.0]
    tracker = SilentHeartbeatTracker(
        threshold_seconds=180.0, interval_seconds=180.0, clock=lambda: now[0]
    )
    tracker.touch("k")
    now[0] = 181.0
    assert tracker.should_emit("k") is True
    now[0] = 200.0
    assert tracker.should_emit("k") is False
    now[0] = 362.0
    assert tracker.should_emit("k") is True


def test_visible_output_resets_silence() -> None:
    now = [0.0]
    tracker = SilentHeartbeatTracker(threshold_seconds=180.0, clock=lambda: now[0])
    tracker.touch("k")
    now[0] = 100.0
    tracker.mark_visible("k")
    now[0] = 200.0
    assert tracker.should_emit("k") is False
    now[0] = 281.0
    assert tracker.should_emit("k") is True


def test_elapsed_minutes_and_forget() -> None:
    now = [0.0]
    tracker = SilentHeartbeatTracker(clock=lambda: now[0])
    tracker.touch("k")
    now[0] = 725.0
    assert tracker.elapsed_minutes("k") == 12
    tracker.forget("k")
    assert tracker.elapsed_minutes("k") == 0


def test_keepalive_emits_heartbeat_after_silence() -> None:
    """静默超过阈值后，keepalive 必须落成一条可见消息。"""
    now = [0.0]
    channel = _make_channel(lambda: now[0])
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    channel._silent_heartbeat.touch("feishu:om_1")
    now[0] = 200.0

    asyncio.run(channel.send(_keepalive()))

    assert len(sent) == 1
    card = json.loads(sent[0][2])
    assert card["elements"][0]["text"]["content"] == HEARTBEAT_TEXT_TEMPLATE.format(minutes=3)


def test_keepalive_stays_silent_before_threshold() -> None:
    """未达静默阈值时 keepalive 不得产生任何消息。"""
    now = [0.0]
    channel = _make_channel(lambda: now[0])
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    channel._silent_heartbeat.touch("feishu:om_1")
    now[0] = 10.0

    asyncio.run(channel.send(_keepalive()))

    assert sent == []


def test_should_emit_survives_self_prune() -> None:
    """当前 key 被 _prune 清掉时不得抛 KeyError。"""
    now = [0.0]
    tracker = SilentHeartbeatTracker(
        threshold_seconds=180.0, interval_seconds=180.0, clock=lambda: now[0]
    )
    tracker.touch("k")
    assert tracker.should_emit("k") is False
    now[0] = 10_000.0  # 远超 IDLE_EXPIRE_SECONDS，_prune 会把自己清掉
    assert tracker.should_emit("k") is False
    now[0] = 10_000.0 + 200.0
    assert tracker.should_emit("k") is True


def test_keepalive_heartbeat_without_preseeded_touch() -> None:
    """生产中首个输入往往是「从未登记过」的 request_id，也要能起跳。"""
    now = [0.0]
    channel = _make_channel(lambda: now[0])
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    # 首个 keepalive 才开始计时；之后每 10s 一条 keepalive，越过阈值必须起跳。
    now[0] = 200.0
    asyncio.run(channel.send(_keepalive()))
    assert sent == []
    now[0] = 400.0

    asyncio.run(channel.send(_keepalive()))

    assert len(sent) == 1


class _FakeCardSession:
    """记录卡片替换内容的流式会话替身。"""

    def __init__(self) -> None:
        self.written: list[str] = []

    def replace(self, text: str) -> None:
        self.written.append(text)


def _delta(request_id: str = "feishu:om_1") -> Message:
    return Message(
        id=request_id,
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"event_type": "chat.delta", "content": "正在处理"},
        event_type=None,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=True,
    )


def test_streaming_delta_resets_silence_window() -> None:
    """流式增量已可见时必须重置静默窗口，keepalive 不得重复打扰。"""
    now = [0.0]
    channel = _make_channel(lambda: now[0])
    channel.config.enable_streaming = True
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    key = "feishu:om_1\0oc_chat\0chat_id"
    session = _FakeCardSession()
    channel._cardkit_sessions[key] = session
    channel._cardkit_buffers[key] = "已有正文"

    now[0] = 200.0
    asyncio.run(channel.send(_delta()))
    assert channel._silent_heartbeat._last_visible.get("feishu:om_1") == 200.0, \
        "delta 必须登记为可见输出（否则静默窗口根本没重置，原断言恒真）"
    now[0] = 379.0
    asyncio.run(channel.send(_keepalive()))
    assert session.written, "delta 必须写进卡片"
    assert sent == [], "距 delta 不足阈值时不得心跳"
    # 越过「delta 时刻 + 阈值」后必须恢复心跳：若窗口未从 delta 起算，
    # 此处 started 晚于 delta，仍不会发——正反两问一起把重置语义钉死。
    now[0] = 381.0
    asyncio.run(channel.send(_keepalive()))
    assert len(sent) == 1, "越过阈值后必须发一条心跳（证明窗口自 delta 重新起算）"


def test_file_delivery_resets_silence_window() -> None:
    """连续性回查（12-09 00:26 轮 medium）：非 cardkit 的可见投递分支（文件/媒体/
    team/询问卡片/skills 卡片）同样要重置静默窗口——否则用户刚收到文件就被心跳打扰，
    且删掉任一处 mark_visible 现有用例全绿、无法捕获。"""
    from unittest.mock import AsyncMock

    now = [0.0]
    channel = _make_channel(lambda: now[0])
    channel.config.enable_file_upload = True
    channel._file_service = MagicMock()
    channel._send_file_message = AsyncMock()
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture

    asyncio.run(channel.send(_keepalive()))          # t=0 登记起点
    file_msg = _keepalive()
    file_msg.id = "feishu:om_1"
    file_msg.event_type = EventType.CHAT_FILE
    file_msg.payload = {"event_type": "chat.file"}
    now[0] = 100.0
    asyncio.run(channel.send(file_msg))              # 用户在此刻真的收到了文件
    assert channel._silent_heartbeat._last_visible.get("feishu:om_1") == 100.0, \
        "文件投递必须登记为可见输出"

    now[0] = 200.0                                   # 距起点 200s＞180，距文件仅 100s
    asyncio.run(channel.send(_keepalive()))
    assert sent == [], "文件投递后的阈值内不得发心跳"


def test_heartbeat_follows_routing_target_delivery() -> None:
    """P2 意见：心跳投递必须与同函数其他可见输出同路由——有 routing_target 时
    用其 delivery，不得回退 metadata 推出来的默认会话。"""
    from types import SimpleNamespace

    now = [0.0]
    channel = _make_channel(lambda: now[0])
    sent: list[tuple] = []

    async def _capture(*args, **kwargs):
        sent.append(args)

    channel._send_feishu_message = _capture
    target = SimpleNamespace(
        delivery=SimpleNamespace(chat_id="oc_route", id_type="chat_id"),
        mention_member_ids=[], mention_all=False, intent="mention",
    )

    now[0] = 0.0
    asyncio.run(channel.send(_keepalive(), routing_target=target))   # 首帧只登记起点
    now[0] = 181.0
    asyncio.run(channel.send(_keepalive(), routing_target=target))

    assert len(sent) == 1, "越过阈值必须发心跳"
    assert sent[0][0] == "oc_route" and sent[0][1] == "chat_id", \
        "心跳必须发到 routing_target.delivery 指定会话"


def test_heartbeat_opportunity_released_when_send_fails() -> None:
    """P3 意见：投递失败必须归还本次心跳机会——下一次 keepalive 立刻能补发，
    不得因一次失败白丢整个间隔窗口（修复前 last_emit 已在发送前被消费）。"""
    now = [0.0]
    channel = _make_channel(lambda: now[0])
    calls: list[tuple] = []
    fail = {"on": True}

    async def _capture(*args, **kwargs):
        if fail["on"]:
            raise RuntimeError("boom")
        calls.append(args)

    channel._send_feishu_message = _capture
    now[0] = 0.0
    asyncio.run(channel.send(_keepalive()))   # 首帧只登记起点
    now[0] = 181.0
    asyncio.run(channel.send(_keepalive()))   # 投递失败：进入 30s 退避
    assert not calls
    fail["on"] = False
    now[0] = 190.0
    asyncio.run(channel.send(_keepalive()))
    assert not calls, "退避窗口内不得重打（防每 10s 一轮 3 次失败调用）"
    now[0] = 212.0
    asyncio.run(channel.send(_keepalive()))
    assert len(calls) == 1, "退避结束后必须补发（不整窗丢弃，180s 窗口未被白扣）"


def test_prune_keeps_long_task_with_recent_visible_output() -> None:
    """P3 意见：回收判据取 started/last_visible/last_emit 的最新值——只优先看
    last_emit 会把「>2h 但一直有可见输出、还没发过心跳」的任务误回收，elapsed 归零。"""
    now = [0.0]
    tracker = SilentHeartbeatTracker(clock=lambda: now[0])
    tracker.touch("k")
    now[0] = 7300.0
    tracker.mark_visible("k")          # 最近可见输出远晚于 started
    now[0] = 7400.0
    tracker.should_emit("k")

    assert "k" in tracker._started, "最近有可见输出的长任务不得被回收"
    assert tracker.elapsed_minutes("k") == 123, "elapsed 必须自真实起点累计，未归零"


def test_prune_still_reclaims_truly_idle_task() -> None:
    """反向锁：真正空闲超过 IDLE_EXPIRE_SECONDS 的条目照旧回收，禁止无界增长。"""
    now = [0.0]
    tracker = SilentHeartbeatTracker(clock=lambda: now[0])
    tracker.touch("k")
    now[0] = 7300.0
    tracker.should_emit("k")           # 本次调用即完成 prune + 重新登记

    assert tracker.elapsed_minutes("k") == 0, "旧起点必须已被回收，重新起算"


@pytest.mark.parametrize(
    ("event_type", "payload", "sender_attr"),
    [
        (EventType.CHAT_MEDIA, {"event_type": "chat.media"}, "_send_media_message"),
        (EventType.TEAM_MESSAGE, {"event_type": "team.message"}, "_send_team_message"),
        (EventType.CHAT_ASK_USER_QUESTION, {"event_type": "chat.ask_user_question"},
         "_send_ask_user_question_card"),
    ],
)
def test_early_return_visible_branches_register_visible_output(
    event_type, payload, sender_attr,
) -> None:
    """P3 意见（12-09 00:35 轮）：媒体/team/询问卡片等提前 return 的可见分支
    都必须登记可见输出——删掉任一分支的登记，本用例即红（此前全绿不可捕获）。"""
    from unittest.mock import AsyncMock

    channel = _make_channel(lambda: 0.0)
    channel.config.enable_file_upload = True
    channel._file_service = MagicMock()
    setattr(channel, sender_attr, AsyncMock())
    channel._mark_visible_output = MagicMock()

    msg = _keepalive()
    msg.event_type = event_type
    msg.payload = payload
    asyncio.run(channel.send(msg))

    channel._mark_visible_output.assert_called_once_with(msg)


def test_failure_backoff_is_capped_and_reset_on_success() -> None:
    """AI 检视 12-09 00:54 轮 P3：失败退避不得无界——连续失败按 2 倍递增且封顶
    10 分钟，成功一次后计数复位（下一轮失败从 30s 重新起算）。"""
    from agent_gateway.channel_manager.im_platforms.feishu.feishu_silent_heartbeat import (
        DEFAULT_RETRY_MAX_SECONDS,
        SilentHeartbeatTracker,
    )

    now = [0.0]
    tracker = SilentHeartbeatTracker(interval_seconds=180.0, clock=lambda: now[0])
    key = "req-backoff"
    tracker.touch(key)
    now[0] = 200.0
    assert tracker.should_emit(key) is True

    def _retry_delay() -> float:
        # release 写入的是「now - interval + delay」，读回即得本次退避时长
        return tracker._last_emit[key] - (now[0] - tracker._interval)

    expected = [30.0, 60.0, 120.0, 240.0, 480.0, 600.0, 600.0]
    for idx, want in enumerate(expected):
        tracker.release(key)
        assert _retry_delay() == pytest.approx(want), f"第 {idx + 1} 次失败退避应为 {want}s"
        assert tracker.consecutive_failures(key) == idx + 1
    assert _retry_delay() <= DEFAULT_RETRY_MAX_SECONDS

    tracker.confirm(key)
    assert tracker.consecutive_failures(key) == 0
    tracker.release(key)
    assert _retry_delay() == pytest.approx(30.0), "成功后复位，退避从 30s 重新起算"
