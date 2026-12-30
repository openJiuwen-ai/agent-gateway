# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""过期用量缓存的后台刷新：inflight 去重，失败后按最小间隔再调度。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.web.web_method_register import workspace as ws_mod


@pytest.fixture(autouse=True)
def _clear_refresh_state():
    ws_mod._USAGE_REFRESH_INFLIGHT.clear()
    ws_mod._USAGE_REFRESH_LAST_ATTEMPT.clear()
    pending = list(ws_mod._USAGE_REFRESH_TASKS)
    for task in pending:
        task.cancel()
    ws_mod._USAGE_REFRESH_TASKS.clear()
    yield
    ws_mod._USAGE_REFRESH_INFLIGHT.clear()
    ws_mod._USAGE_REFRESH_LAST_ATTEMPT.clear()
    leftover = list(ws_mod._USAGE_REFRESH_TASKS)
    for task in leftover:
        task.cancel()
    ws_mod._USAGE_REFRESH_TASKS.clear()


async def _drain_refresh_tasks() -> None:
    pending = list(ws_mod._USAGE_REFRESH_TASKS)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _schedule(**overrides):
    kwargs = {
        "ws": SimpleNamespace(_web_routing={"user_id": "u", "group_id": "g", "bot_id": "b"}),
        "params": {"session_id": "s1", "force_refresh": True},
        "session_id": "s1",
        "user_id": "u",
        "agent_client": object(),
        "uid": "u",
        "gid": "g",
        "bid": "b",
    }
    kwargs.update(overrides)
    ws_mod._schedule_usage_cache_refresh(**kwargs)


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_dedups_inflight(monkeypatch):
    monkeypatch.setattr(ws_mod, "_USAGE_REFRESH_MIN_INTERVAL_SECONDS", 0.0)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = {"n": 0}

    async def fake_forward(_call):
        calls["n"] += 1
        started.set()
        await release.wait()
        return True, {"used_bytes": 42}, None, None

    upsert = AsyncMock()
    monkeypatch.setattr(ws_mod, "_forward_to_agent", fake_forward)
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", upsert)

    _schedule()
    await started.wait()
    _schedule()
    assert calls["n"] == 1
    assert ("u", "g", "b") in ws_mod._USAGE_REFRESH_INFLIGHT

    release.set()
    await _drain_refresh_tasks()
    upsert.assert_awaited_once_with(user_id="u", group_id="g", bot_id="b", used_bytes=42)
    assert ("u", "g", "b") not in ws_mod._USAGE_REFRESH_INFLIGHT

    _schedule()
    await _drain_refresh_tasks()
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_drops_invalid_used_bytes(monkeypatch):
    monkeypatch.setattr(
        ws_mod,
        "_forward_to_agent",
        AsyncMock(return_value=(True, {"used_bytes": -1}, None, None)),
    )
    upsert = AsyncMock()
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", upsert)

    _schedule()
    await _drain_refresh_tasks()
    upsert.assert_not_awaited()
    assert ws_mod._USAGE_REFRESH_INFLIGHT == set()


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_skips_upsert_when_forward_fails(monkeypatch):
    monkeypatch.setattr(
        ws_mod,
        "_forward_to_agent",
        AsyncMock(return_value=(False, {}, "boom", "INTERNAL_ERROR")),
    )
    upsert = AsyncMock()
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", upsert)

    _schedule()
    await _drain_refresh_tasks()
    upsert.assert_not_awaited()
    assert ws_mod._USAGE_REFRESH_INFLIGHT == set()


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_backs_off_after_failure(monkeypatch):
    calls = {"n": 0}

    async def fake_forward(_call):
        calls["n"] += 1
        return False, {}, "boom", "INTERNAL_ERROR"

    monkeypatch.setattr(ws_mod, "_forward_to_agent", fake_forward)
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", AsyncMock())

    clock = {"now": 1000.0}
    monkeypatch.setattr(ws_mod.time, "monotonic", lambda: clock["now"])

    _schedule()
    await _drain_refresh_tasks()
    assert calls["n"] == 1

    clock["now"] = 1020.0
    _schedule()
    await _drain_refresh_tasks()
    assert calls["n"] == 1

    clock["now"] = 1030.0
    _schedule()
    await _drain_refresh_tasks()
    assert calls["n"] == 2


async def test_refresh_expiry_follows_completion_time_after_renewal(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(ws_mod, "time", SimpleNamespace(monotonic=lambda: clock.now))
    forward = AsyncMock(return_value=(True, {"used_bytes": 7}, None, None))
    monkeypatch.setattr(ws_mod, "_forward_to_agent", forward)
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", AsyncMock())

    for now, uid in [(0, "u"), (1, "old"), (2, "edge"), (30, "u")]:
        clock.now = now
        _schedule(uid=uid, user_id=uid)
        await _drain_refresh_tasks()

    clock.now = 2 + ws_mod._USAGE_REFRESH_ATTEMPT_TTL_SECONDS
    _schedule(uid="new", user_id="new")
    await _drain_refresh_tasks()
    assert forward.await_count == 5
    assert dict(ws_mod._USAGE_REFRESH_LAST_ATTEMPT) == {
        ("edge", "g", "b"): 2,
        ("u", "g", "b"): 30,
        ("new", "g", "b"): clock.now,
    }


async def test_refresh_backoff_does_not_scan_unrelated_live_attempts(monkeypatch):
    class Attempts(OrderedDict):
        def items(self):
            for pair in super().items():
                visited.append(pair[0])
                yield pair

    visited = []
    attempts = Attempts()
    attempts[("old", "g", "b")] = 0
    attempts[("first", "g", "b")] = 3990
    attempts[("other", "g", "b")] = 3991
    attempts[("u", "g", "b")] = 3992
    monkeypatch.setattr(ws_mod, "_USAGE_REFRESH_LAST_ATTEMPT", attempts)
    monkeypatch.setattr(ws_mod, "time", SimpleNamespace(monotonic=lambda: 4000))

    _schedule()

    assert visited == [("old", "g", "b"), ("first", "g", "b")]
    assert ("old", "g", "b") not in attempts
    assert not ws_mod._USAGE_REFRESH_TASKS


def test_schedule_usage_cache_refresh_clears_inflight_when_create_task_fails(monkeypatch):
    def boom_create_task(*_args, **_kwargs):
        raise RuntimeError("no running event loop")

    monkeypatch.setattr(ws_mod.asyncio, "create_task", boom_create_task)

    _schedule()
    assert ("u", "g", "b") not in ws_mod._USAGE_REFRESH_INFLIGHT
    assert ws_mod._USAGE_REFRESH_TASKS == set()


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_clears_inflight_when_cancelled_before_start(
    monkeypatch,
):
    monkeypatch.setattr(ws_mod, "_USAGE_REFRESH_MIN_INTERVAL_SECONDS", 0.0)
    started = {"n": 0}

    async def fake_forward(_call):
        started["n"] += 1
        return True, {"used_bytes": 9}, None, None

    monkeypatch.setattr(ws_mod, "_forward_to_agent", fake_forward)
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", AsyncMock())

    _schedule()
    pending = list(ws_mod._USAGE_REFRESH_TASKS)
    assert pending
    assert ("u", "g", "b") in ws_mod._USAGE_REFRESH_INFLIGHT
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    assert started["n"] == 0
    assert ("u", "g", "b") not in ws_mod._USAGE_REFRESH_INFLIGHT

    _schedule()
    await _drain_refresh_tasks()
    assert started["n"] == 1
    assert ("u", "g", "b") not in ws_mod._USAGE_REFRESH_INFLIGHT


@pytest.mark.asyncio
async def test_schedule_usage_cache_refresh_forwards_usage_params_only(monkeypatch):
    captured: list[Any] = []

    async def fake_forward(call):
        captured.append(call)
        return True, {"used_bytes": 7}, None, None

    monkeypatch.setattr(ws_mod, "_forward_to_agent", fake_forward)
    monkeypatch.setattr(ws_mod, "upsert_usage_cache", AsyncMock())

    _schedule(
        params={
            "session_id": "s1",
            "force_refresh": True,
            "relative_path": ".",
            "user_id": "u",
        }
    )
    await _drain_refresh_tasks()

    assert len(captured) == 1
    assert captured[0].params == {"session_id": "s1"}
    assert captured[0].ws._web_routing == {
        "user_id": "u",
        "group_id": "g",
        "bot_id": "b",
    }
