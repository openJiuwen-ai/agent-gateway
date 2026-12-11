from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import os
from pathlib import Path
import time
import subprocess
import sys
from typing import Any
from unittest.mock import Mock

import pytest
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from agent_gateway.application.services import _validate_agent_client_registration


_LOCK_PROBE_SCRIPT = """
import sys
from pathlib import Path

from agent_gateway.gateway_lock import GatewayLock

lock = GatewayLock(Path(sys.argv[1]))
if not lock.acquire(timeout=0):
    print("busy")
    raise SystemExit(1)
print("acquired")
lock.release()
"""

_LOCK_HOLDER_SCRIPT = """
import sys
from pathlib import Path

from agent_gateway.gateway_lock import GatewayLock

lock = GatewayLock(Path(sys.argv[1]))
if not lock.acquire(timeout=0):
    ready_path = Path(sys.argv[2])
    ready_path.parent.mkdir(parents=True, exist_ok=True)
    ready_path.write_text("busy", encoding="utf-8")
    raise SystemExit(1)
ready_path = Path(sys.argv[2])
ready_path.parent.mkdir(parents=True, exist_ok=True)
ready_path.write_text("acquired", encoding="utf-8")
sys.stdin.readline()
lock.release()
"""


@dataclass(frozen=True)
class _RunCall:
    agent_server_url: str
    web_host: str
    web_port: int
    web_path: str
    web_ws_deflate: bool
    required_client_type: str | tuple[str, ...] | None = None


def _isolated_python_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["JIUWENSWARM_HOME"] = str(tmp_path)
    env["JIUWENSWARM_DATA_DIR"] = str(tmp_path)
    return env


def _wait_for_ready_file(path: Path, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        time.sleep(0.05)
    raise TimeoutError(f"lock holder did not report readiness within {timeout:.0f}s")


def _stop_lock_holder(holder: subprocess.Popen[str]) -> None:
    if holder.poll() is not None:
        return
    if holder.stdin is not None:
        holder.stdin.close()
    try:
        holder.wait(timeout=10)
    except subprocess.TimeoutExpired:
        holder.kill()
        holder.wait(timeout=5)


def _assert_lock_is_released(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _LOCK_PROBE_SCRIPT, str(tmp_path)],
        capture_output=True,
        text=True,
        env=_isolated_python_env(tmp_path),
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "acquired"


def _patch_main_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    run: Callable[..., Awaitable[None]],
) -> None:
    from agent_gateway import app_gateway
    from agent_gateway.routing import mcp_remote, session_metadata_remote

    monkeypatch.setenv("WEB_WS_PERMESSAGE_DEFLATE", "0")
    monkeypatch.setattr(app_gateway, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(app_gateway, "_run_with_shutdown_signals", run)
    monkeypatch.setattr(app_gateway, "install_crash_exit_handler", Mock())
    monkeypatch.setattr(app_gateway, "install_async_dump_handler", Mock())
    monkeypatch.setattr(session_metadata_remote, "install", Mock())
    monkeypatch.setattr(mcp_remote, "install", Mock())


@pytest.mark.parametrize("require_adx_router", [False, True])
def test_main_passes_explicit_cli_options_and_releases_workspace_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    require_adx_router: bool,
) -> None:
    from agent_gateway import app_gateway

    calls: list[_RunCall] = []

    async def run(
        *,
        agent_server_url: str,
        web_host: str,
        web_port: int,
        web_path: str,
        web_ws_deflate: bool,
        required_client_type: str | tuple[str, ...] | None = None,
    ) -> None:
        calls.append(
            _RunCall(
                agent_server_url=agent_server_url,
                web_host=web_host,
                web_port=web_port,
                web_path=web_path,
                web_ws_deflate=web_ws_deflate,
                required_client_type=required_client_type,
            )
        )

    _patch_main_boundaries(monkeypatch, tmp_path, run)
    monkeypatch.setattr(
        app_gateway.sys,
        "argv",
        [
            "agent-gateway",
            "--agent-server-url",
            "ws://127.0.0.1:18092",
            "--host",
            "127.0.0.2",
            "--port",
            "19001",
            "--web-path",
            "/gateway-ws",
            *(["--require-adx-router"] if require_adx_router else []),
        ],
    )
    monkeypatch.setenv("AGENT_SERVER_URL", "ws://ignored:1")
    monkeypatch.setenv("WEB_HOST", "ignored")
    monkeypatch.setenv("WEB_PORT", "1")
    monkeypatch.setenv("WEB_PATH", "/ignored")

    app_gateway.main()

    assert calls == [
        _RunCall(
            agent_server_url="ws://127.0.0.1:18092",
            web_host="127.0.0.2",
            web_port=19001,
            web_path="/gateway-ws",
            web_ws_deflate=False,
            required_client_type=("agentos_router", "adx_router") if require_adx_router else None,
        )
    ]
    _assert_lock_is_released(tmp_path)


def test_main_passes_environment_defaults_and_releases_workspace_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent_gateway import app_gateway

    calls: list[_RunCall] = []

    async def run(
        *,
        agent_server_url: str,
        web_host: str,
        web_port: int,
        web_path: str,
        web_ws_deflate: bool,
        required_client_type: str | tuple[str, ...] | None = None,
    ) -> None:
        calls.append(
            _RunCall(
                agent_server_url=agent_server_url,
                web_host=web_host,
                web_port=web_port,
                web_path=web_path,
                web_ws_deflate=web_ws_deflate,
                required_client_type=required_client_type,
            )
        )

    _patch_main_boundaries(monkeypatch, tmp_path, run)
    monkeypatch.setattr(app_gateway.sys, "argv", ["agent-gateway"])
    monkeypatch.setenv("AGENT_SERVER_URL", "ws://127.0.0.1:18092")
    monkeypatch.setenv("WEB_HOST", "127.0.0.2")
    monkeypatch.setenv("WEB_PORT", "19001")
    monkeypatch.setenv("WEB_PATH", "/gateway-ws")

    app_gateway.main()

    assert calls == [
        _RunCall(
            agent_server_url="ws://127.0.0.1:18092",
            web_host="127.0.0.2",
            web_port=19001,
            web_path="/gateway-ws",
            web_ws_deflate=False,
        )
    ]
    _assert_lock_is_released(tmp_path)


def test_main_uses_fallback_defaults_when_environment_is_absent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent_gateway import app_gateway

    calls: list[_RunCall] = []

    async def run(
        *,
        agent_server_url: str,
        web_host: str,
        web_port: int,
        web_path: str,
        web_ws_deflate: bool,
        required_client_type: str | tuple[str, ...] | None = None,
    ) -> None:
        calls.append(
            _RunCall(
                agent_server_url=agent_server_url,
                web_host=web_host,
                web_port=web_port,
                web_path=web_path,
                web_ws_deflate=web_ws_deflate,
                required_client_type=required_client_type,
            )
        )

    _patch_main_boundaries(monkeypatch, tmp_path, run)
    monkeypatch.setattr(app_gateway.sys, "argv", ["agent-gateway"])
    for name in (
        "AGENT_SERVER_URL",
        "AGENT_SERVER_HOST",
        "AGENT_SERVER_PORT",
        "AGENT_PORT",
        "WEB_HOST",
        "WEB_PORT",
        "WEB_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    app_gateway.main()

    assert calls == [
        _RunCall(
            agent_server_url="ws://127.0.0.1:18092",
            web_host="127.0.0.1",
            web_port=19000,
            web_path="/ws",
            web_ws_deflate=False,
        )
    ]
    _assert_lock_is_released(tmp_path)


def test_main_releases_workspace_lock_when_startup_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent_gateway import app_gateway

    calls: list[_RunCall] = []

    async def run(
        *,
        agent_server_url: str,
        web_host: str,
        web_port: int,
        web_path: str,
        web_ws_deflate: bool,
        required_client_type: str | tuple[str, ...] | None = None,
    ) -> None:
        calls.append(
            _RunCall(
                agent_server_url=agent_server_url,
                web_host=web_host,
                web_port=web_port,
                web_path=web_path,
                web_ws_deflate=web_ws_deflate,
                required_client_type=required_client_type,
            )
        )
        raise RuntimeError("startup failed")

    _patch_main_boundaries(monkeypatch, tmp_path, run)
    monkeypatch.setattr(
        app_gateway.sys,
        "argv",
        [
            "agent-gateway",
            "--agent-server-url",
            "ws://127.0.0.1:18092",
        ],
    )

    with pytest.raises(RuntimeError, match="startup failed"):
        app_gateway.main()

    assert len(calls) == 1
    _assert_lock_is_released(tmp_path)


def test_main_rejects_a_lock_held_by_another_process_without_releasing_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agent_gateway import app_gateway
    from agent_gateway.gateway_lock import GatewayLock

    calls: list[_RunCall] = []

    async def run(
        *,
        agent_server_url: str,
        web_host: str,
        web_port: int,
        web_path: str,
        web_ws_deflate: bool,
        required_client_type: str | tuple[str, ...] | None = None,
    ) -> None:
        calls.append(
            _RunCall(
                agent_server_url=agent_server_url,
                web_host=web_host,
                web_port=web_port,
                web_path=web_path,
                web_ws_deflate=web_ws_deflate,
                required_client_type=required_client_type,
            )
        )
        pytest.fail("a second Gateway must not start while another process holds the lock")

    _patch_main_boundaries(monkeypatch, tmp_path, run)
    monkeypatch.setattr(
        app_gateway.sys,
        "argv",
        [
            "agent-gateway",
            "--agent-server-url",
            "ws://127.0.0.1:18092",
        ],
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER_SCRIPT, str(tmp_path), str(tmp_path / "holder.ready")],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        env=_isolated_python_env(tmp_path),
    )
    try:
        assert _wait_for_ready_file(tmp_path / "holder.ready") == "acquired"
        assert holder.poll() is None
        try:
            with pytest.raises(SystemExit) as excinfo:
                app_gateway.main()

            assert excinfo.value.code == 1
            assert calls == []
            assert holder.poll() is None
            holder_info = GatewayLock.find_holder(tmp_path)
            assert holder_info is not None
            assert holder_info["pid"] == holder.pid
        finally:
            _stop_lock_holder(holder)
    finally:
        _stop_lock_holder(holder)

    _assert_lock_is_released(tmp_path)


def extension(kind, client=object()):
    return SimpleNamespace(metadata=SimpleNamespace(id=kind), get_client=lambda: client)


@pytest.mark.parametrize('config', [None, {}, {'gateway': {'agent_client': {'type': 'websocket'}}}])
def test_default_websocket_keeps_implicit_registration(config):
    _validate_agent_client_registration(config, None)


@pytest.mark.parametrize('kind', ['agentos_router', 'custom_extension'])
def test_configured_extension_uses_the_registered_interface(kind):
    _validate_agent_client_registration({'gateway': {'agent_client': {'type': kind}}}, extension(kind))


@pytest.mark.parametrize('registered', [None, extension('other'), extension('agentos_router', None)])
def test_missing_or_wrong_configured_extension_stops_startup(registered):
    with pytest.raises(RuntimeError, match='not registered'):
        _validate_agent_client_registration({'gateway': {'agent_client': {'type': 'agentos_router'}}}, registered)


def test_retained_service_requirement_cannot_select_a_different_client():
    with pytest.raises(RuntimeError, match='not registered'):
        _validate_agent_client_registration({}, extension('agentos_router'), required_type='agentos_router')


@pytest.mark.parametrize("kind", ["agentos_router", "adx_router"])
def test_retained_service_argument_accepts_either_registered_router(kind):
    _validate_agent_client_registration(
        {"gateway": {"agent_client": {"type": kind}}}, extension(kind),
        required_type=("agentos_router", "adx_router"),
    )


def test_registered_runtime_override_keeps_an_explicit_router_requirement():
    config = {"gateway": {"agent_client": {"type": "agentos_router"}}}
    runtime = extension("openjiuwen_runtime_management")
    _validate_agent_client_registration(config, runtime)
    with pytest.raises(RuntimeError, match="not registered"):
        _validate_agent_client_registration(config, runtime, required_type="agentos_router")


@pytest.mark.asyncio
async def test_standalone_startup_rejects_websocket_fallback_when_router_is_required(monkeypatch):
    from agent_gateway import app_gateway, enterprise
    from agent_gateway.common import config
    from agent_gateway.extensions import manager, registry
    from agent_gateway.routing import agent_client

    monkeypatch.delenv("GATEWAY_AGENT_CLIENT_MODE", raising=False)
    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(enterprise, "is_enterprise", lambda: False)
    extensions = SimpleNamespace(get_agent_server_client_extension=lambda: None)
    monkeypatch.setattr(registry.ExtensionRegistry, "create_instance", lambda **kwargs: extensions)
    extension_manager = SimpleNamespace(load_all_extensions=AsyncMock(), list_extensions=lambda: [])
    monkeypatch.setattr(manager, "ExtensionManager", lambda **kwargs: extension_manager)
    monkeypatch.setattr(
        agent_client, "WebSocketAgentServerClient",
        lambda **kwargs: pytest.fail("router-required startup must not construct WebSocket"),
    )

    with pytest.raises(RuntimeError, match=r"not registered \(selected: websocket"):
        await app_gateway._run(
            "ws://unused", "127.0.0.1", 0, "/ws", asyncio.Event(),
            required_client_type=("agentos_router", "adx_router"),
        )


def test_previous_service_argument_is_hidden_from_help():
    result = subprocess.run([sys.executable, '-m', 'agent_gateway.app_gateway',
                             '--require-adx-router', '--help'], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert '--require-adx-router' not in result.stdout
