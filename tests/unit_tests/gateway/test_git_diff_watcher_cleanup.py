# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connection and project cleanup must respect shared Git diff subscriptions."""

import asyncio
import json
from types import SimpleNamespace

import pytest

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
    tasks = registry._poll_tasks.copy()
    try:
        for event in started.values():
            await asyncio.wait_for(event.wait(), timeout=2)
        registry.cleanup_ws(first)
        registry.cleanup_ws(first)
        await _assert_poll_stopped(tasks["private"])
        assert registry._ws_watches == {id(second): {shared.watch_id, other.watch_id}}
        assert registry._project_watches == {"shared": {shared.watch_id}, "other": {other.watch_id}}
        assert set(registry._watches) == {shared.watch_id, other.watch_id}
        assert registry._poll_tasks == {"shared": tasks["shared"], "other": tasks["other"]}
        assert not tasks["shared"].done()
        assert not tasks["other"].done()

        registry.cleanup_project("shared")
        registry.cleanup_project("shared")
        await _assert_poll_stopped(tasks["shared"])
        assert registry._ws_watches == {id(second): {other.watch_id}}
        assert registry._project_watches == {"other": {other.watch_id}}
        assert registry._watches == {other.watch_id: other}
        assert registry._poll_tasks == {"other": tasks["other"]}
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
