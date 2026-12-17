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
    _purge_enterprise_table,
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
        count = await _purge_enterprise_table("cluster_identity")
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
        count = await _purge_enterprise_table("cluster_identity")
        assert count == 0
        assert peek_cluster_identity().cluster_id == ""
    finally:
        remember_cluster_identity(cluster_id="", cluster_name="", namespace="")
