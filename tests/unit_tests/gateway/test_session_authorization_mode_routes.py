# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""企业版会话授权模式：北向路由挂载、方法可解析，以及南向请求的路径与会话标识。"""

from __future__ import annotations

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.channel_manager.web.http_routes.mapped import mapped_routes_for_edition
from agent_gateway.common.request_method import parse_request_method
from agent_gateway.extensions.runtime_management_extension.pod_rest_map import assemble_rest_request

_PATH = "/permissions/session-authorization-mode"
_ROUTES = (
    ("GET", "permissions.session.authorization_mode.get", {"session_id": "sess-1"}),
    ("POST", "permissions.session.authorization_mode.set", {"session_id": "sess-1", "mode": "full_access"}),
)


@pytest.mark.parametrize(("verb", "method", "_params"), _ROUTES)
def test_session_authorization_mode_route_mounts_and_resolves(verb: str, method: str, _params: dict) -> None:
    routes = mapped_routes_for_edition(enterprise=True)
    mounted = {(route.http_method, route.path, route.rpc_method) for route in routes}
    assert (verb, _PATH, method) in mounted
    assert parse_request_method(method).value == method


@pytest.mark.parametrize(("verb", "method", "params"), _ROUTES)
def test_session_authorization_mode_request_carries_session_to_agentserver(
    verb: str, method: str, params: dict
) -> None:
    envelope = E2AEnvelope(request_id="req-1", channel="web", method=method, session_id="sess-1", params=params)
    request = assemble_rest_request(envelope, base_url="http://agentserver:8766")
    assert request.verb == verb
    assert request.url == "http://agentserver:8766/api/v1" + _PATH
    # GET 没有请求体，会话标识只经请求头传递；归属校验在 AgentServer 完成。
    assert request.headers["X-Session-Id"] == "sess-1"
    assert request.json_body == (params if verb == "POST" else None)
