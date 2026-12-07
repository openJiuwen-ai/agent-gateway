# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""cluster_identity 同步只保留模型声明字段。"""

import pytest

from agent_gateway.enterprise.config.manager_config.routers.deps import build_sync_context
from agent_gateway.enterprise.config.manager_config.schemas.application_config_schemas import (
    ClusterIdentityUpsertRequest,
    LoggingConfigUpsertRequest,
)


@pytest.mark.asyncio
async def test_cluster_identity_keeps_cluster_id():
    body = ClusterIdentityUpsertRequest.model_validate(
        {
            "cluster_id": "cluster-mz",
            "cluster_name": "mz",
            "namespace": "default",
        }
    )
    sync = await build_sync_context(body, "PUT")
    assert sync.business["cluster_id"] == "cluster-mz"
    assert sync.business["cluster_name"] == "mz"
    assert "data" not in sync.business


@pytest.mark.asyncio
async def test_logging_sync_keeps_declared_fields_only():
    logging_body = LoggingConfigUpsertRequest.model_validate({"level": "INFO"})
    logging_sync = await build_sync_context(logging_body, "PUT")
    assert logging_sync.business["level"] == "INFO"
