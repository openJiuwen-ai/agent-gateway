# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the enterprise Gateway listener and certificate binding at startup."""

import asyncio
import json
import ssl
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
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
    return issue_bundle(mtls_deployment_id="gateway-test", endpoints={}, sans={"gateway": [_HOST]})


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
async def _running_web_channel():
    channel = WebChannel(WebChannelConfig(enabled=True, host=_HOST, port=0), RobotMessageRouter())
    task = asyncio.create_task(channel.start())
    try:
        await asyncio.wait_for(channel.wait_ready(), 10)
        host, port = channel._listener.bound_addresses[0]
        yield f"{host}:{port}"
    finally:
        await channel.stop()
        await asyncio.wait_for(task, 10)


async def test_enforced_web_channel_uses_mtls_on_the_shared_port(
    gateway_profile, link_bundle, tmp_path, monkeypatch,
):
    from agent_gateway.channel_manager.web import web_channel_app, web_http_routes

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    monkeypatch.setattr("agent_gateway.auth.remote_config.warm_up_in_background", lambda: None)
    web, web_ssl = _client_profile(link_bundle, "web-server", tmp_path)
    manager, manager_ssl = _client_profile(link_bundle, "manager", tmp_path)
    user_rpc = AsyncMock(return_value=JSONResponse({"ok": True}))
    websocket_handler = AsyncMock()
    monkeypatch.setattr(web_http_routes, "_unary", user_rpc)
    monkeypatch.setattr(web_channel_app, "_serve_channel_websocket", websocket_handler)

    async with _running_web_channel() as authority:
        base_url = f"https://{authority}"
        async with httpx.AsyncClient(
            base_url=base_url, verify=web_ssl, headers=web.headers(), trust_env=False,
        ) as client:
            assert (await client.get("/api/v1/agent-templates")).status_code == 200
            assert (await client.get("/api/v1/agent-templates/template-1")).status_code == 200
            assert (await client.post("/api/v1/agent-templates", json={})).status_code == 403
            assert (await client.patch("/api/v1/agent-templates/template-1", json={})).status_code == 403
            assert (await client.delete("/api/v1/agent-templates/template-1")).status_code == 403
        async with httpx.AsyncClient(
            base_url=base_url, verify=manager_ssl, headers=manager.headers(), trust_env=False,
        ) as client:
            assert (await client.get("/api/v1/package-allowlists/catalog")).status_code == 200
            assert (await client.get("/api/v1/agent-templates")).status_code == 403
        async with httpx.AsyncClient(
            base_url=base_url, verify=ssl.create_default_context(cafile=web.ca_file), trust_env=False,
        ) as client:
            with pytest.raises(httpx.TransportError):
                await client.get("/api/v1/ready")
        with pytest.raises(InvalidStatusCode) as upgrade:
            async with connect(f"wss://{authority}/ws", ssl=web_ssl, extra_headers=web.headers()):
                pytest.fail("the enterprise mTLS listener upgraded to WebSocket")
        assert upgrade.value.status_code == 404

    assert user_rpc.await_count == 2
    websocket_handler.assert_not_awaited()


@pytest.mark.parametrize(
    ("edition", "mode", "path", "status"),
    [("enterprise", "off", "/api/v1/health", 200), ("personal", "enforce", "/not-found", 404)],
)
async def test_web_channel_keeps_http_and_websocket_without_mtls(edition, mode, path, status, monkeypatch):
    from agent_gateway.channel_manager.web import web_channel_app

    async def websocket_probe(channel, websocket):
        await websocket.accept()
        await websocket.send_text("connected")

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_PROFILE", "/unused-gateway-profile")
    monkeypatch.setattr("agent_gateway.auth.remote_config.warm_up_in_background", lambda: None)
    monkeypatch.setattr(web_channel_app, "_serve_channel_websocket", websocket_probe)
    async with _running_web_channel() as authority:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert (await client.get(f"http://{authority}{path}")).status_code == status
        async with connect(f"ws://{authority}/ws") as websocket:
            assert await asyncio.wait_for(websocket.recv(), 5) == "connected"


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
    database = SimpleNamespace(ensure_ready=AsyncMock(return_value=handler), close=AsyncMock())
    monkeypatch.setattr(Database, "_current", database)
    try:
        yield handler
    finally:
        await handler.disconnect()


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


async def test_enterprise_mtls_off_accepts_database_without_binding(gateway_database, monkeypatch):
    from agent_gateway.storage_assembly.db_connection import GatewayDbConnection

    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    connection = GatewayDbConnection()
    assert await connection.ensure_ready() is gateway_database
