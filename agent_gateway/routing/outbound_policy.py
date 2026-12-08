# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""交互式出站的显式策略声明.

把散落的通道名 / 事件名特判收口为具名判据，供各入口的 ``send`` 分支与
ChannelManager 派发循环共用。判据只读消息字段，不决定通道实例。
"""

from __future__ import annotations

from typing import Any

from e2a.message import EventType


def _payload(msg: Any) -> dict[str, Any]:
    payload = getattr(msg, "payload", None)
    return payload if isinstance(payload, dict) else {}


def event_name(msg: Any) -> str:
    """消息的事件名：优先 event_type.value，其次 payload.event_type.

    与各入口 send / _serialize_frame 的回退口径一致：只有能解析为已知
    ``EventType`` 时 ``event_type`` 才被填充，否则保持 None，此时回退到 payload。
    """
    value = getattr(getattr(msg, "event_type", None), "value", "")
    if isinstance(value, str) and value:
        return value
    raw = _payload(msg).get("event_type")
    return raw.strip() if isinstance(raw, str) and raw.strip() else ""


def is_cron_push(msg: Any) -> bool:
    """定时任务结果推送（不含 cron 会话流）."""
    payload = _payload(msg)
    return isinstance(payload.get("cron"), dict) and not payload.get("cron_session_stream")


def is_cron_broadcast(msg: Any) -> bool:
    """定时任务推送（含占位与结果）的广播语义."""
    return getattr(msg, "event_type", None) == EventType.CHAT_FINAL and isinstance(
        _payload(msg).get("cron"), dict,
    )


def is_health_check_relay(msg: Any) -> bool:
    return getattr(msg, "event_type", None) == EventType.HEALTH_CHECK_RELAY


def is_proactive_notification(msg: Any) -> bool:
    return (
        getattr(msg, "event_type", None) == EventType.CHAT_FINAL
        and _payload(msg).get("source") == "proactive_notification"
    )


def is_session_message_updated(msg: Any) -> bool:
    return event_name(msg) == "session.message.updated"


def is_cron_run_updated(msg: Any) -> bool:
    return event_name(msg) == "cron.run.updated"


def is_session_live(msg: Any) -> bool:
    metadata = getattr(msg, "metadata", None)
    return isinstance(metadata, dict) and str(metadata.get("delivery_scope") or "") == "session_live"


def allows_session_less_broadcast(msg: Any) -> bool:
    """无 session_id 时允许广播的唯一策略：cron 推送 / cron 状态 / 健康检查 relay / 主动通知.

    该判据是协议运行时兜底广播的唯一入口，不得作为目标解析失败的默认行为。
    """
    return (
        is_cron_push(msg)
        or is_cron_run_updated(msg)
        or is_health_check_relay(msg)
        or is_proactive_notification(msg)
    )


def is_feishu_family_fanout(msg: Any) -> bool:
    """普通飞书多 app 族内 fan-out（企业飞书不进此策略）."""
    if str(getattr(msg, "channel_id", "") or "") != "feishu":
        return False
    return (
        str(getattr(msg, "id", "") or "").startswith("cron-push-")
        or is_health_check_relay(msg)
    )
