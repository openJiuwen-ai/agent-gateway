# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""File change events from the Git watch polling path."""

from types import SimpleNamespace

from agent_gateway.channel_manager.web.git_diff_watcher import GitDiffWatcherRegistry


async def test_file_changes_are_scoped_to_subscription_source_session_and_poll():
    events = []
    added = {"one": 2, "two": 3}

    async def send(ws, event, payload):
        if event == "project.git.diff_files_changed":
            events.append((ws, payload["source"], payload["files"]["a"]["lines_added"]))

    async def fetch(params):
        status = {"current": {"files": {"a": {"file_path": "a", "lines_added": 1}}}}
        if session := params["session_id"]:
            status["last_turn"] = {"files": {"a": {"file_path": "a", "lines_added": added[session]}}}
        return True, status

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    registry.set_diff_status_fetcher(fetch)
    watches = []
    for ws, session, source in (
        ("w1", "one", "current"), ("w2", "one", "last_turn"),
        ("w3", "one", "last_turn"), ("w4", "two", "last_turn"),
    ):
        watch = await registry.add_watch(ws, "p", session)
        await registry.update_files(watch.watch_id, source)
        watches.append(watch)

    await registry._compute_and_push("p", watches)
    assert events == [
        ("w1", "current", 1), ("w2", "last_turn", 2), ("w3", "last_turn", 2), ("w4", "last_turn", 3),
    ]
    events.clear()
    await registry._compute_and_push("p", watches)
    assert not events
    added["one"] = 4
    await registry._compute_and_push("p", watches)
    assert events == [("w2", "last_turn", 4), ("w3", "last_turn", 4)]


async def test_detail_delivery_can_change_an_entry_before_the_next_file_check():
    async def fetch(params):
        return True, {"current": {"files": {"a": {"file_path": "a", "lines_added": 1}}}}

    async def send(ws, event, payload):
        if event == "project.git.diff_detail_changed":
            payload["files"]["a"]["lines_added"] = 2

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    registry.set_diff_status_fetcher(fetch)
    watches = [await registry.add_watch(object(), "p", "") for _ in range(2)]
    for watch in watches:
        await registry.update_files(watch.watch_id, "current")
    await registry.update_detail(watches[0].watch_id, "current", ["a"])
    await registry._compute_and_push("p", watches)
    assert watches[0].last_files_fingerprint != watches[1].last_files_fingerprint
