# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared WebChannel construction helper for channel unit tests."""

from __future__ import annotations

from typing import Any

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig


def make_web_channel(**kwargs: Any) -> WebChannel:
    """Return an enabled WebChannel backed by a fresh RobotMessageRouter."""
    return WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter(), **kwargs)
