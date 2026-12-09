# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""飞书渠道工具执行进度呈现。

长耗时工具执行期间，渠道侧此前对 ``chat.tool_call`` / ``chat.tool_result``
只做「已处理」标记、不更新卡片，用户看到的是完全静止的画面。本模块提供
工具动作摘要、状态行拼装与按会话节流，供渠道把最近动作反映到流式卡片。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

#: 同一会话两次状态行刷新的最小间隔（秒）
DEFAULT_PROGRESS_INTERVAL_SECONDS = 30.0

#: 状态行与正文之间的分隔
STATUS_SEPARATOR = "\n\n---\n"

_TOOL_EVENT_LABELS = {
    "chat.tool_call": "正在执行",
}

#: 工具结果状态 → 用户可读结论（评审意见 #208194500：成功/失败/取消必须区分）。
#: 生产方以 ``status``（stream_utils 与 interface_deep 的历史/中断路径都用它）为主，
#: 另有 ``success`` / ``is_error`` 布尔与 ``state`` 别名；统一在这一处归一。
_TOOL_RESULT_STATUS_LABELS = {
    "success": "已完成",
    "succeeded": "已完成",
    "ok": "已完成",
    "completed": "已完成",
    "complete": "已完成",
    "done": "已完成",
    "finished": "已完成",
    "error": "失败",
    "failed": "失败",
    "failure": "失败",
    "timeout": "超时",
    "timed_out": "超时",
    "cancelled": "已取消",
    "canceled": "已取消",
    "interrupted": "已取消",
    "aborted": "已取消",
}

#: 状态缺失或无法识别时的中性描述——不得把未知结果说成「已完成」。
_UNKNOWN_RESULT_LABEL = "已返回结果"


def _first_name(source: Any) -> str | None:
    """从一层 payload 里取工具名：``tool_name`` 优先，回落仓库既有的 ``name``。"""
    if not isinstance(source, Mapping):
        return None
    for key in ("tool_name", "name"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def extract_tool_name(payload: Mapping[str, Any] | None) -> str | None:
    """取工具名，兼容扁平与嵌套（tool_call/tool_result）两种 payload 形态。

    ``chat.tool_call`` / ``chat.tool_result`` 的生产方用的是 ``name``
    （``feishu_connect.py`` 的卡片分支、``wechat_connect``、``xiaoyi`` 与
    ``a2a_connect`` 都读 ``tool_call.name``），因此 ``name`` 必须与
    ``tool_name`` 同等对待，否则工具进度行会整体失效。
    """
    if not isinstance(payload, Mapping):
        return None
    # 与 ``_extract_message_content`` 的嵌套优先契约一致：先看 tool_call /
    # tool_result 子对象，再回落到扁平字段（扁平 ``name`` 仍是生产方主形制，
    # 两层都读，只是优先级对齐，避免同一 payload 两处取值口径分叉）。
    for nested_key in ("tool_call", "tool_result"):
        nested = _first_name(payload.get(nested_key))
        if nested:
            return nested
    return _first_name(payload)


def _first_status(source: Any) -> str | None:
    """从一层 payload 取状态：``status`` / ``state`` 字符串优先，再退布尔位。"""
    if not isinstance(source, Mapping):
        return None
    for key in ("status", "state"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    for key in ("success", "ok", "is_error"):
        value = source.get(key)
        if isinstance(value, bool):
            if key == "is_error":
                return "error" if value else "success"
            return "success" if value else "error"
    return None


def extract_tool_status(payload: Mapping[str, Any] | None) -> str | None:
    """取工具结果状态，嵌套 ``tool_result`` 优先于扁平字段（与取工具名同序）。"""
    if not isinstance(payload, Mapping):
        return None
    for nested_key in ("tool_result", "tool_call"):
        nested = payload.get(nested_key)
        if isinstance(nested, Mapping):
            status = _first_status(nested)
            if status:
                return status
    return _first_status(payload)


def format_tool_progress(payload: Mapping[str, Any] | None, event_name: str) -> str | None:
    """把工具事件渲染成一行用户可读的状态；无工具名时返回 None。"""
    name = extract_tool_name(payload)
    if not name:
        return None
    if event_name == "chat.tool_result":
        # 评审意见 #208194500：结果行按工具真实状态区分成功/失败/取消；状态缺失
        # 或无法识别时用中性描述，不得一律谎报「已完成」。
        status = extract_tool_status(payload) or ""
        label = _TOOL_RESULT_STATUS_LABELS.get(status, _UNKNOWN_RESULT_LABEL)
        return f"{label}：{name}"
    label = _TOOL_EVENT_LABELS.get(event_name)
    if label is None:
        # AI 检视（12-09 00:13 轮）：未知事件不得兜底渲染成「正在执行」——那会把
        # 任何带工具名的未来事件误报成动作开始；无契约即不渲染状态行。
        return None
    return f"{label}：{name}"


#: 状态行可能出现的状态词全集——直接从渲染表导出，不另存一份同值清单
#: （评审 #208315732 的同一精神：同一语义只允许有一个来源）。
_STATUS_LINE_PREFIXES: tuple[str, ...] = tuple(
    dict.fromkeys(
        [
            *_TOOL_EVENT_LABELS.values(),
            *_TOOL_RESULT_STATUS_LABELS.values(),
            _UNKNOWN_RESULT_LABEL,
        ]
    )
)


def _is_status_line(line: str) -> bool:
    """判断某行是否是 ``format_tool_progress`` 产出的状态行。

    形态只有两种：``状态词：工具名`` 与裸状态词。其余文本一律不是状态行。
    """
    stripped = line.strip()
    if not stripped:
        return False
    if stripped in _STATUS_LINE_PREFIXES:
        return True
    head, sep, _ = stripped.partition("：")
    if not sep:
        return False
    return head.strip() in _STATUS_LINE_PREFIXES


def is_status_only(text: str) -> bool:
    """整段文本是否就是一条状态行、没有任何正文。

    首个 delta 之前工具事件先到时，``compose_progress_text`` 拿到的正文是空的，
    会话内部文本就是一整行裸状态行（没有分隔符，``strip_status_line`` 也剥不掉）。
    这种文本对下游等价于「正文为空」，不能参与按长度兜底的合并。
    """
    stripped = (text or "").strip()
    return bool(stripped) and "\n" not in stripped and _is_status_line(stripped)


def strip_status_line(text: str) -> str:
    """剥掉正文末尾的状态行（``compose_progress_text`` 的反向操作），只留正文。

    评审 12-09 09:50（#208224615）：状态行会随 ``session.replace`` 驻留会话内部
    文本，finalize 若取这一侧，关闭后的卡片末尾会残留「已完成：X」。

    评审 #208315732：原判据「分隔符之后是单行」偏松——markdown 回答常以「分隔线
    ＋一行收尾备注」结尾，这样的合法终帧会被静默剥掉最后一行。改为按状态行形态
    判定：只有「已知状态词＋冒号＋工具名」或裸状态词才剥。
    """
    if not text:
        return text
    idx = text.rfind(STATUS_SEPARATOR)
    if idx < 0:
        return text
    tail = text[idx + len(STATUS_SEPARATOR):].strip()
    if not tail or "\n" in tail:
        return text
    if not _is_status_line(tail):
        return text
    return text[:idx]


def merge_stream_and_final(streamed: str, final: str) -> str:
    """合并流式累积文本与终帧，两侧都先剥掉状态行。

    会话侧（``feishu_streaming_card``）与渠道侧（``feishu_connect``）原来各自实现了
    一份同样的规则，边界一改就得两处同步，评审 12-11 21:13 要求收敛成一份。

    两侧互为前缀时取更长的一侧：终帧通常是渠道侧合并后的完整正文，但上游把终帧
    截断成前缀时（流式侧是严格超集），取终帧会把用户可见的正文尾部静默裁掉
    （评审 12-11 05:40）。流式侧整段只有一条状态行时按正文为空处理（评审 12-11
    13:01）：首个 delta 之前工具事件先到，文本里只有「正在执行：X」，短回答按长度
    兜底会输给它；终帧也没有正文时才留着状态行兜底，免得纯工具调用轮关闭成空卡
    （评审 12-09 09:50 #208224615）。
    """
    streamed = strip_status_line(streamed or "")
    final = strip_status_line(final or "")
    if is_status_only(streamed):
        return final if final.strip() else streamed
    if not streamed.strip():
        return final
    if not final.strip():
        return streamed
    if streamed == final:
        return final
    if final.startswith(streamed):
        return final
    if streamed.startswith(final):
        return streamed
    return final if len(final) >= len(streamed) else streamed


def compose_progress_text(body: str, status: str) -> str:
    """把状态行拼到正文末尾；正文为空时只留状态行。"""
    if not body.strip():
        return status
    return f"{body}{STATUS_SEPARATOR}{status}"


class ToolProgressThrottle:
    """按会话键节流状态行刷新，避免每个工具事件都触发一次卡片更新。"""

    def __init__(
        self,
        interval_seconds: float = DEFAULT_PROGRESS_INTERVAL_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = interval_seconds
        self._clock = clock
        self._last_emitted: dict[str, float] = {}
        # 上一状态行（「已完成：x」/「正在执行：y」）——用于状态变化判别。
        self._last_state: dict[str, str] = {}
        # 最近一次真正落到卡片的状态行文本——供正文刷新续接（评审 #208224623）。
        self._last_line: dict[str, str] = {}

    def allow(
        self,
        key: str,
        *,
        force: bool = False,
        state: str | None = None,
        line: str | None = None,
    ) -> bool:
        """判断该会话此刻是否允许刷新；允许时记录本次时刻与状态。

        ``force=True`` 用于工具的**结束**事件：开始行被节流压掉无所谓，但
        「已完成」若也被同一窗口压掉，卡片会一直停在「正在执行」。

        ``state`` 参与判别（AI 检视 12-09 00:13 轮 P2）：上一步「已完成：x」到
        下一步「正在执行：y」是两条不同状态，若仍按时间窗压掉，卡片会停在误导
        性的「已完成」上——状态变化一律放行，仅同状态的重复刷新受窗口约束。
        """
        now = self._clock()
        last_state = self._last_state.get(key)
        state_changed = state is not None and state != last_state
        if not force and not state_changed:
            last = self._last_emitted.get(key)
            if last is not None and now - last < self._interval:
                return False
        self._last_emitted[key] = now
        if line is not None:
            # 只记真正放行的状态行：被窗口压掉的那次不得覆盖卡片上的实际文案。
            self._last_line[key] = line
        if state is not None:
            if force:
                # AI 检视 12-09 00:35 轮：结束事件（force）落地后清空状态快照，
                # 使下一次同工具的「正在执行：x」必然被判为状态变化而放行——
                # 否则同名工具连续调用时，开始行可能被 30s 窗口按「同状态重复」
                # 压掉，卡片停留在上一轮「已完成」文案上（误导性静止卡片）。
                self._last_state.pop(key, None)
            else:
                self._last_state[key] = state
        return True

    def last_line(self, key: str) -> str | None:
        """最近一条已落到卡片的状态行；正文刷新时续接它，避免被正文覆盖抹掉。"""
        return self._last_line.get(key)

    def forget(self, key: str) -> None:
        """会话结束时清理节流状态，避免常驻。"""
        self._last_emitted.pop(key, None)
        self._last_state.pop(key, None)
        self._last_line.pop(key, None)

    def clear(self) -> None:
        """stop() 清理契约：重启不得继承旧的节流窗口与状态。"""
        self._last_emitted.clear()
        self._last_state.clear()
        self._last_line.clear()
