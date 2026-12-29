# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""交互式出站目标解析的只读结果.

结论只用于诊断与测试断言，不改变 ``channel.send`` 的返回契约。
请求级关联条目的唯一所有者是各入口自己的关联表，通用连接索引只作查询来源。

适配位置登记：A2A 的 ``A2AChannel._pending[request_id] -> queue`` 与请求级目标
等价，本轮只登记不接入（随 A2A 数据面专项）；IM 出站与持久投递不在本模型内。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

# 断连后同主体后继连接的认领宽限期：超过该窗口出现的连接不再被认作原连接的后继。
# 已认领的后继在其保持在线且仍持有该会话期间可继续接收原请求的在途输出；该窗口
# 同时短于 MessageHandler 的 60s 断连取消窗口。Web 与 TUI 共用同一取值。
REATTACH_GRACE_SECONDS = 55.0


class OutboundOutcome(str, Enum):
    """出站目标解析的四种结果."""

    DELIVERED = "delivered"
    NO_TARGET = "no_target"
    AMBIGUOUS = "ambiguous"
    DISCONNECTED = "disconnected"


class TargetLevel(str, Enum):
    """解析命中的目标层级，由高到低."""

    REQUEST = "request"
    CONNECTION = "connection"
    SESSION = "session"
    BROADCAST = "broadcast"


@dataclass(frozen=True)
class OutboundResolution:
    """一次目标解析的只读结果."""

    outcome: OutboundOutcome
    level: TargetLevel
    channel_id: str = ""
    detail: str = ""

    @property
    def delivered(self) -> bool:
        return self.outcome is OutboundOutcome.DELIVERED

    def log_fields(self) -> dict[str, str]:
        """诊断字段：只含目标类型与原因，不含 payload 或凭据."""
        return {
            "outcome": self.outcome.value,
            "level": self.level.value,
            "channel_id": self.channel_id,
            "detail": self.detail,
        }


def log_outbound_resolution(logger: Any, prefix: str, msg: Any, resolution: OutboundResolution) -> None:
    """各入口共用的出站解析诊断日志；命中走 debug，未命中/歧义/断开走 info."""
    fields = resolution.log_fields()
    log = logger.debug if resolution.delivered else logger.info
    log(
        "%s outbound target: outcome=%s level=%s channel_id=%s detail=%s id=%s session_id=%s",
        prefix,
        fields["outcome"],
        fields["level"],
        fields["channel_id"],
        fields["detail"],
        getattr(msg, "id", None),
        getattr(msg, "session_id", None),
    )
