# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Workspace usage ranking across repository pages."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, call

import pytest

from agent_gateway.enterprise.config.manager_config.core.quota import workspace_quota_usage as usage
from agent_gateway.enterprise.config.manager_config.routers.quota_routers import list_workspace_quota_usage


def _install(monkeypatch, rows, policies=()):
    repo = Mock()
    repo.list = AsyncMock(side_effect=lambda *, filters, offset, limit: rows[offset:offset + limit])
    monkeypatch.setattr(usage, "require_enterprise_repository", lambda table: repo)
    monkeypatch.setattr(usage, "list_enabled_grants", AsyncMock(return_value=[]))
    monkeypatch.setattr(usage, "list_enabled_policies", AsyncMock(return_value=list(policies)))
    monkeypatch.setattr(usage, "pick_policy", Mock(wraps=usage.pick_policy))
    return repo


@pytest.mark.asyncio
async def test_usage_only_matches_policies_for_global_winners(monkeypatch):
    rows = [dict(user_id=f"u{i}", bot_id="b", used_bytes=i) for i in range(1001)]
    rows[-1]["reported_at"] = datetime(2026, 1, 1, tzinfo=timezone.utc)
    repo = _install(monkeypatch, rows, [{"policy_id": "p", "limit_bytes": 1000, "match_expr": []}])

    response = await list_workspace_quota_usage(limit=2)

    assert response.code == 200
    assert response.data["items"] == [
        dict(user_id="u1000", group_id="", bot_id="b", used_bytes=1000, limit_bytes=1000,
             source_policy_id="p", status="block", reported_at="2026-01-01T00:00:00Z"),
        dict(user_id="u999", group_id="", bot_id="b", used_bytes=999, limit_bytes=1000,
             source_policy_id="p", status="warn", reported_at=""),
    ]
    assert repo.list.await_args_list == [
        call(filters=None, limit=500, offset=offset) for offset in (0, 500, 1000)
    ]
    assert usage.pick_policy.call_count == 2


@pytest.mark.asyncio
async def test_usage_normalizes_before_ranking_and_preserves_first_equal_row(monkeypatch):
    monkeypatch.setattr(usage, "_PAGE", 3)
    monkeypatch.setattr(usage, "fallback_limit_bytes", lambda: 10)
    rows = [
        dict(user_id="z", bot_id="b", used_bytes=8),
        dict(user_id=" a ", group_id="g", bot_id=" b ", used_bytes="8", reported_at="first"),
        dict(user_id="a", group_id="h", bot_id="a", used_bytes=8),
        dict(user_id="a", group_id="g", bot_id="b", used_bytes=8, reported_at="later"),
        dict(user_id="a", group_id="g", bot_id="a", used_bytes=8),
        dict(user_id=" ", bot_id="b", used_bytes=99),
        dict(user_id="a", bot_id=None, used_bytes=99),
        None,
    ]
    _install(monkeypatch, rows)

    response = await list_workspace_quota_usage(limit=2)

    assert response.data["items"] == [
        dict(user_id="a", group_id="g", bot_id=bot, used_bytes=8, limit_bytes=10,
             source_policy_id="local_default", status="warn", reported_at=reported)
        for bot, reported in [("a", ""), ("b", "first")]
    ]


@pytest.mark.asyncio
async def test_usage_keeps_explicit_empty_group_and_zero_usage(monkeypatch):
    rows = [dict(user_id="u", bot_id="b", used_bytes=value) for value in (-1, "invalid")]
    repo = _install(monkeypatch, rows)

    response = await list_workspace_quota_usage(user_id=" u ", group_id="", bot_id=" b ")

    repo.list.assert_awaited_once_with(
        filters={"user_id": "u", "group_id": "", "bot_id": "b"}, limit=500, offset=0,
    )
    assert [item["used_bytes"] for item in response.data["items"]] == [0, 0]
