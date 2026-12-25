from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agent_gateway.cron import controller as controller_module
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
        self.updates: list[dict] = []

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
        self.updates.append(dict(patch))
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


def test_public_mutations_keep_serialization_decorator() -> None:
    tree = ast.parse(inspect.getsource(controller_module))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CronController")
    methods = {
        n.name: n
        for n in cls.body
        if isinstance(n, ast.AsyncFunctionDef) and n.name in {"create_job", "update_job"}
    }
    assert len(methods) == 2
    for fn in methods.values():
        assert [getattr(d, "id", "") for d in fn.decorator_list] == ["_serialize_mutation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_public_mutations_use_shared_reload_and_export(action: str) -> None:
    events: list[str] = []
    store = _CommitStore(events)
    controller = _controller(store, None, events)
    shared = AsyncMock(return_value={"shared": True})
    controller._reload_and_export = shared  # type: ignore[method-assign]
    if action == "create":
        result = await controller.create_job({"name": "job", "cron_expr": "0 9 * * *", "targets": "web"})
    else:
        result = await controller.update_job("job-1", {"description": "updated"})
    assert result == {"shared": True} and shared.await_count == 1
    assert events == ["write"]


@pytest.mark.asyncio
async def test_update_forwards_explicit_null_and_unknown_keys_after_identity_filter() -> None:
    events: list[str] = []
    store = _CommitStore(events)
    controller = _controller(store, None, events)
    controller._remote_model_rows = AsyncMock(return_value=None)  # type: ignore[method-assign]
    result = await controller.update_job(
        "job-1",
        {
            "model_selection": None,
            "unknown_field": 7,
            "user_id": "spoof",
            "service_id": "svc",
            "_extra": 1,
            "_auth_session": "sess-1",
        },
    )
    changes = store.updates[-1]
    assert changes["model_selection"] is None and changes["unknown_field"] == 7
    for key in ("user_id", "service_id", "_extra", "_auth_session"):
        assert key not in changes
    assert events == ["write", "reload"] and result["model_selection"] is None
