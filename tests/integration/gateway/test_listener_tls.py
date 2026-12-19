# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real TLS handshakes on Web and web-proxy listeners."""

from __future__ import annotations

import asyncio
import ipaddress
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request, WebSocket
from websockets.exceptions import InvalidHandshake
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
        _bind_listen_socket,
        _start_listener,
        _stop_binding,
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
    sock = _bind_listen_socket("127.0.0.1", 0)
    assert sock is not None
    port = sock.getsockname()[1]
    binding = await _start_listener(channel, "demo", port, sock, "127.0.0.1")
    try:
        # A browser has no client certificate; 19000's mTLS must not leak here.
        response = await _get(f"https://127.0.0.1:{port}/", _trusting(pki))
        assert response.status_code == 404
    finally:
        await _stop_binding(binding)


async def test_web_proxy_ports_reuse_the_web_certificate(pki: TlsPki) -> None:
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
        _bind_listen_socket,
        _start_listener,
        _stop_binding,
        build_web_url,
    )

    server = pki.issue("server")
    context = ServerTLS("web", server.cert, server.key).ssl_context(host="127.0.0.1")
    channel = SimpleNamespace(config=SimpleNamespace(ssl_context=context), web_proxy_enabled=False)
    sock = _bind_listen_socket("127.0.0.1", 0)
    assert sock is not None
    port = sock.getsockname()[1]
    binding = await _start_listener(channel, "demo", port, sock, "127.0.0.1")
    try:
        response = await _get(f"https://127.0.0.1:{port}/", _trusting(pki))
        assert response.status_code == 404
        with pytest.raises(_REFUSED):
            await _get(f"http://127.0.0.1:{port}/", True)
    finally:
        await _stop_binding(binding)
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
