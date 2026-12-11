# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SwarmFlow 运行控制北向路由：挂载、参数映射、南向 REST 组装成对存在，以及
HTTP 入口与 WS 入口一致的 run_id 入站契约。

详情面板任务进度的暂停/恢复/停止走 ``swarmflow.{pause,resume,stop}``：北向缺行时
企业 HTTP 前端请求 404，南向 rest_map 缺行时 gateway→AgentServer 组装不出 REST。
两处必须成对提供，本测试同时覆盖两条腿；run_id 超长/错配在转发前被拒（与 WS
入口共用 ``validate_swarmflow_control_params``）。
"""

from __future__ import annotations

import asyncio

import pytest
from e2a.models import E2AEnvelope
from starlette.requests import Request

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.http_routes.mapped import (
    _SESSION_LIFECYCLE_ROUTES,
    mapped_routes_for_edition,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.channel_manager.web.web_http_routes import _params_from_mapped_route
from agent_gateway.common.protocol_ids import (
    WORKFLOW_RUN_ID_MAX_LEN,
    InvalidProtocolId,
    validate_swarmflow_control_params,
)
from agent_gateway.common.request_method import parse_request_method
from agent_gateway.extensions.runtime_management_extension.pod_rest_map import (
    assemble_rest_request,
)

_SWARMFLOW_CONTROL_ROUTES = (
    ("POST", "/sessions/{session_id}/swarmflow/actions/pause", "swarmflow.pause"),
    ("POST", "/sessions/{session_id}/swarmflow/actions/resume", "swarmflow.resume"),
    ("POST", "/sessions/{session_id}/swarmflow/actions/stop", "swarmflow.stop"),
)


@pytest.mark.parametrize(("verb", "path", "method"), _SWARMFLOW_CONTROL_ROUTES)
def test_swarmflow_control_forward_leg_assembles_agentserver_rest(
    verb: str, path: str, method: str,
) -> None:
    """南向腿：E2A method → AgentServer REST（路径含 session_id，run_id 进 body）。"""
    envelope = E2AEnvelope(
        request_id="req-1", channel="web", method=method, session_id="sess-1",
        params={"session_id": "sess-1", "run_id": "wf_1"},
    )
    request = assemble_rest_request(envelope, base_url="http://agentserver:8766")
    assert request.verb == verb
    assert request.url == "http://agentserver:8766/api/v1" + path.format(session_id="sess-1")
    # 南向约定：信封 session_id 进 X-Session-Id 头，不得写 REST body（与北向同形）。
    assert request.json_body == {"run_id": "wf_1"}


@pytest.mark.parametrize("enterprise", [False, True])
def test_swarmflow_control_routes_mount_for_both_editions(enterprise: bool) -> None:
    mounted = {
        (route.http_method, route.path, route.rpc_method)
        for route in mapped_routes_for_edition(enterprise=enterprise)
    }
    assert set(_SWARMFLOW_CONTROL_ROUTES) <= mounted


def test_swarmflow_control_routes_live_in_session_lifecycle_group() -> None:
    """行必须挂在 MAPPED_ROUTES 真源分组里，且 bind_session_param 保持路由亲和。"""
    grouped = {(route.http_method, route.path) for route in _SESSION_LIFECYCLE_ROUTES}
    for verb, path, method in _SWARMFLOW_CONTROL_ROUTES:
        assert (verb, path) in grouped
        row = next(
            route for route in _SESSION_LIFECYCLE_ROUTES
            if route.http_method == verb and route.path == path
        )
        assert row.rpc_method == method
        assert row.bind_session_param is True
        assert row.accept_body is True
        assert row.path_to_param == {"session_id": "session_id"}


def test_swarmflow_control_methods_parse_to_req_method() -> None:
    missing = [
        method
        for _, _, method in _SWARMFLOW_CONTROL_ROUTES
        if parse_request_method(method) is None
    ]
    assert missing == []


@pytest.mark.parametrize(
    ("params", "expected_error"),
    [
        ({"run_id": "wf_" + "x" * WORKFLOW_RUN_ID_MAX_LEN}, "run_id exceeds maximum length"),
        ({"run_id": 123}, "run_id must be a string"),
        ({"run_id": "wf_1", "workflow_run_id": "wf_2"}, "run_id and workflow_run_id must match"),
        ({}, "run_id must be a string"),
    ],
)
def test_swarmflow_control_params_contract_rejects_bad_ids(
    params: dict, expected_error: str,
) -> None:
    """共用校验器：类型/长度/一致性，错误信息与 WS 入口一致。"""
    with pytest.raises(InvalidProtocolId, match=expected_error):
        validate_swarmflow_control_params(params)


def test_swarmflow_control_params_contract_accepts_valid_ids() -> None:
    assert validate_swarmflow_control_params({"run_id": "wf_1"}) is None
    assert validate_swarmflow_control_params(
        {"run_id": "wf_1", "workflow_run_id": "wf_1"}
    ) is None


def test_http_dispatch_rejects_oversized_run_id_before_forwarding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 入口与 WS 入口同一不变量：坏 run_id 在转发前被拒，不产生 outbound。"""
    from agent_gateway.channel_manager.web import web_http_dispatch as disp

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    registered: list[str] = []

    async def _spy_register(*args, **kwargs):
        registered.append(getattr(args[0], "outbound_id", "?"))

    monkeypatch.setattr(channel, "register_ws", _spy_register)

    async def _run():
        with pytest.raises(InvalidProtocolId, match="run_id exceeds maximum length"):
            await disp.dispatch_http_request(
                channel,
                method="swarmflow.pause",
                params={"session_id": "sess-1", "run_id": "wf_" + "x" * WORKFLOW_RUN_ID_MAX_LEN},
                headers={"X-Request-Id": "req-oversize"},
                use_sse=False,
            )

    asyncio.run(_run())
    assert registered == []


@pytest.mark.parametrize(
    ("body", "expected_message"),
    [
        ({"run_id": "wf_" + "x" * WORKFLOW_RUN_ID_MAX_LEN}, "run_id exceeds maximum length"),
        ({"run_id": "wf_1", "workflow_run_id": "wf_2"}, "run_id and workflow_run_id must match"),
    ],
)
def test_pause_route_rejects_bad_run_id_with_400(
    monkeypatch: pytest.MonkeyPatch, body: dict, expected_message: str,
) -> None:
    """路由级响应契约：坏 run_id 在网关被拒——400 / error.code=BAD_REQUEST /
    request_id 透传 / 错误消息内容，且不产生任何出站转发（与 WS 入口的
    oversized 用例对称）。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agent_gateway.channel_manager.web.web_http_routes import _register_mapped_routes

    channel = WebChannel(WebChannelConfig(host="127.0.0.1", port=0), RobotMessageRouter())
    app = FastAPI()
    _register_mapped_routes(app, channel, mapped_routes_for_edition(enterprise=True))
    client = TestClient(app)

    response = client.post(
        "/api/v1/sessions/sess-1/swarmflow/actions/pause",
        json=body,
        headers={"X-Request-Id": "req-route-400"},
    )

    assert response.status_code == 400
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "BAD_REQUEST"
    assert expected_message in payload["error"]["message"]
    assert payload["request_id"] == "req-route-400"
    # 网关拒绝即终局：没有任何出站转发挂到 channel 上（不透传 AgentServer）。
    assert dict(channel.delivery.request_outbounds) == {}


@pytest.mark.asyncio
async def test_swarmflow_pause_params_keep_path_session_and_body_run_id() -> None:
    route = next(
        route for route in _SESSION_LIFECYCLE_ROUTES
        if route.rpc_method == "swarmflow.pause"
    )
    params = await _params_from_mapped_route(
        _request("POST", "/api/v1/sessions/sess-1/swarmflow/actions/pause", {"session_id": "sess-1"}),
        route,
        {"run_id": "wf_1", "session_id": "from-body"},
    )
    assert params["session_id"] == "sess-1"
    assert params["run_id"] == "wf_1"


def _request(method: str, path: str, path_params: dict[str, str]) -> Request:
    return Request({
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "path_params": path_params,
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
    })
