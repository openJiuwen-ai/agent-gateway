# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unreadable stored limits fall back; invalid management writes are rejected."""

import json
from unittest.mock import AsyncMock

import pytest

from agent_gateway.cron.policy import coerce_max_jobs_per_user
from agent_gateway.enterprise.config.manager_config.core.application_config import cron_policy


@pytest.mark.parametrize("number", ["1e400", "-1e400"])
@pytest.mark.asyncio
async def test_overflowing_quota_uses_read_default_and_cannot_replace_policy(monkeypatch, number):
    raw = json.loads(number)
    assert coerce_max_jobs_per_user(raw, default=7) == 7
    repo = AsyncMock()
    monkeypatch.setattr(cron_policy, "require_enterprise_repository", lambda table: repo)

    with pytest.raises(ValueError, match="max_jobs_per_user must be an integer >= 0"):
        await cron_policy.CronPolicyService().upsert(max_jobs_per_user=raw)

    repo.create.assert_not_awaited()
    repo.update.assert_not_awaited()
