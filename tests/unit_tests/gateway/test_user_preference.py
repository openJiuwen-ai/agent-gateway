# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Gateway user_preference 懒缓存与 Service 行为。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agent_gateway.config.user_preference.cache import UserPreferenceCache
from agent_gateway.config.user_preference.constants import DEFAULT_USER_ID
from agent_gateway.config.user_preference.service import UserPreferenceService
from agent_gateway.storage.errors import DuplicateRecordError


class _FakeStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.reads: list[str] = []

    async def ensure_ready(self) -> None:
        return None

    async def get(self, name: str, key: dict[str, Any]) -> dict[str, Any] | None:
        assert name == "user_preference"
        uid = key["user_id"]
        self.reads.append(uid)
        return self.rows.get(uid)

    async def create(self, name: str, record: dict[str, Any]) -> dict[str, Any]:
        assert name == "user_preference"
        uid = str(record["user_id"])
        if uid in self.rows:
            raise DuplicateRecordError(uid)
        self.rows[uid] = dict(record)
        return dict(record)

    async def update(
        self, name: str, key: dict[str, Any], updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        uid = str(key.get("user_id") or "")
        current = self.rows.get(uid)
        if current is None:
            return None
        current.update(updates)
        return dict(current)


@pytest.mark.asyncio
async def test_resolve_order_user_default_yaml(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache(ttl_seconds=60)
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    monkeypatch.setattr(
        svc,
        "_yaml_fallback_language",
        lambda: "en",
    )

    # 无用户行、无默认行 → yaml；并固化为用户行
    assert await svc.get_language("u1") == "en"
    assert store.rows["u1"]["preferred_language"] == "en"

    # 之后改集群默认，已固化用户不再跟随
    store.rows[DEFAULT_USER_ID] = {
        "user_id": DEFAULT_USER_ID,
        "preferred_language": "zh",
        "revision": 1,
    }
    cache.clear()
    assert await svc.get_language("u1") == "en"

    # 显式用户行仍优先
    store.rows["u1"] = {"user_id": "u1", "preferred_language": "zh", "revision": 2}
    cache.clear()
    assert await svc.get_language("u1") == "zh"


@pytest.mark.asyncio
async def test_get_language_materializes_from_cluster_default(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache(ttl_seconds=60)
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    store.rows[DEFAULT_USER_ID] = {
        "user_id": DEFAULT_USER_ID,
        "preferred_language": "zh",
        "revision": 1,
    }

    assert await svc.get_language("alice") == "zh"
    assert store.rows["alice"]["preferred_language"] == "zh"
    assert store.rows["alice"]["revision"] == 1
    assert store.rows["alice"]["extras"] is None
    assert store.rows["alice"]["created_at"] == store.rows["alice"]["updated_at"]
    assert await svc.get_language("alice") == "zh"
    assert store.reads == ["alice", DEFAULT_USER_ID]

    store.rows[DEFAULT_USER_ID]["preferred_language"] = "en"
    cache.clear()
    assert await svc.get_language("alice") == "zh"


@pytest.mark.asyncio
async def test_get_language_empty_user_id_does_not_write(monkeypatch):
    store = _FakeStore()
    svc = UserPreferenceService(cache=UserPreferenceCache())
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    monkeypatch.setattr(svc, "_yaml_fallback_language", lambda: "en")

    assert await svc.get_language(None) == "en"
    assert await svc.get_language("") == "en"
    assert await svc.get_language(DEFAULT_USER_ID) == "en"
    assert store.rows == {}


@pytest.mark.asyncio
async def test_get_language_materialize_failure_still_returns(monkeypatch):
    store = _FakeStore()
    svc = UserPreferenceService(cache=UserPreferenceCache())
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    monkeypatch.setattr(svc, "_yaml_fallback_language", lambda: "en")

    with monkeypatch.context() as patch:
        patch.setattr(store, "create", AsyncMock(side_effect=RuntimeError("db down")))
        assert await svc.get_language("bob") == "en"
        assert "bob" not in store.rows
    assert await svc.get_language("bob") == "en"
    assert store.rows["bob"]["preferred_language"] == "en"


@pytest.mark.asyncio
async def test_materialize_race_keeps_explicit_language_for_next_lookup(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache()
    cache.put(DEFAULT_USER_ID, "en")
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr("agent_gateway.config.user_preference.service.get_persistent_store", lambda: store)
    create = store.create

    async def concurrent_create(name, record):
        await create(name, {**record, "preferred_language": "zh", "extras": {"theme": "dark"}})
        return await create(name, record)

    monkeypatch.setattr(store, "create", concurrent_create)
    assert await svc.get_language("alice") == "en"
    assert store.rows["alice"]["preferred_language"] == "zh"
    assert store.rows["alice"]["extras"] == {"theme": "dark"}
    assert cache.get("alice") == "zh"
    assert await svc.get_language("alice") == "zh"
    assert store.reads == ["alice", "alice"]


def test_late_cache_fill_does_not_extend_usage_ttl(monkeypatch):
    now = 10.0
    monkeypatch.setattr("agent_gateway.config.user_preference.cache.time", SimpleNamespace(monotonic=lambda: now))
    cache = UserPreferenceCache(ttl_seconds=60)
    cache.put("alice", "en")
    now = 20.0
    cache.fill_miss(" alice ", "zh")
    assert cache.get("alice", touch=False) == "en"
    now = 71.0
    assert cache.get("alice") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("uid", "operation"),
    [("alice", "get"), (DEFAULT_USER_ID, "get"), ("alice", "create")],
)
async def test_late_cache_fill_preserves_explicit_save(monkeypatch, uid, operation):
    store = _FakeStore()
    cache = UserPreferenceCache()
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr("agent_gateway.config.user_preference.service.get_persistent_store", lambda: store)
    if operation == "create":
        cache.put(DEFAULT_USER_ID, "zh")
    else:
        store.rows[uid] = {"user_id": uid, "preferred_language": "zh", "revision": 1}

    original = getattr(store, operation)
    ready = asyncio.Event()
    release = asyncio.Event()

    async def delay_first_result(name, data):
        result = dict(await original(name, data))
        if not ready.is_set():
            ready.set()
            await release.wait()
        return result

    monkeypatch.setattr(store, operation, delay_first_result)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        first = group.create_task(svc.get_language(uid))
        await ready.wait()
        if uid == DEFAULT_USER_ID:
            await svc.upsert_default_language("en")
        else:
            await svc.upsert_user_language(uid, "en")
        release.set()

    assert first.result() == "zh"
    assert store.rows[uid]["preferred_language"] == "en"
    assert await svc.get_language(uid) == "en"
    assert store.reads == [uid, uid]


@pytest.mark.asyncio
@pytest.mark.parametrize("read_error", [True, False])
async def test_unreadable_or_invalid_preference_does_not_trigger_create(monkeypatch, read_error):
    store = _FakeStore()
    cache = UserPreferenceCache()
    cache.put(DEFAULT_USER_ID, "zh")
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr("agent_gateway.config.user_preference.service.get_persistent_store", lambda: store)
    if read_error:
        monkeypatch.setattr(store, "get", AsyncMock(side_effect=RuntimeError("read failed")))
    else:
        store.rows["bob"] = {"user_id": "bob", "preferred_language": "invalid"}
    create = AsyncMock(wraps=store.create)
    monkeypatch.setattr(store, "create", create)

    assert await svc.get_language("bob") == "zh"
    create.assert_not_awaited()
    assert cache.get("bob") is None
    if not read_error:
        assert store.reads == ["bob"]


@pytest.mark.asyncio
async def test_upsert_user_rejects_default(monkeypatch):
    store = _FakeStore()
    svc = UserPreferenceService(cache=UserPreferenceCache())
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    with pytest.raises(ValueError, match="__default__"):
        await svc.upsert_user_language(DEFAULT_USER_ID, "zh")


@pytest.mark.asyncio
async def test_upsert_user_and_default(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache(ttl_seconds=60)
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )

    assert await svc.upsert_user_language("alice", "zh") == "zh"
    assert store.rows["alice"]["preferred_language"] == "zh"
    assert store.rows["alice"].get("created_at") is not None
    assert store.rows["alice"].get("updated_at") is not None
    assert store.rows["alice"].get("extras") is None
    assert cache.get("alice") == "zh"

    assert await svc.upsert_default_language("en") == "en"
    assert store.rows[DEFAULT_USER_ID]["preferred_language"] == "en"
    assert cache.get(DEFAULT_USER_ID) == "en"


@pytest.mark.asyncio
async def test_upsert_recreates_deleted_preference_with_initial_revision(monkeypatch):
    store = _FakeStore()
    svc = UserPreferenceService(cache=UserPreferenceCache())
    monkeypatch.setattr("agent_gateway.config.user_preference.service.get_persistent_store", lambda: store)
    await svc.upsert_default_language("en", extras={"theme": "light"})
    await svc.upsert_default_language("zh")
    assert store.rows[DEFAULT_USER_ID]["extras"] == {"theme": "light"}
    assert store.rows[DEFAULT_USER_ID]["revision"] == 2

    async def delete_before_update(name, key, updates):
        del store.rows[key["user_id"]]
        return None

    monkeypatch.setattr(store, "update", delete_before_update)
    await svc.upsert_default_language("en", extras={"theme": "dark"})
    recreated = store.rows[DEFAULT_USER_ID]
    assert recreated["preferred_language"] == "en"
    assert recreated["extras"] == {"theme": "dark"}
    assert recreated["revision"] == 1
    assert recreated["created_at"] == recreated["updated_at"]


@pytest.mark.asyncio
async def test_poll_refresh_updates_language_without_touch(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache(ttl_seconds=60)
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )

    now = 10.0
    monkeypatch.setattr("agent_gateway.config.user_preference.cache.time", SimpleNamespace(monotonic=lambda: now))
    await svc.upsert_user_language("bob", "zh")
    store.rows["bob"]["preferred_language"] = "en"
    original_get = store.get

    async def read_with_concurrent_touch(name, key):
        nonlocal now
        now = 20.0
        assert cache.get("bob") == "zh"
        now = 30.0
        return await original_get(name, key)

    monkeypatch.setattr(store, "get", read_with_concurrent_touch)
    await svc.poll_refresh_cached()
    assert cache.get("bob", touch=False) == "en"
    assert cache._entries["bob"].last_used_at == 20.0


@pytest.mark.asyncio
async def test_poll_evicts_expired_before_refresh(monkeypatch):
    store = _FakeStore()
    cache = UserPreferenceCache(ttl_seconds=60)
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr(
        "agent_gateway.config.user_preference.service.get_persistent_store",
        lambda: store,
    )
    await svc.upsert_user_language("cold", "zh")
    # 直接把使用时间回拨到过期点，避免 sleep 与 TTL 下限（cache.py: max(1.0, ...)）冲突
    cache._entries["cold"].last_used_at -= 61.0
    store.rows["cold"]["preferred_language"] = "en"
    await svc.poll_refresh_cached()
    assert "cold" not in cache.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("old_row", "action", "expected"),
    [("zh", "save", "en"), (None, "save", "en"), ("zh", "evict", None)],
)
async def test_poll_discards_result_if_cache_entry_changed(monkeypatch, old_row, action, expected):
    store = _FakeStore()
    cache = UserPreferenceCache()
    svc = UserPreferenceService(cache=cache)
    monkeypatch.setattr("agent_gateway.config.user_preference.service.get_persistent_store", lambda: store)
    cache.put("alice", "zh")
    if old_row is not None:
        store.rows["alice"] = {"user_id": "alice", "preferred_language": old_row}

    read = asyncio.Event()
    release = asyncio.Event()
    original_get = store.get

    async def delayed_get(name, key):
        row = await original_get(name, key)
        result = dict(row) if row is not None else None
        if not read.is_set():
            read.set()
            await release.wait()
        return result

    monkeypatch.setattr(store, "get", delayed_get)
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(svc.poll_refresh_cached())
        await read.wait()
        if action == "save":
            await svc.upsert_user_language("alice", "en")
        else:
            cache.delete("alice")
        release.set()

    assert cache.get("alice", touch=False) == expected
