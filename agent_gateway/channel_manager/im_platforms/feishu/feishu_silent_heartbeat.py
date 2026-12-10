# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""飞书渠道静默期心跳。

渠道入口此前把 ``keepalive`` 直接丢弃，当一轮任务长时间没有正文产出时，
用户侧完全看不到信号，无法判断任务是否仍在运行。本模块把已有保活事件
转化为受节流的可见心跳：仅在「距上次可见输出超过阈值」且「距上次心跳超过
间隔」时触发。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

#: 距上次可见输出超过该秒数才允许发心跳
DEFAULT_SILENT_THRESHOLD_SECONDS = 180.0

#: 两次心跳之间的最小间隔（秒）
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 180.0

#: 超过该空闲时长未再出现的会话直接清理，避免状态常驻
IDLE_EXPIRE_SECONDS = 7200.0

#: 心跳投递失败后的退避：从 30s 起按 2 倍递增，封顶 10 分钟——连续失败不
#: 无界重试，也不随 keepalive 频率放大故障调用。
DEFAULT_RETRY_BASE_SECONDS = 30.0
DEFAULT_RETRY_MAX_SECONDS = 600.0

#: 可见输出侧惰性回收的触发间隔（每 N 次 mark_visible 扫描一次）
_PRUNE_EVERY_VISIBLE_TOUCHES = 64

HEARTBEAT_TEXT_TEMPLATE = "仍在执行中，已运行 {minutes} 分钟。"


def build_heartbeat_card(minutes: int) -> str:
    """构造心跳卡片（飞书 interactive 消息体 JSON）。"""
    text = HEARTBEAT_TEXT_TEMPLATE.format(minutes=minutes)
    card = {
        "config": {"wide_screen_mode": True},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": text}},
        ],
    }
    return json.dumps(card, ensure_ascii=False)


class SilentHeartbeatTracker:
    """按请求维度跟踪静默时长，决定是否下发心跳。"""

    def __init__(
        self,
        *,
        threshold_seconds: float = DEFAULT_SILENT_THRESHOLD_SECONDS,
        interval_seconds: float = DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold = threshold_seconds
        self._interval = interval_seconds
        self._clock = clock
        self._started: dict[str, float] = {}
        self._last_visible: dict[str, float] = {}
        self._last_emit: dict[str, float] = {}
        # 连续失败次数（成功一次即复位）——用于指数退避封顶。
        self._failures: dict[str, int] = {}
        # 可见输出侧惰性回收的分摊计数（见 mark_visible）。
        self._since_prune = 0

    def touch(self, key: str) -> None:
        """登记请求起始时刻（幂等）。"""
        self._started.setdefault(key, self._clock())

    def mark_visible(self, key: str) -> None:
        """记录一次用户可见输出，重置静默计时。

        P3 意见：空闲回收此前只在 ``should_emit``（keepalive 路径）触发，无
        keepalive 流量时状态永久残留。此处按入账次数分摊回收（每 64 次且有界
        扫描），既兑现 2h 清理承诺，又不把全量扫描压在每帧热路径上。
        """
        self.touch(key)
        now = self._clock()
        self._last_visible[key] = now
        self._since_prune += 1
        if self._since_prune >= _PRUNE_EVERY_VISIBLE_TOUCHES:
            self._since_prune = 0
            self._prune(now)

    def should_emit(self, key: str) -> bool:
        """判断此刻是否应下发心跳；返回 True 时视为已消费本次机会。"""
        now = self._clock()
        self.touch(key)
        # 取起始时刻必须在 prune 之前、且用 .get 兜底：``.get(key, self._started[key])``
        # 的默认值是**急切求值**的，而 ``_prune`` 可能刚刚把本 key 从三张表里清掉
        # （上次活动 > IDLE_EXPIRE_SECONDS），于是默认值表达式自己抛 KeyError。
        started = self._started.get(key, now)
        self._prune(now)
        if key not in self._started:
            # 本次判定把当前 key 自己也 prune 掉了：按「全新请求」处理，
            # 重新起算静默窗口，本次不发心跳。
            self.touch(key)
            return False
        last_visible = self._last_visible.get(key, started)
        if now - last_visible < self._threshold:
            return False
        last_emit = self._last_emit.get(key)
        if last_emit is not None and now - last_emit < self._interval:
            return False
        self._last_emit[key] = now
        return True

    def elapsed_minutes(self, key: str) -> int:
        """返回该请求已运行分钟数；未登记时返回 0。"""
        started = self._started.get(key)
        if started is None:
            return 0
        return int((self._clock() - started) // 60)

    def forget(self, key: str) -> None:
        """请求收尾时同步清理该请求的心跳状态，避免状态常驻。

        现有调用点只有流式卡片的 finalize 收尾段。非流式
        （``enable_streaming=False``）没有卡片终态钩子，终帧主卡片投递后不在结束
        点清状态，其条目改由 ``should_emit`` / ``mark_visible`` 摊入的空闲回收
        清掉（``IDLE_EXPIRE_SECONDS``，默认 2 小时）。两条路径对内存的约束都是
        「有界」而非「请求结束即释放」，此处按实际实现写清，避免文档先于实现。
        """
        self._failures.pop(key, None)
        for store in (self._started, self._last_visible, self._last_emit):
            store.pop(key, None)

    def confirm(self, key: str) -> None:
        """心跳投递成功：复位连续失败计数。"""
        self._failures.pop(key, None)

    def consecutive_failures(self, key: str) -> int:
        """该请求当前连续失败次数（供用例与日志观察）。"""
        return self._failures.get(key, 0)

    def release(self, key: str, *, retry_after: float | None = None) -> None:
        """投递失败后的退避：把本次心跳记为「已消费」，但允许 ``retry_after``
        秒后重试，而不是整窗口归还。

        两轮检视结论互斥：先要求「失败不得白丢窗口」（归还），后要求「失败不得
        每 10s 重打一轮 3 次失败调用」（消费）。折中＝按 backoff 窗口重试：既不
        丢整窗（180s），也不随 keepalive 频率放大故障调用。
        """
        failures = self._failures.get(key, 0)
        if retry_after is None:
            base = DEFAULT_RETRY_BASE_SECONDS
            delay = min(base * (2 ** failures), DEFAULT_RETRY_MAX_SECONDS)
        else:
            delay = max(0.0, float(retry_after))
        self._failures[key] = failures + 1
        self._last_emit[key] = self._clock() - self._interval + delay

    def _prune(self, now: float) -> None:
        # P3 意见：回收判据取三者最新（started/last_visible/last_emit）——只优先看
        # last_emit 会让「>2h 长任务且一直有可见输出、却还没发过心跳」的条目被误回收，
        # elapsed 归零、心跳重新从 0 分钟起算。
        for key, started in list(self._started.items()):
            last = max(
                started,
                self._last_visible.get(key, started),
                self._last_emit.get(key, started),
            )
            if now - last > IDLE_EXPIRE_SECONDS:
                self.forget(key)
