# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the enterprise Gateway listener and certificate binding at startup."""

import asyncio
import json
import ssl
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from websockets.exceptions import InvalidStatusCode
from websockets.legacy.client import connect

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from openjiuwen_runtime.foundation.security.link_certificate_bundle import issue_bundle, materialize_role
from openjiuwen_runtime.foundation.security.link_profile import LinkProfile, LinkProfileError

_HOST = "127.0.0.1"


@pytest.fixture(scope="module")
def link_bundle():
    return issue_bundle(
        mtls_deployment_id="gateway-test",
        endpoints={},
        sans={role: [_HOST] for role in ("gateway", "runtime", "agentserver")},
    )


@pytest.fixture
def gateway_profile(link_bundle, tmp_path, monkeypatch):
    path = materialize_role(link_bundle, "gateway", tmp_path / "gateway")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_PROFILE", str(path))
    return path


def _client_profile(bundle, role, tmp_path):
    path = materialize_role(bundle, role, tmp_path / role)
    profile = LinkProfile.load(str(path), roles={role})
    context = ssl.create_default_context(cafile=profile.ca_file)
    context.load_cert_chain(profile.cert_file, profile.key_file)
    return profile, context


@asynccontextmanager
async def _running_web_channel(monkeypatch):
    channel = WebChannel(WebChannelConfig(enabled=True, host=_HOST, port=0), RobotMessageRouter())
    # Cold extension imports can block the listener's event loop during the first connection.
    monkeypatch.setattr(channel, "ensure_extensions", AsyncMock(return_value=None))
    task = asyncio.create_task(channel.start())
    try:
        await asyncio.wait_for(channel.wait_ready(), 30)
        host, port = channel._listener.bound_addresses[0]
        yield f"{host}:{port}", channel
    finally:
        await channel.stop()
        await asyncio.wait_for(task, 10)


@pytest.mark.integration
@pytest.mark.slow
async def test_enforced_web_channel_uses_mtls_on_the_shared_port(
    gateway_profile, link_bundle, tmp_path, monkeypatch,
):
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import _listener_ssl_context
    from agent_gateway.channel_manager.web import web_channel_app, web_http_routes
    from agent_gateway.enterprise.config.manager_config.routers import quota_routers

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    monkeypatch.setattr("agent_gateway.auth.remote_config.warm_up_in_background", lambda: None)
    web, web_ssl = _client_profile(link_bundle, "web-server", tmp_path)
    manager, manager_ssl = _client_profile(link_bundle, "manager", tmp_path)
    user_rpc = AsyncMock(return_value=JSONResponse({"ok": True}))
    websocket_handler = AsyncMock()
    monkeypatch.setattr(web_http_routes, "_unary", user_rpc)
    monkeypatch.setattr(web_channel_app, "_serve_channel_websocket", websocket_handler)
    quota_usage = AsyncMock(return_value={"items": []})
    monkeypatch.setattr(
        quota_routers, "WorkspaceQuotaUsageService", lambda: SimpleNamespace(list_usage=quota_usage),
    )

    async def chat_frames(*args, **kwargs):
        yield {"type": "event", "event": "chat.delta", "payload": {"text": "pong"}}

    outbound = SimpleNamespace(iter_sse_frames=chat_frames)
    dispatch = AsyncMock(return_value=(outbound, "chat-request", "web_test"))
    monkeypatch.setattr(web_http_routes, "dispatch_http_request", dispatch)

    async with _running_web_channel(monkeypatch) as (authority, channel):
        assert _listener_ssl_context(channel) is None
        base_url = f"https://{authority}"
        async with httpx.AsyncClient(
            base_url=base_url, verify=web_ssl, headers=web.headers(), trust_env=False,
        ) as client:
            assert (await client.get("/api/v1/agent-templates")).status_code == 200
            assert (await client.get("/api/v1/agent-templates/template-1")).status_code == 200
            assert (await client.post("/api/v1/agent-templates", json={})).status_code == 403
            assert (await client.patch("/api/v1/agent-templates/template-1", json={})).status_code == 403
            assert (await client.delete("/api/v1/agent-templates/template-1")).status_code == 403
            assert (
                await client.post("/api/v1/agent-templates/actions/create", json={})
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/agent-templates/template-1/actions/delete", json={},
                )
            ).status_code == 200
            assert (await client.get("/api/v1/workspace-quota/usage")).status_code == 403
            async with client.stream(
                "POST", "/api/v1/chat/completions", json={"session_id": "web_test", "query": "ping"},
            ) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                assert b"event: chat.delta" in await response.aread()
            response = await client.post(
                "/api/v1/chat/completions",
                json={"session_id": "web_test", "query": "ping"},
                headers={"X-Jiuwenswarm-Mtls-Binding-Epoch": str(web.mtls_binding_epoch + 1)},
            )
            assert response.status_code == 403
        async with httpx.AsyncClient(
            base_url=base_url, verify=manager_ssl, headers=manager.headers(), trust_env=False,
        ) as client:
            assert (await client.get("/api/v1/workspace-quota/usage")).status_code == 200
            assert (await client.get("/api/v1/agent-templates")).status_code == 403
            assert (
                await client.post("/api/v1/agent-templates/actions/create", json={})
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/agent-templates/template-1/actions/delete", json={},
                )
            ).status_code == 403
        async with httpx.AsyncClient(
            base_url=base_url, verify=ssl.create_default_context(cafile=web.ca_file), trust_env=False,
        ) as client:
            with pytest.raises(httpx.TransportError):
                await client.get("/api/v1/ready")
        with pytest.raises(InvalidStatusCode) as upgrade:
            async with connect(f"wss://{authority}/ws", ssl=web_ssl, extra_headers=web.headers()):
                pytest.fail("the enterprise mTLS listener upgraded to WebSocket")
        assert upgrade.value.status_code == 404

    assert user_rpc.await_count == 4
    assert [call.args[2] for call in user_rpc.await_args_list] == [
        "agent_templates.list",
        "agent_templates.show",
        "agent_templates.create",
        "agent_templates.delete",
    ]
    dispatch.assert_awaited_once()
    websocket_handler.assert_not_awaited()
    quota_usage.assert_awaited_once()


async def test_managed_runtime_assembly_keeps_outbound_identity_and_pinning(
    gateway_profile, link_bundle, tmp_path, monkeypatch,
):
    from agent_gateway.common.security.link_tls import ServerTLS
    from agent_gateway.enterprise.config.manager_config.routers.runtime_notify import _request_agentserver_refresh
    from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import RuntimeRoutedAgentClient
    from agent_gateway.transport.uvicorn_listener import UvicornListener

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    gateway = LinkProfile.load(str(gateway_profile), roles={"gateway"})
    received = []

    @asynccontextmanager
    async def peer(peer_app, role):
        profile, _ = _client_profile(link_bundle, role, tmp_path)
        context = ServerTLS(
            "web", profile.cert_file, profile.key_file, profile.ca_file,
        ).ssl_context(host=_HOST)
        listener = UvicornListener(
            peer_app, host=_HOST, port=0, ws_per_message_deflate=False, ssl_context=context,
        )
        try:
            await listener.start()
            host, port = listener.bound_addresses[0]
            yield f"https://{host}:{port}"
        finally:
            await listener.stop()

    def record(request: Request):
        for header, value in gateway.headers().items():
            assert request.headers.get(header) == value
        received.append(request.url.path)

    agent_app = FastAPI()

    @agent_app.get("/api/v1/health")
    async def health(request: Request):
        record(request)
        return {"ok": True}

    async with peer(agent_app, "agentserver") as agent_url:
        runtime_app = FastAPI()

        @runtime_app.post("/api/session/route")
        async def route(request: Request):
            record(request)
            return {"rawdata": {
                "pod_id": "test-pod",
                "pod_sse_url": agent_url,
                "mtls_deployment_id": gateway.mtls_deployment_id,
                "mtls_binding_id": gateway.mtls_binding_id,
                "mtls_binding_epoch": gateway.mtls_binding_epoch,
            }}

        @runtime_app.post("/api/session/config_refresh")
        async def config_refresh(request: Request):
            record(request)
            return {"ok": True}

        async with peer(runtime_app, "runtime") as runtime_url:
            monkeypatch.setenv("GATEWAY_RUNTIME_MANAGER_URL", runtime_url)
            client = RuntimeRoutedAgentClient()
            try:
                result = await client._control.route(
                    session_id="s", group_id="g", bot_id="b", request_id="r",
                )
                await client._http.connect(result.pod_sse_url)
                await _request_agentserver_refresh()
                with pytest.raises(LinkProfileError, match="binding and role"):
                    await client._http.connect(runtime_url)
            finally:
                await client.disconnect()

    assert received == ["/api/session/route", "/api/v1/health", "/api/session/config_refresh"]


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
@pytest.mark.parametrize("error_type", [LinkProfileError, RuntimeError])
async def test_runtime_extension_with_unusable_link_identity(mode, error_type, monkeypatch, caplog):
    from openjiuwen_runtime.foundation.security import link_profile

    from agent_gateway.extensions.runtime_management_extension.extension import register_extensions

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    load_identity = Mock(side_effect=error_type("cannot open certificate mount"))
    monkeypatch.setattr(link_profile, "load_service_identity", load_identity)
    registry = Mock()

    if mode == "enforce":
        with pytest.raises(error_type, match="cannot open certificate mount"):
            await register_extensions(registry)
        registry.register_agent_server_client.assert_not_called()
    else:
        [extension] = await register_extensions(registry)
        try:
            registry.register_agent_server_client.assert_called_once_with(extension)
        finally:
            await extension.shutdown()

    if mode == "off":
        load_identity.assert_not_called()
    else:
        load_identity.assert_called_once_with("gateway")
    assert ("link mTLS observe preflight failed" in caplog.text) == (mode == "observe")


@pytest.mark.parametrize("client_name", ["runtime", "agentserver"])
@pytest.mark.parametrize(
    ("edition", "runtime_profile", "mode", "reject"),
    [
        ("enterprise", "", "enforce", True),
        ("enterprise", "", "", False),
        ("enterprise", "", "off", False),
        ("enterprise", "", "observe", False),
        ("personal", "", "enforce", False),
        ("", "agentos", "enforce", False),
    ],
    ids=["enterprise-enforce", "enterprise-default", "enterprise-off", "enterprise-observe", "personal", "agentos"],
)
def test_direct_http_clients_require_link_profile_in_enforce(
    client_name, edition, runtime_profile, mode, reject, monkeypatch,
):
    from agent_gateway.enterprise.plane import EnterprisePlaneError
    from agent_gateway.southbound.control.runtime import RuntimeSessionRouteClient
    from agent_gateway.southbound.data.http_sse import HttpSseConnection

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", runtime_profile)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    client_type = {"runtime": RuntimeSessionRouteClient, "agentserver": HttpSseConnection}[client_name]
    http_client = AsyncMock(spec=httpx.AsyncClient)
    if reject:
        with pytest.raises(EnterprisePlaneError, match="requires a Gateway link profile"):
            client_type(http_client=http_client)
    else:
        assert isinstance(client_type(http_client=http_client), client_type)


async def test_managed_data_transport_rejects_unbound_http_target_before_connect(monkeypatch):
    from agent_gateway.enterprise.plane import EnterprisePlaneError
    from agent_gateway.southbound.contracts import ConnectionTarget, TransportKind
    from agent_gateway.southbound.data.http_sse import HttpSseConnection
    from agent_gateway.southbound.data.transport import AgentDataTransport

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    connect = AsyncMock()
    monkeypatch.setattr(HttpSseConnection, "connect", connect)
    transport = AgentDataTransport()
    target = ConnectionTarget(transport=TransportKind.HTTP_SSE, endpoint="https://agentserver.invalid")

    with pytest.raises(EnterprisePlaneError, match="requires a Gateway link profile"):
        await transport._open(target)
    connect.assert_not_awaited()


@pytest.mark.parametrize(
    ("edition", "mode", "runtime_profile", "path", "status"),
    [
        ("enterprise", "off", "", "/api/v1/health", 200),
        ("personal", "", "", "/not-found", 404),
        ("personal", "enforce", "", "/not-found", 404),
        ("", "", "agentos", "/not-found", 404),
    ],
    ids=["enterprise-off", "personal-default", "personal-enforce", "agentos-default"],
)
async def test_web_channel_keeps_http_and_websocket_without_mtls(
    edition, mode, runtime_profile, path, status, monkeypatch,
):
    from agent_gateway.channel_manager.web import web_channel_app

    async def websocket_probe(channel, websocket):
        await websocket.accept()
        await websocket.send_text("connected")
        await websocket.close()

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", runtime_profile)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_PROFILE", "/unused-gateway-profile")
    monkeypatch.setattr("agent_gateway.auth.remote_config.warm_up_in_background", lambda: None)
    monkeypatch.setattr(web_channel_app, "_serve_channel_websocket", websocket_probe)
    async with _running_web_channel(monkeypatch) as (authority, _):
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(f"http://{authority}{path}")).status_code == status
            if edition == "enterprise":
                readiness = f"http://{authority}/api/v1/health/agent-rpc"
                monkeypatch.delenv("JIUWENSWARM_AGENT_RPC_TOKEN", raising=False)
                assert (await client.get(readiness)).status_code == 503
                monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "short")
                assert (await client.get(readiness)).status_code == 503
                monkeypatch.setenv("JIUWENSWARM_AGENT_RPC_TOKEN", "ab" * 32)
                response = await client.get(readiness)
                assert response.status_code == 200
                assert response.json() == {"ok": True}
        async with connect(f"ws://{authority}/ws") as websocket:
            assert await asyncio.wait_for(websocket.recv(), 5) == "connected"
            await asyncio.wait_for(websocket.wait_closed(), 5)
            assert websocket.close_code == 1000


@pytest.fixture
async def gateway_database(tmp_path, monkeypatch):
    from agent_gateway.enterprise.db.database import Database
    from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_DB_TYPE", "sqlite")
    monkeypatch.setenv("GATEWAY_REPLICAS", "1")
    monkeypatch.setenv("GATEWAY_EPHEMERAL_BACKEND", "memory")
    handler = SQLiteHandler(str(tmp_path / "gateway.db"))
    await handler.connect()
    database = Database()
    database._handler = handler
    database.tables_registered = True
    monkeypatch.setattr(Database, "_current", database)
    try:
        yield handler
    finally:
        await database.close()


@pytest.mark.parametrize("session_map_repository", [True, False])
async def test_enforced_startup_requires_database_binding_without_profile_marker(
    gateway_profile, link_bundle, gateway_database, session_map_repository, monkeypatch,
):
    from agent_gateway.storage_assembly.setup import start_gateway_storage, teardown_gateway_storage_repositories
    from openjiuwen_runtime.foundation.security.link_material_store import migrate, public_values

    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    profile = json.loads(gateway_profile.read_text())
    del profile["persistence"]
    gateway_profile.write_text(json.dumps(profile))
    config = {"gateway": {"storage": {"repositories": False, "session_map_repository": session_map_repository}}}
    engine = gateway_database.get_engine()
    table = await migrate(engine)

    with pytest.raises(LinkProfileError, match="no authorized database state"):
        await start_gateway_storage(config)

    row = public_values(link_bundle, "gateway")
    async with engine.begin() as connection:
        await connection.execute(table.insert().values(**row, created_at=row["updated_at"]))
    context = await start_gateway_storage(config)
    assert context is not None
    await teardown_gateway_storage_repositories(context)
    async with engine.connect() as connection:
        assert (await connection.execute(table.select())).first() is not None


async def test_enterprise_mtls_off_accepts_database_without_binding(gateway_database, monkeypatch):
    from agent_gateway.storage_assembly.db_connection import GatewayDbConnection

    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    connection = GatewayDbConnection()
    assert await connection.ensure_ready() is gateway_database
    await connection.close()
