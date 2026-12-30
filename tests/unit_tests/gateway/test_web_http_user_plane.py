# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的 HTTP 入口：路由层在开始输出之前拒绝，分发层使用门禁给出的身份。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from starlette.requests import Request

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_http_dispatch as dispatch_mod
from agent_gateway.channel_manager.web import web_http_routes as routes_mod
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.common.cron_events import cron_notification_scope
from agent_gateway.cron.delivery.live_bus import cron_live_bus
from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_mod
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    RequestFacts,
    UserPlaneUnavailable,
    UserPlaneVerdict,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource


class _FakeGate:
    """门禁的替身：记录收到的请求事实，按预设给出结论或抛出依赖故障。"""

    def __init__(self, verdict: UserPlaneVerdict | None = None, error: Exception | None = None) -> None:
        self.verdict = verdict if verdict is not None else UserPlaneVerdict(allowed=True, identity=_identity())
        self.error = error
        self.facts: list[RequestFacts] = []
        self.entries: list[bool] = []

    async def decide(self, facts: RequestFacts, *, websocket: bool = False) -> UserPlaneVerdict:
        self.facts.append(facts)
        self.entries.append(websocket)
        if self.error is not None:
            raise self.error
        return self.verdict


def _identity(user: str = "u-alice", bot: str = "bot-1") -> IdentityContract:
    return IdentityContract(
        user_id=user,
        scope={"user_id": user, "group_id": "org-a", "bot_id": bot},
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
        extensions={
            "trusted": True,
            "display_trusted": True,
            "agent_identity": {},
            "groups": {"org-a": "Organization A"},
        },
    )


_DENIED = UserPlaneVerdict(allowed=False, status=403, code="INSTANCE_NOT_ADMITTED", message="Agent or instance not admitted")
_UNAUTHENTICATED = UserPlaneVerdict(allowed=False, status=401, code="UNAUTHORIZED", message="not authenticated")


class _StopRequest(Exception):
    """让订阅式路由在订阅之后立即结束，测试不必消费事件流。"""


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _FakeGate:
    """启用用户面认证，并把共用门禁换成可预设结论的替身。"""
    fake = _FakeGate()
    for module in (dispatch_mod, routes_mod):
        monkeypatch.setattr(module, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: fake)
    return fake


@pytest.fixture
def disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (dispatch_mod, routes_mod):
        monkeypatch.setattr(module, "user_plane_enabled", lambda: False)


def _channel() -> WebChannel:
    return WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())


def _capture_dispatch(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """替换向下游转发的那一步，记录组装出的请求消息。"""
    captured: dict[str, Any] = {}
    real_message = dispatch_mod.Message

    def _message(**kwargs: Any):
        captured.update(kwargs)
        return real_message(**kwargs)

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(dispatch_mod, "Message", _message)
    monkeypatch.setattr(dispatch_mod, "invoke_web_request", _noop)
    return captured


def _dispatch(channel: WebChannel, **overrides: Any) -> Any:
    request: dict[str, Any] = {
        "method": "session.create",
        "params": {},
        "headers": {
            "X-Request-Id": "req-1",
            "Authorization": "Bearer t",
            "X-User-Id": "u-bob",
            "X-Bot-Id": "bot-1",
        },
        "client_host": "localhost",
        "path": "/api/v1/sessions",
    }
    request.update(overrides)
    return dispatch_mod.dispatch_http_request(channel, **request)


@pytest.mark.usefixtures("native_web_transport")
class TestDispatch:
    @pytest.mark.asyncio
    async def test_a_rejected_request_is_answered_with_the_verdict_and_not_forwarded(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gate.verdict = _DENIED
        forward = AsyncMock()
        monkeypatch.setattr(dispatch_mod, "invoke_web_request", forward)
        channel = _channel()

        outbound, req_id, _sid = await _dispatch(channel)
        frame = await outbound.wait_response("req-1")
        await channel.unregister_request_outbound(outbound)

        assert (frame["ok"], frame["code"], frame["error"]) == (False, "INSTANCE_NOT_ADMITTED", "Agent or instance not admitted")
        assert req_id == "req-1"
        forward.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_gate_receives_the_path_the_query_and_the_body(self, gate: _FakeGate) -> None:
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(
            channel,
            method="chat.interrupt",
            path="/api/v1/chat/abc/actions/interrupt",
            query={"bot_id": "bot-2"},
            params={"session_id": "abc"},
        )
        await channel.unregister_request_outbound(outbound)

        facts = gate.facts[0]
        assert facts.path == "/api/v1/chat/abc/actions/interrupt"
        assert facts.headers["Authorization"] == "Bearer t"
        assert gate_mod.multi_values(facts.query, "bot_id") == ["bot-2"]
        assert facts.body == {"session_id": "abc"}

    @pytest.mark.asyncio
    async def test_an_allowed_request_is_forwarded_as_the_authenticated_user(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured = _capture_dispatch(monkeypatch)
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(channel)
        await channel.unregister_request_outbound(outbound)

        # 请求头声明的是 u-bob，转发时用的是认证出的 u-alice。
        assert captured["user_id"] == "u-alice"
        assert captured["metadata"]["user_id"] == "u-alice"
        assert captured["metadata"]["routing"] == {"group_id": "org-a", "bot_id": "bot-1"}
        # 认证得出的组织列表随请求带给 Agent 准入。
        assert captured["metadata"]["user_groups"] == {"org-a": "Organization A"}

    @pytest.mark.asyncio
    async def test_a_declared_gateway_id_is_not_copied_into_the_request(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured = _capture_dispatch(monkeypatch)
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(
            channel, headers={"X-Request-Id": "req-1", "Authorization": "Bearer t", "X-Gateway-Id": "gw-forged"}
        )
        await channel.unregister_request_outbound(outbound)

        # gateway_id 没有经过核对：身份里没有它，分发层也不从请求头补进来。
        assert "gateway_id" not in captured["metadata"]["routing"]
        assert "gateway_id" not in captured["metadata"]["query"]

    @pytest.mark.asyncio
    async def test_the_connection_status_method_bypasses_the_gate(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured = _capture_dispatch(monkeypatch)
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(
            channel,
            method="connection.status",
            path="/api/v1/connection/status",
            headers={"X-Request-Id": "req-1", "X-User-Id": "u-bob"},
        )
        await channel.unregister_request_outbound(outbound)

        # 就绪探针不带会话凭据：这个方法与 health 一样开放，沿用原来的身份入口。
        assert gate.facts == []
        assert captured["user_id"] == "u-bob"

    @pytest.mark.asyncio
    async def test_a_bound_identity_is_used_without_consulting_the_gate(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured = _capture_dispatch(monkeypatch)
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(channel, user_plane_identity=_identity("u-carol"))
        await channel.unregister_request_outbound(outbound)

        assert captured["user_id"] == "u-carol"
        assert gate.facts == []

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_answer_503(self, gate: _FakeGate) -> None:
        gate.error = UserPlaneUnavailable("ConnectTimeout")
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(channel)
        frame = await outbound.wait_response("req-1")
        await channel.unregister_request_outbound(outbound)

        assert (frame["ok"], frame["code"]) == (False, "SERVICE_UNAVAILABLE")

    @pytest.mark.asyncio
    async def test_nothing_changes_when_the_user_plane_is_disabled(
        self, disabled: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        consult = AsyncMock()
        monkeypatch.setattr(gate_mod, "get_user_plane_gate", consult)
        captured = _capture_dispatch(monkeypatch)
        channel = _channel()

        outbound, _rid, _sid = await _dispatch(channel)
        await channel.unregister_request_outbound(outbound)

        consult.assert_not_called()
        # 沿用原来的入口：请求头里的用户标识就是转发的身份，也没有组织列表。
        assert captured["user_id"] == "u-bob"
        assert "user_groups" not in captured["metadata"]


def _app() -> FastAPI:
    app = FastAPI()
    routes_mod.register_web_http_api_routes(app, _channel(), enterprise=True)
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _stub_ok_dispatch(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """路由放行后的转发替身：回一个成功的响应帧，并记录收到的身份。"""
    frame = {"type": "res", "id": "req-1", "ok": True, "payload": {}}
    outbound = SimpleNamespace(wait_response=AsyncMock(return_value=frame))
    stub = AsyncMock(return_value=(outbound, "req-1", "sid-1"))
    monkeypatch.setattr(routes_mod, "dispatch_http_request", stub)
    return stub


_HEADERS = {"X-Request-Id": "req-1", "Authorization": "Bearer t", "X-Bot-Id": "bot-1"}
_SCOPE = {
    "type": "http",
    "method": "GET",
    "path": "/api/v1/sessions/s-1/live",
    "query_string": b"",
    "headers": [(name.lower().encode(), value.encode()) for name, value in _HEADERS.items()],
}


class TestRoutes:
    """路由层的结论直接决定 HTTP 状态码，流式接口也在此之前返回。"""

    @pytest.mark.asyncio
    async def test_an_unauthenticated_request_gets_401_before_dispatch(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gate.verdict = _UNAUTHENTICATED
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, "GET", "/api/v1/sessions", headers={"X-Request-Id": "req-1"})

        assert response.status_code == 401
        assert response.json()["error"]["code"] == "UNAUTHORIZED"
        assert response.headers["X-Request-Id"] == "req-1"
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method, path, body",
        [
            ("GET", "/api/v1/sessions", None),
            ("GET", "/api/v1/sessions/s-1/history", None),
            ("POST", "/api/v1/chat/completions", {"session_id": "s-1", "query": "hi"}),
        ],
    )
    async def test_a_denied_request_gets_403_with_a_json_envelope(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch, method: str, path: str, body: dict | None
    ) -> None:
        gate.verdict = _DENIED
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, method, path, json=body, headers=_HEADERS)

        assert response.status_code == 403
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"]["code"] == "INSTANCE_NOT_ADMITTED"
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_streaming_chat_route_returns_the_status_instead_of_a_200_stream(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gate.verdict = _UNAUTHENTICATED
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(
            app,
            "POST",
            "/api/v1/chat/completions",
            json={"session_id": "s-1", "query": "hi"},
            headers={"Accept": "text/event-stream", "X-Request-Id": "req-1"},
        )

        assert response.status_code == 401
        assert "text/event-stream" not in response.headers["content-type"]
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_get_503(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gate.error = UserPlaneUnavailable("ConnectTimeout")
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, "GET", "/api/v1/sessions", headers=_HEADERS)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_allowed_request_reaches_dispatch_with_the_bound_identity(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, "GET", "/api/v1/sessions", headers=_HEADERS)

        assert response.status_code == 200
        assert dispatch.await_args.kwargs["user_plane_identity"] is gate.verdict.identity
        assert dispatch.await_args.kwargs["path"] == "/api/v1/sessions"

    @pytest.mark.asyncio
    async def test_the_health_route_is_not_gated(self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _app()

        response = await _request(app, "GET", "/api/v1/health")

        assert response.status_code == 200
        assert gate.facts == []

    @pytest.mark.asyncio
    async def test_the_connection_status_route_stays_open_without_a_session(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, "GET", "/api/v1/connection/status", headers={"X-Request-Id": "req-1"})

        assert response.status_code == 200
        assert gate.facts == []
        assert dispatch.await_args.kwargs["user_plane_identity"] is None

    @pytest.mark.asyncio
    async def test_session_live_decides_the_request_once(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
        app = _app()
        _stub_ok_dispatch(monkeypatch)
        endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v1/sessions/{session_id}/live")
        request = Request(_SCOPE)
        monkeypatch.setattr(request, "is_disconnected", AsyncMock(return_value=False))

        # 直接调用处理函数；事件流不在这里消费。
        response = await endpoint("s-1", request)

        assert response.status_code == 200
        # 元信息查询和实时订阅属于同一请求：门禁只判定一次。
        assert len(gate.facts) == 1

    @pytest.mark.asyncio
    async def test_cron_live_subscribes_as_the_authenticated_user(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app = _app()
        _stub_ok_dispatch(monkeypatch)
        scopes: list[str] = []

        def subscribe(scope: str, *, replay: bool) -> None:
            scopes.append(scope)
            raise _StopRequest

        monkeypatch.setattr(cron_live_bus, "subscribe", subscribe)

        with pytest.raises(_StopRequest):
            await _request(
                app,
                "GET",
                "/api/v1/cron/runs/live",
                # 请求头声明的是另一个用户和组织；订阅范围只取认证出的身份。
                headers={**_HEADERS, "X-User-Id": "u-bob", "X-Group-Id": "org-other"},
            )

        assert scopes == [
            cron_notification_scope(user_id="u-alice", group_id="org-a", bot_id="bot-1", app_id="default")
        ]


class TestWorkspaceDownload:
    """工作区下载路由不在路由层判定，由分发入口按请求自身的路径和 query 判定。"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "verdict, failure, status, code",
        [
            (_UNAUTHENTICATED, None, 401, "UNAUTHORIZED"),
            (_DENIED, None, 403, "INSTANCE_NOT_ADMITTED"),
            (None, UserPlaneUnavailable("ConnectTimeout"), 503, "SERVICE_UNAVAILABLE"),
        ],
    )
    async def test_a_rejected_download_is_answered_before_forwarding(
        self,
        gate: _FakeGate,
        monkeypatch: pytest.MonkeyPatch,
        verdict: UserPlaneVerdict | None,
        failure: Exception | None,
        status: int,
        code: str,
    ) -> None:
        if verdict is not None:
            gate.verdict = verdict
        gate.error = failure
        forward = AsyncMock()
        monkeypatch.setattr(dispatch_mod, "invoke_web_request", forward)

        response = await _request(
            _app(),
            "GET",
            "/api/v1/workspace/download",
            params={"relative_path": "notes/a.txt", "session_id": "s-1"},
            headers=_HEADERS,
        )

        assert response.status_code == status
        assert response.json()["error"]["code"] == code
        forward.assert_not_awaited()
        # 分发入口把这个路由自己的路径和 query 交给门禁；缺少任何一个，对账都会失去依据。
        assert gate.facts[0].path == "/api/v1/workspace/download"
        assert gate_mod.multi_values(gate.facts[0].query, "session_id") == ["s-1"]

    @pytest.mark.asyncio
    async def test_nothing_changes_when_the_user_plane_is_disabled(self, disabled: None, monkeypatch: pytest.MonkeyPatch) -> None:
        consult = AsyncMock()
        monkeypatch.setattr(gate_mod, "get_user_plane_gate", consult)
        app = _app()
        dispatch = _stub_ok_dispatch(monkeypatch)

        response = await _request(app, "GET", "/api/v1/sessions", headers={"X-Request-Id": "req-1"})

        assert response.status_code == 200
        consult.assert_not_called()
        assert dispatch.await_args.kwargs["user_plane_identity"] is None
