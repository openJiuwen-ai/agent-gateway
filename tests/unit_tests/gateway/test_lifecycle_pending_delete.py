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
        self.cleared: list[str] = []
        self.ensure_lifecycle_watch = None

    def register_method(self, method, handler) -> None:
        self.methods[method] = handler

    async def send_response(self, ws, req_id, ok, payload=None, error=None, code=None) -> None:
        self.responses.append({"req_id": req_id, "ok": ok, "payload": payload})

    async def send_event(self, ws, event, payload) -> None:
        self.events.append((event, payload))

    def clear_session_busy(self, session_id: str) -> None:
        self.cleared.append(session_id)

    def connection_user_id(self, ws) -> str:
        return "u1"


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    original_sleep = asyncio.sleep

    async def poll_immediately(_delay):
        await original_sleep(0)

    monkeypatch.setattr(lifecycle_handlers.asyncio, "sleep", poll_immediately)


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
        if kwargs["req_method"].value == "project.lifecycle":
            return True, {"events": [
                _completed_delete_event("s-done", 1),
                _completed_delete_event("s-untracked", 1),
                _completed_delete_event("s-pending", 1),
                _completed_delete_event("s-pending", 2),
            ]}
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
                {"session_id": "s-kept", "project_id": "p1", "ok": True, "deleted": False},
            ]
        }

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    _register(channel, hook)

    await channel.methods["session.delete"](
        object(), "delete-batch", {"session_ids": ["s-done", "s-pending", "s-failed", "s-kept"]}, "current", "u1"
    )

    # The failed result never releases; the pending one waits for the watcher.
    assert released == [("p1", "s-done")]
    assert channel.responses[-1]["ok"] is True
    assert channel.cleared == ["s-done"]
    assert [(event, item["session_id"]) for event, item in channel.events] == [("session.deleted", "s-done")]
    await asyncio.wait_for(_watcher(), 1)
    assert released == [("p1", "s-done"), ("p1", "s-pending")]


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [{"ok": False}, {"ok": True, "deleted": False}])
async def test_failed_delete_ends_tracking_without_closing_session(monkeypatch, result):
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    released = []
    failed = _completed_delete_event("s1", 2)
    failed["event"] = "session.lifecycle.updated"
    failed["result"] = {"session_id": "s1", **result}
    polls = 0

    async def hook(project_id, session_id):
        released.append(session_id)

    async def fake_call(**kwargs):
        nonlocal polls
        if kwargs["req_method"].value == "session.delete":
            return True, {"session_id": "s1", "accepted": True}
        polls += 1
        if polls == 1:
            return True, {"events": []}
        if polls == 2:
            return True, {"events": [failed]}
        channel.clients.clear()
        return True, {"events": []}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    _register(channel, hook)
    await channel.methods["session.delete"](ws, "delete", {"session_id": "s1"}, "current", "u1")
    await asyncio.wait_for(_watcher(), 1)

    assert released == []
    assert channel.cleared == []
    assert channel.events == [("session.lifecycle.updated", failed["payload"])]
    assert polls == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_failure", [False, True], ids=["early-completion", "retry-during-poll"])
async def test_delete_during_poll_uses_the_next_snapshot_once(monkeypatch, stale_failure):
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    released = []
    first_poll = asyncio.Event()
    accepted = asyncio.Event()
    completed = _completed_delete_event("s1", 2)
    completed["result"] = {"session_id": "s1", "ok": True}
    polls = 0

    async def hook(project_id, session_id):
        released.append((project_id, session_id))

    async def fake_call(**kwargs):
        nonlocal polls
        if kwargs["req_method"].value == "session.delete":
            await first_poll.wait()
            assert not released
            return True, {"session_id": "s1", "stop_pending": True}
        polls += 1
        if polls == 1:
            first_poll.set()
            if stale_failure:
                # The previous attempt's result was read before the retry was accepted.
                await accepted.wait()
                failed = _completed_delete_event("s1", 1)
                failed["result"] = {"session_id": "s1", "ok": False}
                return True, {"events": [failed]}
        if polls >= 3:
            channel.clients.clear()
        return True, {"events": [completed]}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    _register(channel, hook)
    async with asyncio.timeout(1):
        await channel.methods["session.delete"](ws, "delete", {"session_id": "s1"}, "current", "u1")
        accepted.set()
        await _watcher()

    assert released == [("p1", "s1")]
    assert channel.cleared == ["s1"]
    expected_events = ["session.lifecycle", "session.deleted"] if stale_failure else []
    assert [event for event, _ in channel.events] == expected_events
    assert polls == 3


@pytest.mark.asyncio
async def test_pending_delete_releases_on_completion_event(monkeypatch: pytest.MonkeyPatch) -> None:
    released: list[tuple[str, str]] = []
    allow_poll = asyncio.Event()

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

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current", "u1"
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

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current", "u1"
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

    monkeypatch.setattr(lifecycle_handlers, "_PENDING_DELETE_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-pending", {"session_id": "s-pending"}, "current", "u1"
    )
    await asyncio.wait_for(_watcher(), 1)

    assert polls == 1
    assert released == [("p1", "s-pending")]


@pytest.mark.asyncio
async def test_expiry_releases_every_session_when_one_follow_up_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released: list[str] = []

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

    monkeypatch.setattr(lifecycle_handlers, "_PENDING_DELETE_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    ws = object()
    channel.clients.append(ws)
    _register(channel, hook)

    await channel.methods["session.delete"](
        ws, "delete-batch", {"session_ids": ["s-first", "s-second"]}, "current", "u1"
    )
    await asyncio.wait_for(_watcher(), 1)

    assert released == ["s-first", "s-second"]
