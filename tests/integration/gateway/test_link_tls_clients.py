# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Outbound links present the Gateway certificate and trust only the configured CA."""

from __future__ import annotations

import asyncio
import json
import ssl
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import aiohttp
import pytest
import pytest_asyncio
from fastapi import FastAPI, WebSocket
from fastapi.responses import PlainTextResponse, RedirectResponse

from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import _same_peer, new_web_proxy_client_session
from agent_gateway.common.etcd.client import EtcdError, EtcdJsonClient, etcd_ssl_context
from agent_gateway.common.security.link_tls import ClientTLS, LinkTLSError, ServerTLS
from agent_gateway.extensions.adx.config import load_router_config
from agent_gateway.extensions.adx.router_client import AdxRouterClient
from agent_gateway.extensions.adx.ssh_relay import AdxSshRelay
from agent_gateway.extensions.agentos.agentos_router.agentos_authenticator import AgentOSAuthenticator
from agent_gateway.extensions.agentos.agentos_router.registry_client import RegistryClient, RegistryConfig
from agent_gateway.extensions.agentos.config_updater.service import ConfigUpdaterService
from agent_gateway.extensions.agentos.registry_watcher.service import RegistryWatcherService
from agent_gateway.extensions.auth.credential_authenticator import AuthContext
from agent_gateway.extensions.manager import ExtensionManager
from agent_gateway.cron.storage.etcd_store import EtcdCronJobStore
from agent_gateway.southbound.orchestration.assembly import assemble_client
from agent_gateway.transport.uvicorn_listener import UvicornListener


def _client_profile(*, enterprise: bool):
    from agent_gateway.startup.deployment_profile import DeploymentProfile

    return DeploymentProfile(
        edition="enterprise" if enterprise else "personal",
        runtime_profile="",
        client_mode="websocket",
        agent_client_type="websocket",
        shared_directory_layout=not enterprise,
        requires_initial_connection=True,
        agent_client_mode="websocket",
    )
from tests._support.tls_pki import CLIENT_AUTH, TlsPki

_LINKS = ("ADX", "AGENT_SERVER", "ETCD", "REGISTRY", "AUTH_SERVICE")


def test_web_proxy_same_peer_accepts_implicit_default_port() -> None:
    current = SimpleNamespace(host="gateway.example", port=None)
    assert _same_peer(urlsplit("https://gateway.example/login"), current)
    assert _same_peer(urlsplit("https://gateway.example:443/login"), current)
    assert not _same_peer(urlsplit("https://gateway.example:444/login"), current)


@pytest.fixture(autouse=True)
def _no_tls_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for link in _LINKS:
        for name in ("CA_FILE", "CERT_FILE", "KEY_FILE"):
            monkeypatch.delenv(f"AGENT_GATEWAY_{link}_TLS_{name}", raising=False)


def _use_gateway_certificate(monkeypatch: pytest.MonkeyPatch, pki: TlsPki, link: str) -> None:
    client = pki.issue(f"gateway-{link.lower()}", usages=(CLIENT_AUTH,))
    monkeypatch.setenv(f"AGENT_GATEWAY_{link}_TLS_CA_FILE", pki.ca)
    monkeypatch.setenv(f"AGENT_GATEWAY_{link}_TLS_CERT_FILE", client.cert)
    monkeypatch.setenv(f"AGENT_GATEWAY_{link}_TLS_KEY_FILE", client.key)


def _upstream_app() -> FastAPI:
    """Stands in for etcd, Registry 4003, Manager auth and the ADX ingress."""
    app = FastAPI()

    @app.post("/v3/kv/range")
    async def etcd_range() -> dict:
        return {"header": {"revision": "7"}, "kvs": []}

    @app.get("/api/images")
    async def images() -> list:
        return []

    @app.post("/api/v1/auth/verify")
    async def verify() -> dict:
        return {"data": {"valid": True, "user_id": "alice"}}

    @app.get("/web")
    async def web() -> PlainTextResponse:
        return PlainTextResponse("upstream")

    @app.websocket("/agent")
    async def agent(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text(json.dumps({"type": "event", "event": "connection.ack", "payload": {}}))
        with suppress(Exception):
            await ws.receive_text()

    @app.websocket("/redirect")
    async def redirect(ws: WebSocket) -> None:
        await ws.send_denial_response(RedirectResponse("ws://127.0.0.1:1/agent", status_code=302))

    @app.websocket("/relative-redirect")
    async def relative_redirect(ws: WebSocket) -> None:
        await ws.send_denial_response(RedirectResponse("/agent", status_code=302))

    @app.websocket("/other-peer-redirect")
    async def other_peer_redirect(ws: WebSocket) -> None:
        await ws.send_denial_response(RedirectResponse("wss://127.0.0.1:1/agent", status_code=302))

    return app


@pytest_asyncio.fixture
async def upstream(pki: TlsPki) -> AsyncIterator[str]:
    """HTTPS/WSS server that requires a client certificate from the test CA."""
    server = pki.issue("upstream")
    context = ServerTLS("web", server.cert, server.key, pki.ca).ssl_context(host="127.0.0.1")
    listener = UvicornListener(
        _upstream_app(), host="127.0.0.1", port=0, ws_per_message_deflate=False, ssl_context=context,
    )
    await asyncio.wait_for(listener.start(), 5)
    host, port = listener.bound_addresses[0]
    try:
        yield f"https://{host}:{port}"
    finally:
        await asyncio.wait_for(listener.stop(), 10)


@pytest_asyncio.fixture
async def upstream_one_way(pki: TlsPki) -> AsyncIterator[str]:
    """HTTPS/WSS server that only proves its own identity."""
    server = pki.issue("upstream-one-way")
    context = ServerTLS("web", server.cert, server.key).ssl_context(
        host="127.0.0.1", verify_clients=False,
    )
    listener = UvicornListener(
        _upstream_app(), host="127.0.0.1", port=0, ws_per_message_deflate=False, ssl_context=context,
    )
    await asyncio.wait_for(listener.start(), 5)
    host, port = listener.bound_addresses[0]
    try:
        yield f"https://{host}:{port}"
    finally:
        await asyncio.wait_for(listener.stop(), 10)


@pytest.mark.parametrize("enterprise", [False, True])
async def test_agent_server_client_presents_gateway_certificate(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, upstream: str, enterprise: bool,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "AGENT_SERVER")
    wss_url = upstream.replace("https://", "wss://") + "/agent"
    agent = assemble_client(
        None, profile=_client_profile(enterprise=enterprise), uri=wss_url,
        ssl_context=ClientTLS.from_env("agent_server").ssl_context(wss_url),
    )
    try:
        await agent.connect(wss_url)
        assert agent.server_ready
    finally:
        await agent.disconnect()


@pytest.mark.parametrize("enterprise", [False, True])
async def test_agent_server_client_one_way_tls_trusts_gateway_ca(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, upstream_one_way: str, enterprise: bool,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "AGENT_SERVER")
    monkeypatch.delenv("AGENT_GATEWAY_AGENT_SERVER_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("AGENT_GATEWAY_AGENT_SERVER_TLS_KEY_FILE", raising=False)
    wss_url = upstream_one_way.replace("https://", "wss://") + "/agent"
    agent = assemble_client(
        None, profile=_client_profile(enterprise=enterprise), uri=wss_url,
        ssl_context=ClientTLS.from_env("agent_server").ssl_context(wss_url),
    )
    try:
        await agent.connect(wss_url)
        assert agent.server_ready
    finally:
        await agent.disconnect()


def test_agent_server_tls_rejects_plaintext_url(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "AGENT_SERVER")
    with pytest.raises(LinkTLSError, match="not https:// or wss://"):
        ClientTLS.from_env("agent_server").ssl_context("ws://127.0.0.1:19002")


async def test_etcd_client_presents_gateway_certificate(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, upstream: str,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "ETCD")
    client = EtcdJsonClient([upstream], ssl_context=etcd_ssl_context([upstream]))
    plain = EtcdJsonClient([upstream])
    try:
        assert (await client.range(b"key")).revision == 7
        with pytest.raises(EtcdError):
            await plain.range(b"key")
    finally:
        await client.aclose()
        await plain.aclose()


def test_etcd_consumers_refuse_plaintext_endpoints_when_tls_is_configured(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "ETCD")
    endpoints = ["https://127.0.0.1:32379", "127.0.0.1:32380"]
    with pytest.raises(LinkTLSError, match="http://127.0.0.1:32380"):
        EtcdCronJobStore(endpoints=endpoints)
    with pytest.raises(LinkTLSError):
        ConfigUpdaterService(etcd_endpoints=endpoints, config={})
    with pytest.raises(LinkTLSError):
        RegistryWatcherService(etcd_endpoints=endpoints, on_desired=AsyncMock())
    with pytest.raises(LinkTLSError, match="requires valid HTTPS endpoints"):
        etcd_ssl_context(["wss://127.0.0.1:32379"])


async def test_registry_and_auth_clients_present_gateway_certificate(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, upstream: str,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "REGISTRY")
    _use_gateway_certificate(monkeypatch, pki, "AUTH_SERVICE")
    registry = RegistryClient(
        RegistryConfig(endpoint=upstream), ssl_context=ClientTLS.from_env("registry").ssl_context(upstream),
    )
    auth = AgentOSAuthenticator(
        upstream, ssl_context=ClientTLS.from_env("auth_service").ssl_context(upstream),
    )
    try:
        assert await registry.list_images() == []
        result = await auth.authenticate(AuthContext(credentials={"token": "t"}))
        assert result.success and result.user_id == "alice"
    finally:
        await registry.close()
        await auth.aclose()
    assert auth._auth_client.is_closed


def _adx_config(monkeypatch: pytest.MonkeyPatch, ingress_url: str, workspace_root: Path, **overrides):
    monkeypatch.setenv("TEST_ADX_KEY", "platform-secret")
    settings = {"ingress_url": ingress_url, "tenant": "appliance", "token_env": "TEST_ADX_KEY",
                "connect_timeout_seconds": 5, **overrides}
    return load_router_config({"gateway": {
        "agent_client": {"type": "agentos_router", "agent_namespace": "test"},
        "adx": settings, "agentos": {"workspace_root": str(workspace_root)},
    }})


async def test_adx_ingress_tls_reaches_control_agent_and_web_proxy(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, upstream: str, tmp_path: Path,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "ADX")
    router = AdxRouterClient(_adx_config(monkeypatch, upstream, tmp_path))
    agent = router._ws_pool._factory()
    try:
        assert (await router._control.http.get(f"{upstream}/web")).text == "upstream"
        with pytest.raises(ValueError, match="requires a wss:// URL"):
            await agent.connect(upstream.replace("https://", "ws://") + "/agent")
        await agent.connect(upstream.replace("https://", "wss://") + "/agent")
        assert agent.server_ready
        async with new_web_proxy_client_session(ssl_context=router.ingress_ssl_context) as session:
            with pytest.raises(aiohttp.ClientConnectionError, match="TLS requires an HTTPS or WSS URL"):
                await session.get("http://127.0.0.1:1/web")
            async with session.get(f"{upstream}/web") as response:
                assert await response.text() == "upstream"
            async with session.ws_connect(upstream.replace("https://", "wss://") + "/agent") as ws:
                assert json.loads((await ws.receive()).data)["event"] == "connection.ack"
            with pytest.raises(aiohttp.ClientConnectionError, match="TLS redirect to plaintext refused"):
                async with session.ws_connect(upstream.replace("https://", "wss://") + "/redirect"):
                    pass
            with pytest.raises(aiohttp.ClientConnectionError, match="different peer refused"):
                async with session.ws_connect(upstream.replace("https://", "wss://") + "/other-peer-redirect"):
                    pass
            async with session.ws_connect(upstream.replace("https://", "wss://") + "/relative-redirect") as ws:
                assert json.loads((await ws.receive()).data)["event"] == "connection.ack"
        assert router._ssh_relay._ssl_context is router.ingress_ssl_context
    finally:
        await agent.disconnect()
        await router.shutdown()


def test_adx_tls_settings_refuse_plaintext_ingress(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, tmp_path: Path,
) -> None:
    _use_gateway_certificate(monkeypatch, pki, "ADX")
    config = _adx_config(monkeypatch, "http://127.0.0.1:8080", tmp_path, allow_loopback_http=True)
    with pytest.raises(LinkTLSError, match="AGENT_GATEWAY_ADX_TLS"):
        AdxRouterClient(config)


async def test_extension_tls_errors_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._loaded_extensions = []
    manager.loader = SimpleNamespace(
        discover_extension_roots=lambda: [Path("agentos")],
        load_manifest=lambda path: {},
        load_extension=AsyncMock(side_effect=LinkTLSError("AGENT_GATEWAY_ADX_TLS_* is set")),
    )
    with pytest.raises(LinkTLSError, match="ADX_TLS"):
        await manager.load_all_extensions()


async def test_tls_failure_closes_loaded_extensions_and_allows_startup_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.application.services import assemble_services
    from agent_gateway.common import config
    from agent_gateway.extensions.registry import ExtensionRegistry

    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(ExtensionManager, "_setup_search_paths", lambda self: None)
    loaded = SimpleNamespace(shutdown=AsyncMock())

    async def load(manager):
        manager._loaded_extensions.append(loaded)
        raise LinkTLSError("AGENT_GATEWAY_ADX_TLS_CERT_FILE is invalid")

    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load)
    from agent_gateway.startup.deployment_profile import DeploymentProfile
    from agent_gateway.startup.startup_context import StartupContext
    profile = DeploymentProfile("personal", "", "", "websocket", requires_initial_connection=True)
    ctx = StartupContext(
        agent_server_url="ws://127.0.0.1:1", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=asyncio.Event(), config_saved_factory=lambda **kwargs: None,
        restart_gateway=lambda: None, process_start_t0=0.0, startup_import_phases=[],
        preprocessor=SimpleNamespace(), connect_with_retry=AsyncMock(),
    )
    for _ in range(2):
        with pytest.raises(LinkTLSError, match="ADX_TLS"):
            await assemble_services(profile, ctx)
        assert ExtensionRegistry._instance is None

    async def fail_close(_registry):
        raise RuntimeError("registry close failed")

    monkeypatch.setattr(ExtensionRegistry, "aclose", fail_close)
    with pytest.raises(LinkTLSError, match="ADX_TLS"):
        await assemble_services(profile, ctx)
    assert ExtensionRegistry._instance is None
    assert loaded.shutdown.await_count == 3


async def test_ssh_connect_tunnel_requires_mtls_and_verifies_ssh_host(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, tmp_path: Path,
) -> None:
    asyncssh = pytest.importorskip("asyncssh")
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key.write_private_key(str(tmp_path / "id_ed25519"))
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_bytes(b"[env-test]:2222 " + host_key.export_public_key())

    class SshServer(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, key):
            return key == client_key.convert_to_public()

    async def run(process):
        process.stdout.write("ssh-over-mtls\n")
        process.exit(0)

    ssh_server = await asyncssh.listen(
        "127.0.0.1", 0, server_factory=SshServer, server_host_keys=[host_key], process_factory=run,
    )
    accepted = []
    tasks = set()

    async def tunnel(reader, writer):
        task = asyncio.current_task()
        tasks.add(task)
        upstream_writer = None
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            assert writer.get_extra_info("ssl_object").getpeercert()
            assert request.startswith(b"CONNECT env-test:2222 HTTP/1.1\r\n")
            assert b"Authorization: Bearer platform-secret\r\n" in request
            accepted.append(request)
            upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", ssh_server.get_port())
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()

            async def pump(source, target):
                try:
                    while data := await source.read(32768):
                        target.write(data)
                        await target.drain()
                finally:
                    target.close()

            await asyncio.gather(pump(reader, upstream_writer), pump(upstream_reader, writer))
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            if upstream_writer is not None:
                upstream_writer.close()
                await upstream_writer.wait_closed()
            await writer.wait_closed()
            tasks.discard(task)

    server = pki.issue("connect-ingress")
    server_context = ServerTLS("web", server.cert, server.key, pki.ca).ssl_context(host="127.0.0.1")
    ingress = await asyncio.start_server(tunnel, "127.0.0.1", 0, ssl=server_context)
    port = ingress.sockets[0].getsockname()[1]
    config = _adx_config(monkeypatch, f"https://127.0.0.1:{port}", tmp_path, ssh_known_hosts=str(known_hosts))
    # Replace only key discovery; TLS, CONNECT, SSH authentication and host checks are real.
    _use_gateway_certificate(monkeypatch, pki, "ADX")
    context = ClientTLS.from_env("adx").ssl_context(config.ingress_url)
    relay = AdxSshRelay(config, ssl_context=context)
    monkeypatch.setattr(relay, "_resolve_client_keys", lambda user: [str(tmp_path / "id_ed25519")])
    try:
        connection = await asyncio.wait_for(relay._connect("env-test", "alice"), 5)
        try:
            assert (await connection.run("probe", check=True)).stdout == "ssh-over-mtls\n"
        finally:
            connection.close()
            await connection.wait_closed()
        assert len(accepted) == 1
        relay._ssl_context = ssl.create_default_context(cafile=pki.ca)
        with pytest.raises((OSError, asyncio.IncompleteReadError)):
            await asyncio.wait_for(relay._connect("env-test", "alice"), 5)
        assert len(accepted) == 1
        relay._ssl_context = context
        wrong_host = asyncssh.generate_private_key("ssh-ed25519")
        known_hosts.write_bytes(b"[env-test]:2222 " + wrong_host.export_public_key())
        with pytest.raises(asyncssh.HostKeyNotVerifiable):
            await asyncio.wait_for(relay._connect("env-test", "alice"), 5)
    finally:
        ingress.close()
        ssh_server.close()
        await ingress.wait_closed()
        await ssh_server.wait_closed()
        for task in tuple(tasks):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
