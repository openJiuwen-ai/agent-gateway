# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""purge 删除 cluster_identity 时同步清掉本进程缓存。"""

import pytest

from agent_gateway.config.cluster_identity import (
    peek_cluster_identity,
    remember_cluster_identity,
)
from agent_gateway.enterprise.config.manager_config.core.application_config import (
    cluster_identity as cluster_identity_mod,
)
from agent_gateway.enterprise.config.manager_config.core.instance.instance_data_lifecycle import (
    INSTANCE_PURGE_TABLES,
    _ENTERPRISE_PURGE_TABLES,
    _purge_cluster_identity,
    _purge_content_masking,
    _purge_team_policy_tables,
)


class _Repo:
    def __init__(self, deleted: bool) -> None:
        self.deleted = deleted

    async def delete(self) -> bool:
        return self.deleted


@pytest.mark.asyncio
async def test_purge_cluster_identity_clears_process_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cluster_identity_mod,
        "require_enterprise_repository",
        lambda _table: _Repo(True),
    )
    remember_cluster_identity(
        cluster_id="id-1",
        cluster_name="gateway",
        namespace="ns-a",
    )

    try:
        count = await _purge_cluster_identity()
        identity = peek_cluster_identity()
        assert count == 1
        assert identity.cluster_id == ""
        assert identity.cluster_name == ""
        assert identity.namespace == ""
        assert identity.loaded is True
    finally:
        remember_cluster_identity(cluster_id="", cluster_name="", namespace="")


@pytest.mark.asyncio
async def test_purge_cluster_identity_clears_cache_when_row_already_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cluster_identity_mod,
        "require_enterprise_repository",
        lambda _table: _Repo(False),
    )
    remember_cluster_identity(
        cluster_id="id-1",
        cluster_name="gateway",
        namespace="ns-a",
    )

    try:
        count = await _purge_cluster_identity()
        assert count == 0
        assert peek_cluster_identity().cluster_id == ""
    finally:
        remember_cluster_identity(cluster_id="", cluster_name="", namespace="")


def test_instance_purge_tables_include_content_masking() -> None:
    assert "content_masking_config" in INSTANCE_PURGE_TABLES
    assert "channel_config" in INSTANCE_PURGE_TABLES
    assert "task_memory_config" in INSTANCE_PURGE_TABLES
    assert "cron_job" in INSTANCE_PURGE_TABLES
    assert "a4p_cron_intent_token" in INSTANCE_PURGE_TABLES
    assert "manager_sign_pubkey" in INSTANCE_PURGE_TABLES
    assert "channel_config" in _ENTERPRISE_PURGE_TABLES
    assert "task_memory_config" in _ENTERPRISE_PURGE_TABLES
    assert "cron_job" in _ENTERPRISE_PURGE_TABLES
    assert "a4p_cron_intent_token" in _ENTERPRISE_PURGE_TABLES
    assert "manager_sign_pubkey" in _ENTERPRISE_PURGE_TABLES
    assert "logging_config" in _ENTERPRISE_PURGE_TABLES
    assert "memory_config" in _ENTERPRISE_PURGE_TABLES


@pytest.mark.asyncio
async def test_purge_content_masking_deletes_pushed_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    deleted = {"called": False}

    async def _delete_all(table_name: str) -> int:
        assert table_name == "content_masking_config"
        return 1

    class _MaskService:
        async def delete(self) -> None:
            deleted["called"] = True

    monkeypatch.setattr(
        "agent_gateway.enterprise.config.manager_config.core.instance.instance_data_lifecycle._delete_all_table_rows",
        _delete_all,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.manager_config.core.application_config.content_masking_config.ContentMaskingConfigService",
        _MaskService,
    )

    count = await _purge_content_masking()
    assert count == 1
    assert deleted["called"] is True


@pytest.mark.asyncio
async def test_purge_team_policy_tables_skips_without_shared_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_gateway.enterprise.db.team_store_actor.use_shared_team_store",
        lambda: False,
    )
    assert await _purge_team_policy_tables() == {}


@pytest.mark.asyncio
async def test_purge_team_policy_tables_deletes_shared_store_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted: list[str] = []

    class _Actor:
        handler = object()

        def call(self, fn):
            return fn()

    async def _run_team_store(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(
        "agent_gateway.enterprise.db.team_store_actor.use_shared_team_store",
        lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.db.team_store_actor.get_team_store_actor",
        lambda: _Actor(),
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.db.team_store_actor.run_team_store",
        _run_team_store,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.db.team_store_actor.list_record_dicts",
        lambda _handler, table: [{"policy_id": f"{table}-1"}],
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.config.manager_config.core.quota.policy_tx.run_policy_statement",
        lambda _actor, statement, _params: deleted.append(str(statement)),
    )

    counts = await _purge_team_policy_tables()
    assert counts == {"team_quota_policy": 1, "team_swarmflow_policy": 1}
    assert deleted == [
        "DELETE FROM team_quota_policy",
        "DELETE FROM team_swarmflow_policy",
    ]
