# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared ChannelManager test doubles for gateway unit tests."""

from unittest.mock import Mock


class MessageHandlerStub:
    @staticmethod
    def resolve_app_id(msg) -> str:
        return getattr(msg, "app_id", None) or "default"


class StubChannel:
    def __init__(self, channel_id: str, app_id: str = "default") -> None:
        self.channel_id = channel_id
        self.app_id = app_id
        self.on_message = Mock()
