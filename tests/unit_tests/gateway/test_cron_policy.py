# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_gateway.cron.policy import DEFAULT_MAX_JOBS_PER_USER, resolve_max_jobs_per_user
from agent_gateway.enterprise.config.manager_config.core.application_config.cron_policy import (
    coerce_max_jobs_per_user,
)


def test_coerce_max_jobs_per_user_accepts_non_negative() -> None:
    assert coerce_max_jobs_per_user(0) == 0
    assert coerce_max_jobs_per_user(3) == 3
    assert coerce_max_jobs_per_user("8") == 8


def test_coerce_max_jobs_per_user_falls_back_on_invalid() -> None:
    assert coerce_max_jobs_per_user(None) == DEFAULT_MAX_JOBS_PER_USER
    assert coerce_max_jobs_per_user(True) == DEFAULT_MAX_JOBS_PER_USER
    assert coerce_max_jobs_per_user(-1) == DEFAULT_MAX_JOBS_PER_USER
    assert coerce_max_jobs_per_user("x") == DEFAULT_MAX_JOBS_PER_USER
    assert coerce_max_jobs_per_user(float("inf")) == DEFAULT_MAX_JOBS_PER_USER
    assert coerce_max_jobs_per_user(float("-inf")) == DEFAULT_MAX_JOBS_PER_USER


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_unlimited_on_personal_edition() -> None:
    with patch("agent_gateway.enterprise.is_enterprise", return_value=False):
        assert await resolve_max_jobs_per_user() is None


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_unlimited_when_repo_missing() -> None:
    with (
        patch("agent_gateway.enterprise.is_enterprise", return_value=True),
        patch(
            "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
            return_value=None,
        ),
    ):
        assert await resolve_max_jobs_per_user() is None


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_unlimited_when_row_missing() -> None:
    repo = MagicMock()
    repo.get = AsyncMock(return_value=None)
    with (
        patch("agent_gateway.enterprise.is_enterprise", return_value=True),
        patch(
            "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
            return_value=repo,
        ),
    ):
        assert await resolve_max_jobs_per_user() is None


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_reads_managed_row() -> None:
    repo = MagicMock()
    repo.get = AsyncMock(return_value={"max_jobs_per_user": 2})
    with (
        patch("agent_gateway.enterprise.is_enterprise", return_value=True),
        patch(
            "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
            return_value=repo,
        ),
    ):
        assert await resolve_max_jobs_per_user() == 2


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_keeps_explicit_five() -> None:
    repo = MagicMock()
    repo.get = AsyncMock(return_value={"max_jobs_per_user": 5})
    with (
        patch("agent_gateway.enterprise.is_enterprise", return_value=True),
        patch(
            "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
            return_value=repo,
        ),
    ):
        assert await resolve_max_jobs_per_user() == 5


@pytest.mark.asyncio
async def test_resolve_max_jobs_per_user_unlimited_on_repo_error() -> None:
    repo = MagicMock()
    repo.get = AsyncMock(side_effect=RuntimeError("db down"))
    with (
        patch("agent_gateway.enterprise.is_enterprise", return_value=True),
        patch(
            "agent_gateway.config.enterprise.access.get_enterprise_record_repository",
            return_value=repo,
        ),
    ):
        assert await resolve_max_jobs_per_user() is None


@pytest.mark.asyncio
async def test_cron_controller_job_metadata_wires_resolved_quota() -> None:
    from agent_gateway.cron.controller import CronController

    with patch(
        "agent_gateway.cron.policy.resolve_max_jobs_per_user",
        new=AsyncMock(return_value=7),
    ):
        meta = await CronController.job_metadata()
    assert meta["max_jobs_per_user"] == 7


@pytest.mark.asyncio
async def test_cron_controller_job_metadata_omits_quota_when_unlimited() -> None:
    from agent_gateway.cron.controller import CronController

    with patch(
        "agent_gateway.cron.policy.resolve_max_jobs_per_user",
        new=AsyncMock(return_value=None),
    ):
        meta = await CronController.job_metadata()
    assert "max_jobs_per_user" not in meta
