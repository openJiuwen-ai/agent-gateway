"""Cron 文件存储在读取失败时必须 fail-closed，不能把空库写回覆盖全部任务。"""

from __future__ import annotations

import json

import pytest

from agent_gateway.runtime.cron.store import CronStoreDataError, FileCronJobStore


def _write_corrupt_store(path) -> str:
    broken = '{"version": 1, "jobs": ['
    path.write_text(broken, encoding="utf-8")
    return broken


async def test_create_job_refuses_to_overwrite_corrupt_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    broken = _write_corrupt_store(path)
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.create_job(
            name="新任务",
            cron_expr="0 0 9 * * ? *",
            timezone="Asia/Shanghai",
            description="提醒",
            targets="web",
        )

    assert path.read_text(encoding="utf-8") == broken


async def test_update_and_delete_refuse_to_wipe_corrupt_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    broken = _write_corrupt_store(path)
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.update_job("job-1", {"name": "改名"})
    with pytest.raises(CronStoreDataError):
        await store.delete_job("job-1", force=True)

    assert path.read_text(encoding="utf-8") == broken


async def test_empty_store_file_is_rejected_on_mutation(tmp_path):
    path = tmp_path / "cron_jobs.json"
    path.write_text("", encoding="utf-8")
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.create_job(
            name="新任务",
            cron_expr="0 0 9 * * ? *",
            timezone="Asia/Shanghai",
            description="提醒",
            targets="web",
        )

    assert path.read_text(encoding="utf-8") == ""


async def test_non_array_jobs_is_rejected_on_mutation(tmp_path):
    path = tmp_path / "cron_jobs.json"
    path.write_text(json.dumps({"version": 1, "jobs": {}}), encoding="utf-8")
    store = FileCronJobStore(path)

    with pytest.raises(CronStoreDataError):
        await store.create_job(
            name="新任务",
            cron_expr="0 0 9 * * ? *",
            timezone="Asia/Shanghai",
            description="提醒",
            targets="web",
        )


async def test_create_job_keeps_existing_jobs_with_valid_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    path.write_text(json.dumps({"version": 1, "jobs": []}), encoding="utf-8")
    store = FileCronJobStore(path)

    job = await store.create_job(
        name="新任务",
        cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai",
        description="提醒",
        targets="web",
    )

    saved = await FileCronJobStore(path).get_job(job.id)
    assert saved is not None
