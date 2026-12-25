# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版统一 HTTP 面上，用户面专家写路径不得与管理面同步路径重合。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.routing import Match

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_channel_app import build_web_channel_app
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.enterprise.http_route_guard import (
    duplicate_http_routes,
    iter_http_method_paths,
)
from agent_gateway.enterprise.plane import reset_enterprise_plane

_USER_BODY = {
    "name": "review-expert",
    "description": "desc",
    "persona": "persona",
    "skills": [],
    "mcps": [],
    "tags": [],
    "quickInputs": [],
}


@pytest.fixture
def enterprise_app(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    monkeypatch.delenv("JIUWENSWARM_LINK_MTLS_PROFILE", raising=False)
    reset_enterprise_plane()
    channel = WebChannel(
        WebChannelConfig(enabled=True, host="127.0.0.1", port=0),
        RobotMessageRouter(),
    )
    app = build_web_channel_app(channel)
    try:
        yield app
    finally:
        reset_enterprise_plane()


def test_enterprise_http_routes_expand_included_manager_routes(enterprise_app) -> None:
    expanded = {
        (method, path) for method, path in iter_http_method_paths(enterprise_app.routes)
    }
    assert ("POST", "/api/v1/agent-templates") in expanded
    assert ("PATCH", "/api/v1/agent-templates/{template_id}") in expanded
    assert ("DELETE", "/api/v1/agent-templates/{template_id}") in expanded
    assert ("POST", "/api/v1/agent-templates/actions/create") in expanded
    assert ("POST", "/api/v1/agent-templates/{id}/actions/delete") in expanded
    top_level_names = {getattr(route, "name", None) for route in enterprise_app.routes}
    assert "create_agent_template" not in top_level_names
    assert any(type(route).__name__ == "_IncludedRouter" for route in enterprise_app.routes)


def test_enterprise_http_routes_have_no_method_path_duplicates(enterprise_app) -> None:
    assert duplicate_http_routes(enterprise_app) == []


def _first_full_match(app, method: str, path: str):
    scope = {"type": "http", "method": method, "path": path, "root_path": ""}
    for route in app.routes:
        if route.matches(scope)[0] is Match.FULL:
            return route
    raise AssertionError(f"no full match for {method} {path}")


def test_user_plane_write_paths_are_not_classified_as_manager_routes(enterprise_app) -> None:
    create = _first_full_match(
        enterprise_app, "POST", "/api/v1/agent-templates/actions/create",
    )
    delete = _first_full_match(
        enterprise_app, "POST", "/api/v1/agent-templates/expert-1/actions/delete",
    )
    manager_create = _first_full_match(enterprise_app, "POST", "/api/v1/agent-templates")
    assert type(create).__name__ == "APIRoute"
    assert type(delete).__name__ == "APIRoute"
    assert type(manager_create).__name__ == "_IncludedRouter"
    assert getattr(create, "name", "").startswith("webhttp_agent_templates.create_")
    assert getattr(delete, "name", "").startswith("webhttp_agent_templates.delete_")


def test_user_plane_expert_writes_do_not_hit_manager_handlers(
    enterprise_app, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.channel_manager.web import web_http_routes
    from agent_gateway.enterprise.config.manager_config.routers import template_routers

    user_rpc = AsyncMock(return_value=JSONResponse({"ok": True, "data": {"id": "user-plane"}}))
    monkeypatch.setattr(web_http_routes, "_unary", user_rpc)

    manager_calls: list[str] = []

    async def _create(self, template):
        manager_calls.append("create")
        return {"template_id": template.get("template_id")}

    async def _delete(self, template_id):
        manager_calls.append("delete")

    monkeypatch.setattr(template_routers.AgentTemplateService, "create", _create)
    monkeypatch.setattr(template_routers.AgentTemplateService, "delete", _delete)
    monkeypatch.setattr(template_routers, "trigger_runtime_config_update", lambda: None)

    client = TestClient(enterprise_app)
    created = client.post("/api/v1/agent-templates/actions/create", json=_USER_BODY)
    deleted = client.post("/api/v1/agent-templates/review-tpl/actions/delete", json={})
    manager_created = client.post(
        "/api/v1/agent-templates",
        json={"template_id": "review-tpl", "template_name": "Review", "data": {}},
    )

    assert created.status_code == 200
    assert deleted.status_code == 200
    assert manager_created.status_code == 200
    assert [call.args[2] for call in user_rpc.await_args_list] == [
        "agent_templates.create",
        "agent_templates.delete",
    ]
    assert manager_calls == ["create"]
