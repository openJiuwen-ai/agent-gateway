from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agent_gateway.cron.controller import CronController


class _CommitStore:
    def __init__(self, events: list[str], write_error: Exception | None = None) -> None:
        self.events = events
        self.write_error = write_error
        self.existing = SimpleNamespace(
            id="job-1",
            name="job",
            cron_expr="0 9 * * *",
            timezone="Asia/Shanghai",
            project_id="",
            work_mode="work",
            targets="web",
            session_id=None,
            user_id="",
            group_id="",
            bot_id="",
        )
        self.create_job_ids: list[str | None] = []

    async def get_job(self, job_id: str) -> SimpleNamespace | None:
        return self.existing if job_id == self.existing.id else None

    async def create_job(self, **kwargs) -> SimpleNamespace:
        self.events.append("write")
        self.create_job_ids.append(kwargs["job_id"])
        if self.write_error is not None:
            raise self.write_error
        return self._result(kwargs)

    async def update_job(self, job_id: str, patch: dict) -> SimpleNamespace:
        self.events.append("write")
        if self.write_error is not None:
            raise self.write_error
        return self._result({"job_id": job_id, **patch})

    @staticmethod
    def _result(kwargs: dict) -> SimpleNamespace:
        result = SimpleNamespace(**kwargs)
        result.to_dict = lambda: dict(kwargs)
        return result


def _controller(store: _CommitStore, reload_error: Exception | None, events: list[str]):
    async def reload() -> None:
        events.append("reload")
        if reload_error is not None:
            raise reload_error

    scheduler = SimpleNamespace(
        project_execution_allowed=AsyncMock(return_value=True),
        reload=reload,
    )
    with patch("agent_gateway.cron.controller.is_enterprise", return_value=False):
        controller = CronController(store=store, scheduler=scheduler)
    controller._zen_entries = AsyncMock(return_value=[])
    return controller


@pytest.mark.asyncio
async def test_create_forwards_explicit_job_id_and_reloads_once() -> None:
    events: list[str] = []
    store = _CommitStore(events)
    controller = _controller(store, None, events)
    params = {
        "id": "job-1",
        "name": "job",
        "cron_expr": "0 9 * * *",
        "targets": "web",
    }
    with patch("agent_gateway.cron.controller.is_enterprise", return_value=False):
        result = await controller.create_job(params)
    assert store.create_job_ids == ["job-1"]
    assert events == ["write", "reload"]
    assert result["job_id"] == "job-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
@pytest.mark.parametrize("failure_stage", ["write", "reload"])
async def test_write_and_reload_failures_keep_commit_boundary(
    action: str, failure_stage: str
) -> None:
    events: list[str] = []
    error = RuntimeError(f"{failure_stage} failed")
    store = _CommitStore(events, error if failure_stage == "write" else None)
    controller = _controller(
        store, error if failure_stage == "reload" else None, events
    )
    with (
        patch("agent_gateway.cron.controller.is_enterprise", return_value=False),
        pytest.raises(RuntimeError) as caught,
    ):
        if action == "create":
            await controller.create_job(
                {"name": "job", "cron_expr": "0 9 * * *", "targets": "web"}
            )
        else:
            await controller.update_job("job-1", {"description": "updated"})
    assert caught.value is error
    assert events == (["write"] if failure_stage == "write" else ["write", "reload"])
