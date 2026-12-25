# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版才挂 CORE/mapped；personal 不挂；mapped 企业剔 A2A ingress。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_gateway

ROOT = Path(agent_gateway.__file__).resolve().parent
MAPPED_PATH = ROOT / "channel_manager" / "web" / "http_routes" / "mapped.py"
OUTBOUND_PATH = ROOT / "channel_manager" / "web" / "outbound.py"
TIMEOUTS_PATH = ROOT / "channel_manager" / "web" / "web_http_timeouts.py"
HTTP_PATH = ROOT / "channel_manager" / "web" / "web_http_routes.py"
CHANNEL_APP_PATH = ROOT / "channel_manager" / "web" / "web_channel_app.py"


def _load_module(mod_name: str, path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # Restore prior module identities after the test, including on failure.
    monkeypatch.setitem(sys.modules, mod_name, mod)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mapped_mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    return _load_module("jw_mapped_edition_ut", MAPPED_PATH, monkeypatch)


def test_mapped_routes_for_edition_strips_a2a_ingress(mapped_mod: ModuleType) -> None:
    personal = mapped_mod.mapped_routes_for_edition(enterprise=False)
    enterprise = mapped_mod.mapped_routes_for_edition(enterprise=True)
    assert any("/a2a/ingress" in r.path for r in personal)
    assert not any("/a2a/ingress" in r.path for r in enterprise)
    assert not any("/a2a/outbound" in r.path for r in personal)
    assert not any("/a2a/outbound" in r.path for r in enterprise)
    assert not any(r.path.startswith("/agent-templates") for r in personal)
    assert any(r.path == "/agent-templates" for r in enterprise)
    assert any(
        r.http_method == "POST" and r.path == "/agent-templates/actions/create"
        for r in enterprise
    )
    assert any(
        r.http_method == "POST" and r.path == "/agent-templates/{id}/actions/delete"
        for r in enterprise
    )
    assert not any(
        r.rpc_method == "agent_templates.create" and r.path == "/agent-templates"
        for r in enterprise
    )
    assert not any(
        r.rpc_method == "agent_templates.delete" and r.http_method == "DELETE"
        for r in enterprise
    )


def test_personal_edition_hides_asset_transfer_http(mapped_mod: ModuleType) -> None:
    personal = {r.rpc_method for r in mapped_mod.mapped_routes_for_edition(enterprise=False)}
    enterprise = {r.rpc_method for r in mapped_mod.mapped_routes_for_edition(enterprise=True)}
    assert "assets.export" not in personal
    assert "assets.import" not in personal
    assert "assets.export" in enterprise
    assert "assets.import" in enterprise
    assert "assets.stage_url" not in personal
    assert "assets.stage_url" in enterprise
    assert "agent_templates.create" in enterprise
    assert "agent_templates.update" in enterprise
    assert "agent_templates.delete" in enterprise
    assert "agent_groups.import_local" not in enterprise
    assert "agent_templates.import_local" not in enterprise


def test_register_http_routes_personal_skips_core(monkeypatch: pytest.MonkeyPatch) -> None:
    share = ModuleType("agent_gateway.channel_manager.web.personal_share_api")
    share.register_personal_share_routes = lambda app, channel: app.add_api_route(
        "/share-api/jobs", lambda: None, methods=["GET"],
    )
    monkeypatch.setitem(sys.modules, share.__name__, share)
    ge = ModuleType("agent_gateway.enterprise")
    ge.is_enterprise = lambda: False  # type: ignore[attr-defined]
    ge.try_build_enterprise_plane = lambda: None  # type: ignore[attr-defined]
    ge.EnterprisePlaneError = type(  # type: ignore[attr-defined]
        "EnterprisePlaneError", (RuntimeError,), {}
    )
    monkeypatch.setitem(sys.modules, "agent_gateway.enterprise", ge)

    for pkg in (
        "jiuwenswarm",
        "agent_gateway.channel_manager",
        "agent_gateway.channel_manager.web",
    ):
        if pkg not in sys.modules:
            m = ModuleType(pkg)
            m.__path__ = []  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, pkg, m)

    # Stub baseline mounts used by web_channel_app.register_http_routes.
    cfile = ModuleType("agent_gateway.channel_manager.web.container_file_http")
    cfile.attach_container_file_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, cfile.__name__, cfile)

    traj = ModuleType("agent_gateway.channel_manager.web.trajectory_http")
    traj.attach_trajectory_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, traj.__name__, traj)

    diagnosis = ModuleType("agent_gateway.channel_manager.web.diagnosis_http")
    diagnosis.attach_diagnosis_routes = lambda app, channel: None
    monkeypatch.setitem(sys.modules, diagnosis.__name__, diagnosis)

    files = ModuleType("agent_gateway.channel_manager.web.enterprise_files")
    files.register_enterprise_file_routes = lambda app, channel: None
    monkeypatch.setitem(sys.modules, files.__name__, files)

    auth = ModuleType("agent_gateway.channel_manager.web.web_http_auth")
    auth.register_auth_routes = lambda app: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, auth.__name__, auth)

    common = ModuleType("jiuwenswarm.common")
    common.__path__ = []  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.common", common)

    adapter = ModuleType("agent_gateway.channel_manager.web.ws_connection_adapter")
    adapter.StarletteWsAdapter = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, adapter.__name__, adapter)

    ext_host = ModuleType("agent_gateway.extensions.application_host")
    ext_host.iter_websocket_routes = lambda *_a, **_k: []  # type: ignore[attr-defined]
    ext_host.mount_application_plugin_http_routes = lambda *_a, **_k: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jiuwenswarm.extensions", ModuleType("jiuwenswarm.extensions"))
    monkeypatch.setitem(sys.modules, ext_host.__name__, ext_host)

    channel_app = _load_module("jw_web_channel_app_edition_ut", CHANNEL_APP_PATH, monkeypatch)
    app = FastAPI()
    channel_app.register_http_routes(
        app, MagicMock(auth_service_provider=None, credential_update_sink=None),
    )
    paths = {getattr(r, "path", None) for r in app.routes}
    assert "/share-api/jobs" in paths
    assert "/api/ag-ui/run" in paths
    assert "/api/v1/chat/completions" not in paths
    assert "/api/v1/health" not in paths
    assert "/api/v1/catalog" not in paths


def test_register_http_routes_enterprise_mounts_core(monkeypatch: pytest.MonkeyPatch) -> None:
    share = ModuleType("agent_gateway.channel_manager.web.personal_share_api")

    def unexpected_personal_export(*args):
        pytest.fail("Enterprise must not mount personal export mutations")

    share.register_personal_share_routes = unexpected_personal_export
    monkeypatch.setitem(sys.modules, share.__name__, share)
    class _FakePlane:
        def install_web_channel(self, app: FastAPI, channel: object) -> None:
            from agent_gateway.channel_manager.web.web_http_routes import (
                register_web_http_api_routes,
            )
            from agent_gateway.channel_manager.web.enterprise_files import (
                register_enterprise_file_routes,
            )

            register_web_http_api_routes(app, channel, enterprise=True)
            register_enterprise_file_routes(app, channel)

    ge = ModuleType("agent_gateway.enterprise")
    ge.is_enterprise = lambda: True  # type: ignore[attr-defined]
    ge.try_build_enterprise_plane = lambda: _FakePlane()  # type: ignore[attr-defined]
    ge.EnterprisePlaneError = type(  # type: ignore[attr-defined]
        "EnterprisePlaneError", (RuntimeError,), {}
    )
    monkeypatch.setitem(sys.modules, "agent_gateway.enterprise", ge)

    for pkg in (
        "jiuwenswarm",
        "agent_gateway.channel_manager",
        "agent_gateway.channel_manager.web",
        "jiuwenswarm.common",
        "agent_gateway.common.security",
        "jiuwenswarm.extensions",
    ):
        if pkg not in sys.modules:
            m = ModuleType(pkg)
            m.__path__ = []  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, pkg, m)

    cfile = ModuleType("agent_gateway.channel_manager.web.container_file_http")
    cfile.attach_container_file_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, cfile.__name__, cfile)

    traj = ModuleType("agent_gateway.channel_manager.web.trajectory_http")
    traj.attach_trajectory_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, traj.__name__, traj)

    diagnosis = ModuleType("agent_gateway.channel_manager.web.diagnosis_http")
    diagnosis.attach_diagnosis_routes = lambda app, channel: None
    monkeypatch.setitem(sys.modules, diagnosis.__name__, diagnosis)

    files = ModuleType("agent_gateway.channel_manager.web.enterprise_files")
    files.register_enterprise_file_routes = lambda app, channel: None
    monkeypatch.setitem(sys.modules, files.__name__, files)

    auth = ModuleType("agent_gateway.channel_manager.web.web_http_auth")
    auth.register_auth_routes = lambda app: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, auth.__name__, auth)

    monkeypatch.delenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", raising=False)
    monkeypatch.delenv("JIUWENSWARM_ENABLE_ORIGIN_CHECK", raising=False)

    adapter = ModuleType("agent_gateway.channel_manager.web.ws_connection_adapter")
    adapter.StarletteWsAdapter = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, adapter.__name__, adapter)

    ext_host = ModuleType("agent_gateway.extensions.application_host")
    ext_host.iter_websocket_routes = lambda *_a, **_k: []  # type: ignore[attr-defined]
    ext_host.mount_application_plugin_http_routes = lambda *_a, **_k: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, ext_host.__name__, ext_host)

    # Stub dispatch before loading web_http_routes.
    dispatch_mod = ModuleType("agent_gateway.channel_manager.web.web_http_dispatch")
    dispatch_mod.dispatch_http_request = MagicMock()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, dispatch_mod.__name__, dispatch_mod)

    routes_pkg = ModuleType("agent_gateway.channel_manager.web.http_routes")
    routes_pkg.__path__ = []  # type: ignore[attr-defined]
    routes_pkg.register_special_http_routes = lambda app, channel: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, routes_pkg.__name__, routes_pkg)
    share_jobs = ModuleType(routes_pkg.__name__ + ".share_jobs")
    share_jobs.register_share_job_routes = lambda app: None
    monkeypatch.setitem(sys.modules, share_jobs.__name__, share_jobs)

    # Manager routes have independent mTLS tests; isolate this mount contract.
    manager = ModuleType("agent_gateway.manager_config")
    manager.register_manager_config_routes = lambda app: None
    monkeypatch.setitem(sys.modules, manager.__name__, manager)

    # File behavior has separate tests against the AgentServer adapter.
    files = ModuleType("agent_gateway.channel_manager.web.enterprise_files")
    files.register_enterprise_file_routes = lambda app, channel: None
    monkeypatch.setitem(sys.modules, files.__name__, files)
    monkeypatch.delenv("GATEWAY_IDENTITY_HTTP_URL", raising=False)
    monkeypatch.delenv("GATEWAY_MANAGER_HTTP_URL", raising=False)

    mapped = _load_module(
        "agent_gateway.channel_manager.web.http_routes.mapped",
        MAPPED_PATH,
        monkeypatch,
    )
    routes_pkg.mapped_routes_for_edition = mapped.mapped_routes_for_edition  # type: ignore[attr-defined]
    routes_pkg.catalog_entries = mapped.catalog_entries  # type: ignore[attr-defined]
    routes_pkg.WebHttpMappedRoute = mapped.WebHttpMappedRoute  # type: ignore[attr-defined]

    _load_module("agent_gateway.channel_manager.web.web_http_timeouts", TIMEOUTS_PATH, monkeypatch)
    _load_module("agent_gateway.channel_manager.web.outbound", OUTBOUND_PATH, monkeypatch)
    web_http = _load_module(
        "agent_gateway.channel_manager.web.web_http_routes",
        HTTP_PATH,
        monkeypatch,
    )

    channel_app = _load_module("jw_web_channel_app_ent_ut", CHANNEL_APP_PATH, monkeypatch)
    app = FastAPI()
    from types import SimpleNamespace
    channel_app.register_http_routes(app, SimpleNamespace(config=SimpleNamespace(path="/ws")))
    # The extension HTTP interception is the only middleware the Web channel adds;
    # the authentication gate upstream removed must not come back.
    assert all(
        getattr(middleware.kwargs.get("dispatch"), "__name__", "") == "extension_http"
        for middleware in app.user_middleware
    ), app.user_middleware
    client = TestClient(app)
    preflight = client.options("/api/ag-ui/run", headers={
        "Origin": "https://app.example",
        "Access-Control-Request-Method": "POST",
    })
    assert preflight.status_code == 204
    assert preflight.headers["Access-Control-Allow-Origin"] == "*"
    assert client.get("/api/v1/health").status_code == 200
    catalog = client.get("/api/v1/catalog").json()
    paths = [r["path"] for r in catalog["data"]["routes"]]
    assert "/api/v1/chat/completions" in paths
    assert not any(p.startswith("/api/v1/a2a/ingress") for p in paths)
    assert not any(p.startswith("/api/v1/a2a/outbound") for p in paths)
    assert "/api/v1/chat/{session_id}/actions/steer" not in paths
    assert "/api/v1/workspace/download" not in paths
    assert "/api/sessions" not in paths

    # These were blocked by the removed middleware before dispatch, even when
    # the deployment deliberately omitted built-in Identity.
    outbound = SimpleNamespace(wait_response=AsyncMock(return_value={"ok": True, "payload": {}}))
    dispatch = AsyncMock(return_value=(outbound, "request", "session"))
    monkeypatch.setattr(web_http, "dispatch_http_request", dispatch)
    assert client.get("/api/v1/connection/status").status_code == 200
    assert client.post("/api/v1/sessions", json={}).status_code == 201
    assert [call.kwargs["method"] for call in dispatch.await_args_list] == ["connection.status", "session.create"]

    dispatch.reset_mock()
    searched = client.get(
        "/api/v1/agent-templates",
        params={"filter": "builtin+hub", "query": "英语", "cache_mode": "prefer_cache", "refresh": "true"},
    )
    assert searched.status_code == 200
    forwarded = dispatch.await_args.kwargs["params"]
    assert dispatch.await_args.kwargs["method"] == "agent_templates.list"
    assert forwarded["filter"] == "builtin+hub"
    assert forwarded["query"] == "英语"
    assert forwarded["cache_mode"] == "prefer_cache"
    assert forwarded["refresh"] is True

    dispatch.reset_mock()
    plain = client.get("/api/v1/agent-templates", params={"filter": "builtin+hub"})
    assert plain.status_code == 200
    assert "query" not in dispatch.await_args.kwargs["params"]
