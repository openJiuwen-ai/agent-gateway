# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression coverage for enterprise configuration cache lifetimes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from agent_gateway.enterprise.config.effective import loader

pytestmark = pytest.mark.unit


async def test_effective_config_uses_independent_fixed_ttls_and_reload(monkeypatch):
    now = 0.0
    monkeypatch.setattr(loader, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(loader, "is_enterprise", lambda: True)
    monkeypatch.setattr(loader, "_resource_row_cache", loader._TtlSingleFlightCache(600))
    monkeypatch.setattr(loader, "_agent_template_cache", loader._TtlSingleFlightCache(600))
    monkeypatch.setattr(loader, "_template_entity_cache", loader.TemplateEntityCache())
    rows = {
        "instance_agent_resource": [{"ref_template_id": "agent"}],
        "agent_template": [{"template_ref": {"default_model": ["m"]}}],
        "model_template": [{"template_id": "m", "model_id": "first"}],
    }
    records = AsyncMock(side_effect=lambda table, **kwargs: rows[table])
    monkeypatch.setattr(loader.db_queries, "list_records", records)
    request = SimpleNamespace(metadata={"routing": {"bot_id": "bot"}})

    async def model_id():
        config = await loader.load_effective_enterprise_config(
            request, {loader.TemplateRefSlot.DEFAULT_MODEL}
        )
        return config.models["default_model"][0]["model_id"]

    assert await model_id() == "first"
    rows["model_template"] = [{"template_id": "m", "model_id": "second"}]
    now = 600.0
    assert await model_id() == "first"
    assert records.await_count == 3
    now = 601.0
    assert await model_id() == "first"
    assert records.await_count == 5
    loader.invalidate_enterprise_config_caches()
    assert await model_id() == "second"
    assert records.await_count == 8


def test_sweep_reclaims_expired_entries_after_replacement(monkeypatch):
    now = 11.0
    monkeypatch.setattr(loader, "time", SimpleNamespace(monotonic=lambda: now))
    cache = loader._TtlSingleFlightCache(ttl_seconds=10)
    cache._store("updated", 1, 0.0, cache._generation)
    cache._store("expired", 1, 0.0, cache._generation)
    cache._store("boundary", 1, 1.0, cache._generation)
    cache._store("updated", 2, 2.0, cache._generation)

    cache._purge_expired()
    assert set(cache._entries) == {"updated", "boundary"}
    assert cache._fresh("updated") == 2
    now = 13.0
    cache._purge_expired()
    assert not cache._entries


async def test_template_hits_keep_original_expiry_and_request_order(monkeypatch):
    now = 0.0
    monkeypatch.setattr(loader, "time", SimpleNamespace(monotonic=lambda: now))
    cache = loader.TemplateEntityCache(ttl_seconds=10)
    first = {"template_id": "a", "version": 1}
    second = {"template_id": "b"}
    updated = {"template_id": "a", "version": 2}
    fetch = AsyncMock(side_effect=[[first], [second], [updated]])
    monkeypatch.setattr(loader.db_queries, "fetch_templates_by_slot", fetch)

    assert await cache.get_by_ids("default_model", ["a"]) == [first]
    now = 5.0
    assert await cache.get_by_ids("default_model", ["b", "a", "b"]) == [second, first]
    now = 10.0
    assert await cache.get_by_ids("video_model", ["a"]) == [first]
    now = 11.0
    assert await cache.get_by_ids("default_model", ["a", "b"]) == [updated, second]
    assert fetch.await_args_list == [
        call("default_model", ["a"]),
        call("default_model", ["b"]),
        call("default_model", ["a"]),
    ]


async def test_concurrent_template_batches_recheck_overlapping_ids(monkeypatch):
    cache = loader.TemplateEntityCache()
    calls = []

    async def fetch(slot, ids):
        calls.append((slot, ids))
        await asyncio.sleep(0)
        return [{"template_id": tid} for tid in ids]

    monkeypatch.setattr(loader.db_queries, "fetch_templates_by_slot", fetch)
    first, second = await asyncio.gather(
        cache.get_by_ids("default_model", ["a", "b"]),
        cache.get_by_ids("video_model", ["b", "c"]),
    )
    assert first == [{"template_id": "a"}, {"template_id": "b"}]
    assert second == [{"template_id": "b"}, {"template_id": "c"}]
    assert calls == [("default_model", ["a", "b"]), ("video_model", ["c"])]


@pytest.mark.parametrize("batch", [False, True], ids=["row", "templates"])
async def test_invalidation_during_fetch_cannot_overwrite_new_generation(monkeypatch, batch):
    started = asyncio.Event()
    release = asyncio.Event()
    old = {"template_id": "a", "version": 1}
    new = {"template_id": "a", "version": 2}

    async def load(*args):
        if not started.is_set():
            started.set()
            await release.wait()
            return [old] if batch else old
        return [new] if batch else new

    fetch = AsyncMock(side_effect=load)
    cache = loader.TemplateEntityCache() if batch else loader._TtlSingleFlightCache()
    monkeypatch.setattr(loader.db_queries, "fetch_templates_by_slot", fetch)

    async def read():
        if batch:
            return (await cache.get_by_ids("default_model", ["a"]))[0]
        return await cache.get_or_fetch("a", fetch)

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        pending = tasks.create_task(read())
        await started.wait()
        cache.invalidate()
        # 失效只清条目: 后来者排在同一把锁上, 等在飞读取结束后再取新值。
        queued = tasks.create_task(read())
        await asyncio.sleep(0)
        assert not queued.done()
        release.set()
        assert await pending == old
        assert await queued == new
        assert await read() == new
    assert fetch.await_count == 2
