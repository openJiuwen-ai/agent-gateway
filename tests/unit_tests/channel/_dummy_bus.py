# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared no-op message bus for protocol channel unit tests."""


class DummyBus:
    @staticmethod
    async def publish_user_messages(msg):
        return None
