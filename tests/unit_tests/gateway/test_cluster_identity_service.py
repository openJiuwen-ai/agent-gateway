# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""cluster_identity 写入、轮询应用、启动冷加载的核心路径。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import agent_gateway.config.cluster_identity as cache_mod
from agent_gateway.config.cluster_identity import (
    peek_cluster_identity,
    reload_cluster_identity_from_db,
    remember_cluster_identity,
)
from agent_gateway.config_poll.appliers import (
    TableApplyContext,
    apply_cluster_identity_table,
)
from agent_gateway.enterprise.config.manager_config.core.application_config import (
    cluster_identity as cluster_identity_mod,
)
from agent_gateway.enterprise.config.manager_config.core.application_config.cluster_identity import (
    ClusterIdentityService,
)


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
    cache_mod._cached_at = None
    yield
    remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
    cache_mod._current = cache_mod.ClusterIdentity()
    cache_mod._cached_at = None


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


@pytest.mark.asyncio
async def test_reload_keeps_previous_when_db_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remember_cluster_identity(
        cluster_id="id-1",
        cluster_name="gateway",
        namespace="mz",
        data={"ok": True},
    )
    previous = peek_cluster_identity()

    def _boom(_table: str):
        raise RuntimeError("db down")

    monkeypatch.setattr(
        "agent_gateway.enterprise.config.manager_config.infrastructure"
        ".repository_access.require_enterprise_repository",
        _boom,
    )

    loaded = await reload_cluster_identity_from_db()
    assert loaded == previous
    assert peek_cluster_identity() == previous
    assert cache_mod._cache_fresh(cache_mod._CACHE_TTL_SECONDS) is True


@pytest.mark.parametrize("retry_after", [0, 30])
async def test_cold_failure_throttles_reads_until_retry(monkeypatch, retry_after):
    now = 0.0
    monkeypatch.setattr(cache_mod, "time", SimpleNamespace(monotonic=lambda: now))
    repo = SimpleNamespace(get=AsyncMock(side_effect=[
        RuntimeError("unavailable"),
        {"cluster_id": "recovered"},
    ]))
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.manager_config.infrastructure"
        ".repository_access.require_enterprise_repository",
        lambda _table: repo,
    )

    assert not (await cache_mod.current_cluster_identity()).loaded
    now = 1.0
    assert not (await cache_mod.current_cluster_identity()).loaded
    assert repo.get.await_count == 1

    now = float(retry_after) if retry_after else now
    recovered = await cache_mod.current_cluster_identity(max_age=retry_after)
    assert recovered.loaded and recovered.cluster_id == "recovered"
    assert await cache_mod.current_cluster_identity() == recovered
    assert repo.get.await_count == 2
