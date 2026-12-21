# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway process with certificate files: TLS on WEB_PORT, plaintext GATEWAY_PORT."""

from __future__ import annotations

import asyncio
import json
import shlex
import ssl
import sys
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.legacy.client import connect

from testcases_support.process import (
    _seed_gateway_config,
    free_port,
    gateway_cmd,
    service_env,
    start_process,
    stop_process,
    wait_tcp,
)
from tests._support.tls_pki import TlsPki

_REFUSED = (OSError, ConnectionClosed, InvalidHandshake)


@pytest.fixture(autouse=True)
def use_current_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_GATEWAY_BIN", f"{shlex.quote(sys.executable)} -m agent_gateway.app_gateway")


def _launch(home: Path, env: dict[str, str], web_port: int, gateway_port: int, agent_server_url: str):
    env["GATEWAY_HOST"] = "127.0.0.1"
    env["GATEWAY_PORT"] = str(gateway_port)
    command = [*gateway_cmd(), "--agent-server-url", agent_server_url]
    if env.get("AGENT_GATEWAY_WEB_PLAINTEXT_HOST"):
        # The fixture seeds a ready workspace for the stub AgentServer. Do not
        # migrate the stub config to a deployed AgentOS router on startup.
        env.update(
            JIUWENSWARM_RUNTIME_PROFILE="agentos", AGENT_GATEWAY_RUNTIME_WORKSPACE_READY="1",
            WEB_HOST="127.0.0.1", WEB_PORT=str(web_port),
        )
        # An installed AgentOS .env must not override the service's two bind addresses.
        config = Path(env["JIUWENSWARM_DATA_DIR"]) / "config"
        config.mkdir(parents=True, exist_ok=True)
        (config / ".env").write_text("WEB_HOST=0.0.0.0\nAGENT_GATEWAY_WEB_PLAINTEXT_HOST=off\n")
    else:
        command.extend(["--host", "127.0.0.1", "--port", str(web_port)])
    _seed_gateway_config(home)
    log_path = home / "gateway.log"
    return start_process(command, env, log_path), log_path


def _trusting(pki: TlsPki, certificate=None) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=pki.ca)
    if certificate is not None:
        context.load_cert_chain(certificate.cert, certificate.key)
    return context


@pytest.mark.parametrize("plaintext_host", ["", "127.0.0.2"])
def test_gateway_serves_wss_on_web_and_ws_on_protocol(
    tmp_path: Path, stub_agent_server, plaintext_host: str,
) -> None:
    pki = TlsPki(tmp_path)
    server = pki.issue("gateway")
    home = tmp_path / "home"
    home.mkdir()
    env = service_env(home)
    env.update({
        "AGENT_GATEWAY_WEB_TLS_CERT_FILE": server.cert,
        "AGENT_GATEWAY_WEB_TLS_KEY_FILE": server.key,
        "AGENT_GATEWAY_WEB_PLAINTEXT_HOST": plaintext_host,
    })
    if plaintext_host:
        # The appliance allows Nginx to connect without a client certificate.
        env["AGENT_GATEWAY_WEB_TLS_CA_FILE"] = pki.ca
        env["AGENT_GATEWAY_WEB_TLS_CLIENT_AUTH"] = "optional"
    web_port, gateway_port = free_port(), free_port()
    proc, log_path = _launch(home, env, web_port, gateway_port, stub_agent_server.url)

    async def verify():
        # As with wait_ws_ready, wait for the application handshake, not just
        # TCP. First-use callback imports can outlast the server's open timeout.
        async with asyncio.timeout(60):
            while True:
                try:
                    async with connect(
                        f"wss://127.0.0.1:{web_port}/ws", ssl=_trusting(pki), open_timeout=5,
                    ) as ws:
                        assert json.loads(await asyncio.wait_for(ws.recv(), 10))["event"] == "connection.ack"
                    break
                except _REFUSED:
                    assert proc.poll() is None, log_path.read_text(encoding="utf-8", errors="replace")
                    await asyncio.sleep(0.2)
        with pytest.raises(_REFUSED):
            async with connect(f"ws://127.0.0.1:{web_port}/ws", open_timeout=5):
                pass
        legacy_url = f"ws://127.0.0.2:{web_port}/ws"
        if plaintext_host:
            async with connect(legacy_url, open_timeout=5) as ws:
                assert json.loads(await asyncio.wait_for(ws.recv(), 10))["event"] == "connection.ack"
        else:
            with pytest.raises(OSError):
                async with connect(legacy_url, open_timeout=5):
                    pytest.fail("plaintext listener was not requested")
        async with connect(f"ws://127.0.0.1:{gateway_port}/tui", open_timeout=10):
            pass
        with pytest.raises(_REFUSED):
            async with connect(f"wss://127.0.0.1:{gateway_port}/tui", ssl=_trusting(pki), open_timeout=5):
                pass

    try:
        wait_tcp(web_port, proc, log_path, 90.0)
        wait_tcp(gateway_port, proc, log_path, 90.0)
        # The handshakes above prove the web listener negotiated TLS and the
        # protocol listener stayed plaintext.
        asyncio.run(verify())
    finally:
        stop_process(proc)


def test_gateway_refuses_to_start_with_a_partial_certificate_pair(tmp_path: Path, stub_agent_server) -> None:
    pki = TlsPki(tmp_path)
    server = pki.issue("gateway")
    home = tmp_path / "home"
    home.mkdir()
    env = service_env(home)
    env["AGENT_GATEWAY_WEB_TLS_CERT_FILE"] = server.cert
    env.pop("AGENT_GATEWAY_WEB_TLS_KEY_FILE", None)
    web_port, gateway_port = free_port(), free_port()
    proc, log_path = _launch(home, env, web_port, gateway_port, stub_agent_server.url)
    try:
        assert proc.wait(timeout=60) != 0
    finally:
        stop_process(proc)
    assert "AGENT_GATEWAY_WEB_TLS_KEY_FILE" in log_path.read_text(encoding="utf-8", errors="replace")
