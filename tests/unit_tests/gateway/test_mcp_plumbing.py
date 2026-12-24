# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""command.mcp 全链路登记与 MCP 错误码映射。

command.mcp 是既有方法：协议枚举、Web 转发集合、南向 REST 组装均已存在，
本文件钉住这些登记不被回退；企业版 Web 门禁使用的 MCP_* 错误码北向映射一并锁定。
TUI 转发集合不受 Web 门禁影响，保持原样。
"""

from __future__ import annotations

import pytest
from e2a.message import ReqMethod
from e2a.models import E2AEnvelope

from agent_gateway.channel_manager.web.app_web_handlers import (
    _FORWARD_NO_LOCAL_HANDLER_METHODS,
    _FORWARD_REQ_METHODS,
)
from agent_gateway.channel_manager.web.web_http_routes import _envelope_from_res
from agent_gateway.common.request_method import parse_request_method
from agent_gateway.southbound.data.rest_map import REST_ROUTES, assemble_rest_request

_MCP_PATH = "/sessions/{session_id}/commands/mcp"


def test_mcp_registered_in_protocol_enum() -> None:
    member = parse_request_method("command.mcp")
    assert member is not None
    assert member.value == "command.mcp"
    assert ReqMethod("command.mcp") is member


def test_mcp_in_web_forward_sets() -> None:
    assert "command.mcp" in _FORWARD_REQ_METHODS
    assert "command.mcp" in _FORWARD_NO_LOCAL_HANDLER_METHODS


def test_mcp_southbound_route_row() -> None:
    assert REST_ROUTES["command.mcp"] == ("POST", _MCP_PATH)


def test_mcp_assembles_post_with_path_session_and_body() -> None:
    envelope = E2AEnvelope(
        request_id="req-1", channel="web", method="command.mcp",
        session_id="sess-1",
        params={"session_id": "sess-1", "action": "show", "name": "jira"},
    )
    request = assemble_rest_request(envelope, base_url="http://agentserver:8766")
    assert request.verb == "POST"
    assert request.url == "http://agentserver:8766/api/v1/sessions/sess-1/commands/mcp"
    assert request.json_body == {"action": "show", "name": "jira"}


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("MCP_BAD_REQUEST", 400),
        ("MCP_FORBIDDEN_ACTION", 403),
        ("MCP_NOT_FOUND", 404),
        ("MCP_INTERNAL", 500),
        ("MCP_CONFIG_UNAVAILABLE", 503),
    ],
)
def test_envelope_maps_mcp_error_codes(code: str, status: int) -> None:
    body, http_status = _envelope_from_res(
        {"ok": False, "code": code, "error": "request failed"},
        "req-1",
        rpc_method="command.mcp",
    )
    assert http_status == status
    assert body["error"]["code"] == code
