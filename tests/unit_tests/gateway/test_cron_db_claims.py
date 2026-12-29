# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise cron claim predicates against committed SQLite rows."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import create_async_engine

from agent_gateway.cron.storage.db_schedule import claim_oneshot_run, claim_periodic_run
from agent_gateway.cron.domain.models import CronJob
from agent_gateway.enterprise.db.database import Database


@pytest.fixture
async def engine(tmp_path, monkeypatch):
    url = URL.create("sqlite+aiosqlite", database=str(tmp_path / "claims.db"))
    engine = create_async_engine(url, connect_args={"timeout": 30})
    db = SimpleNamespace(ensure_ready=AsyncMock(return_value=SimpleNamespace(get_engine=lambda: engine)))
    monkeypatch.setattr(Database, "current", staticmethod(lambda: db))
    try:
        async with engine.begin() as connection:
            await connection.execute(text("""
                CREATE TABLE cron_job (
                    job_id TEXT PRIMARY KEY, next_run_at DATETIME,
                    enabled BOOLEAN, expired BOOLEAN, updated_at DATETIME
                )
            """))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def job():
    return CronJob(
        id="daily", name="Daily report", enabled=True, cron_expr="0 0 9 * * ? *",
        timezone="UTC", description="report", targets="web",
    )


@pytest.fixture
def fire_at():
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    return tomorrow.replace(hour=9, minute=0, second=0, microsecond=0)


async def seed(engine, job_id, fire_at, *, enabled=True, expired=False):
    async with engine.begin() as connection:
        await connection.execute(
            text("""
                INSERT INTO cron_job (job_id, next_run_at, enabled, expired)
                VALUES (:id, :fire, :enabled, :expired)
            """),
            {
                "id": job_id,
                "fire": fire_at.astimezone(timezone.utc).replace(tzinfo=None),
                "enabled": enabled,
                "expired": expired,
            },
        )


async def read(engine, job_id):
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT next_run_at, enabled, expired, updated_at FROM cron_job WHERE job_id = :id"),
            {"id": job_id},
        )
        return result.mappings().one()


@pytest.mark.parametrize("claim", [claim_periodic_run, claim_oneshot_run])
async def test_two_claimants_only_one_commits(engine, job, fire_at, claim):
    await seed(engine, job.id, fire_at)
    await seed(engine, "sibling", fire_at)
    sibling = await read(engine, "sibling")
    results = await asyncio.gather(claim(job, fire_at), claim(job, fire_at))
    assert sorted(results) == [False, True]
    assert not await claim(job, fire_at)
    row = await read(engine, job.id)
    assert row["updated_at"] is not None
    if claim is claim_oneshot_run:
        assert not row["enabled"] and row["expired"]
        expected = fire_at
    else:
        assert row["enabled"] and not row["expired"]
        expected = fire_at + timedelta(days=1)
    assert datetime.fromisoformat(row["next_run_at"]) == expected.replace(tzinfo=None)
    assert await read(engine, "sibling") == sibling


@pytest.mark.parametrize("claim", [claim_periodic_run, claim_oneshot_run])
@pytest.mark.parametrize("enabled, expired, skew", [
    (False, False, 0),
    (True, True, 0),
    (True, False, -1),
    (True, False, 1),
])
async def test_ineligible_claim_preserves_entire_row(engine, job, fire_at, claim, enabled, expired, skew):
    await seed(engine, job.id, fire_at, enabled=enabled, expired=expired)
    before = await read(engine, job.id)
    assert not await claim(job, fire_at + timedelta(seconds=skew))
    assert await read(engine, job.id) == before


async def test_periodic_claim_accepts_equivalent_instant_in_another_timezone(engine, job, fire_at):
    await seed(engine, job.id, fire_at)
    local_fire = fire_at.astimezone(timezone(timedelta(hours=8)))
    assert await claim_periodic_run(job, local_fire)
    assert not await claim_periodic_run(job, fire_at)
    row = await read(engine, job.id)
    assert datetime.fromisoformat(row["next_run_at"]) == (
        fire_at + timedelta(days=1)
    ).replace(tzinfo=None)
