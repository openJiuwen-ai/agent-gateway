# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared ``BaseWsChannel`` test doubles for the routing test package.

Both routing tests drive the writer/registration lifecycle through a minimal
channel subclass. Importing this module performs the same package-load order
as the runtime so ``base_ws_channel`` does not trip the pre-existing circular
import through ``channel_manager/__init__``.
"""

import importlib

# Load the package first so web_connect -> base_ws_channel resolve in the same
# order the runtime uses.
importlib.import_module("agent_gateway.channel_manager")

from agent_gateway.routing.base_ws_channel import BaseWsChannel


class FakeWs:
    closed = False


class Channel(BaseWsChannel):
    channel_id = "test"

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    def _serialize_frame(self, msg, routing_target, *, member_names=None):
        return {}
