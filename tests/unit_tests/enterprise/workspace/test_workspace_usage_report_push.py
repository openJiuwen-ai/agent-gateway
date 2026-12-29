# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Agent 用量上报由 Gateway 写入 workspace_quota_usage，非法值直接丢弃。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from agent_gateway.enterprise.capabilities.workspace import quota as quota_mod
from agent_gateway.message_handler.message_handler import MessageHandler


def _handler() -> MessageHandler:
    return object.__new__(MessageHandler)


@pytest.mark.asyncio
async def test_usage_report_upserts_valid_payload(monkeypatch):
    upsert = AsyncMock()
    monkeypatch.setattr(quota_mod, "upsert_usage_cache", upsert)

    await _handler()._handle_workspace_usage_report_push(
        {
            "user_id": "u1",
            "group_id": "g1",
            "bot_id": "b1",
            "used_bytes": 2048,
        }
    )
    upsert.assert_awaited_once_with(
        user_id="u1", group_id="g1", bot_id="b1", used_bytes=2048,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"user_id": "u1", "bot_id": "b1", "used_bytes": 2048},
        {"user_id": "u1", "group_id": "", "bot_id": "b1", "used_bytes": 2048},
    ],
)
async def test_usage_report_upserts_when_group_id_missing_or_empty(monkeypatch, payload):
    """实现只要求 user_id / bot_id；空或缺失 group_id 仍写入，缓存键里 group_id 为空串。"""
    upsert = AsyncMock()
    monkeypatch.setattr(quota_mod, "upsert_usage_cache", upsert)

    await _handler()._handle_workspace_usage_report_push(payload)
    upsert.assert_awaited_once_with(
        user_id="u1", group_id="", bot_id="b1", used_bytes=2048,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"user_id": "", "group_id": "g1", "bot_id": "b1", "used_bytes": 1},
        {"user_id": "u1", "group_id": "g1", "bot_id": "", "used_bytes": 1},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "used_bytes": -1},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "used_bytes": True},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1", "used_bytes": "8"},
        {"user_id": "u1", "group_id": "g1", "bot_id": "b1"},
    ],
)
async def test_usage_report_drops_invalid_payload(monkeypatch, payload):
    upsert = AsyncMock()
    monkeypatch.setattr(quota_mod, "upsert_usage_cache", upsert)

    await _handler()._handle_workspace_usage_report_push(payload)
    upsert.assert_not_awaited()
