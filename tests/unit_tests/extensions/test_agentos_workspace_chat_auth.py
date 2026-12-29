from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import Headers
from websockets.datastructures import Headers as WebsocketsHeaders
from websockets.legacy.client import connect

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.tui.tui_channel import TuiChannel
from agent_gateway.channel_manager.web.web_channel_app import _serve_channel_websocket
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.routing.protocol_runtime import ProtocolRuntime, ProtocolRuntimeConfig, RouteConfig


@pytest.fixture
def affinity_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "true")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)


def _auth_result(success: bool = True) -> AuthResult:
    return AuthResult(
        success=success,
        user_id="iam-user-id",
        extensions={"username": "alice"},
    )


def _web_channel(auth_result: AuthResult) -> WebChannel:
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.set_handshake_auth(AsyncMock(return_value=auth_result))
    channel.handle_connection = AsyncMock()
    return channel


@pytest.mark.usefixtures("native_web_transport")
async def test_web_chat_uses_existing_auth_without_workspace_ticket(affinity_on: None) -> None:
    channel = _web_channel(_auth_result())
    websocket = MagicMock()
    websocket.headers = Headers({"authorization": "Bearer access-token"})
    websocket.url.path = "/ws"
    websocket.url.query = ""
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()

    await _serve_channel_websocket(channel, websocket)

    channel._handshake_auth.assert_awaited_once()
    websocket.accept.assert_awaited_once()
    channel.handle_connection.assert_awaited_once()


@pytest.mark.usefixtures("native_web_transport")
async def test_web_chat_still_rejects_failed_existing_auth_without_ticket(affinity_on: None) -> None:
    channel = _web_channel(_auth_result(success=False))
    websocket = MagicMock()
    websocket.headers = Headers({"authorization": "Bearer invalid-token"})
    websocket.url.path = "/ws"
    websocket.url.query = ""
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()

    await _serve_channel_websocket(channel, websocket)

    websocket.accept.assert_not_awaited()
    websocket.send_denial_response.assert_awaited_once()


def _tui_runtime(auth_result: AuthResult) -> ProtocolRuntime:
    channel = TuiChannel()
    channel.set_handshake_auth(AsyncMock(return_value=auth_result))
    route = RouteConfig(path="/tui", channel_id="tui", ws_channel=channel)
    return ProtocolRuntime(ProtocolRuntimeConfig(port=0, routes={"/tui": route}), RobotMessageRouter())


def _tui_headers() -> WebsocketsHeaders:
    return WebsocketsHeaders([
        ("Authorization", "Bearer access-token"),
        ("X-User-Id", "alice"),
    ])


async def test_tui_chat_uses_existing_auth_without_workspace_ticket(affinity_on: None) -> None:
    runtime = _tui_runtime(_auth_result())
    websocket = MagicMock(spec=["request", "send", "close", "__aiter__"])
    websocket.request = SimpleNamespace(path="/tui", headers=_tui_headers())
    websocket.send = AsyncMock()
    websocket.close = AsyncMock()

    result = await runtime._process_request(websocket, websocket.request)

    assert result is None
    runtime.config.routes["/tui"].ws_channel._handshake_auth.assert_awaited_once()
    await runtime._connection_handler(websocket)
    websocket.close.assert_not_awaited()
    assert json.loads(websocket.send.await_args.args[0])["event"] == "connection.ack"
    assert websocket._gateway_user_id == "alice"


async def test_tui_chat_still_rejects_failed_existing_auth_without_ticket(affinity_on: None) -> None:
    runtime = _tui_runtime(_auth_result(success=False))

    result = await runtime._process_request("/tui", _tui_headers())

    assert result is not None
    assert int(result[0]) == 401


async def test_tui_chat_binds_iam_username_without_declared_user(affinity_on: None) -> None:
    runtime = _tui_runtime(_auth_result())
    observed_users = []
    runtime.on_connect(lambda ws: observed_users.append(ws._gateway_user_id))

    await runtime.start()
    try:
        host, port = runtime._listener.bound_addresses[0]
        async with connect(
            f"ws://{host}:{port}/tui", extra_headers={"Authorization": "Bearer access-token"}
        ) as websocket:
            assert json.loads(await websocket.recv())["event"] == "connection.ack"
            assert observed_users == ["alice"]
    finally:
        await runtime.stop()

    runtime.config.routes["/tui"].ws_channel._handshake_auth.assert_awaited_once()
