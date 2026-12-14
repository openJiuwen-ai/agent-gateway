# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Integration/wiring unit tests for FD budget, pressure shedding, and WS hygiene."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import errno
from http import HTTPStatus
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_gateway import app_gateway
from agent_gateway.application import single
from agent_gateway.channel_manager.base import BaseWebChannel, RobotMessageRouter
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.protocol.web_proxy import web_proxy_listen
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import (
    WebProxyChannelConfig,
)
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import (
    _proxy_ws,
    build_agent_port_app,
)
from agent_gateway.channel_manager.web.web_channel_app import build_web_channel_app
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.common import config as config_module
from agent_gateway.common import fd_limits
from agent_gateway.common.fd_limits import (
    NofileLimit,
    is_fd_pressure_active,
    record_fd_exhaustion,
    reset_fd_pressure_state,
)
from agent_gateway.cron import proactive_cron_sync
from agent_gateway.routing.protocol_runtime import (
    ProtocolRuntime,
    ProtocolRuntimeConfig,
    RouteConfig,
)
from agent_gateway.startup import lifecycle as lifecycle_module


@pytest.fixture(autouse=True)
def _clean_fd_state():
    reset_fd_pressure_state()
    yield
    reset_fd_pressure_state()


@pytest.mark.parametrize("agentos", [False, True])
def test_app_gateway_main_raises_nofile_only_for_agentos(
    monkeypatch,
    agentos: bool,
) -> None:
    if agentos:
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    else:
        monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)

    raise_calls: list[str] = []
    logged: list[NofileLimit | None] = []

    monkeypatch.setattr(
        fd_limits,
        "raise_nofile_soft_limit",
        lambda: (
            raise_calls.append("raised")
            or NofileLimit(soft=65536, hard=524288, previous_soft=1024, target=65536)
        ),
    )
    monkeypatch.setattr(fd_limits, "log_nofile_limit", lambda res: logged.append(res))
    monkeypatch.setattr(sys, "argv", ["agent-gateway"])
    monkeypatch.setattr(app_gateway, "install_crash_exit_handler", lambda *_a, **_k: None)
    monkeypatch.setattr(app_gateway, "install_async_dump_handler", lambda *_a, **_k: None)
    monkeypatch.setattr(lifecycle_module, "gateway_workspace_lock", lambda *_a, **_k: nullcontext())
    monkeypatch.setattr(app_gateway, "_run_with_shutdown_signals", AsyncMock())

    app_gateway.main()

    if agentos:
        assert raise_calls == ["raised"]
        assert len(logged) == 1
        assert logged[0] is not None and logged[0].soft == 65536
    else:
        assert raise_calls == []
        assert logged == []


@pytest.mark.asyncio
@pytest.mark.parametrize("agentos", [False, True])
async def test_run_single_starts_and_cancels_fd_monitor_only_for_agentos(
    monkeypatch,
    agentos: bool,
) -> None:
    if agentos:
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    else:
        monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)

    monitor_events: list[str] = []

    class _FakeMonitor:
        async def run(self) -> None:
            monitor_events.append("started")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                monitor_events.append("cancelled")
                raise

    monkeypatch.setattr(single, "FdPressureMonitor", _FakeMonitor)

    shutdown = asyncio.Event()
    manager = ChannelManager(SimpleNamespace())
    services = SimpleNamespace(
        credential_access=object(),
        auth_service_provider=lambda: None,
        credential_update_sink=object(),
        client=object(),
        third_agent=object(),
        agent_server_ext=SimpleNamespace(set_key_issuer=Mock()),
        extension_registry=object(),
        message_handler=object(),
        im_inbound=object(),
        im_outbound=object(),
        cron_scheduler=object(),
        cron_controller=object(),
        heartbeat_controller=object(),
        heartbeat_service=object(),
        config_updater=None,
        channel_manager=manager,
        updater_service=object(),
        initial_channels_conf={},
        full_cfg={},
        stop=AsyncMock(),
        start_preparation=Mock(),
    )
    monkeypatch.setattr(single, "assemble_services", AsyncMock(return_value=services))
    web = SimpleNamespace(stop=AsyncMock())
    homepage = asyncio.Event()
    homepage.set()
    monkeypatch.setattr(single, "assemble_web", Mock(return_value=(web, homepage)))
    monkeypatch.setattr(
        single,
        "start_web_core",
        AsyncMock(side_effect=lambda *_a: asyncio.create_task(asyncio.Event().wait())),
    )
    runtime = SimpleNamespace(start=AsyncMock(), wait_until_closed=asyncio.Event().wait)
    tui = SimpleNamespace(protocol_runtime=runtime, stop=AsyncMock())
    monkeypatch.setattr(single, "assemble_tui_acp", AsyncMock(return_value=tui))
    monkeypatch.setattr(config_module, "get_config", lambda: {})
    monkeypatch.setattr(proactive_cron_sync, "sync_proactive_tick_job", AsyncMock())
    monkeypatch.setattr(single, "shutdown_gateway_telemetry", AsyncMock())

    class _Channels:
        def __init__(self, **_kwargs):
            pass

        def start_a2a(self) -> None:
            pass

        def install(self) -> None:
            pass

        def schedule_initial_configuration(self):
            return asyncio.create_task(asyncio.sleep(0))

        async def stop_configuration(self) -> None:
            pass

        async def stop_a2a(self) -> None:
            pass

        async def stop_channels(self) -> None:
            pass

    monkeypatch.setattr(single, "OptionalChannels", _Channels)

    run_task = asyncio.create_task(
        single.run_single(
            "ws://example/ws",
            "127.0.0.1",
            0,
            "/ws",
            shutdown,
            config_saved_factory=Mock(),
            restart_gateway=Mock(),
            process_start_t0=0.0,
            startup_import_phases=[],
            preprocessor=SimpleNamespace(with_credential_access=lambda _access: object()),
            connect_with_retry=AsyncMock(),
        )
    )
    await asyncio.sleep(0.05)
    shutdown.set()
    await asyncio.wait_for(run_task, timeout=5.0)

    if agentos:
        assert monitor_events == ["started", "cancelled"]
    else:
        assert monitor_events == []


@pytest.mark.asyncio
async def test_web_channel_app_sheds_non_health_http_and_ws_under_agentos_fd_pressure(
    monkeypatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    app = build_web_channel_app(channel)

    @app.get("/api/v1/test-emfile")
    async def _emfile_route():
        raise OSError(errno.EMFILE, "Too many open files")

    @app.get("/api/v1/test-ok")
    async def _ok_route():
        return {"ok": True}

    @app.get("/api/v1/health")
    async def _health_route():
        return {"ok": True, "status": "ready"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        normal = await client.get("/api/v1/test-ok")
        assert normal.status_code == 200

        # Hitting EMFILE returns 503 and trips process-wide critical pressure
        emfile_resp = await client.get("/api/v1/test-emfile")
        assert emfile_resp.status_code == 503
        assert emfile_resp.headers.get("Retry-After") == "5"
        assert is_fd_pressure_active()

        # Subsequent non-health HTTP requests are shed immediately with 503
        shed_resp = await client.get("/api/v1/test-ok")
        assert shed_resp.status_code == 503
        assert shed_resp.headers.get("Retry-After") == "5"

        # Health probes remain exempted so orchestrators do not blind-kill the pod
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200

    with TestClient(app) as sync_client:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with sync_client.websocket_connect("/ws"):
                pass
        assert exc_info.value.code == 1013


@pytest.mark.asyncio
async def test_protocol_runtime_sheds_handshake_and_tags_emfile_disconnect(
    monkeypatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    reported: list[tuple[Any, dict[str, Any]]] = []

    class _StubWsChannel:
        def report_disconnect(self, ws: Any, **kwargs: Any) -> None:
            reported.append((ws, kwargs))

    runtime = ProtocolRuntime(
        ProtocolRuntimeConfig(
            enabled=True,
            host="127.0.0.1",
            port=19001,
            routes={
                "/tui": RouteConfig(
                    path="/tui",
                    channel_id="tui",
                    ws_channel=_StubWsChannel(),
                )
            },
        ),
        SimpleNamespace(publish_user_messages=AsyncMock()),
    )

    # Legacy 2-tuple process_request signature returns 503 tuple under critical pressure
    record_fd_exhaustion(OSError(errno.EMFILE, "Too many open files"), source="test")
    legacy_resp = await runtime._process_request("/tui", {})
    assert legacy_resp[0] == HTTPStatus.SERVICE_UNAVAILABLE
    assert ("Retry-After", "5") in legacy_resp[1]

    # Modern websockets Request signature returns websockets Response(503)
    modern_req = SimpleNamespace(path="/tui", headers={})
    modern_resp = BaseWebChannel.service_unavailable_handshake_response((modern_req,))
    assert modern_resp.status_code == 503
    assert modern_resp.headers["Retry-After"] == "5"

    # _teardown_connection on EMFILE trips pressure and forwards resource_pressure=True
    reset_fd_pressure_state()

    class _FakeWs:
        pass

    fake_ws = _FakeWs()
    await runtime._teardown_connection(
        runtime.config.routes["/tui"],
        fake_ws,
        "/tui",
        normal_close=False,
        disconnect_exc=OSError(errno.EMFILE, "Too many open files"),
    )
    assert is_fd_pressure_active()
    assert reported == [
        (fake_ws, {"reason": "fd_pressure", "resource_pressure": True})
    ]


@pytest.mark.asyncio
async def test_web_proxy_sheds_under_fd_pressure_and_closes_upstream_ws_on_accept_error(
    monkeypatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    released: list[str] = []

    async def _release_hold() -> None:
        released.append("hold-released")

    async def _resolver(_user_id: str, _agent_type: str, _protocol: str, **_kwargs):
        return "ws://127.0.0.1:18080/socket", _release_hold

    channel = WebChannel(
        WebChannelConfig(enabled=True, host="127.0.0.1", port=19000),
        RobotMessageRouter(),
    )
    channel.web_resolver = _resolver
    channel.web_proxy_enabled = True
    channel.web_proxy_auth_enabled = False
    channel.web_proxy_config = WebProxyChannelConfig(
        enabled=True,
        auth_enabled=False,
        listen_host="127.0.0.1",
        advertise_host="127.0.0.1",
        idle_timeout_sec=900,
    )
    app = build_agent_port_app(channel, "openclaw")

    # 1. Under critical FD pressure, HTTP gets 503 + Retry-After and WS gets 1013
    record_fd_exhaustion(OSError(errno.EMFILE, "Too many open files"), source="test")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/?user_id=u1")
        assert resp.status_code == 503
        assert resp.headers.get("Retry-After") == "5"

    with TestClient(app) as sync_client:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with sync_client.websocket_connect("/?user_id=u1"):
                pass
        assert exc_info.value.code == 1013

    # 2. If upstream ws_ctx.__aenter__() succeeds and client websocket.accept() fails,
    #    ws_ctx.__aexit__ and runtime hold release MUST both run.
    reset_fd_pressure_state()
    upstream_events: list[str] = []

    class _FakeWsCtx:
        async def __aenter__(self):
            upstream_events.append("enter")
            return SimpleNamespace()

        async def __aexit__(self, exc_type, exc, tb):
            upstream_events.append("exit")
            return False

    fake_session = SimpleNamespace(ws_connect=lambda *_a, **_k: _FakeWsCtx())
    monkeypatch.setattr(
        web_proxy_listen,
        "_ensure_proxy_session",
        AsyncMock(return_value=fake_session),
    )

    closed_codes: list[Any] = []

    class _FailingAcceptWebSocket:
        headers = {}
        query_params = {"user_id": "u1"}
        cookies = {}
        url = SimpleNamespace(path="/", query="user_id=u1")
        client = SimpleNamespace(host="127.0.0.1")
        client_state = SimpleNamespace(name="CONNECTING")

        async def accept(self) -> None:
            raise RuntimeError("client vanished before accept")

        async def close(self, code: int = 1000, reason: str = "") -> None:
            closed_codes.append((code, reason))

    with pytest.raises(RuntimeError, match="client vanished before accept"):
        await _proxy_ws(
            channel,
            _FailingAcceptWebSocket(),  # type: ignore[arg-type]
            agent_type="openclaw",
            tail="",
        )

    assert upstream_events == ["enter", "exit"]
    assert released == ["hold-released"]
