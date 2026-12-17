# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistent result delivery admission follows the channel capability catalog."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager import channel_manager as channel_manager_module
from agent_gateway.channel_manager.catalog import Capability
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.message_handler.message_handler import MessageHandler


def _manager() -> ChannelManager:
    return ChannelManager(object.__new__(MessageHandler))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_id",
    ["telegram", "xiaoyi", "wechat", None, "feishu_enterprise"],
)
async def test_non_persistent_channel_is_rejected(channel_id):
    result = await _manager().deliver_persistent_result({"channel": channel_id})

    assert result == {"outcome": "failed", "error_code": "INVALID_DELIVERY_CHANNEL"}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["feishu", "dingtalk", "welink"])
async def test_persistent_family_passes_capability_admission(channel_id):
    result = await _manager().deliver_persistent_result(
        {
            "channel": channel_id,
            "app_id": "cli_missing",
            "chat_id": "oc_group",
            "idempotency_key": "stable-key",
            "text": "final answer",
        }
    )

    # Admission is driven by Capability.PERSISTENT_DELIVERY, not a hardcoded
    # channel set; a capable family reaches the app-routing stage.
    assert result["error_code"] != "INVALID_DELIVERY_CHANNEL"


def test_persistent_delivery_channels_follow_catalog_capability(monkeypatch):
    descriptors = [
        SimpleNamespace(
            family="feishu",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(
            family="feishu_enterprise",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(
            family="custom",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(family="other", capabilities=set()),
    ]
    monkeypatch.setattr(
        channel_manager_module,
        "iter_descriptors",
        lambda: iter(descriptors),
    )

    assert channel_manager_module._persistent_delivery_channels() == frozenset(
        {"feishu", "custom"}
    )
