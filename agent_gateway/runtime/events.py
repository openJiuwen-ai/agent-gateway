# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared event types and stream failure detection for Gateway consumers."""

from __future__ import annotations

# Terminal error event types: a model/agent/runtime failure surfaced as a
# stream event rather than a raised exception. Such events can arrive with
# ``ok=True`` because the AgentServer-side producer defaults ``ok`` to True,
# so consumers must inspect ``event_type`` in addition to ``event.ok``.
# Relying on ``event.ok`` alone misclassifies failed runs as succeeded (the
# bug behind 心跳任务 showing 「上次运行成功」 while every model call failed).
# Shared so every consumer -- AgentServer heartbeat/session-message executors,
# cron scheduler, runtime turn confirmation -- agrees on the set, and adding a
# new terminal error type is a one-place change.
TERMINAL_ERROR_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "chat.error",
        "runtime.error",
        "execution.error",
        "team.error",
        "error",
    }
)


def is_failed_agent_chunk(chunk: object) -> bool:
    """Recognize terminal error events and legacy error frames without mutating the payload."""
    if getattr(chunk, "ok", True) is False:
        return True
    payload = getattr(chunk, "payload", None)
    if not isinstance(payload, dict):
        return False
    event = payload.get("event_type")
    return (isinstance(event, str) and event in TERMINAL_ERROR_EVENT_TYPES) or (
        event in (None, "") and bool(getattr(chunk, "is_complete", False)) and "error" in payload
    )


__all__ = ["TERMINAL_ERROR_EVENT_TYPES", "is_failed_agent_chunk"]
