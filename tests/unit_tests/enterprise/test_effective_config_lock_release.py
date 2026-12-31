# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-key single-flight locks end with their last user, never earlier."""

import asyncio
from types import SimpleNamespace

import pytest

from agent_gateway.enterprise.config.effective import loader
from agent_gateway.enterprise.config.effective.loader import (
    TemplateEntityCache,
    _TtlSingleFlightCache,
)
from agent_gateway.enterprise.config.effective.schemas import TemplateRefSlot

pytestmark = pytest.mark.unit


async def test_invalidate_key_releases_the_key_lock():
    cache = _TtlSingleFlightCache(ttl_seconds=600.0)
    await cache.get_or_fetch("row-1", lambda: asyncio.sleep(0, result="value"))

    assert cache._locks == {}

    cache.invalidate_key("row-1")
    assert "row-1" not in cache._entries
    assert "row-1" not in cache._locks


async def test_purge_expired_releases_locks_without_entries(monkeypatch):
    now = 0.0
    monkeypatch.setattr(loader, "time", SimpleNamespace(monotonic=lambda: now))
    cache = _TtlSingleFlightCache(ttl_seconds=0.0)
    await cache.get_or_fetch("row-1", lambda: asyncio.sleep(0, result="value"))

    # A zero TTL still includes the write instant; the lock already has no users.
    cache._purge_expired()
    assert "row-1" in cache._entries
    assert cache._locks == {}

    now = 1.0
    cache._purge_expired()

    assert cache._entries == {}
    assert cache._locks == {}


async def test_invalidate_key_does_not_bypass_in_flight_fetch():
    cache = _TtlSingleFlightCache(ttl_seconds=600.0)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fetcher():
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return "value"

    first = asyncio.create_task(cache.get_or_fetch("row-1", fetcher))
    await entered.wait()
    # 条目已发出但调用方还没拿到锁时失效，不能把锁从表里摘掉让后来者绕过单飞。
    cache.invalidate_key("row-1")
    second = asyncio.create_task(cache.get_or_fetch("row-1", fetcher))
    await asyncio.sleep(0)
    assert calls == 1
    assert not second.done()

    release.set()
    assert await first == "value"
    assert await second == "value"
    assert calls == 1
    assert cache._locks == {}


async def test_template_cache_invalidate_does_not_bypass_in_flight_fetch(
    monkeypatch,
):
    cache = TemplateEntityCache(ttl_seconds=600.0)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0
    active = 0
    max_active = 0

    async def fetcher(slot, template_ids):
        nonlocal active, calls, max_active
        calls += 1
        active += 1
        max_active = max(max_active, active)
        entered.set()
        try:
            await release.wait()
        finally:
            active -= 1
        return [{"template_id": "template-1"}]

    monkeypatch.setattr(loader.db_queries, "fetch_templates_by_slot", fetcher)

    first = asyncio.create_task(
        cache.get_by_ids(TemplateRefSlot.PERMISSIONS, ["template-1"])
    )
    await entered.wait()
    cache.invalidate()
    second = asyncio.create_task(
        cache.get_by_ids(TemplateRefSlot.PERMISSIONS, ["template-1"])
    )
    await asyncio.sleep(0)

    assert max_active == 1
    assert not second.done()

    release.set()
    assert await first == [{"template_id": "template-1"}]
    assert await second == [{"template_id": "template-1"}]
    assert calls == 2
    assert cache._locks == {}
