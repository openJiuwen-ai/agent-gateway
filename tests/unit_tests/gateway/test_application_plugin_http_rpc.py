# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for generic application plugin HTTP RPC and asset framing headers."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent_gateway.extensions import application_host
from agent_gateway.extensions.application_host import (
    MAX_PLUGIN_RPC_BODY_BYTES,
    mount_application_plugin_http_routes,
)
from agent_gateway.extensions.auth.identity import (
    AuthMethod,
    IdentityContract,
    IdentitySource,
)
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.application_plugin import (
    ApplicationPluginExtension,
    FrontendContribution,
    PluginRpcError,
)
from agent_gateway.extensions.sdk.base import ExtensionMetadata


class _RpcPlugin(ApplicationPluginExtension):
    plugin_id = "demo-rpc"

    def __init__(self, asset_root: Path | None = None, *, enabled: bool = True) -> None:
        self._asset_root = asset_root
        self._enabled = enabled
        self.calls: list[tuple[str, dict[str, Any], Mapping[str, Any] | None]] = []
        self._meta = ExtensionMetadata(
            id=self.plugin_id,
            name="Demo RPC Plugin",
            version="0.1.0",
            description="Generic plugin for HTTP RPC tests",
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

    def frontend_asset_root(self) -> Path | None:
        return self._asset_root

    async def handle_http_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        identity: Mapping[str, Any] | None = None,
    ) -> Any:
        self.calls.append((method, params, identity))
        if method == "fail.forbidden":
            raise PluginRpcError(403, "forbidden", "access denied")
        if method == "echo":
            return {"params": params, "identity": dict(identity) if identity is not None else None}
        raise PluginRpcError(404, "method_not_found", f"unknown method: {method}")


class _StaticOnlyPlugin(ApplicationPluginExtension):
    plugin_id = "static-only"

    def __init__(self) -> None:
        self._meta = ExtensionMetadata(
            id=self.plugin_id,
            name="Static Only",
            version="0.1.0",
            description="No HTTP RPC handler",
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


def _build_client(*plugins: ApplicationPluginExtension) -> TestClient:
    registry = ExtensionRegistry(SimpleNamespace(), {}, logging.getLogger(__name__))
    for plugin in plugins:
        registry.register_application_plugin(plugin)
    app = FastAPI()
    mount_application_plugin_http_routes(app, registry)
    return TestClient(app)


def test_personal_http_rpc_dispatch_validation_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(application_host, "user_plane_enabled", lambda: False)
    plugin = _RpcPlugin()
    static_plugin = _StaticOnlyPlugin()
    client = _build_client(plugin, static_plugin)

    ok = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "echo", "params": {"k": "v"}},
    )
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "payload": {"params": {"k": "v"}, "identity": None}}

    err = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "fail.forbidden"},
    )
    assert err.status_code == 403
    assert err.json() == {"ok": False, "code": "forbidden", "error": "access denied"}

    assert client.post("/api/application-plugins/static-only/rpc", json={"method": "echo"}).status_code == 404
    assert client.post("/api/application-plugins/missing/rpc", json={"method": "echo"}).status_code == 404

    assert client.post("/api/application-plugins/demo-rpc/rpc", content=b"{bad").status_code == 400
    assert client.post("/api/application-plugins/demo-rpc/rpc", json=["not-a-dict"]).status_code == 400
    assert client.post("/api/application-plugins/demo-rpc/rpc", json={"method": "   "}).status_code == 400
    assert client.post("/api/application-plugins/demo-rpc/rpc", json={"method": "echo", "params": []}).status_code == 400

    oversized = b'{"method":"echo","params":{"x":"' + (b"a" * (MAX_PLUGIN_RPC_BODY_BYTES + 16)) + b'"}}'
    assert client.post("/api/application-plugins/demo-rpc/rpc", content=oversized).status_code == 413

    assert client.post(
        "/api/application-plugins/demo-rpc/rpc",
        content=b"{}",
        headers={"Content-Length": str(MAX_PLUGIN_RPC_BODY_BYTES + 1)},
    ).status_code == 413


def test_http_rpc_enforces_origin_check_against_cross_site_posts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", "1")
    monkeypatch.setattr(application_host, "user_plane_enabled", lambda: False)
    plugin = _RpcPlugin()
    client = _build_client(plugin)

    blocked = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        content='{"method":"echo","params":{}}',
        headers={
            "Content-Type": "text/plain",
            "Origin": "https://evil.example",
            "Sec-Fetch-Site": "cross-site",
        },
    )
    assert blocked.status_code == 403
    assert plugin.calls == []


def test_disabled_plugin_rejects_http_rpc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(application_host, "user_plane_enabled", lambda: False)
    plugin = _RpcPlugin(enabled=False)
    client = _build_client(plugin)

    resp = client.post("/api/application-plugins/demo-rpc/rpc", json={"method": "echo"})
    assert resp.status_code == 404
    assert plugin.calls == []


def test_enterprise_http_rpc_enforces_user_plane_gate_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.enterprise.user_plane_auth import user_plane_gate

    monkeypatch.setattr(application_host, "user_plane_enabled", lambda: True)
    plugin = _RpcPlugin()
    client = _build_client(plugin)

    denied_verdict = SimpleNamespace(
        allowed=False,
        identity=None,
        status=401,
        code="unauthorized",
        message="missing session",
    )
    monkeypatch.setattr(
        user_plane_gate,
        "get_user_plane_gate",
        lambda: SimpleNamespace(decide=AsyncMock(return_value=denied_verdict)),
    )
    resp_401 = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "echo"},
        headers={"X-User-Id": "forged-user"},
    )
    assert resp_401.status_code == 401
    assert plugin.calls == []

    monkeypatch.setattr(
        user_plane_gate,
        "get_user_plane_gate",
        lambda: SimpleNamespace(
            decide=AsyncMock(side_effect=user_plane_gate.UserPlaneUnavailable("idp down"))
        ),
    )
    resp_503 = client.post("/api/application-plugins/demo-rpc/rpc", json={"method": "echo"})
    assert resp_503.status_code == 503
    assert plugin.calls == []

    verified_identity = IdentityContract(
        user_id="alice",
        scope={"group_id": "grp-1", "bot_id": "bot-2"},
        auth_method=AuthMethod.PLATFORM_SESSION,
        identity_source=IdentitySource.VERIFIED,
    )
    allowed_verdict = SimpleNamespace(
        allowed=True,
        identity=verified_identity,
        status=200,
        code="ok",
        message="",
    )
    monkeypatch.setattr(
        user_plane_gate,
        "get_user_plane_gate",
        lambda: SimpleNamespace(decide=AsyncMock(return_value=allowed_verdict)),
    )
    resp_200 = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "echo", "params": {"page": 1}},
        headers={"X-User-Id": "forged-user"},
    )
    assert resp_200.status_code == 200
    assert resp_200.json() == {
        "ok": True,
        "payload": {
            "params": {"page": 1},
            "identity": {"group_id": "grp-1", "bot_id": "bot-2", "user_id": "alice"},
        },
    }


def test_plugin_asset_route_emits_same_origin_framing_csp_and_blocks_traversal(
    tmp_path: Path,
) -> None:
    assets = tmp_path / "dist"
    assets.mkdir()
    (assets / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")

    plugin = _RpcPlugin(asset_root=assets)
    client = _build_client(plugin)

    resp = client.get("/api/application-plugins/demo-rpc/assets/index.html")
    assert resp.status_code == 200
    assert resp.headers["content-security-policy"] == "frame-ancestors 'self'"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["cache-control"] == "no-cache"

    traversal = client.get("/api/application-plugins/demo-rpc/assets/%2e%2e/secret.txt")
    assert traversal.status_code == 404


def test_manifest_exposes_rpc_url_and_structured_outlets_with_traversal_guard(
    tmp_path: Path,
) -> None:
    assets = tmp_path / "dist"
    (assets / "outlets").mkdir(parents=True)
    (assets / "index.html").write_text("<html></html>", encoding="utf-8")
    (assets / "outlets" / "index.js").write_text("export default {};", encoding="utf-8")
    (assets / "outlets" / "style.css").write_text(".x{}", encoding="utf-8")
    (tmp_path / "escape.js").write_text("alert(1)", encoding="utf-8")

    class _OutletPlugin(_RpcPlugin):
        def frontend_contributions(self) -> tuple[FrontendContribution, ...]:
            return (
                FrontendContribution(
                    id="demo:main",
                    nav_key="app:demo",
                    title="Demo",
                    entrypoint="index.html",
                ),
                FrontendContribution(
                    id="demo:bad-outlet",
                    nav_key="app:demo-bad",
                    title="Bad",
                    entrypoint="index.html",
                    outlets_entrypoint="../escape.js",
                    outlets_stylesheet="../escape.js",
                ),
            )

    client = _build_client(_OutletPlugin(asset_root=assets))
    manifest = client.get("/api/application-plugins").json()
    by_id = {entry["id"]: entry for entry in manifest["plugins"]}

    main = by_id["demo:main"]
    assert main["rpc_url"] == "/api/application-plugins/demo-rpc/rpc"
    assert main["outlets_url"] == "/api/application-plugins/demo-rpc/assets/outlets/index.js"
    assert main["outlets_css_url"] == "/api/application-plugins/demo-rpc/assets/outlets/style.css"
    assert main["outlets"] == {
        "script_url": "/api/application-plugins/demo-rpc/assets/outlets/index.js",
        "style_url": "/api/application-plugins/demo-rpc/assets/outlets/style.css",
    }

    bad = by_id["demo:bad-outlet"]
    assert "outlets_url" not in bad
    assert "outlets_css_url" not in bad
    assert "outlets" not in bad


def test_enterprise_identity_center_fallback_when_user_plane_gate_inactive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.enterprise import edition
    from agent_gateway.enterprise.user_plane_auth import identity_center

    monkeypatch.setattr(application_host, "user_plane_enabled", lambda: False)
    monkeypatch.setattr(edition, "is_enterprise", lambda: True)
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://identity-center:8000")

    plugin = _RpcPlugin()
    client = _build_client(plugin)

    assert client.post("/api/application-plugins/demo-rpc/rpc", json={"method": "echo"}).status_code == 401

    class _FakeIC:
        def __init__(self, base_url: str) -> None:
            self.base_url = base_url

        async def user_session(self, authorization: str):
            assert authorization == "Bearer valid-tok"
            return identity_center.IdentityCenterUser(
                user_id="alice",
                groups={"grp-1": "Team One"},
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(identity_center, "IdentityCenterClient", _FakeIC)

    denied = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "echo"},
        headers={"Authorization": "Bearer valid-tok", "X-Jiuwen-Group-Id": "grp-other"},
    )
    assert denied.status_code == 403

    allowed = client.post(
        "/api/application-plugins/demo-rpc/rpc",
        json={"method": "echo", "params": {"ok": True}},
        headers={"Authorization": "Bearer valid-tok", "X-Jiuwen-Group-Id": "grp-1"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["payload"]["identity"] == {
        "user_id": "alice",
        "group_id": "grp-1",
        "org_id": "grp-1",
        "tenant_id": "grp-1",
    }
