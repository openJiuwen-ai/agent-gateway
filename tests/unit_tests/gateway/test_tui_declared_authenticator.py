# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TUI declared-identity authenticator: zero-behaviour-change gate representation."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent_gateway.app_gateway import GatewayServer, GatewayServerConfig, RouteConfig
from agent_gateway.extensions.auth.gate import GateDecision, GateEntry, GateRequest
from agent_gateway.routing.tui_authenticator import (
    TuiDeclaredAuthenticator,
    declared_tui_user_id,
)


def _request(
    *,
    path: str = "/tui",
    query: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    connection_user_id: str | None = None,
) -> GateRequest:
    return GateRequest(
        entry=GateEntry.WS_HANDSHAKE,
        channel="tui",
        path=path,
        query=query or {},
        headers=headers or {},
        connection_user_id=connection_user_id,
    )


@pytest.mark.parametrize(
    "headers, query, expected",
    [
        ({"X-User-Id": "header-user"}, {"user_id": "query-user"}, "header-user"),
        ({}, {"user_id": "query-user"}, "query-user"),
        # An invalid header falls back to the query source.
        ({"X-User-Id": "bad user"}, {"user_id": "query-user"}, "query-user"),
        ({"X-User-Id": "bad user"}, {"user_id": "bad$user"}, None),
        ({}, {}, None),
    ],
)
def test_declared_tui_user_id_keeps_header_over_query_and_safe_charset(headers, query, expected):
    assert declared_tui_user_id(headers, query) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verified, headers, query, expected_user, expected_scope",
    [
        # IAM-verified username wins over every declaration.
        ("alice", {"X-User-Id": "bob"}, {"user_id": "carol"}, "alice",
         {"user_id": "alice"}),
        # Empty verified string stays bound; it must not fall back to header/query.
        ("", {"X-User-Id": "bob"}, {"user_id": "carol"}, "", {}),
        # Without IAM, header wins over query.
        (None, {"X-User-Id": "bob"}, {"user_id": "carol"}, "bob", {"user_id": "bob"}),
        # Invalid header falls back to query.
        (None, {"X-User-Id": "bad user"}, {"user_id": "carol"}, "carol", {"user_id": "carol"}),
        (None, {"X-User-Id": "bad user"}, {"user_id": "bad$user"}, None, {}),
    ],
)
async def test_authenticate_handshake_identity_matrix(
    verified, headers, query, expected_user, expected_scope,
):
    decision = await TuiDeclaredAuthenticator().authenticate_handshake(
        _request(headers=headers, query=query, connection_user_id=verified)
    )

    assert decision.allowed is True
    assert decision.identity is not None
    assert decision.identity.user_id == expected_user
    assert dict(decision.identity.scope) == expected_scope


@pytest.mark.asyncio
async def test_authenticate_handshake_scope_keeps_headers_over_query():
    decision = await TuiDeclaredAuthenticator().authenticate_handshake(
        _request(
            headers={"X-User-Id": "alice", "X-Group-Id": "group-h", "X-Bot-Id": "bot-h"},
            query={"user_id": "alice", "group_id": "group-q", "gateway_id": "gw-q"},
        )
    )

    assert dict(decision.identity.scope) == {
        "user_id": "alice",
        "group_id": "group-h",
        "bot_id": "bot-h",
        "gateway_id": "gw-q",
    }


@pytest.mark.asyncio
async def test_authenticate_frame_replays_the_connection_identity():
    decision = await TuiDeclaredAuthenticator().authenticate_frame(
        GateRequest(entry=GateEntry.WS_FRAME, channel="tui", connection_user_id="alice")
    )

    assert decision.allowed is True
    assert decision.identity.user_id == "alice"


@pytest.mark.asyncio
async def test_authenticate_http_is_not_callable_for_tui():
    with pytest.raises(NotImplementedError):
        await TuiDeclaredAuthenticator().authenticate_http(
            GateRequest(entry=GateEntry.HTTP_REQUEST, channel="tui")
        )


class _Socket:
    def __init__(self, path: str, headers: dict[str, str], iam_username=None) -> None:
        self.path = path
        self.request_headers = dict(headers)
        self.remote_address = ("127.0.0.1", 1)
        self.frames: list[dict] = []
        self.closed = False
        if iam_username is not None:
            self._gateway_iam_username = iam_username

    async def send(self, data: str) -> None:
        self.frames.append(json.loads(data))

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def close(self, **kwargs) -> None:
        self.closed = True


def _server() -> GatewayServer:
    return GatewayServer(
        GatewayServerConfig(
            routes={
                "/tui": RouteConfig(path="/tui", channel_id="tui"),
                "/acp": RouteConfig(path="/acp", channel_id="acp"),
            }
        ),
        SimpleNamespace(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "iam, headers, query, expected_user, expected_scope",
    [
        ("alice", {"X-User-Id": "bob", "X-Group-Id": "g-h"},
         "?user_id=carol&group_id=g-q", "alice",
         {"user_id": "alice", "group_id": "g-h"}),
        (None, {"X-User-Id": "bob", "X-Group-Id": "g-h"},
         "?user_id=carol&group_id=g-q", "bob",
         {"user_id": "bob", "group_id": "g-h"}),
        (None, {"X-User-Id": "bad user"}, "?user_id=carol", "carol",
         {"user_id": "carol"}),
        (None, {"X-Group-Id": "g-h"},
         "?group_id=g-q&bot_id=b-q", None,
         {"group_id": "g-h", "bot_id": "b-q"}),
        ("", {"X-User-Id": "bob", "X-Group-Id": "g-h"}, "?group_id=g-q", "",
         {"group_id": "g-h"}),
    ],
)
async def test_tui_connection_uses_gate_identity(
    iam, headers, query, expected_user, expected_scope,
):
    server = _server()
    ws = _Socket("/tui" + query, headers, iam_username=iam)

    await server._connection_handler(ws)

    assert ws._gateway_user_id == expected_user
    assert ws._web_routing == expected_scope


@pytest.mark.asyncio
async def test_acp_connection_keeps_its_pre_gate_identity_path():
    server = _server()
    ws = _Socket("/acp?user_id=carol", {"X-User-Id": "bob"})

    await server._connection_handler(ws)

    # ACP does not go through the TUI gate and does not project routing scope.
    assert ws._gateway_user_id == "bob"
    assert not hasattr(ws, "_web_routing")


@pytest.mark.asyncio
async def test_tui_scope_follows_identity_rewritten_by_a_connect_hook():
    server = _server()
    ws = _Socket("/tui?group_id=g-q", {"X-User-Id": "bob", "X-Group-Id": "g-h"})
    server.on_connect(lambda socket: setattr(socket, "_gateway_user_id", "claimed"))

    await server._connection_handler(ws)

    assert ws._gateway_user_id == "claimed"
    assert ws._web_routing == {"user_id": "claimed", "group_id": "g-h"}


class _DenyingAuthenticator:
    """门禁拒绝结论的最小认证器；第一步的 TUI 认证器不会拒绝。"""

    scenario = "tui-denied"

    async def authenticate_handshake(self, request: GateRequest) -> GateDecision:
        return GateDecision.deny("denied", "UNAUTHORIZED")

    async def authenticate_frame(self, request: GateRequest) -> GateDecision:
        return GateDecision.deny("denied", "UNAUTHORIZED")

    async def authenticate_http(self, request: GateRequest) -> GateDecision:
        return GateDecision.deny("denied", "UNAUTHORIZED")


@pytest.mark.asyncio
async def test_tui_connection_is_closed_when_the_gate_denies(monkeypatch):
    from agent_gateway.extensions.auth.gate import UnifiedGate
    from agent_gateway.routing import protocol_runtime

    monkeypatch.setattr(
        protocol_runtime, "_TUI_DECLARED_GATE", UnifiedGate(_DenyingAuthenticator())
    )
    server = _server()
    ws = _Socket("/tui?user_id=carol", {"X-User-Id": "bob"})

    await server._connection_handler(ws)

    assert ws.closed is True
    assert ws not in server._clients
    assert not hasattr(ws, "_gateway_user_id")
    assert not hasattr(ws, "_web_routing")


@pytest.mark.asyncio
async def test_tui_connection_is_not_retained_when_the_gate_raises(monkeypatch):
    from agent_gateway.routing import protocol_runtime

    class _Boom:
        async def decide(self, request: GateRequest) -> GateDecision:
            raise RuntimeError("gate unavailable")

    monkeypatch.setattr(protocol_runtime, "_TUI_DECLARED_GATE", _Boom())
    server = _server()
    ws = _Socket("/tui?user_id=carol", {"X-User-Id": "bob"})

    with pytest.raises(RuntimeError):
        await server._connection_handler(ws)

    assert ws not in server._clients
