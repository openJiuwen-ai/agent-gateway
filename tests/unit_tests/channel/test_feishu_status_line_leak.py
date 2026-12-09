# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""评审 12-09 09:50 两条：状态行必须随正文续接，且不得残留进关闭卡片与快照。

意见 1（#208224615）：状态行经 ``session.replace`` 驻留会话内部文本后，finalize 的
合并逻辑会优先取带状态行的一侧，已关闭卡片末尾残留「已完成：X」；空 final 分支把
内部文本原样落盘。且原防泄漏用例用替身会话只记录参数，未走真实合并路径。

意见 2（#208224623）：正文更新（chat.delta）用缓冲正文整体覆盖卡片，刚写入的状态行
被抹掉；应保留最近一条状态行并在正文刷新时续接。

因此本文件的用例走**真实** `FeishuStreamingSession` 与真实的合并函数、真实的
`chat.delta` / `chat.tool_result` 处理路径，不以替身参数记录代替合并行为。
"""

import asyncio
from unittest.mock import MagicMock

from e2a.message import EventType, Message

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import (
    FeishuChannel,
    FeishuConfig,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_streaming_card import (
    FeishuStreamingSession,
    _merge_streamed_and_final,
)
from agent_gateway.channel_manager.im_platforms.feishu.feishu_tool_progress import (
    ToolProgressThrottle,
    compose_progress_text,
    merge_stream_and_final,
    strip_status_line,
)

BODY = "这是最终回答。"
STATUS = "已完成：read_file"


def _streamed() -> str:
    """会话内部文本：正文 + 状态行（状态行由工具事件写入）。"""
    return compose_progress_text(BODY, STATUS)


class _FakeCardKit:
    """只实现会话需要的三个接口，close_card 记录真正落盘的摘要。"""

    def __init__(self) -> None:
        self.closed: list[str] = []

    async def create_card(self) -> str:
        return "card_1"

    async def update_content(self, *args: object, **kwargs: object) -> None:
        return None

    async def close_card(self, card_id: str, summary: str, sequence: int) -> None:
        self.closed.append(summary)


async def _noop_send_card(content: str) -> None:
    return None


class TestStripStatusLine:
    """状态行的剥离是纯函数，正文里不带分隔符时不得误伤。"""

    def test_strips_trailing_status_line(self) -> None:
        assert strip_status_line(_streamed()) == BODY

    def test_keeps_text_without_separator(self) -> None:
        assert strip_status_line(BODY) == BODY

    def test_empty_stays_empty(self) -> None:
        assert strip_status_line("") == ""


class TestSessionLayerMerge:
    """会话层 `_merge_streamed_and_final` 是 finalize 真正走的合并函数。"""

    def test_status_only_stream_does_not_beat_short_final(self) -> None:
        """会话文本只有一条裸状态行时，短终帧不得被它按长度顶掉（评审 12-11 13:01）。"""
        assert _merge_streamed_and_final(STATUS, "好的") == "好的"

    def test_bare_status_word_stream_does_not_beat_final(self) -> None:
        assert _merge_streamed_and_final("已完成", "好的") == "好的"

    def test_status_only_stream_kept_when_final_empty(self) -> None:
        """终帧没有正文（纯工具调用轮）：留着状态行，别关闭成空卡。"""
        assert _merge_streamed_and_final(STATUS, "") == STATUS

    def test_final_wins_and_status_line_is_dropped(self) -> None:
        assert _merge_streamed_and_final(_streamed(), BODY) == BODY

    def test_empty_final_returns_body_without_status_line(self) -> None:
        assert _merge_streamed_and_final(_streamed(), "") == BODY

    def test_streamed_superset_keeps_tail(self) -> None:
        """流式侧是终帧严格超集时不得取短帧，否则正文尾部被静默裁掉（评审 12-11 05:40）。"""
        streamed = BODY + "尾部还有一段。"
        assert _merge_streamed_and_final(streamed, BODY) == streamed

    def test_streamed_superset_with_status_line_keeps_tail(self) -> None:
        streamed = compose_progress_text(BODY + "尾部还有一段。", STATUS)
        assert _merge_streamed_and_final(streamed, BODY) == BODY + "尾部还有一段。"


class TestConnectLayerMerge:
    """渠道层合并（chat.final 的缓冲合并）同样不得把状态行带进终帧。"""

    def test_status_only_stream_does_not_beat_short_final(self) -> None:
        """旧路径同样按「裸状态行＝正文为空」处理（评审 12-11 13:01）。"""
        assert FeishuChannel._merge_stream_and_final_content(STATUS, "好的") == "好的"

    def test_status_only_stream_kept_when_final_empty(self) -> None:
        assert FeishuChannel._merge_stream_and_final_content(STATUS, "") == STATUS

    def test_final_is_prefix_of_streamed(self) -> None:
        assert FeishuChannel._merge_stream_and_final_content(_streamed(), BODY) == BODY

    def test_empty_final_strips_status(self) -> None:
        assert FeishuChannel._merge_stream_and_final_content(_streamed(), "") == BODY

    def test_longer_final_is_kept(self) -> None:
        longer = BODY + "补充细节。"
        assert FeishuChannel._merge_stream_and_final_content(_streamed(), longer) == longer

    def test_streamed_superset_keeps_tail(self) -> None:
        """非卡片旧路径上流式侧是原始累积 delta，终帧为截断前缀时不得取短帧。"""
        streamed = BODY + "尾部还有一段。"
        assert FeishuChannel._merge_stream_and_final_content(streamed, BODY) == streamed


class TestRealSessionFinalize:
    """走真实 FeishuStreamingSession.finalize，断言真正落盘的摘要无状态行。"""

    def test_finalize_with_final_text_drops_status_line(self) -> None:
        async def run() -> tuple[str, list[str]]:
            kit = _FakeCardKit()
            session = FeishuStreamingSession(kit, _noop_send_card, debounce_ms=0)
            await session.start()
            session.replace(_streamed())
            out = await session.finalize(BODY)
            return out, kit.closed

        out, closed = asyncio.run(run())
        assert out == BODY
        assert closed and closed[-1] == BODY

    def test_finalize_with_empty_final_drops_status_line(self) -> None:
        async def run() -> tuple[str, list[str]]:
            kit = _FakeCardKit()
            session = FeishuStreamingSession(kit, _noop_send_card, debounce_ms=0)
            await session.start()
            session.replace(_streamed())
            out = await session.finalize("")
            return out, kit.closed

        out, closed = asyncio.run(run())
        assert out == BODY
        assert closed and closed[-1] == BODY


    def test_finalize_short_answer_is_not_replaced_by_bare_status_line(self) -> None:
        """首个 delta 之前工具事件先到：关闭卡片必须是终帧正文，不是进度行。"""

        async def run() -> tuple[str, list[str]]:
            kit = _FakeCardKit()
            session = FeishuStreamingSession(kit, _noop_send_card, debounce_ms=0)
            await session.start()
            session.replace(STATUS)
            out = await session.finalize("好的")
            return out, kit.closed

        out, closed = asyncio.run(run())
        assert out == "好的"
        assert closed and closed[-1] == "好的"


class TestThrottleRemembersLastLine:
    """节流器要记住「最近一条状态行」，供正文刷新续接。"""

    def test_records_line_on_allow(self) -> None:
        throttle = ToolProgressThrottle(30.0, clock=lambda: 0.0)
        assert throttle.allow("k", state=STATUS, line=STATUS) is True
        assert throttle.last_line("k") == STATUS

    def test_force_keeps_line_for_continuation(self) -> None:
        throttle = ToolProgressThrottle(30.0, clock=lambda: 0.0)
        throttle.allow("k", state=STATUS, line=STATUS, force=True)
        assert throttle.last_line("k") == STATUS

    def test_blocked_refresh_does_not_overwrite_line(self) -> None:
        now = [0.0]
        throttle = ToolProgressThrottle(30.0, clock=lambda: now[0])
        throttle.allow("k", state=STATUS, line=STATUS)
        now[0] = 1.0
        assert throttle.allow("k", state=STATUS, line="正在执行：shell") is False
        assert throttle.last_line("k") == STATUS

    def test_forget_and_clear_drop_line(self) -> None:
        throttle = ToolProgressThrottle(30.0, clock=lambda: 0.0)
        throttle.allow("k", state=STATUS, line=STATUS)
        throttle.forget("k")
        assert throttle.last_line("k") is None
        throttle.allow("k", state=STATUS, line=STATUS)
        throttle.clear()
        assert throttle.last_line("k") is None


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


def _delta_message(content: str) -> Message:
    return Message(
        id="req-tool",
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"event_type": "chat.delta", "content": content},
        event_type=EventType.CHAT_DELTA,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=True,
    )


def _tool_result_message(tool_name: str) -> Message:
    return Message(
        id="req-tool",
        type="event",
        channel_id="feishu",
        session_id="feishu_session",
        params={},
        timestamp=0.0,
        ok=True,
        payload={"event_type": "chat.tool_result", "tool_name": tool_name, "status": "success"},
        event_type=EventType.CHAT_TOOL_RESULT,
        metadata={"feishu_chat_id": "oc_chat"},
        enable_streaming=True,
    )


class _RecordingSession:
    """只记录 replace 的会话替身——但断言对象是**真实**的处理路径产生的文本。"""

    def __init__(self) -> None:
        self.written: list[str] = []

    def replace(self, text: str) -> None:
        self.written.append(text)

    async def finalize(self, text: str = "") -> None:
        self.written.append(text)


class TestDeltaContinuation:
    """chat.delta 的正文刷新必须续接最近一条状态行（意见 2）。"""

    def test_delta_keeps_latest_status_line(self) -> None:
        channel = _make_channel()
        session = _RecordingSession()
        key = "req-tool\0oc_chat\0chat_id"
        channel._cardkit_sessions[key] = session
        channel._cardkit_buffers[key] = ""

        asyncio.run(channel.send(_tool_result_message("read_file")))
        assert session.written[-1] == compose_progress_text("", "已完成：read_file")

        asyncio.run(channel.send(_delta_message("第一段正文")))
        assert channel._cardkit_buffers[key] == "第一段正文"
        assert session.written[-1] == compose_progress_text("第一段正文", "已完成：read_file")


class TestStatusLineFalsePositive:
    """评审 #208315732：只有形态固定的状态行才允许剥。

    状态行由本模块产出（``format_tool_progress``），形态＝「已知状态词：工具名」。
    其余「分隔符 + 单行」一律视为正文，不得静默丢弃。
    """

    def test_separator_with_closing_note_is_kept(self) -> None:
        text = f"{BODY}\n\n---\n以上是本次改动摘要。"
        assert strip_status_line(text) == text

    def test_separator_with_date_line_is_kept(self) -> None:
        text = f"{BODY}\n\n---\n2026-12-09"
        assert strip_status_line(text) == text

    def test_separator_with_unrelated_label_is_kept(self) -> None:
        text = f"{BODY}\n\n---\n备注：见上文"
        assert strip_status_line(text) == text

    def test_sentence_starting_with_status_word_is_kept(self) -> None:
        text = f"{BODY}\n\n---\n已完成的事情如上。"
        assert strip_status_line(text) == text

    def test_real_status_lines_are_still_stripped(self) -> None:
        for status in (
            "已完成：read_file",
            "正在执行：shell",
            "失败：web_search",
            "超时：slow_tool",
            "已取消：cancelled_tool",
            "已返回结果：opaque_tool",
        ):
            assert strip_status_line(f"{BODY}\n\n---\n{status}") == BODY, status

    def test_bare_status_word_is_still_stripped(self) -> None:
        assert strip_status_line(f"{BODY}\n\n---\n已完成") == BODY


def test_merge_rule_lives_in_one_place() -> None:
    """评审 12-11 21:13：会话侧与渠道侧各写了一份合并规则，边界得人工同步。

    合并规则现在只在 ``feishu_tool_progress.merge_stream_and_final`` 一处，两个调用点
    都只做转发。这里用一张覆盖各分支的表把三处输出钉在一起：谁单独改规则都在这里炸。
    """
    cases = [
        (STATUS, "好的"),
        ("已完成", "好的"),
        (STATUS, ""),
        ("", BODY),
        (_streamed(), BODY),
        (_streamed(), ""),
        (BODY, _streamed()),
        (BODY, BODY),
        (BODY, BODY + "尾部还有一段。"),
        (BODY + "尾部还有一段。", BODY),
        ("短文", "更长的回答正文"),
    ]
    for streamed, final in cases:
        expected = merge_stream_and_final(streamed, final)
        assert _merge_streamed_and_final(streamed, final) == expected, (streamed, final)
        assert (
            FeishuChannel._merge_stream_and_final_content(streamed, final) == expected
        ), (streamed, final)
