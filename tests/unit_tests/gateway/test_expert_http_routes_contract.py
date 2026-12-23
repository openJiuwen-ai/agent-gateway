# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""公共专家路由表与企业北向 _NORTHBOUND 键集合必须一致。"""

from __future__ import annotations

from agent_gateway.common.expert_http_routes import expert_http_routes
from agent_gateway.enterprise.capabilities.experts.http_routes import _NORTHBOUND


def test_northbound_keys_match_public_expert_routes() -> None:
    public = {row.method for row in expert_http_routes()}
    assert public == set(_NORTHBOUND)
    assert "agent_templates.create" in public
    assert "agent_templates.update" in public
    assert "agent_templates.delete" in public
    assert "agent_groups.import_local" not in public
    assert "agent_templates.import_local" not in public
