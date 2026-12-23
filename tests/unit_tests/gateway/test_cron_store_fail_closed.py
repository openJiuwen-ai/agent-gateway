"""Cron 文件存储在读取失败时必须 fail-closed，不能把空库写回覆盖全部任务。"""

from __future__ import annotations

import json

import pytest

from agent_gateway.runtime.cron.cron_job_mutations import build_cron_job
from agent_gateway.runtime.cron.store import CronStoreDataError, FileCronJobStore


def _write_corrupt_store(path) -> str:
    broken = '{"version": 1, "jobs": ['
    path.write_text(broken, encoding="utf-8")
    return broken


def test_build_cron_job_validates_without_touching_the_store(tmp_path):
    path = tmp_path / "cron_jobs.json"
    # 构造存储本身不落盘；后续构建任务也不应创建存储文件。
    FileCronJobStore(path)
    fields = dict(
        job_id="daily", name=" daily ", cron_expr="0 0 9 * * ? *",
        timezone="Asia/Shanghai", description="提醒", targets="web",
    )
    job = build_cron_job(**fields, group_id="group", bot_id="bot", wake_offset_seconds=30)
    assert (job.id, job.name, job.group_id, job.bot_id) == ("daily", "daily", "group", "bot")
    assert job.wake_offset_seconds == 30
    assert job.enabled is True
    with pytest.raises(ValueError, match="single model"):
        build_cron_job(**fields, model_selection={"type": "model_group"})
    assert not path.exists()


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
    assert saved.name == "新任务"
    assert saved.cron_expr == "0 0 9 * * ? *"


async def test_create_job_bootstraps_missing_store_file(tmp_path):
    """首次安装（存储文件不存在）时 create_job 必须成功初始化空库。"""
    path = tmp_path / "cron_jobs.json"
    assert not path.exists()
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
    assert saved.name == "新任务"
    assert saved.cron_expr == "0 0 9 * * ? *"


async def test_disable_project_jobs_skips_non_dict_entries(tmp_path):
    """disable_project_jobs 遇到损坏的非 dict 元素时跳过，与其它变更路径一致。"""
    path = tmp_path / "cron_jobs.json"
    path.write_text(
        json.dumps({"version": 1, "jobs": ["broken", {"project_id": "p1", "enabled": True}]}),
        encoding="utf-8",
    )
    store = FileCronJobStore(path)

    await store.disable_project_jobs("p1")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["jobs"] == ["broken", {"project_id": "p1", "enabled": False}]
