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


def test_user_plane_create_and_delete_use_action_paths() -> None:
    by_method = {row.method: row for row in expert_http_routes()}
    create = by_method["agent_templates.create"]
    delete = by_method["agent_templates.delete"]
    update = by_method["agent_templates.update"]
    assert (create.verb, create.path) == ("POST", "/agent-templates/actions/create")
    assert (delete.verb, delete.path) == ("POST", "/agent-templates/{id}/actions/delete")
    assert (update.verb, update.path) == ("PUT", "/agent-templates/{id}")
    assert _NORTHBOUND["agent_templates.delete"]["accept_body"] is True
    assert _NORTHBOUND["agent_templates.delete"]["path_to_param"] == {"id": "id"}
