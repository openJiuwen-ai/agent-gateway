# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""An accepted Session deletion releases its context only once it completes."""

import asyncio

import pytest

from agent_gateway.channel_manager.web import lifecycle_handlers
from agent_gateway.channel_manager.web.lifecycle_handlers import (
    register_lifecycle_handlers,
)


class _FakeChannel:
    def __init__(self) -> None:
        self.channel_id = "web"
        self.clients: list[object] = []
        self.methods: dict[str, object] = {}
        self.responses: list[dict] = []
        self.events: list[tuple[str, dict]] = []
        self.ensure_lifecycle_watch = None

    def register_method(self, method, handler) -> None:
        self.methods[method] = handler

    async def send_response(self, ws, req_id, ok, payload=None, error=None, code=None) -> None:
        self.responses.append({"req_id": req_id, "ok": ok, "payload": payload})

    async def send_event(self, ws, event, payload) -> None:
        self.events.append((event, payload))

    def connection_user_id(self, ws):
        return ""


def _completed_delete_event(session_id: str, revision: int, project_id: str = "p1") -> dict:
    return {
        "event": "session.lifecycle",
        "kind": "delete",
        "completed": True,
        "payload": {
            "resource_id": session_id,
            "project_id": project_id,
            "revision": revision,
        },
        "result": {"session_id": session_id, "ok": True, "deleted": True},
    }


def _watcher() -> asyncio.Task:
    return next(
        task for task in asyncio.all_tasks() if task.get_name() == "web-lifecycle-events"
    )


def _register(channel: _FakeChannel, hook) -> None:
    register_lifecycle_handlers(
        channel,
        resolve_client=lambda: None,
        resolve_cron=lambda: None,
        on_session_deleted=hook,
    )


@pytest.mark.asyncio
async def test_batch_releases_only_completed_results(monkeypatch: pytest.MonkeyPatch) -> None:
    released: list[tuple[str, str]] = []

    async def hook(project_id: str, session_id: str) -> None:
        released.append((project_id, session_id))

    async def fake_call(**kwargs):
        return True, {
            "results": [
                {"session_id": "s-done", "project_id": "p1", "ok": True},
                {
                    "session_id": "s-pending",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                },
                {"session_id": "s-failed", "project_id": "p1", "ok": False},
            ]
        }

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    _register(channel, hook)

    await channel.methods["session.delete"](
        object(), "delete-batch", {"session_ids": ["s-done", "s-pending", "s-failed"]}, "current"
    )

    # The failed result never releases; the pending one waits for the watcher.
    assert released == [("p1", "s-done")]
    assert channel.responses[-1]["ok"] is True


@pytest.mark.asyncio
async def test_pending_delete_releases_on_completion_event(monkeypatch: pytest.MonkeyPatch) -> None:
    released: list[tuple[str, str]] = []
    allow_poll = asyncio.Event()
    original_sleep = asyncio.sleep

    async def hook(project_id: str, session_id: str) -> None:
        released.append((project_id, session_id))

    async def fake_call(**kwargs):
        if kwargs["req_method"].value == "project.lifecycle":
            await allow_poll.wait()
            channel.clients.clear()
            return True, {"events": [_completed_delete_event("s-pending", 1)]}
        return True, {
            "results": [
                {
                    "session_id": "s-pending",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                }
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current"
    )
    assert released == []

    allow_poll.set()
    await asyncio.wait_for(_watcher(), 1)

    assert released == [("p1", "s-pending")]


@pytest.mark.asyncio
async def test_pending_delete_keeps_polling_after_last_client_disconnects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released: list[tuple[str, str]] = []
    allow_poll = asyncio.Event()
    original_sleep = asyncio.sleep
    polls = 0

    async def hook(project_id: str, session_id: str) -> None:
        released.append((project_id, session_id))

    async def fake_call(**kwargs):
        nonlocal polls
        if kwargs["req_method"].value == "project.lifecycle":
            await allow_poll.wait()
            polls += 1
            return True, {"events": [_completed_delete_event("s-pending", 1)]}
        return True, {
            "results": [
                {
                    "session_id": "s-pending",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                }
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current"
    )
    channel.clients.clear()
    allow_poll.set()
    await asyncio.wait_for(_watcher(), 1)

    assert polls == 1
    assert released == [("p1", "s-pending")]


@pytest.mark.asyncio
async def test_pending_delete_timeout_releases_and_stops_watcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released: list[tuple[str, str]] = []
    original_sleep = asyncio.sleep
    polls = 0

    async def hook(project_id: str, session_id: str) -> None:
        released.append((project_id, session_id))

    async def fake_call(**kwargs):
        nonlocal polls
        if kwargs["req_method"].value == "project.lifecycle":
            polls += 1
            channel.clients.clear()
            return True, {"events": []}
        return True, {
            "results": [
                {
                    "session_id": "s-pending",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                }
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "_PENDING_DELETE_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current"
    )
    await asyncio.wait_for(_watcher(), 1)

    assert polls == 1
    assert released == [("p1", "s-pending")]


@pytest.mark.asyncio
async def test_expiry_releases_every_session_when_one_follow_up_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released: list[str] = []
    original_sleep = asyncio.sleep

    async def hook(project_id: str, session_id: str) -> None:
        released.append(session_id)
        if session_id == "s-first":
            raise RuntimeError("follow-up failed")

    async def fake_call(**kwargs):
        if kwargs["req_method"].value == "project.lifecycle":
            channel.clients.clear()
            return True, {"events": []}
        return True, {
            "results": [
                {
                    "session_id": "s-first",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                },
                {
                    "session_id": "s-second",
                    "project_id": "p1",
                    "ok": True,
                    "accepted": True,
                    "finalizing": True,
                },
            ]
        }

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers, "_PENDING_DELETE_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-batch", {"session_ids": ["s-first", "s-second"]}, "current"
    )
    await asyncio.wait_for(_watcher(), 1)

    assert released == ["s-first", "s-second"]
