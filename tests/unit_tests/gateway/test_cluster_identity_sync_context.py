# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""cluster_identity 落库 cluster_id，其他同步继续丢掉历史信封字段 jiuwenclaw_id。"""

import pytest
from pydantic import BaseModel, ConfigDict

from agent_gateway.enterprise.config.manager_config.routers.deps import build_sync_context
from agent_gateway.enterprise.config.manager_config.schemas.application_config_schemas import (
    ClusterIdentityUpsertRequest,
    LoggingConfigUpsertRequest,
)


class _LegacyEnvelopeBody(BaseModel):
    """模拟其他配置：模型未声明 jiuwenclaw_id，请求里仍可能带上。"""

    model_config = ConfigDict(extra="allow")

    level: str


@pytest.mark.asyncio
async def test_cluster_identity_keeps_cluster_id():
    body = ClusterIdentityUpsertRequest.model_validate(
        {
            "cluster_id": "cluster-mz",
            "cluster_name": "mz",
            "namespace": "default",
            "jiuwenclaw_id": "legacy",
        }
    )
    sync = await build_sync_context(body, "PUT")
    assert sync.business["cluster_id"] == "cluster-mz"
    assert sync.business["cluster_name"] == "mz"
    assert "jiuwenclaw_id" not in sync.business
    assert "data" not in sync.business


@pytest.mark.asyncio
async def test_other_sync_still_drops_legacy_jiuwenclaw_id():
    body = _LegacyEnvelopeBody.model_validate(
        {"level": "INFO", "jiuwenclaw_id": "cluster-mz"}
    )
    sync = await build_sync_context(body, "PUT")
    assert "jiuwenclaw_id" not in sync.business
    assert sync.business["level"] == "INFO"

    logging_body = LoggingConfigUpsertRequest.model_validate(
        {"level": "INFO", "jiuwenclaw_id": "cluster-mz"}
    )
    logging_sync = await build_sync_context(logging_body, "PUT")
    assert "jiuwenclaw_id" not in logging_sync.business
