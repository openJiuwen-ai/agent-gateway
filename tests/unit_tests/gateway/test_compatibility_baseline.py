# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility baselines for real Gateway startup and persisted state.

The legacy case reads a representative pre-split on-disk config and restarts the
current Gateway. This repository has no released-version upgrade entrypoint, so
these tests do not claim to automate a real upgrade.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from websockets.sync.client import connect

from testcases_gateway.gateway_client import GatewayWsClient
from testcases_gateway.stub_agent_server import StubAgentServer
from testcases_support.process import (
    GatewayProcess,
    free_port,
    gateway_cmd,
    service_env,
    start_process,
    stop_process,
    wait_tcp,
    wait_ws_ready,
)
from tests._support.contract_snapshot import assert_contract_baseline


_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
_START_TIMEOUT = 45.0
_STOP_TIMEOUT = 20.0
_LEGACY_AGENT_ID = "mate_legacy"
_LOG_SENTINEL = "nch00-fixed-token-4f9c2a"
_LOG_ROUTE_NAMES = ("gateway", "agent_gateway.channel_manager.web")
_EXPECTED_LOG_FILES = {
    "logs/gateway/agent_gateway/agent_server.log",
    "logs/gateway/agent_gateway/channel.log",
    "logs/gateway/agent_gateway/full.log",
    "logs/gateway/agent_gateway/gateway.log",
    "logs/gateway/agent_gateway/permissions.log",
}

_LOG_PROBE_SCRIPT = """
import json
import logging
import sys

from agent_gateway.common.log_sanitize import mask_sensitive
from agent_gateway.common.logging_setup import setup_gateway_logger

root = setup_gateway_logger()
for name in ("gateway", "agent_gateway.channel_manager.web"):
    logging.getLogger(name).warning("compatibility-route=%s token=%s", name, sys.argv[1])
for handler in root.handlers:
    handler.flush()
print(json.dumps({"masked_token": mask_sensitive("token=" + sys.argv[1])}))
"""


@pytest.fixture(autouse=True)
def _use_checkout_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "AGENT_GATEWAY_BIN",
        f"{shlex.quote(sys.executable)} -m agent_gateway.app_gateway",
    )


@pytest.fixture
def stub_agent_server() -> Iterator[StubAgentServer]:
    server = StubAgentServer().start()
    try:
        yield server
    finally:
        server.stop()


def _write_config(home: Path, scenario: str, *, legacy_welink: bool = False) -> Path:
    template = yaml.safe_load(
        (_REPOSITORY_ROOT / "agent_gateway" / "resources" / "config.yaml").read_text(
            encoding="utf-8"
        )
    )
    template["logging"] = {
        "level": "INFO",
        "console_level": "INFO",
        "gateway": "INFO",
        "channel": "INFO",
        "agent_server": "INFO",
        "full": "INFO",
    }
    template["telemetry"]["enabled"] = False
    template["updater"]["enabled"] = False
    template["extensions"] = {
        "extension_dirs": "",
        "include_package_extensions": scenario == "agentos",
        "enabled": ["AgentOS Router"] if scenario == "agentos" else [],
    }
    gateway = template["gateway"]
    gateway["deployment_mode"] = "standalone"
    gateway["cron"] = {"store_backend": "file", "etcd_endpoints": []}
    gateway["agent_client"] = {
        "type": "agentos_router" if scenario == "agentos" else "websocket",
        "agent_namespace": "default",
    }
    if scenario == "enterprise":
        gateway["storage"] = {
            "repositories": True,
            "session_map_repository": True,
            "ephemeral": True,
        }
    if scenario == "agentos":
        gateway["adx"] = {
            "ingress_url": "http://127.0.0.1:1",
            "allow_loopback_http": True,
            "tenant": "nch00",
            "token_env": "NCH00_ADX_TOKEN",
            "builtin_image": "unused",
        }
        agentos = gateway["agentos"]
        agentos["workspace_root"] = str(home / "agentos-users")
        agentos["connect_warmup_enabled"] = False
        agentos["sandbox_idle_timeout_seconds"] = 0
        agentos["disconnect_cleanup_timeout_seconds"] = 0
        agentos["registry"]["endpoint"] = ""
        agentos["registry"]["node"] = ""
        agentos["auth_enabled"] = False
    if legacy_welink:
        template["channels"]["welink"] = {
            "enabled": False,
            "account": "legacy-reader",
            "agent_id": _LEGACY_AGENT_ID,
            "assistant_credential_id": "legacy-ak",
            "assistant_secret": "legacy-secret",
            "credential_dir": str(home / "legacy-credential"),
            "cli_authorized": False,
        }

    config_path = home / ".jiuwenswarm" / "config" / "config-gateway.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(yaml.safe_dump(template, sort_keys=False), encoding="utf-8")
    return config_path


def _gateway_env(home: Path, scenario: str) -> dict[str, str]:
    env = service_env(home)
    for name in (
        "JIUWENSWARM_CONFIG_DIR",
        "GATEWAY_AGENT_CLIENT_MODE",
        "GATEWAY_DB_HOST",
        "GATEWAY_DB_PORT",
        "GATEWAY_DB_USER",
        "GATEWAY_DB_PASSWORD",
        "GATEWAY_DB_NAME",
    ):
        env.pop(name, None)
    env.update(
        {
            "PYTHONPATH": str(_REPOSITORY_ROOT)
            + os.pathsep
            + env.get("PYTHONPATH", ""),
            "JIUWENSWARM_EDITION": "enterprise" if scenario == "enterprise" else "personal",
            "JIUWENSWARM_RUNTIME_PROFILE": "agentos" if scenario == "agentos" else "",
            "GATEWAY_AGENT_CLIENT_MODE": "",
            "GATEWAY_EPHEMERAL_BACKEND": "memory",
            "GATEWAY_DB_TYPE": "sqlite",
            "GATEWAY_REPLICAS": "1",
            "NCH00_ADX_TOKEN": "nch00-fake-token",
            "OTEL_ENABLED": "false",
            "LOG_LEVEL": "INFO",
            "AGENTOS_GATEWAY_LOG_DIR": "",
            "AGENT_CONNECT_RETRY": "3",
            "AGENT_CONNECT_RETRY_INTERVAL": "0.2",
            "JIUWENSWARM_AGENT_PREWARM": "0",
            "A2A_SERVER_ENABLED": "false",
        }
    )
    if scenario == "enterprise":
        env["GATEWAY_DB_HOST"] = "127.0.0.1"
        env["GATEWAY_SQLITE_PATH"] = str(
            home / ".jiuwenswarm" / "enterprise" / "gateway.db"
        )
    return env


def _require_scenario_dependencies(scenario: str) -> None:
    if scenario == "enterprise":
        pytest.importorskip(
            "agent_gateway.enterprise.db.database",
            reason="enterprise runtime foundation dependency is not installed",
        )
    elif scenario == "agentos":
        pytest.importorskip(
            "agent_gateway.extensions.agentos.agentos_router.extension",
            reason="AgentOS router dependency is not installed",
        )


def _wait_for_log(log_path: Path, proc: subprocess.Popen, marker: str) -> None:
    deadline = time.monotonic() + _START_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(
                f"gateway exited with {proc.returncode}\n"
                f"{log_path.read_text(encoding='utf-8', errors='replace')[-3000:]}"
            )
        if marker in log_path.read_text(encoding="utf-8", errors="replace"):
            return
        time.sleep(0.1)
    raise AssertionError(f"gateway log marker not found: {marker}\n{log_path.read_text()}")


def _start_gateway(
    home: Path,
    scenario: str,
    agent_server_url: str,
    *,
    web_port: int | None = None,
) -> tuple[GatewayProcess, int]:
    web_port = web_port or free_port()
    gateway_port = free_port()
    log_path = home / f"compatibility-{scenario}-{web_port}.log"
    env = _gateway_env(home, scenario)
    env["GATEWAY_PORT"] = str(gateway_port)
    command = [
        *gateway_cmd(),
        "--host",
        "127.0.0.1",
        "--port",
        str(web_port),
        "--agent-server-url",
        agent_server_url,
    ]
    proc = start_process(command, env, log_path)
    try:
        wait_ws_ready(web_port, proc, log_path, _START_TIMEOUT)
        wait_tcp(gateway_port, proc, log_path, _START_TIMEOUT)
        _wait_for_log(log_path, proc, "startup stage=ready")
    except Exception:
        stop_process(proc)
        raise
    return GatewayProcess(proc, web_port, home, log_path), gateway_port


def _channel_ids(client: GatewayWsClient) -> set[str]:
    frames = client.request("channel.get", rid="compatibility-channels")
    response = frames[-1]
    assert response["ok"] is True, response
    return {item["channel_id"] for item in response["payload"]["channels"]}


def _assert_protocol_ack(port: int, path: str, transport: str) -> None:
    with connect(
        f"ws://127.0.0.1:{port}{path}",
        open_timeout=5,
        close_timeout=1,
    ) as websocket:
        ack = json.loads(websocket.recv(timeout=5))
    assert ack["type"] == "event"
    assert ack["event"] == "connection.ack"
    assert ack["payload"]["protocol_version"] == "1.0"
    assert ack["payload"]["transport"] == transport


def _assert_graceful_stop(gateway: GatewayProcess) -> None:
    gateway.proc.send_signal(signal.SIGTERM)
    try:
        gateway.proc.wait(timeout=_STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        pytest.fail(
            "gateway did not exit after SIGTERM\n"
            f"{gateway.log_path.read_text(encoding='utf-8', errors='replace')[-3000:]}"
        )
    assert gateway.proc.returncode == 0
    assert "[App] Gateway stopped" in gateway.log_path.read_text(encoding="utf-8")


def _legacy_binding(client: GatewayWsClient, request_id: str) -> dict[str, Any]:
    frames = client.request("channel.welink.get_bindings", rid=request_id)
    response = frames[-1]
    assert response["ok"] is True, response
    return response["payload"]


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="SIGTERM graceful shutdown is not a Windows process contract",
)
@pytest.mark.parametrize("scenario", ["personal", "enterprise", "agentos"])
def test_minimal_gateway_start_listeners_channels_and_sigterm(
    tmp_path: Path,
    stub_agent_server: StubAgentServer,
    scenario: str,
) -> None:
    _require_scenario_dependencies(scenario)
    home = tmp_path / scenario
    home.mkdir()
    _write_config(home, scenario)
    gateway, gateway_port = _start_gateway(home, scenario, stub_agent_server.url)
    try:
        client = GatewayWsClient(gateway.ws_url)
        try:
            assert_contract_baseline("ws_connection_ack", client.ack)
            assert _channel_ids(client) == {"acp", "tui", "web"}
        finally:
            client.close()
        _assert_protocol_ack(gateway_port, "/tui", "tui")
        _assert_protocol_ack(gateway_port, "/acp", "acp")
        _assert_graceful_stop(gateway)
    finally:
        if gateway.proc.poll() is None:
            gateway.stop()


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="SIGTERM graceful shutdown is not a Windows process contract",
)
def test_legacy_config_and_persistent_id_survive_real_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_agent_server: StubAgentServer,
) -> None:
    from agent_gateway.channel_manager.im_platforms.welink import welink_binding
    from agent_gateway.common import config as config_module

    home = tmp_path / "legacy"
    home.mkdir()
    config_path = _write_config(home, "personal", legacy_welink=True)
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "_YAML_PARSE_CACHE", {})

    direct = welink_binding.public_welink_authorization(
        welink_binding.load_welink_section()
    )
    assert direct["persistent_agent_id"] == _LEGACY_AGENT_ID
    assert "agent_id" in yaml.safe_load(config_path.read_text(encoding="utf-8"))["channels"]["welink"]

    first_web_port = None
    for run in range(2):
        gateway, _ = _start_gateway(
            home,
            "personal",
            stub_agent_server.url,
            web_port=first_web_port,
        )
        first_web_port = gateway.port
        try:
            client = GatewayWsClient(gateway.ws_url)
            try:
                assert _channel_ids(client) == {"acp", "tui", "web"}
                deadline = time.monotonic() + 15
                while True:
                    payload = _legacy_binding(client, f"legacy-binding-{run}")
                    if payload["persistent_agent_id"] == _LEGACY_AGENT_ID:
                        break
                    if time.monotonic() >= deadline:
                        pytest.fail(f"legacy persistent ID was not readable: {payload}")
                    time.sleep(0.2)
                assert payload["bindings"][0]["persistent_agent_id"] == _LEGACY_AGENT_ID
            finally:
                client.close()
            _assert_graceful_stop(gateway)
        finally:
            if gateway.proc.poll() is None:
                gateway.stop()

    assert "agent_id" in yaml.safe_load(config_path.read_text(encoding="utf-8"))["channels"]["welink"]


def test_logging_paths_logger_landing_and_sensitive_sentinel(tmp_path: Path) -> None:
    home = tmp_path / "logging"
    home.mkdir()
    env = _gateway_env(home, "personal")
    result = subprocess.run(
        [sys.executable, "-c", _LOG_PROBE_SCRIPT, _LOG_SENTINEL],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    data_dir = home / ".jiuwenswarm"
    log_root = data_dir / "logs" / "gateway" / "agent_gateway"
    log_paths = sorted(path for path in log_root.glob("*.log") if path.is_file())
    relative_paths = [path.relative_to(data_dir).as_posix() for path in log_paths]
    assert set(relative_paths) == _EXPECTED_LOG_FILES
    assert not list((data_dir / "log-locks").glob("*.lock"))
    assert not list(log_root.glob("*.lock"))

    contents = {
        path.relative_to(data_dir).as_posix(): path.read_text(encoding="utf-8")
        for path in log_paths
    }
    logger_routes = {
        name: {
            "files": [
                relative
                for relative, text in contents.items()
                if f"compatibility-route={name}" in text
            ],
            "console": f"compatibility-route={name}" in result.stderr,
        }
        for name in _LOG_ROUTE_NAMES
    }
    assert logger_routes == {
        "gateway": {"files": ["logs/gateway/agent_gateway/gateway.log"], "console": True},
        "agent_gateway.channel_manager.web": {
            "files": ["logs/gateway/agent_gateway/gateway.log"], "console": True,
        },
    }

    masked_token = json.loads(result.stdout)["masked_token"]
    assert masked_token.startswith("token=******(fp:")
    assert masked_token.endswith(")")
    combined_output = result.stdout + result.stderr + "".join(contents.values())
    assert _LOG_SENTINEL not in combined_output

    assert_contract_baseline(
        "compatibility_logging",
        {
            "log_files": relative_paths,
            "logger_routes": logger_routes,
            "masked_token": masked_token,
        },
    )
