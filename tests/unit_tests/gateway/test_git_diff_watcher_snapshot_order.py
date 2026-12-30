# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A shared Git poll must not publish data for a different subscription snapshot."""

import asyncio
from types import SimpleNamespace

import pytest

from agent_gateway.channel_manager.web.git_diff_watcher import GitDiffWatcherRegistry


def _status(path, version):
    entry = {"file_path": path, "lines_added": version, "hunks": [{"lines": [f"+{version}"]}]}
    return {"current": {"files": {path: entry}}}


@pytest.fixture
def watcher():
    events = []

    async def send(ws, event, payload):
        events.append((ws, event, payload.get("files")))

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    return registry, events


@pytest.mark.parametrize("scope", ["files", "detail"])
async def test_poll_started_before_new_snapshot_cannot_replace_it(watcher, scope):
    registry, events = watcher
    watch = await registry.add_watch("switch", "p", "")
    peer = await registry.add_watch("peer", "p", "")
    await registry.update_files(peer.watch_id, "current")
    await registry.update_files(watch.watch_id, "current")
    await registry.update_detail(watch.watch_id, "current", ["a"])
    entered, resume = asyncio.Event(), asyncio.Event()
    status = _status("a", 1)

    async def fetch(params):
        result = status
        entered.set()
        await resume.wait()
        return True, result

    registry.set_diff_status_fetcher(fetch)
    poll = asyncio.create_task(registry._compute_and_push("p", [watch, peer]))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        status = _status("b", 2)
        if scope == "files":
            # Refreshing the same source also establishes a new first response.
            await registry.update_files(watch.watch_id, "current")
            registry.seed_files_fingerprint(watch.watch_id, status, "current")
        else:
            await registry.update_detail(watch.watch_id, "current", ["b"])
            registry.seed_detail_fingerprint(watch.watch_id, status, "current", ["b"])
    finally:
        resume.set()
        await poll

    target = f"project.git.diff_{scope}_changed"
    assert not any(ws == "switch" and event == target for ws, event, _ in events)
    assert any(ws == "peer" and event == "project.git.diff_files_changed" for ws, event, _ in events)
    other = "detail" if scope == "files" else "files"
    assert any(ws == "switch" and event == f"project.git.diff_{other}_changed" for ws, event, _ in events)
    events.clear()
    await registry._compute_and_push("p", [watch])
    assert not any(event == target for _, event, _ in events)
    status = _status("b", 3)
    await registry._compute_and_push("p", [watch])
    assert [files["b"]["lines_added"] for _, event, files in events if event == target] == [3]


@pytest.mark.parametrize("scope", ["files", "detail"])
async def test_poll_during_snapshot_does_not_fetch_or_publish_new_history(watcher, scope):
    registry, events = watcher
    watch = await registry.add_watch("ws", "p", "s", include_last_turn=False)
    sessions = []
    entered, resume = asyncio.Event(), asyncio.Event()
    poll = None

    async def fetch(params):
        sessions.append(params["session_id"])
        entered.set()
        await resume.wait()
        return True, {"last_turn": _status("b", 2)["current"]} if params["session_id"] else {}

    async def snapshot(current):
        nonlocal poll
        poll = asyncio.create_task(registry._compute_and_push("p", [current]))
        await asyncio.wait_for(entered.wait(), 2)
        status = {"last_turn": _status("b", 1)["current"]}
        if scope == "files":
            registry.seed_files_fingerprint(current.watch_id, status, "last_turn")
        else:
            registry.seed_detail_fingerprint(current.watch_id, status, "last_turn", ["b"])

    registry.set_diff_status_fetcher(fetch)
    try:
        if scope == "files":
            await registry.update_files_with_restore(watch.watch_id, "last_turn", on_snapshot=snapshot)
        else:
            await registry.update_detail_with_restore(watch.watch_id, "last_turn", ["b"], on_snapshot=snapshot)
    finally:
        resume.set()
        if poll is not None:
            await poll

    target = f"project.git.diff_{scope}_changed"
    assert sessions == [None]
    assert not any(event == target for _, event, _ in events)
    await registry._compute_and_push("p", [watch])
    assert sessions == [None, None, "s"]
    assert [files["b"]["lines_added"] for _, event, files in events if event == target] == [2]


@pytest.mark.parametrize("scope", ["summary", "files", "detail"])
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_tentative_snapshot_stays_out_of_delivery_and_rolls_back(watcher, scope, error):
    registry, events = watcher
    await registry.add_watch("peer", "p", "")

    async def fetch(params):
        return True, _status("a", 1)

    async def fail_snapshot(watch):
        await registry._compute_and_push("p", registry._get_watches_for_project("p"))
        raise error

    registry.set_diff_status_fetcher(fetch)
    if scope != "summary":
        watch = await registry.add_watch("switch", "p", "")
        await registry.update_files(watch.watch_id, "current")
        await registry.update_detail(watch.watch_id, "current", ["a"])
    with pytest.raises(error):
        if scope == "summary":
            await registry.add_watch("switch", "p", "", on_initial=fail_snapshot)
        elif scope == "files":
            await registry.update_files_with_restore(watch.watch_id, "last_turn", on_snapshot=fail_snapshot)
        else:
            await registry.update_detail_with_restore(watch.watch_id, "current", ["b"], on_snapshot=fail_snapshot)

    assert any(ws == "peer" for ws, _, _ in events)
    if scope == "summary":
        assert not any(ws == "switch" for ws, _, _ in events)
        assert [w.ws for w in registry._watches.values()] == ["peer"]
    else:
        target = f"project.git.diff_{scope}_changed"
        assert not any(event == target for _, event, _ in events)
        assert watch.files_source == "current" and watch.detail_files == {"a"}
        await registry._compute_and_push("p", [watch])
        assert [list(files) for _, event, files in events if event == target] == [["a"]]
