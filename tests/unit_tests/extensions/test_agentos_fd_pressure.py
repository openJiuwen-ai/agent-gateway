# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentOS FD exhaustion protection tests across WebChannel, ManagedRouter, and Auth."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import errno
from types import SimpleNamespace
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.message import ReqMethod
from e2a.models import E2AEnvelope
import httpx
import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.channel_manager import ChannelEvent, ChannelManager
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.common.fd_limits import (
    is_fd_pressure_active,
    record_fd_exhaustion,
    reset_fd_pressure_state,
)
from agent_gateway.extensions.agentos.agentos_router.agent_manager import AgentManager
from agent_gateway.extensions.agentos.agentos_router.agentos_authenticator import (
    AgentOSAuthenticator,
)
from agent_gateway.extensions.agentos.agentos_router.backend import (
    AgentApiError,
    SandboxInfo,
)
from agent_gateway.extensions.agentos.agentos_router.models import AgentInfo, ImageInfo
from agent_gateway.extensions.agentos.agentos_router.router_client import (
    AgentOSRouterClient,
    _is_agent_network_error,
    _is_ws_connect_retryable,
)
from agent_gateway.extensions.agentos.agentos_router.ssh_relay import (
    _is_ssh_connect_retryable,
)


@pytest.fixture(autouse=True)
def _clean_fd_state():
    reset_fd_pressure_state()
    yield
    reset_fd_pressure_state()


class _FakeControlBackend:
    def __init__(self) -> None:
        self.server_ready = True
        self.agent_namespace = "default"
        self.frontend_endpoint = "http://adx.test:8888"
        self.config = SimpleNamespace(token="test-adx-token")
        self.create_calls = 0
        self.delete_calls: list[str] = []
        self.send_exc: BaseException | None = None
        self.wait_exc: BaseException | None = None

    async def connect(self, uri: str) -> None:
        del uri

    async def disconnect(self) -> None:
        return None

    async def create_sandbox(
        self,
        *,
        namespace: str,
        name: str,
        workspace: str,
        runtime_spec: dict[str, Any],
        env_vars: dict[str, str] | None = None,
        mounts: list[dict[str, Any]] | None = None,
        builtin: bool | None = None,
        web_port: int | None = None,
        trace_id: str | None = None,
    ) -> SandboxInfo:
        del namespace, name, workspace, runtime_spec, env_vars, mounts, builtin, web_port, trace_id
        self.create_calls += 1
        return SandboxInfo(sandbox_id=f"sbx-{self.create_calls}", metadata={})

    async def delete_sandbox(self, sandbox_id: str) -> None:
        self.delete_calls.append(sandbox_id)

    async def get_agent_info(self, instance_id: str) -> dict[str, Any]:
        return {
            "instance_id": instance_id,
            "status": "running",
            "node_ip": "127.0.0.1",
            "sandbox_ip": "127.0.0.1",
            "env_vars": {},
        }

    async def wait_until_running(self, instance_id: str, **_kwargs: Any) -> dict[str, Any]:
        if self.wait_exc is not None:
            raise self.wait_exc
        return await self.get_agent_info(instance_id)

    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        del timeout
        if self.send_exc is not None:
            raise self.send_exc
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
        )

    async def send_request_stream(
        self,
        envelope: E2AEnvelope,
    ) -> AsyncIterator[AgentResponseChunk]:
        if self.send_exc is not None:
            raise self.send_exc
        yield AgentResponseChunk(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            is_complete=True,
        )


class _FakeWsClient:
    def __init__(self, backend: _FakeControlBackend) -> None:
        self._backend = backend
        self.connect_calls = 0

    def set_server_push_handler(self, _handler) -> None:
        return None

    def set_or_update_server_config(self, *, config, env=None) -> None:
        del config, env

    async def connect(self, _uri: str) -> None:
        self.connect_calls += 1

    async def disconnect(self) -> None:
        return None

    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        return await self._backend.send_request(envelope, timeout=timeout)

    def send_request_stream(
        self,
        envelope: E2AEnvelope,
    ) -> AsyncIterator[AgentResponseChunk]:
        return self._backend.send_request_stream(envelope)


class _FakeRegistry:
    async def get_image_info(self, image_name: str) -> ImageInfo:
        return ImageInfo(
            image_name=image_name,
            image_uri=f"harbor.local/adapted/{image_name}:latest",
            metadata={
                "agent_type": image_name,
                "runtime_spec": {
                    "runtime": "python3.11",
                    "sandbox_type": "docker",
                    "rootfs": {"imageurl": f"harbor.local/adapted/{image_name}:latest"},
                    "cpu": 1000,
                    "memory": 2048,
                },
                "env_vars": {},
            },
        )

    async def list_user_images(self, _user_id: str) -> list[ImageInfo]:
        return []

    async def register_agent(self, _agent_info: AgentInfo) -> None:
        return None

    async def unregister_agent(self, _agent_id: str, **_kwargs: Any) -> None:
        return None

    async def update_instance(self, _service_id: str, **_kwargs: Any) -> None:
        return None

    async def close(self) -> None:
        return None


def _make_router(
    backend: _FakeControlBackend,
    *,
    disconnect_cleanup_timeout_seconds: float = 0.03,
    connect_warmup_enabled: bool = False,
) -> AgentOSRouterClient:
    return AgentOSRouterClient(
        backend,
        _FakeRegistry(),
        AgentManager(),
        ws_client_factory=lambda: _FakeWsClient(backend),
        disconnect_cleanup_timeout_seconds=disconnect_cleanup_timeout_seconds,
        connect_warmup_enabled=connect_warmup_enabled,
    )


def _envelope(user_id: str = "u1", session_id: str = "sess-1") -> E2AEnvelope:
    return E2AEnvelope(
        request_id="req-1",
        channel="web",
        user_id=user_id,
        session_id=session_id,
        method=ReqMethod.CHAT_SEND.value,
        params={"content": "hello", "agent_type": "jiuwenswarm"},
    )


class _EmfileWebSocket:
    """Fake WebChannel WS whose recv iterator raises EMFILE mid-connection."""

    def __init__(self, user_id: str = "u1") -> None:
        self.remote_address = ("127.0.0.1", 50000)
        self.path = f"/ws?user_id={user_id}"
        self.request_headers = {"X-User-Id": user_id}
        self._authenticated_user_id = user_id
        self._verified_user_id = user_id
        self.sent_frames: list[str] = []
        self.closed = False

    async def send(self, payload: str) -> None:
        self.sent_frames.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        del code, reason
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        raise OSError(errno.EMFILE, "Too many open files")


@pytest.mark.asyncio
async def test_web_channel_emfile_disconnect_preserves_sandbox_while_zeroing_connections() -> None:
    backend = _FakeControlBackend()
    router = _make_router(backend, disconnect_cleanup_timeout_seconds=0.03)
    manager = ChannelManager(SimpleNamespace())
    web_channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    manager.register_channel(web_channel)
    router.set_channel_manager(manager)

    try:
        resp = await router.send_request(_envelope(user_id="u1"))
        assert resp.ok
        assert backend.create_calls == 1

        ws = _EmfileWebSocket(user_id="u1")
        await web_channel._connection_handler(ws, ws.path)
        await asyncio.sleep(0.08)

        assert is_fd_pressure_active()
        # Connection count accurately returns to 0 (no permanent positive leak)
        assert router._agent_manager.get_user_connection_count("u1") == 0
        # Healthy user sandbox was NOT deleted by _delayed_cleanup!
        assert backend.delete_calls == []
        runtimes = await router._agent_manager.list_user_agents("u1")
        assert len(runtimes) == 1
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_emfile_in_southbound_request_or_probe_never_force_deletes_sandbox() -> None:
    emfile = OSError(errno.EMFILE, "Too many open files")
    assert _is_ws_connect_retryable(emfile) is False
    assert is_fd_pressure_active()

    reset_fd_pressure_state()
    assert _is_ssh_connect_retryable(emfile) is False
    assert is_fd_pressure_active()

    reset_fd_pressure_state()
    assert _is_agent_network_error(emfile) is False
    assert is_fd_pressure_active()

    # End-to-end through ManagedRouter.send_request: EMFILE on send raises
    # without invoking _cleanup_agent_on_network_failure (delete_calls stays empty).
    reset_fd_pressure_state()
    backend = _FakeControlBackend()
    router = _make_router(backend)
    try:
        first = await router.send_request(_envelope(user_id="u1"))
        assert first.ok
        assert backend.create_calls == 1

        backend.send_exc = OSError(errno.EMFILE, "Too many open files")
        with pytest.raises(OSError) as exc_info:
            await router.send_request(_envelope(user_id="u1"))
        assert exc_info.value.errno == errno.EMFILE
        assert is_fd_pressure_active()
        assert backend.delete_calls == []

        # Likewise, if wait_until_running wraps EMFILE inside AgentApiError.__cause__,
        # _cleanup_agent_on_instance_unavailable skips force-deleting the sandbox.
        reset_fd_pressure_state()
        backend.send_exc = None
        await router._ws_pool.close_all()
        wrapped_probe_err = AgentApiError("ADX operation outcome is unknown")
        wrapped_probe_err.__cause__ = OSError(errno.ENFILE, "File table overflow")
        backend.wait_exc = wrapped_probe_err
        err_resp = await router.send_request(_envelope(user_id="u1"))
        assert not err_resp.ok
        assert is_fd_pressure_active()
        assert backend.delete_calls == []
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_managed_router_skips_warmup_pre_reconnect_and_ws_closed_cleanup_under_fd_pressure() -> None:
    backend = _FakeControlBackend()
    router = _make_router(
        backend,
        disconnect_cleanup_timeout_seconds=0.02,
        connect_warmup_enabled=True,
    )
    try:
        record_fd_exhaustion(OSError(errno.EMFILE, "Too many open files"), source="test")

        # 1. Connect event while FD pressure is active skips connect warmup sandbox creation
        await router._on_channel_event(
            ChannelEvent(event_type="connected", channel_type="web", user_id="u1")
        )
        await asyncio.sleep(0.05)
        assert backend.create_calls == 0
        assert router._warmup_tasks == {}

        # 2. Pre-reconnect is skipped while FD pressure is active
        router._schedule_pre_reconnect(
            user_id="u1",
            session_id="sess-1",
            agent_type="jiuwenswarm",
            instance_id="sbx-1",
        )
        assert router._pre_reconnect_tasks == {}

        # 3. Offline southbound WS close while FD pressure is active does not schedule cleanup
        router._agent_manager.decrement_user_connections("u1")
        assert router._agent_manager.get_user_connection_count("u1") == 0
        await router._handle_agent_ws_closed(
            SimpleNamespace(),
            user_id="u1",
            session_id="sess-1",
            agent_type="jiuwenswarm",
            instance_id="sbx-1",
            reason="ConnectionClosedError",
        )
        assert "u1" not in router._pending_cleanups
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_agentos_authenticator_bounds_pool_closes_on_shutdown_and_trips_emfile(
    monkeypatch,
) -> None:
    auth = AgentOSAuthenticator("http://iam.local:8000", timeout=4.0)
    pool = auth._auth_client._transport._pool  # type: ignore[attr-defined]
    assert pool._max_connections == 64
    assert pool._max_keepalive_connections == 16

    attempts = 0

    async def _post_emfile(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        err = httpx.ConnectError("socket open failed")
        err.__cause__ = OSError(errno.EMFILE, "Too many open files")
        raise err

    monkeypatch.setattr(auth._auth_client, "post", _post_emfile)
    result = await auth._authenticate_token("token-123")

    assert not result.success
    assert result.extensions.get("error_code") == "IAM_UNAVAILABLE"
    # Fails fast on attempt 1 instead of retrying 3 times under local EMFILE
    assert attempts == 1
    assert is_fd_pressure_active()

    # ManagedRouter.shutdown() closes the authenticator's underlying httpx client
    backend = _FakeControlBackend()
    router = _make_router(backend)
    router._auth_client = auth
    assert not auth._auth_client.is_closed
    await router.shutdown()
    assert auth._auth_client.is_closed
