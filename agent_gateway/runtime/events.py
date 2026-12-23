# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared Agent Runtime event constants used by Gateway consumers."""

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


__all__ = ["TERMINAL_ERROR_EVENT_TYPES"]
