# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for enterprise user-plane identity enforcement on application plugin endpoints."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from agent_gateway.channel_manager.web import web_channel_app, web_http_dispatch
from agent_gateway.channel_manager.web.web_channel_app import build_web_channel_app
from agent_gateway.extensions.auth.identity import (
    AuthMethod,
    IdentityContract,
    IdentitySource,
)
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.application_plugin import (
    ApplicationPluginExtension,
    WebSocketRouteContribution,
)
from agent_gateway.extensions.sdk.base import ExtensionMetadata


@dataclass
class _CapturedConnection:
    scope: dict[str, Any] | None = None
    first_frame: dict[str, Any] | None = None


class _DemoWsPlugin(ApplicationPluginExtension):
    plugin_id = "demo-ws-plugin"

    def __init__(self, captured: _CapturedConnection, *, enabled: bool = True) -> None:
        self._captured = captured
        self._enabled = enabled
        self._meta = ExtensionMetadata(
            id=self.plugin_id,
            name="Demo WS Plugin",
            version="0.1.0",
            description="Test WS plugin",
            author="test",
            min_jiuwenswarm_version="0.1.0",
            dependencies=[],
            config_schema={},
        )

    @property
    def metadata(self) -> ExtensionMetadata:
        return self._meta

    async def initialize(self, config: Any) -> None:
        del config

    async def shutdown(self) -> None:
        return None

    def is_enabled(self) -> bool:
        return self._enabled

    def websocket_routes(self) -> tuple[WebSocketRouteContribution, ...]:
        captured = self._captured

        async def _endpoint(websocket: Any) -> None:
            captured.scope = getattr(websocket, "enterprise_plugin_scope", None)
            await websocket.accept()
            captured.first_frame = await websocket.receive()
            if captured.first_frame.get("type") == "websocket.disconnect":
                return
            await websocket.send_text("ok")
            await websocket.close()

        return (
            WebSocketRouteContribution(
                path="/ws/plugins/demo",
                endpoint=_endpoint,
                check_origin=False,
            ),
        )


def _fake_channel(
    plugin: ApplicationPluginExtension,
    *,
    recheck_return: bool = True,
) -> SimpleNamespace:
    registry = ExtensionRegistry(SimpleNamespace(), {}, logging.getLogger(__name__))
    registry.register_application_plugin(plugin)
    return SimpleNamespace(
        config=SimpleNamespace(path="/ws"),
        application_plugin_registry=registry,
        container_file_client=None,
        agent_client=None,
        _recheck_user_plane=AsyncMock(return_value=recheck_return),
    )


def _mount_plugin_ws_app(
    monkeypatch: pytest.MonkeyPatch,
    channel: SimpleNamespace,
) -> Any:
    monkeypatch.setattr(web_channel_app, "register_http_routes", lambda *_a, **_k: None)
    return build_web_channel_app(channel)


def test_enterprise_plugin_ws_rejects_unauthenticated_handshake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedConnection()
    channel = _fake_channel(_DemoWsPlugin(captured))
    app = _mount_plugin_ws_app(monkeypatch, channel)

    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(
        web_channel_app,
        "_decide_user_plane_handshake",
        AsyncMock(return_value=(JSONResponse({"detail": "unauthorized"}, status_code=401), None)),
    )

    client = TestClient(app)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/plugins/demo"):
            pass

    assert captured.scope is None
    assert captured.first_frame is None


def test_enterprise_plugin_ws_attaches_verified_scope_and_rechecks_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedConnection()
    channel = _fake_channel(_DemoWsPlugin(captured), recheck_return=False)
    app = _mount_plugin_ws_app(monkeypatch, channel)

    identity = IdentityContract(
        user_id="alice",
        scope={"group_id": "grp-1", "bot_id": "bot-9"},
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
    )
    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(
        web_channel_app,
        "_decide_user_plane_handshake",
        AsyncMock(return_value=(None, identity)),
    )

    client = TestClient(app)
    with client.websocket_connect("/ws/plugins/demo") as ws:
        ws.send_text("hello")

    assert captured.scope == {"group_id": "grp-1", "bot_id": "bot-9", "user_id": "alice"}
    assert captured.first_frame == {"type": "websocket.disconnect", "code": 1008}
    channel._recheck_user_plane.assert_awaited_once()


def test_enterprise_plugin_ws_omits_scope_for_unverified_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedConnection()
    channel = _fake_channel(_DemoWsPlugin(captured), recheck_return=True)
    app = _mount_plugin_ws_app(monkeypatch, channel)

    unverified = IdentityContract(
        user_id="alice",
        scope={"group_id": "grp-1"},
        auth_method=AuthMethod.DECLARED,
        identity_source=IdentitySource.FALLBACK_DECLARED,
    )
    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(
        web_channel_app,
        "_decide_user_plane_handshake",
        AsyncMock(return_value=(None, unverified)),
    )

    client = TestClient(app)
    with client.websocket_connect("/ws/plugins/demo") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "ok"

    assert captured.scope is None


def test_personal_plugin_ws_skips_user_plane_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedConnection()
    channel = _fake_channel(_DemoWsPlugin(captured))
    app = _mount_plugin_ws_app(monkeypatch, channel)

    decide_mock = AsyncMock()
    monkeypatch.setattr(web_channel_app, "user_plane_enabled", lambda: False)
    monkeypatch.setattr(web_channel_app, "_decide_user_plane_handshake", decide_mock)

    client = TestClient(app)
    with client.websocket_connect("/ws/plugins/demo") as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "ok"

    assert captured.scope is None
    decide_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_http_dispatch_sets_enterprise_plugin_scope_only_for_verified_platform_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registered: list[Any] = []
    channel = SimpleNamespace(
        channel_id="web",
        register_request_outbound=registered.append,
        send_response=AsyncMock(),
    )

    async def _noop_dispatch(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(web_http_dispatch, "invoke_web_request", _noop_dispatch)

    verified = IdentityContract(
        user_id="bob",
        scope={"group_id": "grp-2", "bot_id": "bot-3"},
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
    )
    outbound, _, _ = await web_http_dispatch.dispatch_http_request(
        channel,
        method="sessions.list",
        params={},
        headers={},
        user_plane_identity=verified,
    )
    assert getattr(outbound, "enterprise_plugin_scope", None) == {
        "group_id": "grp-2",
        "bot_id": "bot-3",
        "user_id": "bob",
    }

    declared = IdentityContract(
        user_id="eve",
        scope={"group_id": "grp-spoof"},
        auth_method=AuthMethod.DECLARED,
        identity_source=IdentitySource.FALLBACK_DECLARED,
    )
    outbound_unverified, _, _ = await web_http_dispatch.dispatch_http_request(
        channel,
        method="sessions.list",
        params={},
        headers={},
        user_plane_identity=declared,
    )
    assert not hasattr(outbound_unverified, "enterprise_plugin_scope")
