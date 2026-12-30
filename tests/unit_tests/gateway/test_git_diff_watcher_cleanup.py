# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connection and project cleanup must respect shared Git diff subscriptions."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.web import git_diff_watcher
from agent_gateway.channel_manager.web.git_diff_watcher import GitDiffWatcherRegistry
from agent_gateway.channel_manager.web.git_ws_handler import GitDiffWebSocketHandler


async def _assert_poll_stopped(task: asyncio.Task[None]) -> None:
    (result,) = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)
    assert task.done()
    assert result is None or isinstance(result, asyncio.CancelledError)


async def test_cleanup_releases_only_unreferenced_project_polls():
    registry = GitDiffWatcherRegistry()
    first, second = object(), object()
    await registry.add_watch(first, "private", "a")
    await registry.add_watch(first, "shared", "b")
    shared = await registry.add_watch(second, "shared", "c")
    other = await registry.add_watch(second, "other", "d")
    started = {project: asyncio.Event() for project in ("private", "shared", "other")}

    async def fetch(params):
        started[params["project_id"]].set()
        await asyncio.Event().wait()

    registry.set_diff_status_fetcher(fetch)
    for project in started:
        registry.mark_dirty(project)
    polls = registry._polls.copy()
    tasks = {project: poll.task for project, poll in polls.items()}
    try:
        for event in started.values():
            await asyncio.wait_for(event.wait(), timeout=2)
        registry.cleanup_ws(first)
        registry.cleanup_ws(first)
        await _assert_poll_stopped(tasks["private"])
        assert registry._ws_watches == {id(second): {shared.watch_id, other.watch_id}}
        assert registry._project_watches == {"shared": {shared.watch_id}, "other": {other.watch_id}}
        assert set(registry._watches) == {shared.watch_id, other.watch_id}
        assert registry._polls == {"shared": polls["shared"], "other": polls["other"]}
        assert not tasks["shared"].done()
        assert not tasks["other"].done()

        registry.cleanup_project("shared")
        registry.cleanup_project("shared")
        await _assert_poll_stopped(tasks["shared"])
        assert registry._ws_watches == {id(second): {other.watch_id}}
        assert registry._project_watches == {"other": {other.watch_id}}
        assert registry._watches == {other.watch_id: other}
        assert registry._polls == {"other": polls["other"]}
        assert not tasks["other"].done()
    finally:
        registry.shutdown()
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


@pytest.mark.parametrize("unwatch_during", [None, "old"])
async def test_unwatch_during_project_or_session_fetch_skips_stale_delivery(unwatch_during):
    calls, sent = [], []

    async def respond(ws, req_id, *, ok, payload):
        sent.append((ws, req_id, ok, payload["cancelled"]))

    async def send(ws, event, payload):
        sent.append((ws, event))

    async def fetch(params):
        session = params["session_id"]
        calls.append(session)
        if session == unwatch_during:
            await handler._handle_message(old.ws, json.dumps({
                "type": "req", "id": "stop", "method": "project.git.diff_unwatch",
                "params": {"watch_id": old.watch_id, "scope": "all"},
            }))
        return True, {"current": {"files": {"a": {"file_path": "a"}}}}

    channel = SimpleNamespace(send_event=send, send_response=respond)
    registry = GitDiffWatcherRegistry(channel)
    registry.set_diff_status_fetcher(fetch)
    handler = GitDiffWebSocketHandler(channel, registry)
    old = await registry.add_watch(object(), "p", "old")
    await registry.update_files(old.watch_id, "current")
    await registry.update_detail(old.watch_id, "current", ["a"])
    live = await registry.add_watch(object(), "p", "live")

    await registry._compute_and_push("p", [old, live])

    assert calls == ([None, "live"] if unwatch_during is None else [None, "old", "live"])
    assert sent == [(old.ws, "stop", True, True), (live.ws, "project.git.diff_changed")]
    assert not (old.last_summary_fingerprint or old.last_files_fingerprint or old.last_detail_fingerprint)


@pytest.mark.parametrize("disconnect_after", [1, 2])
async def test_disconnect_between_pushes_skips_remaining_scopes(disconnect_after):
    sent = []

    async def send(ws, event, payload):
        sent.append((ws, event))
        if len(sent) == disconnect_after:
            registry.cleanup_ws(ws)

    async def fetch(params):
        return True, {"current": {"files": {"a": {"file_path": "a"}}}}

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    registry.set_diff_status_fetcher(fetch)
    old = await registry.add_watch(object(), "p", "same")
    await registry.update_files(old.watch_id, "current")
    await registry.update_detail(old.watch_id, "current", ["a"])
    live = await registry.add_watch(object(), "p", "same")
    await registry._compute_and_push("p", [old, live])
    expected = [(old.ws, "project.git.diff_changed"), (old.ws, "project.git.diff_files_changed")]
    assert sent == expected[:disconnect_after] + [(live.ws, "project.git.diff_changed")]


async def test_error_broadcast_skips_watches_removed_during_first_send():
    sent = []

    async def send(ws, event, payload):
        sent.append(event)
        registry.cleanup_ws(ws)

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    ws = object()
    await registry.add_watch(ws, "p", "a")
    await registry.add_watch(ws, "p", "b")
    await registry._push_error_event("p", RuntimeError("fetch failed"))
    assert sent == ["project.git.error"]


async def test_project_wake_coalesces_new_watches_without_per_watch_tasks(monkeypatch):
    monkeypatch.setattr(git_diff_watcher, "DEBOUNCE_SEC", 0)
    monkeypatch.setattr(git_diff_watcher, "POLL_INTERVAL_SEC", 60)
    registry = GitDiffWatcherRegistry()
    fetched = asyncio.Queue()

    async def fetch(params):
        fetched.put_nowait(params["project_id"])
        return True, {}

    registry.set_diff_status_fetcher(fetch)
    for _ in range(16):
        await registry.add_watch(object(), "p", "")
    before = asyncio.all_tasks()
    registry.mark_dirty("p")
    poll = registry._polls["p"]
    try:
        async with asyncio.timeout(2):
            assert await fetched.get() == "p"
            assert await fetched.get() == "p"  # Initial mark_dirty's debounced refresh.
            assert asyncio.all_tasks() - before == {poll.task}
            for _ in range(3):
                watch = await registry.add_watch(object(), "p", "")
                registry.commit_initial_summary(watch.watch_id, {})
            assert await fetched.get() == "p"
            assert fetched.empty()
            assert not poll.wake.is_set()
            assert asyncio.all_tasks() - before == {poll.task}
    finally:
        registry.shutdown()
        await _assert_poll_stopped(poll.task)


async def test_project_poll_restarts_after_structural_error_and_resubscribe(monkeypatch):
    monkeypatch.setattr(git_diff_watcher, "DEBOUNCE_SEC", 0)
    monkeypatch.setattr(git_diff_watcher, "POLL_INTERVAL_SEC", 0)
    registry = GitDiffWatcherRegistry()
    attempts = 0
    periodic = asyncio.get_running_loop().create_future()

    async def fetch(params):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return False, {"code": "NOT_GIT_REPOSITORY"}
        if attempts == 3:
            # Schedule a mark in the same loop turn as the zero-length poll timeout.
            asyncio.get_running_loop().call_soon(registry.mark_dirty, "p")
        if attempts == 4:
            periodic.set_result(registry._polls["p"].wake.is_set())
        return True, {}

    registry.set_diff_status_fetcher(fetch)
    registry.mark_dirty("p")
    assert not registry._polls
    watch = await registry.add_watch(object(), "p", "")
    registry.mark_dirty("p")
    paused = registry._polls["p"]
    await _assert_poll_stopped(paused.task)
    assert attempts == 1
    registry.mark_dirty("p")
    resumed = registry._polls["p"]
    try:
        assert await asyncio.wait_for(periodic, timeout=2) is False
        assert resumed.wake is not paused.wake
        await registry.remove_watch(watch.watch_id)
        assert not registry._polls
        await registry.add_watch(object(), "p", "")
        registry.mark_dirty("p")
        fresh = registry._polls["p"]
        await _assert_poll_stopped(resumed.task)
        assert fresh.wake is not resumed.wake
        assert not fresh.task.done()
    finally:
        tasks = [poll.task for poll in registry._polls.values()]
        registry.shutdown()
        await asyncio.gather(*tasks, return_exceptions=True)
