# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real TLS handshakes on Web and web-proxy listeners."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request, WebSocket
from websockets.exceptions import InvalidHandshake, InvalidStatusCode
from websockets.legacy.client import connect

from agent_gateway.common.security.link_tls import ServerTLS
from agent_gateway.transport.uvicorn_listener import UvicornListener
from tests._support.tls_pki import CLIENT_AUTH, Issued, TlsPki

# A rejected client certificate or a plaintext request surfaces as either kind.
_REFUSED = (OSError, InvalidHandshake, httpx.TransportError)
_TEST_NET_IP = str(ipaddress.ip_address(0xC000020A))


def _trusting(pki: TlsPki, certificate: Issued | None = None) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=pki.ca)
    if certificate is not None:
        context.load_cert_chain(certificate.cert, certificate.key)
    return context


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/probe")
    async def probe(request: Request) -> dict[str, str]:
        return {"scheme": request.url.scheme}

    @app.websocket("/ws")
    async def websocket(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("ready")
        await ws.close()

    return app


@asynccontextmanager
async def _web_listener(context: ssl.SSLContext | None) -> AsyncIterator[str]:
    listener = UvicornListener(
        _app(), host="127.0.0.1", port=0, ws_per_message_deflate=False, ssl_context=context,
    )
    try:
        await asyncio.wait_for(listener.start(), 5)
        host, port = listener.bound_addresses[0]
        yield f"{host}:{port}"
    finally:
        await asyncio.wait_for(listener.stop(), 10)


async def _get(url: str, verify: ssl.SSLContext | bool) -> httpx.Response:
    async with httpx.AsyncClient(verify=verify, timeout=5, trust_env=False) as client:
        return await client.get(url)


async def test_web_listener_serves_https_and_wss_only(pki: TlsPki) -> None:
    server = pki.issue("server")
    context = ServerTLS("web", server.cert, server.key).ssl_context(host="127.0.0.1")
    async with _web_listener(context) as address:
        response = await _get(f"https://{address}/probe", _trusting(pki))
        assert response.json() == {"scheme": "https"}
        async with connect(f"wss://{address}/ws", ssl=_trusting(pki)) as ws:
            assert await ws.recv() == "ready"
        with pytest.raises(_REFUSED):
            await _get(f"http://{address}/probe", True)
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await _get(f"https://{address}/probe", True)


async def test_web_listener_shares_port_and_lifespan_for_mtls_and_plaintext(pki: TlsPki) -> None:
    events = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        events.append("startup")
        yield
        events.append("shutdown")

    app = _app()
    app.router.lifespan_context = lifespan
    server = pki.issue("server")
    client = _trusting(pki, pki.issue("client", usages=(CLIENT_AUTH,)))
    tls_host, plain_host = "127.0.0.1", "127.0.0.2"
    listener = UvicornListener(
        app, host=tls_host, plaintext_host=plain_host, port=0, ws_per_message_deflate=False,
        ssl_context=ServerTLS("web", server.cert, server.key, pki.ca).ssl_context(host=tls_host),
    )
    try:
        await asyncio.wait_for(listener.start(), 5)
        addresses = listener.bound_addresses
        port = addresses[0][1]
        assert set(addresses) == {(tls_host, port), (plain_host, port)}
        assert events == ["startup"]

        secure, plain = await asyncio.gather(
            _get(f"https://{tls_host}:{port}/probe", client),
            _get(f"http://{plain_host}:{port}/probe", True),
        )
        assert secure.json() == {"scheme": "https"}
        assert plain.json() == {"scheme": "http"}
        async with connect(f"wss://{tls_host}:{port}/ws", ssl=client) as wss:
            assert await wss.recv() == "ready"
        async with connect(f"ws://{plain_host}:{port}/ws") as ws:
            assert await ws.recv() == "ready"
        with pytest.raises(_REFUSED):
            await _get(f"https://{tls_host}:{port}/probe", _trusting(pki))
        with pytest.raises(_REFUSED):
            await _get(f"http://{tls_host}:{port}/probe", True)
    finally:
        await asyncio.wait_for(listener.stop(), 10)

    assert events == ["startup", "shutdown"]
    for host, port in addresses:
        socket.create_server((host, port)).close()


async def test_both_web_listeners_enforce_the_same_handshake_auth(pki: TlsPki) -> None:
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    server = pki.issue("server")
    tls_host, plain_host = "127.0.0.1", "127.0.0.2"
    config = WebChannelConfig(
        enabled=True, host=tls_host, plaintext_host=plain_host, port=0,
        ssl_context=ServerTLS("web", server.cert, server.key).ssl_context(host=tls_host),
    )
    channel = WebChannel(config, RobotMessageRouter())
    channel.set_handshake_auth(lambda **kwargs: SimpleNamespace(success=False))
    task = asyncio.create_task(channel.start())
    try:
        await asyncio.wait_for(channel.wait_ready(), 15)
        port = channel._listener.bound_addresses[0][1]
        for url, context in (
            (f"wss://{tls_host}:{port}/ws", _trusting(pki)),
            (f"ws://{plain_host}:{port}/ws", None),
        ):
            with pytest.raises(InvalidStatusCode) as exc:
                async with connect(url, ssl=context, open_timeout=5):
                    pytest.fail("unauthorized connection upgraded")
            assert exc.value.status_code == 401
    finally:
        await asyncio.wait_for(channel.stop(), 10)
        await asyncio.wait_for(task, 5)


async def test_occupied_plaintext_port_fails_readiness_and_releases_tls_port(pki: TlsPki) -> None:
    tls_host, plain_host = "127.0.0.1", "127.0.0.2"
    server = pki.issue("server")
    context = ServerTLS("web", server.cert, server.key).ssl_context(host=tls_host)
    with socket.create_server((plain_host, 0)) as occupied:
        port = occupied.getsockname()[1]
        listener = UvicornListener(
            _app(), host=tls_host, port=port, plaintext_host=plain_host,
            ws_per_message_deflate=False, ssl_context=context,
        )
        try:
            with pytest.raises(OSError) as exc:
                await asyncio.wait_for(listener.start(), 15)
            assert exc.value.errno == errno.EADDRINUSE
            with pytest.raises(OSError):
                await asyncio.wait_for(listener.wait_ready(), 1)
            socket.create_server((tls_host, port)).close()
        finally:
            await asyncio.wait_for(listener.stop(), 10)


async def test_web_listener_client_certificate_required_and_optional(pki: TlsPki) -> None:
    server = pki.issue("server")
    client = pki.issue("client", usages=(CLIENT_AUTH,))
    required = ServerTLS("web", server.cert, server.key, pki.ca, "required").ssl_context(host="127.0.0.1")
    async with _web_listener(required) as address:
        assert (await _get(f"https://{address}/probe", _trusting(pki, client))).status_code == 200
        with pytest.raises(_REFUSED):
            await _get(f"https://{address}/probe", _trusting(pki))
    optional = ServerTLS("web", server.cert, server.key, pki.ca, "optional").ssl_context(host="127.0.0.1")
    async with _web_listener(optional) as address:
        assert (await _get(f"https://{address}/probe", _trusting(pki, client))).status_code == 200
        assert (await _get(f"https://{address}/probe", _trusting(pki))).status_code == 200


async def test_optional_mode_still_rejects_certificates_from_other_cas(pki: TlsPki, tmp_path: Path) -> None:
    server = pki.issue("server")
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    foreign = TlsPki(other_dir, name="other").issue("foreign", usages=(CLIENT_AUTH,))
    optional = ServerTLS("web", server.cert, server.key, pki.ca, "optional").ssl_context(host="127.0.0.1")
    async with _web_listener(optional) as address:
        with pytest.raises(_REFUSED):
            await _get(f"https://{address}/probe", _trusting(pki, foreign))


async def test_web_proxy_ports_use_one_way_tls_when_web_requires_client_certificate(pki: TlsPki) -> None:
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
        _start_listener,
        _stop_bindings,
    )

    server = pki.issue("server")
    required = ServerTLS("web", server.cert, server.key, pki.ca).ssl_context(host="127.0.0.1")
    one_way = ServerTLS("web", server.cert, server.key, pki.ca).ssl_context(
        host="127.0.0.1", verify_clients=False,
    )
    channel = SimpleNamespace(
        config=SimpleNamespace(ssl_context=required, web_proxy_listener_ssl_context=one_way),
        web_proxy_enabled=False,
    )
    binding = await _start_listener(channel, "demo", 0, "127.0.0.1")
    try:
        port = binding.listener.bound_addresses[0][1]
        # A browser has no client certificate; 19000's mTLS must not leak here.
        response = await _get(f"https://127.0.0.1:{port}/", _trusting(pki))
        assert response.status_code == 404
    finally:
        await _stop_bindings([binding])


async def test_web_proxy_shares_a_dynamic_port_for_plaintext_vip_and_local_tls(
    monkeypatch: pytest.MonkeyPatch, pki: TlsPki, unused_tcp_port: int,
) -> None:
    from agent_gateway.application.web import web_plaintext_host
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import WebProxyChannelConfig
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import WebPortManager
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    loopback = ipaddress.IPv4Address(socket.INADDR_LOOPBACK)
    tls_host, node_host, vip = str(loopback), str(loopback + 1), str(loopback + 2)
    monkeypatch.setenv("AGENT_GATEWAY_WEB_PLAINTEXT_HOST", node_host)
    server = pki.issue("server", hosts=(tls_host, vip))
    tls = ServerTLS("web", server.cert, server.key, pki.ca)
    config = WebChannelConfig(
        enabled=True, host=tls_host, plaintext_host=web_plaintext_host(tls_host, tls_enabled=tls.enabled),
        ssl_context=tls.ssl_context(host=tls_host),
        web_proxy_listener_ssl_context=tls.ssl_context(host=tls_host, verify_clients=False),
    )
    channel = WebChannel(config, RobotMessageRouter())
    channel.web_proxy_enabled = True
    channel.web_proxy_auth_enabled = False
    channel.web_proxy_config = WebProxyChannelConfig(
        enabled=True, auth_enabled=False, listen_host=vip, advertise_host=vip,
    )
    manager = WebPortManager(channel)
    port = unused_tcp_port
    client = _trusting(pki)
    async with _web_listener(None) as upstream:
        async def resolve(_user_id: str, _agent_type: str, protocol: str) -> str:
            return f"{protocol}://{upstream}"

        channel.web_resolver = resolve
        try:
            await manager.reconcile({"demo": port})
            assert manager.port_for("demo") == port
            # Only the main Web port uses the node address. The proxy uses the VIP.
            socket.create_server((node_host, port)).close()
            plain, secure = await asyncio.gather(
                _get(f"http://{vip}:{port}/probe?user_id=u", True),
                _get(f"https://{tls_host}:{port}/probe?user_id=u", client),
            )
            assert plain.status_code == secure.status_code == 200
            for url, context in (
                (f"ws://{vip}:{port}/ws?user_id=u", None),
                (f"wss://{tls_host}:{port}/ws?user_id=u", client),
            ):
                async with connect(url, ssl=context, open_timeout=5) as ws:
                    assert await asyncio.wait_for(ws.recv(), 5) == "ready"
            with pytest.raises(_REFUSED):
                await _get(f"http://{tls_host}:{port}/", True)
            with pytest.raises(_REFUSED):
                await _get(f"https://{vip}:{port}/", client)

            await manager.reconcile({})
            assert manager.port_for("demo") is None
            for host in (tls_host, vip):
                socket.create_server((host, port)).close()
        finally:
            await manager.close_all()


async def test_web_proxy_ports_reuse_the_web_certificate(pki: TlsPki) -> None:
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
        _start_listener,
        _stop_bindings,
        build_web_url,
    )

    server = pki.issue("server")
    context = ServerTLS("web", server.cert, server.key).ssl_context(host="127.0.0.1")
    channel = SimpleNamespace(config=SimpleNamespace(ssl_context=context), web_proxy_enabled=False)
    binding = await _start_listener(channel, "demo", 0, "127.0.0.1")
    try:
        port = binding.listener.bound_addresses[0][1]
        response = await _get(f"https://127.0.0.1:{port}/", _trusting(pki))
        assert response.status_code == 404
        with pytest.raises(_REFUSED):
            await _get(f"http://127.0.0.1:{port}/", True)
    finally:
        await _stop_bindings([binding])
    assert build_web_url(host="h", port=1, user_id="u", secure=True).startswith("https://h:1/")
    assert build_web_url(host="h", port=1, user_id="u").startswith("http://h:1/")


async def test_listener_certificate_errors_stop_startup_before_any_connection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from unittest.mock import AsyncMock, Mock

    from agent_gateway.application import single
    from agent_gateway.common.security.link_tls import LinkTLSError

    monkeypatch.setenv("AGENT_GATEWAY_WEB_TLS_CERT_FILE", str(tmp_path / "server.pem"))
    monkeypatch.delenv("AGENT_GATEWAY_WEB_TLS_KEY_FILE", raising=False)
    assemble_services = AsyncMock()
    monkeypatch.setattr(single, "assemble_services", assemble_services)
    from agent_gateway.startup.startup_context import StartupContext
    ctx = StartupContext(
        agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=asyncio.Event(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=SimpleNamespace(),
        connect_with_retry=AsyncMock(),
    )
    with pytest.raises(LinkTLSError, match="AGENT_GATEWAY_WEB_TLS_KEY_FILE"):
        await single.run_single(ctx)
    assemble_services.assert_not_called()


def test_advertised_gateway_urls_follow_the_web_certificate(monkeypatch: pytest.MonkeyPatch, pki: TlsPki) -> None:
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import _forward_ws_headers
    from agent_gateway.common.config_panel.config_set_handlers import build_external_cli_publish_url

    for name in ("CERT_FILE", "KEY_FILE", "CA_FILE", "CLIENT_AUTH"):
        monkeypatch.delenv(f"AGENT_GATEWAY_WEB_TLS_{name}", raising=False)
    monkeypatch.setenv("WEB_HOST", _TEST_NET_IP)
    monkeypatch.setenv("GATEWAY_HOST", _TEST_NET_IP)
    monkeypatch.setenv("WEB_PORT", "19000")
    assert build_external_cli_publish_url() == f"ws://{_TEST_NET_IP}:19000/ws"
    assert _forward_ws_headers({})["Origin"] == f"http://{_TEST_NET_IP}:19000"
    server = pki.issue("server", hosts=(_TEST_NET_IP,))
    monkeypatch.setenv("AGENT_GATEWAY_WEB_TLS_CERT_FILE", server.cert)
    monkeypatch.setenv("AGENT_GATEWAY_WEB_TLS_KEY_FILE", server.key)
    assert build_external_cli_publish_url() == f"wss://{_TEST_NET_IP}:19000/ws"
    assert _forward_ws_headers({})["Origin"] == f"https://{_TEST_NET_IP}:19000"
