# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""command.compact.status 全链路登记与 compact 错误码映射。

/compact 异步任务状态查询是新增方法：协议兼容层、南向 REST 组装、Web 转发
白名单任一处缺行，轮询都会 METHOD_NOT_FOUND 或组装不出 AgentServer REST。
TUI 不参与轮询，CLI 转发集合保持原样；AGENT_SERVER_TIMEOUT 北向映射 504。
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

_STATUS_PATH = "/sessions/{session_id}/commands/compact/{operation_id}"


def test_compact_status_registered_in_protocol_enum() -> None:
    member = parse_request_method("command.compact.status")
    assert member is not None
    assert member.value == "command.compact.status"
    assert ReqMethod("command.compact.status") is member


def test_compact_status_in_web_forward_sets() -> None:
    assert "command.compact.status" in _FORWARD_REQ_METHODS
    assert "command.compact.status" in _FORWARD_NO_LOCAL_HANDLER_METHODS


def test_compact_status_not_added_to_tui_forward_sets() -> None:
    try:
        import pysbd  # noqa: F401
    except Exception:  # noqa: BLE001
        pytest.skip("pysbd unusable on this interpreter (0.3.4 invalid escapes)")
    from agent_gateway.channel_manager.tui.tui_connect import (
        CLI_FORWARD_NO_LOCAL_HANDLER_METHODS,
        CLI_FORWARD_REQ_METHODS,
    )

    assert "command.compact" in CLI_FORWARD_REQ_METHODS
    assert "command.compact.status" not in CLI_FORWARD_REQ_METHODS
    assert "command.compact.status" not in CLI_FORWARD_NO_LOCAL_HANDLER_METHODS


def test_compact_status_southbound_route_row() -> None:
    assert REST_ROUTES["command.compact.status"] == ("GET", _STATUS_PATH)


def test_compact_status_assembles_get_with_path_ids() -> None:
    envelope = E2AEnvelope(
        request_id="req-1", channel="web", method="command.compact.status",
        session_id="sess-1",
        params={"session_id": "sess-1", "operation_id": "cmp_01"},
    )
    request = assemble_rest_request(envelope, base_url="http://agentserver:8766")
    assert request.verb == "GET"
    assert request.url == (
        "http://agentserver:8766/api/v1/sessions/sess-1/commands/compact/cmp_01"
    )
    assert request.json_body is None
    assert request.query is None


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("AGENT_SERVER_TIMEOUT", 504),
        ("FORBIDDEN", 403),
        ("METHOD_NOT_FOUND", 404),
        ("SERVICE_UNAVAILABLE", 503),
    ],
)
def test_envelope_maps_compact_error_codes(code: str, status: int) -> None:
    body, http_status = _envelope_from_res(
        {"ok": False, "code": code, "error": "request failed"},
        "req-1",
        rpc_method="command.compact",
    )
    assert http_status == status
    assert body["error"]["code"] == code
