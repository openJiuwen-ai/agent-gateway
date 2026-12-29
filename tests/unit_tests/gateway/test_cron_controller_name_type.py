# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cron create/update must reject non-string ``name`` (no silent str() coerce)."""

from __future__ import annotations

import pytest

from tests.unit_tests.gateway._cron_controller_stub import (
    cron_job_params,
    make_cron_controller,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_name", [1, True, 1.5, {"x": 1}, ["1"], None])
async def test_create_job_rejects_non_string_name(tmp_path, bad_name):
    controller, store = make_cron_controller(tmp_path)

    with pytest.raises(ValueError, match="name must be a string"):
        await controller.create_job(cron_job_params(name=bad_name))

    assert await store.list_jobs() == []


@pytest.mark.asyncio
async def test_create_job_accepts_numeric_looking_string_name(tmp_path):
    controller, store = make_cron_controller(tmp_path)

    job = await controller.create_job(cron_job_params(name="1"))

    assert job["name"] == "1"
    assert (await store.get_job(job["id"])).name == "1"


@pytest.mark.asyncio
async def test_update_job_rejects_non_string_name(tmp_path):
    controller, store = make_cron_controller(tmp_path)
    created = await controller.create_job(cron_job_params(name="keep-me"))

    with pytest.raises(ValueError, match="name must be a string"):
        await controller.update_job(created["id"], {"name": 1})

    assert (await store.get_job(created["id"])).name == "keep-me"
