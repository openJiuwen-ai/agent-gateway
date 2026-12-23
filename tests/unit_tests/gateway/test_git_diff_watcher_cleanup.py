# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Connection and project cleanup must respect shared Git diff subscriptions."""

import asyncio

from agent_gateway.channel_manager.web.git_diff_watcher import GitDiffWatcherRegistry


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
        await asyncio.wait_for(asyncio.shield(tasks["private"]), timeout=2)
        assert registry._ws_watches == {id(second): {shared.watch_id, other.watch_id}}
        assert registry._project_watches == {"shared": {shared.watch_id}, "other": {other.watch_id}}
        assert set(registry._watches) == {shared.watch_id, other.watch_id}
        assert registry._poll_tasks == {"shared": tasks["shared"], "other": tasks["other"]}

        registry.cleanup_project("shared")
        registry.cleanup_project("shared")
        await asyncio.wait_for(asyncio.shield(tasks["shared"]), timeout=2)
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
