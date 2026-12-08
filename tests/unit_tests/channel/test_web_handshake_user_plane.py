# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的 WS 入口：握手在被接受之前判定，连接使用门禁给出的身份。"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import Headers, QueryParams

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web import web_channel_app
from agent_gateway.channel_manager.web import web_connect as connect_mod
from agent_gateway.channel_manager.web.web_channel_app import _serve_channel_websocket
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_mod
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    RequestFacts,
    UserPlaneUnavailable,
    UserPlaneVerdict,
)
from agent_gateway.extensions.auth.identity import AuthMethod, IdentityContract, IdentitySource
from tests.unit_tests.gateway.test_web_http_user_plane import _FakeGate, _identity


def _websocket(headers: dict | None = None, query: str = "bot_id=bot-1", path: str = "/ws") -> MagicMock:
    websocket = MagicMock()
    websocket.headers = Headers(headers if headers is not None else {"Authorization": "Bearer t"})
    websocket.url.path = path
    websocket.url.query = query
    websocket.query_params = QueryParams(query)
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()
    return websocket


def _channel() -> WebChannel:
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.handle_connection = AsyncMock()
    return channel


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _FakeGate:
    fake = _FakeGate()
    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: fake)
    return fake


def _denial(websocket: MagicMock) -> tuple[int, str]:
    response = websocket.send_denial_response.await_args.args[0]
    return response.status_code, response.body.decode()


class TestHandshake:
    @pytest.mark.asyncio
    async def test_an_allowed_handshake_is_accepted_with_the_bound_identity(self, gate: _FakeGate) -> None:
        channel = _channel()
        websocket = _websocket(headers={"Cookie": "openjiuwen_user_access_token=t"})

        await _serve_channel_websocket(channel, websocket)

        websocket.send_denial_response.assert_not_awaited()
        websocket.accept.assert_awaited_once()
        adapter = channel.handle_connection.await_args.args[0]
        assert adapter.user_plane_identity is gate.verdict.identity
        facts = gate.facts[0]
        assert facts.path == "/ws"
        assert facts.headers["Cookie"] == "openjiuwen_user_access_token=t"
        assert gate_mod.multi_values(facts.query, "bot_id") == ["bot-1"]

    @pytest.mark.asyncio
    async def test_the_handshake_is_judged_as_a_websocket_entry(self, gate: _FakeGate) -> None:
        channel = _channel()

        await _serve_channel_websocket(channel, _websocket(query=""))

        # 握手按 WS 入口的规则判定，不按 HTTP 路径的规则。
        assert gate.entries == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "verdict, status, code",
        [
            (UserPlaneVerdict(allowed=False, status=401, code="UNAUTHORIZED", message="not authenticated"), 401, "UNAUTHORIZED"),
            (
                UserPlaneVerdict(allowed=False, status=403, code="INSTANCE_NOT_ADMITTED", message="Agent or instance not admitted"),
                403,
                "INSTANCE_NOT_ADMITTED",
            ),
        ],
    )
    async def test_a_rejected_handshake_is_refused_before_accept(
        self, gate: _FakeGate, verdict: UserPlaneVerdict, status: int, code: str
    ) -> None:
        gate.verdict = verdict
        channel = _channel()
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        denied_status, _body = _denial(websocket)
        assert denied_status == status
        websocket.accept.assert_not_called()
        channel.handle_connection.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_refuse_the_handshake_with_503(self, gate: _FakeGate) -> None:
        gate.error = UserPlaneUnavailable("ConnectTimeout")
        channel = _channel()
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        assert _denial(websocket)[0] == 503
        websocket.accept.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_git_path_is_judged_without_requiring_a_bot_id(self, gate: _FakeGate) -> None:
        channel = _channel()
        websocket = _websocket(query="", path="/ws/git")

        await _serve_channel_websocket(channel, websocket)

        websocket.send_denial_response.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_handshake_already_bound_by_a_hook_keeps_the_existing_path(self, gate: _FakeGate) -> None:
        channel = _channel()
        bound = AsyncMock(return_value=_hook_result("alice"))
        channel.set_handshake_auth(bound)
        websocket = _websocket()

        await _serve_channel_websocket(channel, websocket)

        websocket.accept.assert_awaited_once()
        assert gate.facts == []
        adapter = channel.handle_connection.await_args.args[0]
        assert adapter.user_plane_identity is None
        assert adapter.verified_user_id == "alice"

    @pytest.mark.asyncio
    async def test_nothing_changes_when_the_user_plane_is_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: False)
        consult = AsyncMock()
        monkeypatch.setattr(gate_mod, "get_user_plane_gate", consult)
        channel = _channel()
        websocket = _websocket(headers={})

        await _serve_channel_websocket(channel, websocket)

        consult.assert_not_called()
        websocket.accept.assert_awaited_once()
        assert channel.handle_connection.await_args.args[0].user_plane_identity is None


def _hook_result(user: str) -> Any:
    from agent_gateway.extensions.auth.credential_authenticator import AuthResult

    return AuthResult(success=True, user_id=user, extensions={"connection_user_id": user})


class TestConnection:
    """连接处理：握手的身份直接作为连接身份，不再按声明值解析。"""

    def _stopped_channel(self, monkeypatch: pytest.MonkeyPatch) -> tuple[WebChannel, dict[str, Any]]:
        channel = _channel()
        captured: dict[str, Any] = {}

        class _Stop(Exception):
            pass

        async def _register(ws: Any, key: Any) -> None:
            captured["key"] = key
            raise _Stop()

        monkeypatch.setattr(channel, "register_ws", _register)
        return channel, captured

    @pytest.mark.asyncio
    async def test_the_connection_uses_the_authenticated_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        decide = AsyncMock()
        monkeypatch.setattr(connect_mod, "UnifiedGate", lambda *_a, **_k: MagicMock(decide=decide))
        ws = MagicMock()
        ws.user_plane_identity = _identity("u-alice", bot="bot-1")
        ws.path = "/ws?user_id=u-bob&bot_id=bot-9"

        with pytest.raises(Exception):
            await channel._connection_handler(ws, ws.path)

        assert captured["key"].user_id == "u-alice"
        assert ws._web_connection_user_id == "u-alice"
        # query 里声明的是 bot-9；连接的路由身份取认证出的值，不含未核对的 gateway_id。
        assert ws._web_routing == {"user_id": "u-alice", "group_id": "org-a", "bot_id": "bot-1"}
        decide.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_git_connection_uses_the_authenticated_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        from agent_gateway.channel_manager.web.git_ws_handler import GitDiffWebSocketHandler

        monkeypatch.setattr(GitDiffWebSocketHandler, "handle_connection", AsyncMock())
        channel.git_watcher_registry = MagicMock()
        ws = MagicMock()
        ws.user_plane_identity = _identity("u-alice", bot="bot-1")

        with pytest.raises(Exception):
            await channel._connection_handler(ws, "/ws/git?user_id=u-bob")

        assert captured["key"].user_id == "u-alice"
        assert ws._web_connection_user_id == "u-alice"

    @pytest.mark.asyncio
    async def test_other_connections_keep_resolving_the_declared_user(self, monkeypatch: pytest.MonkeyPatch) -> None:
        channel, captured = self._stopped_channel(monkeypatch)
        decide = AsyncMock()
        decide.return_value = MagicMock(
            identity=IdentityContract(
                user_id="u-bob",
                scope={"user_id": "u-bob", "bot_id": "bot-9"},
                auth_method=AuthMethod.TRUSTED_HEADER,
                identity_source=IdentitySource.UPSTREAM_DECLARED,
                extensions={"trusted": True, "display_trusted": False, "agent_identity": {}},
            )
        )
        monkeypatch.setattr(connect_mod, "UnifiedGate", lambda *_a, **_k: MagicMock(decide=decide))
        ws = MagicMock(spec=[])
        ws.path = "/ws?user_id=u-bob&bot_id=bot-9"

        with pytest.raises(Exception):
            await channel._connection_handler(ws, ws.path)

        decide.assert_awaited_once()
        assert captured["key"].user_id == "u-bob"
