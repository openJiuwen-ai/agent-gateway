# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared WebChannel construction helper for channel unit tests."""

from __future__ import annotations

from typing import Any

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig


def make_web_channel(*, flow_control: bool | None = None, **kwargs: Any) -> WebChannel:
    """Return an enabled WebChannel backed by a fresh RobotMessageRouter.

    ``flow_control=False`` keeps the legacy drop-on-full queue for tests of that path.
    """
    config = WebChannelConfig(enabled=True, outbound_flow_control=flow_control is not False)
    return WebChannel(config, RobotMessageRouter(), **kwargs)
