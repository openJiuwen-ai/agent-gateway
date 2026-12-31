# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Immutable WebSocket limits installed once per Gateway startup."""

from collections.abc import Mapping
from dataclasses import dataclass, fields

from agent_gateway.common.ws_limits import (
    AGENT_WS_MAX_MESSAGE_BYTES,
    WEB_WS_MAX_MESSAGE_BYTES,
)


@dataclass(frozen=True)
class WebSocketLimits:
    web_max_message_bytes: int = WEB_WS_MAX_MESSAGE_BYTES
    agent_max_message_bytes: int = AGENT_WS_MAX_MESSAGE_BYTES
    outbound_queue_max_bytes: int = 2 * 1024 * 1024
    outbound_queue_max_events: int = 512


_limits = WebSocketLimits()


def configure_websocket_limits(config: Mapping) -> None:
    """Validate the complete section before replacing the process snapshot."""
    global _limits
    gateway = config.get("gateway")
    section = gateway.get("websocket", {}) if isinstance(gateway, Mapping) else {}
    if not isinstance(section, Mapping):
        raise TypeError("gateway.websocket must be a mapping")
    values = {}
    for field in fields(WebSocketLimits):
        value = section.get(field.name, field.default)
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"gateway.websocket.{field.name} must be a positive integer")
        values[field.name] = value
    _limits = WebSocketLimits(**values)


def websocket_limits() -> WebSocketLimits:
    return _limits
