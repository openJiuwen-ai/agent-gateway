"""Workspace ticket verification on the real Web and TUI WebSocket handshakes."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from starlette.datastructures import Headers as StarletteHeaders
from websockets.datastructures import Headers as WebsocketsHeaders

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.tui.tui_channel import TuiChannel
from agent_gateway.channel_manager.web.web_channel_app import (
    _serve_channel_websocket,
    build_web_channel_app,
)
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.extensions.agentos import workspace_handshake
from agent_gateway.extensions.agentos.workspace_handshake import verify_workspace_handshake
from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.routing.protocol_runtime import (
    ProtocolRuntime,
    ProtocolRuntimeConfig,
    RouteConfig,
)

_VERIFY_URL = "http://127.0.0.1:28090/api/v1/workspace/connection/verify"


def _headers(**values: str) -> StarletteHeaders:
    return StarletteHeaders(
        raw=[(name.lower().encode(), value.encode()) for name, value in values.items()]
    )


def _auth(username: str = "alice") -> AuthResult:
    return AuthResult(
        success=True,
        user_id="iam-user-id",
        extensions={"username": username, "role": "user"},
    )


def _success_body(username: str = "alice", workspace: str | None = None) -> dict[str, Any]:
    return {
        "code": 200,
        "message": "success",
        "data": {
            "username": username,
            "workspace": workspace if workspace is not None else username,
            "node_id": "node-1",
            "node_ip": "127.0.0.1",
            "ownership_version": "7",
            "expires_at": 4102444800,
        },
    }


class _FakePlatformGateway:
    def __init__(
        self,
        *,
        status: int = 200,
        body: Any = None,
        error: Exception | None = None,
    ) -> None:
        self.status = status
        self.body = _success_body() if body is None else body
        self.error = error
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if self.error is not None:
                raise self.error
            return httpx.Response(self.status, json=self.body)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture
def affinity_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTOS_WORKSPACE_AFFINITY", "true")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)


@pytest.fixture
def affinity_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTOS_WORKSPACE_AFFINITY", raising=False)


def _install_gateway(
    monkeypatch: pytest.MonkeyPatch, gateway: _FakePlatformGateway
) -> _FakePlatformGateway:
    monkeypatch.setattr(workspace_handshake, "_async_client", gateway.client)
    return gateway


# --- Verifier -----------------------------------------------------------------


async def test_affinity_off_allows_without_calling_the_platform_gateway(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = AsyncMock()
    monkeypatch.setattr(workspace_handshake, "_post_verification", post)

    decision = await verify_workspace_handshake(
        headers={}, auth_result=None, channel="web"
    )

    assert decision.allowed is True
    assert decision.username == ""
    post.assert_not_awaited()


async def test_valid_ticket_is_posted_once_with_bearer_and_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    headers = _headers(authorization="Bearer login-token", **{"x-workspace-ticket": "ticket-1"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is True
    assert decision.username == "alice"
    assert len(gateway.requests) == 1
    request = gateway.requests[0]
    assert str(request.url) == _VERIFY_URL
    assert request.headers["authorization"] == "Bearer login-token"
    assert json.loads(request.content) == {"ticket": "ticket-1"}


async def test_platform_gateway_url_can_be_overridden(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    monkeypatch.setenv("AGENTOS_PLATFORM_GATEWAY_URL", "http://pgw.example:9/")
    headers = _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="tui"
    )

    assert decision.allowed is True
    assert str(gateway.requests[0].url) == (
        "http://pgw.example:9/api/v1/workspace/connection/verify"
    )


async def test_cookie_credential_is_not_accepted(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    headers = _headers(
        cookie="other=x; openjiuwen_access_token=cookie-token",
        **{"x-workspace-ticket": "ticket"},
    )

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is False
    assert gateway.requests == []


@pytest.mark.parametrize(
    "gateway, reason",
    [
        (_FakePlatformGateway(status=401), "unavailable"),
        (_FakePlatformGateway(status=503), "unavailable"),
        (_FakePlatformGateway(body={"code": 401, "message": "used", "data": None}), "success"),
        (_FakePlatformGateway(body={"code": 200, "message": "success", "data": None}), "no data"),
        (_FakePlatformGateway(body=_success_body(username="bob")), "username"),
        (_FakePlatformGateway(body=_success_body(workspace="other")), "workspace"),
        (_FakePlatformGateway(error=httpx.ConnectError("down")), "unavailable"),
    ],
)
async def test_failed_verification_fails_closed(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch, gateway: _FakePlatformGateway, reason: str
) -> None:
    _install_gateway(monkeypatch, gateway)
    headers = _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is False
    assert reason in decision.reason


async def test_network_failure_is_not_retried(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(
        monkeypatch, _FakePlatformGateway(error=httpx.ConnectError("down"))
    )
    headers = _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="tui"
    )

    assert decision.allowed is False
    assert len(gateway.requests) == 1


async def test_malformed_envelope_fails_closed(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway(body="not-an-object"))
    headers = _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is False


@pytest.mark.parametrize(
    "headers",
    [
        _headers(authorization="Bearer t"),
        _headers(**{"x-workspace-ticket": "ticket"}),
        _headers(
            authorization="Basic t",
            **{"x-workspace-ticket": "ticket"},
        ),
    ],
)
async def test_missing_credential_or_ticket_fails_closed(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch, headers: StarletteHeaders
) -> None:
    post = AsyncMock()
    monkeypatch.setattr(workspace_handshake, "_post_verification", post)

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is False
    post.assert_not_awaited()


async def test_duplicate_ticket_header_fails_closed(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = AsyncMock()
    monkeypatch.setattr(workspace_handshake, "_post_verification", post)
    headers = StarletteHeaders(
        raw=[
            (b"authorization", b"Bearer t"),
            (b"x-workspace-ticket", b"one"),
            (b"x-workspace-ticket", b"two"),
        ]
    )

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=_auth(), channel="web"
    )

    assert decision.allowed is False
    post.assert_not_awaited()


@pytest.mark.parametrize(
    "auth_result",
    [
        None,
        AuthResult(success=True, user_id="declared-user"),
        AuthResult(success=False, user_id="alice", extensions={"username": "alice"}),
    ],
)
async def test_missing_iam_username_fails_closed_including_auth_disabled(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch, auth_result: AuthResult | None
) -> None:
    post = AsyncMock()
    monkeypatch.setattr(workspace_handshake, "_post_verification", post)
    headers = _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})

    decision = await verify_workspace_handshake(
        headers=headers, auth_result=auth_result, channel="web"
    )

    assert decision.allowed is False
    post.assert_not_awaited()


async def test_broken_gate_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> bool:
        raise ValueError("enterprise edition is incompatible with workspace affinity")

    monkeypatch.setattr(workspace_handshake, "workspace_affinity_enabled", broken)

    decision = await verify_workspace_handshake(
        headers=_headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"}),
        auth_result=_auth(),
        channel="web",
    )

    assert decision.allowed is False


# --- Web handshake -------------------------------------------------------------


def _web_channel(auth_result: AuthResult | None) -> WebChannel:
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())

    async def authenticate(**kwargs: Any) -> AuthResult | None:
        return auth_result

    channel.set_handshake_auth(authenticate)
    channel.handle_connection = AsyncMock()
    return channel


def _web_upgrade(headers: StarletteHeaders) -> MagicMock:
    websocket = MagicMock()
    websocket.headers = headers
    websocket.url.path = "/ws"
    websocket.url.query = ""
    websocket.client = MagicMock(host="127.0.0.1", port=9)
    websocket.scope = {}
    websocket.send_denial_response = AsyncMock()
    websocket.accept = AsyncMock()
    return websocket


async def test_web_handshake_verifies_ticket_before_accept(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    channel = _web_channel(_auth())
    websocket = _web_upgrade(
        _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})
    )

    await _serve_channel_websocket(channel, websocket)

    websocket.accept.assert_awaited_once()
    channel.handle_connection.assert_awaited_once()  # type: ignore[attr-defined]
    assert gateway.requests[0].headers["authorization"] == "Bearer t"


async def test_web_handshake_records_the_iam_username_without_a_declaration(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_gateway(monkeypatch, _FakePlatformGateway())
    auth_result = AuthResult(
        success=True,
        user_id="iam-user-id",
        extensions={"username": "alice", "connection_user_id": ""},
    )
    channel = _web_channel(auth_result)
    seen: list[tuple[str | None, str | None]] = []

    async def handle_connection(adapter: Any, *, path: str) -> None:
        seen.append(
            (adapter.verified_user_id, channel._resolve_connection_user_id({}, adapter))
        )

    channel.handle_connection = handle_connection
    websocket = _web_upgrade(
        _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})
    )

    await _serve_channel_websocket(channel, websocket)

    assert seen == [("alice", "alice")]


async def test_web_handshake_keeps_the_legacy_identity_when_affinity_is_off(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    auth_result = AuthResult(
        success=True,
        user_id="iam-user-id",
        extensions={"username": "alice", "connection_user_id": ""},
    )
    channel = _web_channel(auth_result)
    seen: list[str | None] = []

    async def handle_connection(adapter: Any, *, path: str) -> None:
        seen.append(channel._resolve_connection_user_id({}, adapter))

    channel.handle_connection = handle_connection
    websocket = _web_upgrade(
        _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})
    )

    await _serve_channel_websocket(channel, websocket)

    assert seen == [None]
    assert gateway.requests == []


async def test_web_handshake_with_bad_ticket_is_rejected_before_accept(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_gateway(monkeypatch, _FakePlatformGateway(body=_success_body(username="bob")))
    channel = _web_channel(_auth())
    websocket = _web_upgrade(
        _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})
    )

    await _serve_channel_websocket(channel, websocket)

    websocket.accept.assert_not_called()
    channel.handle_connection.assert_not_awaited()  # type: ignore[attr-defined]
    websocket.send_denial_response.assert_awaited_once()
    assert websocket.send_denial_response.await_args.args[0].status_code == 401


async def test_web_handshake_without_iam_username_is_rejected(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    channel = _web_channel(AuthResult(success=True, user_id="declared"))
    websocket = _web_upgrade(
        _headers(authorization="Bearer t", **{"x-workspace-ticket": "ticket"})
    )

    await _serve_channel_websocket(channel, websocket)

    websocket.accept.assert_not_called()
    websocket.send_denial_response.assert_awaited_once()
    assert gateway.requests == []


async def test_web_handshake_skips_verification_when_affinity_is_off(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    channel = _web_channel(_auth())
    websocket = _web_upgrade(_headers())

    await _serve_channel_websocket(channel, websocket)

    websocket.accept.assert_awaited_once()
    assert gateway.requests == []


async def test_web_http_request_does_not_verify_a_workspace_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("ag_ui")
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    app = build_web_channel_app(channel)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        response = await client.get("/health")

    assert response.status_code == 404
    assert gateway.requests == []


# --- TUI handshake -------------------------------------------------------------


def _tui_runtime(
    auth_result: AuthResult | None, *, channel_id: str = "tui"
) -> ProtocolRuntime:
    tui_channel = TuiChannel()

    async def authenticate(**kwargs: Any) -> AuthResult | None:
        return auth_result

    tui_channel.set_handshake_auth(authenticate)
    route = RouteConfig(path="/tui", channel_id=channel_id, ws_channel=tui_channel)
    return ProtocolRuntime(
        ProtocolRuntimeConfig(routes={"/tui": route}), RobotMessageRouter()
    )


def _tui_headers(
    *,
    ticket: str | None = "ticket",
    token: str | None = "t",
    websocket_key: str = "sec-websocket-key-1",
) -> WebsocketsHeaders:
    pairs: list[tuple[str, str]] = []
    if token:
        pairs.append(("Authorization", f"Bearer {token}"))
    if ticket:
        pairs.append(("X-Workspace-Ticket", ticket))
    if websocket_key:
        pairs.append(("Sec-WebSocket-Key", websocket_key))
    return WebsocketsHeaders(pairs)


async def test_tui_handshake_accepts_a_valid_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())

    result = await runtime._process_request("/tui", _tui_headers())

    assert result is None
    assert len(gateway.requests) == 1
    assert gateway.requests[0].headers["authorization"] == "Bearer t"


async def test_tui_route_without_auth_channel_rejects_upgrade(affinity_on):
    runtime = _tui_runtime(None)
    runtime.config.routes["/tui"].ws_channel = None
    denial = await runtime._process_request("/tui", _tui_headers())
    assert int(denial[0]) == 401


class _TuiSocket:
    path = "/tui"
    remote_address = ("127.0.0.1", 12345)

    def __init__(self, headers: WebsocketsHeaders) -> None:
        self.request_headers = headers
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        return None

    def __aiter__(self) -> "_TuiSocket":
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


async def test_tui_connection_records_the_iam_username_without_a_declaration(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())
    headers = _tui_headers()
    websocket = _TuiSocket(headers)

    assert await runtime._process_request("/tui", headers) is None
    await runtime._connection_handler(websocket)

    assert websocket._gateway_user_id == "alice"
    assert runtime._connection_user_id(websocket) == "alice"


async def test_tui_connection_keeps_the_legacy_identity_when_affinity_is_off(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())
    headers = _tui_headers()
    websocket = _TuiSocket(headers)

    assert await runtime._process_request("/tui", headers) is None
    await runtime._connection_handler(websocket)

    assert websocket._gateway_user_id is None
    assert gateway.requests == []


async def test_tui_verified_identity_is_bound_to_one_handshake(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())
    headers = _tui_headers(websocket_key="sec-websocket-key-1")
    other_headers = _tui_headers(websocket_key="sec-websocket-key-2")

    assert await runtime._process_request("/tui", headers) is None

    other = _TuiSocket(other_headers)
    other.close = AsyncMock()
    await runtime._connection_handler(other)
    other.close.assert_awaited_once_with(code=1008, reason="workspace handshake required")
    assert not other.sent

    original = _TuiSocket(headers)
    await runtime._connection_handler(original)
    assert original._gateway_user_id == "alice"


async def test_tui_handshake_rejects_a_bad_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_gateway(monkeypatch, _FakePlatformGateway(body=_success_body(username="bob")))
    runtime = _tui_runtime(_auth())

    result = await runtime._process_request("/tui", _tui_headers())

    assert isinstance(result, tuple)
    assert int(result[0]) == 401


async def test_tui_handshake_rejects_a_missing_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())

    result = await runtime._process_request("/tui", _tui_headers(ticket=None))

    assert isinstance(result, tuple)
    assert int(result[0]) == 401
    assert gateway.requests == []


async def test_tui_handshake_rejects_a_missing_iam_username(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(AuthResult(success=True, user_id="declared"))

    result = await runtime._process_request("/tui", _tui_headers())

    assert isinstance(result, tuple)
    assert int(result[0]) == 401
    assert gateway.requests == []


async def test_tui_handshake_skips_verification_when_affinity_is_off(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth())

    result = await runtime._process_request("/tui", _tui_headers(ticket=None))

    assert result is None
    assert gateway.requests == []


async def test_tui_still_rejects_failed_iam_authentication(
    affinity_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _tui_runtime(AuthResult(success=False, error="denied"))

    result = await runtime._process_request("/tui", _tui_headers())

    assert isinstance(result, tuple)
    assert int(result[0]) == 401


async def test_acp_handshake_is_not_gated_by_the_workspace_ticket(
    affinity_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _install_gateway(monkeypatch, _FakePlatformGateway())
    runtime = _tui_runtime(_auth(), channel_id="acp")

    result = await runtime._process_request("/tui", _tui_headers(ticket=None))

    assert result is None
    assert gateway.requests == []
