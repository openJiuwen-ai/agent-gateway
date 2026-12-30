# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""cluster_identity 写入、轮询应用、启动冷加载的核心路径。"""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import agent_gateway.config.cluster_identity as cache_mod
from agent_gateway.config.cluster_identity import (
    current_cluster_identity,
    peek_cluster_identity,
    reload_cluster_identity_from_db,
    remember_cluster_identity,
)
from agent_gateway.config.enterprise import (
    EnterpriseRecordRepository,
    get_enterprise_record_repository,
    set_enterprise_record_repository,
)
from agent_gateway.config_poll.appliers import (
    TableApplyContext,
    apply_cluster_identity_table,
)
from agent_gateway.config_poll.syncer import ConfigPollSyncer
from agent_gateway.enterprise.config.manager_config.core.application_config import (
    cluster_identity as cluster_identity_mod,
)
from agent_gateway.enterprise.config.manager_config.core.application_config.cluster_identity import (
    ClusterIdentityService,
)
from agent_gateway.enterprise.user_plane_auth.grants import GrantsUnavailable, ManagerDbGrantSource
from agent_gateway.enterprise.user_plane_auth.settings import UserPlaneSettings
from agent_gateway.storage import PersistentStore


class _IdentityRepo:
    """内存一行，模拟 create / get / update 与 revision 自增。"""

    def __init__(self) -> None:
        self.row: dict[str, Any] | None = None
        self.next_id = 1

    async def get(self) -> dict[str, Any] | None:
        return None if self.row is None else dict(self.row)

    async def create(self, fields: dict[str, Any]) -> dict[str, Any]:
        row = {
            "id": self.next_id,
            "cluster_name": "",
            "namespace": "default",
            "revision": 1,
            "data": None,
            **fields,
        }
        self.next_id += 1
        self.row = dict(row)
        return dict(row)

    async def update(
        self,
        _filters: dict[str, Any],
        fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        if self.row is None:
            return None
        expected = fields.get("revision")
        if expected is not None and int(self.row.get("revision") or 0) != int(expected):
            return None
        updated = dict(self.row)
        for key, value in fields.items():
            if key == "revision":
                continue
            updated[key] = value
        updated["revision"] = int(self.row.get("revision") or 0) + 1
        self.row = updated
        return dict(updated)


@pytest.fixture(autouse=True)
def _reset_process_cache():
    remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
    cache_mod._current = cache_mod.ClusterIdentity()
    cache_mod._cached_at = 0.0
    yield
    remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
    cache_mod._current = cache_mod.ClusterIdentity()
    cache_mod._cached_at = 0.0


@pytest.mark.asyncio
async def test_put_creates_then_updates_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _IdentityRepo()
    monkeypatch.setattr(
        cluster_identity_mod,
        "require_enterprise_repository",
        lambda _table: repo,
    )
    service = ClusterIdentityService()

    created = await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
        }
    )
    assert created["cluster_id"] == "id-1"
    assert created["cluster_name"] == "gateway"
    assert created["namespace"] == "mz"
    assert created["revision"] == 1
    assert peek_cluster_identity().cluster_name == "gateway"

    updated = await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway-2",
            "namespace": "ns-b",
        }
    )
    assert updated["cluster_name"] == "gateway-2"
    assert updated["namespace"] == "ns-b"
    assert updated["revision"] == 2
    assert peek_cluster_identity().cluster_name == "gateway-2"
    assert peek_cluster_identity().namespace == "ns-b"


@pytest.mark.asyncio
async def test_data_absent_keeps_value_explicit_null_clears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _IdentityRepo()
    monkeypatch.setattr(
        cluster_identity_mod,
        "require_enterprise_repository",
        lambda _table: repo,
    )
    service = ClusterIdentityService()

    await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
            "data": {"region": "cn"},
        }
    )
    assert peek_cluster_identity().data == {"region": "cn"}

    kept = await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
        }
    )
    assert kept["data"] == {"region": "cn"}
    assert peek_cluster_identity().data == {"region": "cn"}
    assert kept["revision"] == 2

    cleared = await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
            "data": None,
        }
    )
    assert cleared["data"] is None
    assert peek_cluster_identity().data is None
    assert cleared["revision"] == 3


@pytest.mark.asyncio
async def test_partial_update_does_not_clear_omitted_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _IdentityRepo()
    monkeypatch.setattr(
        cluster_identity_mod,
        "require_enterprise_repository",
        lambda _table: repo,
    )
    service = ClusterIdentityService()
    await service.upsert(
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
        }
    )

    updated = await service.upsert({"cluster_id": "id-1", "cluster_name": "only-name"})
    assert updated["cluster_name"] == "only-name"
    assert updated["namespace"] == "mz"
    assert peek_cluster_identity().namespace == "mz"


@pytest.mark.asyncio
async def test_config_poll_applies_row_into_process_cache() -> None:
    await apply_cluster_identity_table(
        TableApplyContext(
            rows=[
                {
                    "cluster_id": "id-2",
                    "cluster_name": "replica",
                    "namespace": "mz",
                    "revision": 3,
                    "data": {"k": 1},
                }
            ]
        )
    )
    identity = peek_cluster_identity()
    assert identity.loaded is True
    assert identity.cluster_id == "id-2"
    assert identity.cluster_name == "replica"
    assert identity.namespace == "mz"
    assert identity.data == {"k": 1}


@pytest.fixture
def identity_store():
    previous = get_enterprise_record_repository("cluster_identity")
    store = AsyncMock(spec=PersistentStore)
    repo = EnterpriseRecordRepository(store, "cluster_identity")
    set_enterprise_record_repository("cluster_identity", repo)
    try:
        yield store
    finally:
        set_enterprise_record_repository("cluster_identity", previous)


@pytest.mark.asyncio
async def test_current_identity_reads_once_until_expiry_then_clears_on_empty_row(identity_store):
    identity_store.get.side_effect = [
        {"cluster_id": " id-1 ", "cluster_name": " gateway ", "namespace": " mz ", "data": {"ok": True}},
        None,
    ]

    loaded = await current_cluster_identity()
    assert loaded == cache_mod.ClusterIdentity("id-1", "gateway", "mz", {"ok": True}, loaded=True)
    assert await current_cluster_identity() is loaded
    identity_store.get.assert_awaited_once_with("cluster_identity", {})

    assert await current_cluster_identity(max_age=0) == cache_mod.ClusterIdentity(loaded=True)
    assert peek_cluster_identity().cluster_id == ""
    assert identity_store.get.await_count == 2


@pytest.mark.asyncio
async def test_grant_lookup_does_not_restore_identity_deleted_during_read(identity_store):
    async def read_before_delete(table, filters):
        await ClusterIdentityService().delete()
        return {"cluster_id": "old"}

    identity_store.get.side_effect = read_before_delete
    handler = SimpleNamespace(engine=None, connect=AsyncMock())
    source = ManagerDbGrantSource(UserPlaneSettings(), handler=handler)

    with pytest.raises(GrantsUnavailable, match="instance identity is not loaded"):
        await source.active_grants("user", [])

    handler.connect.assert_not_awaited()
    identity_store.delete.assert_awaited_once_with("cluster_identity", {})
    assert peek_cluster_identity() == cache_mod.ClusterIdentity(loaded=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True], ids=["empty", "failed"])
async def test_late_read_cannot_clear_or_extend_newer_identity(identity_store, monkeypatch, failed):
    now = 100.0
    monkeypatch.setattr(cache_mod, "time", SimpleNamespace(monotonic=lambda: now))

    async def read_across_poll(table, filters):
        nonlocal now
        await apply_cluster_identity_table(TableApplyContext(rows=[{"cluster_id": "new"}]))
        now += 60
        if failed:
            raise OSError("old read failed")
        return None

    identity_store.get.side_effect = read_across_poll
    assert (await current_cluster_identity()).cluster_id == "new"
    identity_store.get.side_effect = None
    identity_store.get.return_value = {"cluster_id": "next"}
    assert (await current_cluster_identity()).cluster_id == "next"


@pytest.fixture
def poll_identity(identity_store, monkeypatch):
    monkeypatch.setattr("agent_gateway.config_poll.syncer.POLL_TABLES", ("cluster_identity",))
    monkeypatch.setattr("agent_gateway.storage.access.get_persistent_store", lambda: identity_store)
    monkeypatch.setattr("agent_gateway.config.user_preference.get_user_preference_service", AsyncMock)
    return ConfigPollSyncer().run_once


@pytest.mark.asyncio
async def test_poll_discards_late_row_and_retries_same_stamp(identity_store, poll_identity):
    rows = [{"id": 5, "revision": 1, "cluster_id": "old"}]

    async def read_before_delete(table):
        await ClusterIdentityService().delete()
        return rows

    identity_store.list.side_effect = read_before_delete
    await poll_identity()
    assert peek_cluster_identity() == cache_mod.ClusterIdentity(loaded=True)
    identity_store.delete.assert_awaited_once()

    identity_store.list.side_effect = None
    identity_store.list.return_value = rows
    await poll_identity()
    restored = peek_cluster_identity()
    assert restored.cluster_id == "old"
    await poll_identity()
    assert peek_cluster_identity() is restored


@pytest.mark.asyncio
async def test_empty_poll_reconciles_cold_load_and_later_local_publication(identity_store, poll_identity):
    identity_store.get.return_value = {"cluster_id": "cold"}
    cold = await reload_cluster_identity_from_db()
    identity_store.list.side_effect = [OSError("unavailable"), [], [], []]

    await poll_identity()
    assert peek_cluster_identity() is cold
    await poll_identity()
    cleared = peek_cluster_identity()
    assert cleared == cache_mod.ClusterIdentity(loaded=True)
    await poll_identity()
    assert peek_cluster_identity() is cleared

    remember_cluster_identity(cluster_id="local", cluster_name="", namespace="")
    await poll_identity()
    assert peek_cluster_identity() == cleared


@pytest.mark.asyncio
@pytest.mark.parametrize("unwired", [False, True], ids=["db-error", "unwired"])
async def test_reload_keeps_previous_when_db_unreachable(identity_store, unwired, monkeypatch):
    previous = remember_cluster_identity(
        cluster_id="id-1",
        cluster_name="gateway",
        namespace="mz",
        data={"ok": True},
    )
    monkeypatch.setattr(cache_mod, "_cached_at", cache_mod._cached_at - 60)
    if unwired:
        set_enterprise_record_repository("cluster_identity", None)
    identity_store.get.side_effect = OSError("db down")

    assert await current_cluster_identity() is previous
    assert peek_cluster_identity() is previous
    assert cache_mod._cache_fresh(cache_mod._CACHE_TTL_SECONDS)
    assert await current_cluster_identity() is previous
    assert identity_store.get.await_count == (0 if unwired else 1)


@pytest.mark.asyncio
async def test_unwired_cold_load_does_not_cache_a_successful_empty_read(identity_store):
    repo = get_enterprise_record_repository("cluster_identity")
    set_enterprise_record_repository("cluster_identity", None)
    assert not (await reload_cluster_identity_from_db()).loaded

    set_enterprise_record_repository("cluster_identity", repo)
    identity_store.get.return_value = {"cluster_id": "id-2"}
    assert (await current_cluster_identity()).cluster_id == "id-2"


def test_identity_read_does_not_load_manager_config_routes() -> None:
    script = """
import asyncio
import sys
from unittest.mock import AsyncMock
from agent_gateway.config.cluster_identity import current_cluster_identity
from agent_gateway.config.enterprise import set_enterprise_record_repository

repo = AsyncMock()
repo.get.return_value = {"cluster_id": "id-1"}
set_enterprise_record_repository("cluster_identity", repo)
assert asyncio.run(current_cluster_identity()).cluster_id == "id-1"
assert "agent_gateway.enterprise.config.manager_config" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
