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


async def test_session_summary_does_not_replace_current_files_or_hunks():
    calls, events = [], []
    turn_available = True

    async def fetch(params):
        session = params["session_id"]
        calls.append((session, params["include_files"], params["include_hunks"], params["hunk_paths"]))
        if session and not turn_available:
            return False, {"error": "history unavailable"}
        files = {}
        if params["include_files"]:
            files["a"] = {
                "file_path": "a", "lines_added": added,
                "hunks": [{"lines": [f"+{added}"]}] if params["include_hunks"] else [],
            }
        return True, {
            "current": {"files": files, "stats": {"lines_added": added}},
            "last_turn": {"stats": {"lines_added": 9}} if session else None,
        }

    async def send(ws, event, payload):
        events.append((event, payload))

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    registry.set_diff_status_fetcher(fetch)
    watch = await registry.add_watch(object(), "p", "s")
    await registry.update_files(watch.watch_id, "current")
    await registry.update_detail(watch.watch_id, "current", ["a"])

    for added in (1, 2):
        await registry._compute_and_push("p", [watch])
        assert calls == [(None, True, True, ["a"]), ("s", False, False, None)]
        assert [name for name, _ in events] == [
            "project.git.diff_changed", "project.git.diff_files_changed", "project.git.diff_detail_changed",
        ]
        summary, listing, detail = [payload for _, payload in events]
        assert summary["last_turn"]["stats"] == {"lines_added": 9}
        assert listing["files"]["a"]["lines_added"] == added
        assert listing["files"]["a"]["hunks"] == []
        assert detail["files"]["a"]["hunks"] == [{"lines": [f"+{added}"]}]
        calls.clear()
        events.clear()

    await registry._compute_and_push("p", [watch])
    assert not events
    turn_available = False
    await registry._compute_and_push("p", [watch])
    assert [name for name, _ in events] == ["project.git.diff_changed"]
    assert events[0][1]["last_turn"] is None


async def test_current_snapshot_is_shared_but_outbound_changes_stay_in_the_session():
    received = []

    async def fetch(params):
        session = params["session_id"]
        entry = {"file_path": "a", "hunks": [{"lines": ["+original"]}]}
        return True, {
            "repo": {"branch": session or "main"},
            "current": {"stats": {"lines_added": 1}, "files": {"a": entry}},
            "last_turn": {"stats": {"lines_added": 2}, "change_set_id": session} if session else None,
        }

    async def send(ws, event, payload):
        if event == "project.git.diff_changed":
            stats = payload["current"]["stats"]
            received.append((
                ws, payload["repo"]["branch"], stats["lines_added"], payload["last_turn"]["change_set_id"],
            ))
            stats["lines_added"] = 42
        elif event == "project.git.diff_detail_changed":
            lines = payload["files"]["a"]["hunks"][0]["lines"]
            received.append((ws, lines[0]))
            lines[0] = "+rewritten"

    registry = GitDiffWatcherRegistry(SimpleNamespace(send_event=send))
    registry.set_diff_status_fetcher(fetch)
    watches = [await registry.add_watch(s, "p", s) for s in ("one", "two")]
    for watch in watches:
        await registry.update_detail(watch.watch_id, "current", ["a"])
    await registry._compute_and_push("p", watches)
    assert received == [
        ("one", "main", 1, "one"), ("one", "+original"),
        ("two", "main", 1, "two"), ("two", "+original"),
    ]
