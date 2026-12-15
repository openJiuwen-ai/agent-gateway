# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Real scheduler construction preserves task budgets and established identity."""

import hashlib
import hmac
from pathlib import Path

import pytest

from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.cron.store import CronJobStore
from tests.unit_tests.gateway.test_cron_scheduler import FakeAgentClient, FakeMessageHandler


@pytest.mark.asyncio
@pytest.mark.parametrize("secret", [None, "isolated-test-secret"])
@pytest.mark.parametrize("mode", ["agent", "team"])
async def test_actual_wake_sends_timeout_and_session_bound_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: str | None, mode: str,
) -> None:
    from agent_gateway.cron import live_bus

    bus = live_bus.CronLiveBus()
    monkeypatch.setattr(bus, "_enqueue_redis_publish", lambda *args: None)
    monkeypatch.setattr(live_bus, "cron_live_bus", bus)
    if secret is None:
        monkeypatch.delenv("JIUWENSWARM_CRON_RUN_SECRET", raising=False)
    else:
        monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", secret)
    store = CronJobStore(path=tmp_path / "jobs.json")
    job = await store.create_job(name="budget test", cron_expr="0 0 9 * * ? *", timezone="UTC",
                                 description="isolated scheduled execution", targets="web", mode=mode,
                                 timeout_seconds=60)
    client = FakeAgentClient()
    scheduler = CronSchedulerService(store=store, agent_client=client, message_handler=FakeMessageHandler())
    run_id = f"{job.id}:1234"
    await scheduler._on_wake(job, run_id)
    task = scheduler._run_tasks[run_id]
    try:
        await task
        assert client.stream_requests
        envelope = client.stream_requests[0]
        metadata = envelope.channel_context["cron"]
        assert metadata["timeout_seconds"] == 60
        assert envelope.params["cron"]["timeout_seconds"] == 60
        assert metadata["job_id"] == job.id and metadata["run_id"] == run_id
        if secret is None:
            assert "run_token" not in metadata
        else:
            signed = f"cron-run|{run_id}|{job.id}|{envelope.session_id}".encode()
            expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
            assert metadata["run_token"] == expected
            assert envelope.params["cron"]["run_token"] == expected
    finally:
        task.cancel()
        await scheduler.stop()
