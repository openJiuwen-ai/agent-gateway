# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cron create/update must reject non-bool ``enabled`` (no bool("false") flip)."""

from __future__ import annotations

import pytest

from tests.unit_tests.gateway._cron_controller_stub import (
    cron_job_params,
    make_cron_controller,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_enabled",
    ["false", "true", 1, 0, None, {"not": "boolean"}],
)
async def test_update_job_rejects_non_boolean_enabled(tmp_path, bad_enabled):
    controller, store = make_cron_controller(tmp_path)
    created = await controller.create_job(cron_job_params(enabled=False))

    with pytest.raises(ValueError, match="enabled must be boolean"):
        await controller.update_job(created["id"], {"enabled": bad_enabled})

    assert (await store.get_job(created["id"])).enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_update_job_accepts_boolean_enabled(tmp_path, enabled):
    controller, store = make_cron_controller(tmp_path)
    created = await controller.create_job(cron_job_params(enabled=not enabled))

    job = await controller.update_job(created["id"], {"enabled": enabled})

    assert job["enabled"] is enabled
    assert (await store.get_job(created["id"])).enabled is enabled


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_enabled",
    ["false", "true", 1, 0, None, {"not": "boolean"}],
)
async def test_create_job_rejects_non_boolean_enabled(tmp_path, bad_enabled):
    controller, store = make_cron_controller(tmp_path)

    with pytest.raises(ValueError, match="enabled must be boolean"):
        await controller.create_job(cron_job_params(enabled=bad_enabled))

    assert await store.list_jobs() == []
