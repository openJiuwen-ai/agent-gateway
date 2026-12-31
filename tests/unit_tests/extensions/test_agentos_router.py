from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from e2a.models import E2AEnvelope
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.message import ReqMethod

from agent_gateway import telemetry
from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_listen import _proxy_http
from agent_gateway.extensions.agentos.agentos_router.agent_manager import (
    AgentCreateFailed,
    AgentCreating,
    AgentDeleted,
    AgentFailure,
    AgentManager,
    AgentPreCreateError,
    AgentRebuildPending,
    AgentRuntime,
    AgentSandboxCleanupExhausted,
    DELETE_REASON_IDLE,
    DELETE_REASON_INSTANCE_UNAVAILABLE,
)
from agent_gateway.extensions.agentos.agentos_router.config import (
    DEFAULT_AGENT_WORKSPACE_ROOT,
    SshChannelEndpoint,
    agentos_router_selected,
    load_router_config,
    read_mapping_path,
    read_optional_float,
    resolve_float_setting,
)
from agent_gateway.extensions.agentos.agentos_router.backend import (
    AGENT_GENERATION_ENV,
    DEFAULT_THIRD_AGENT_PROBE_SETTINGS,
    RuntimeProbeSettings,
)
from agent_gateway.extensions.agentos.agentos_router.extension import AgentOSRouter
from agent_gateway.extensions.agentos.agentos_router.models import (
    AgentInfo,
    AgentStatus,
    ImageInfo,
)
from agent_gateway.extensions.agentos.agentos_router.registry_client import (
    InstanceRecord,
    LaunchSpec,
    RegistryConflictError,
    RegistryConnectionError,
    RegistryNotFoundError,
    RegistryValidationError,
    instance_service_id,
)
from agent_gateway.extensions.agentos.agentos_router.router_client import (
    USER_DIRECTORY_ENV_KEY,
    AgentOSRouterClient,
    _AUTO_RESUME_MAX_RETRIES,
    _MAX_UNCERTAIN_CREATE_ATTEMPTS,
    _RETIRED_SANDBOX_BUDGET_SECONDS,
    _RETIRED_SANDBOX_MAX_CLEANUP_ROUNDS,
    _SandboxAttempt,
    _extract_placement_ips,
    _is_agent_network_error,
    _is_ws_connect_retryable,
    sandbox_name,
    _third_agent_probe_port,
    _third_agent_ssh_probe_port,
    _with_default_third_agent_probes,
    _with_web_access_cmds,
    resolve_agent_workspace,
)
from agent_gateway.extensions.agentos.agentos_router.backend import (
    DEFAULT_RUNTIME_PROBE_SETTINGS,
    DEFAULT_THIRD_AGENT_PROBE_SETTINGS,
    RuntimeProbeSettings,
    SandboxInfo,
    AgentApiError,
    AgentCreateUncertainError,
    AgentDeleteRejectedError,
    AgentGenerationMismatchError,
    AgentNotFoundError,
    AgentNotVisibleError,
    AgentRequestNotSentError,
    AgentTimeoutError,
    deterministic_agent_instance_id,
)
from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.data.websocket import WebSocketConnection
from tests.unit_tests.extensions._workspace_links import link_workspace_directory


def _ssh_channel(
    *,
    ip: str = "0.0.0.0",
    port: int = 2222,
) -> SshChannelEndpoint:
    return SshChannelEndpoint(ip=ip, port=port)


class FakeAdxControlClient:
    def __init__(self) -> None:
        self.server_ready = True
        self.agent_namespace = "default"
        self.frontend_endpoint = "http://adx.test:8888"
        self.send_calls = 0
        self.create_calls = 0
        self.create_payloads: list[dict[str, Any]] = []
        self.delete_calls: list[str] = []
        self.config = SimpleNamespace(token="test-adx-token")
        self.ws_connect_uris: list[str] = []
        self.wait_running_calls: list[str] = []
        self.get_info_statuses: list[str] = []
        self.sandbox_env_vars: dict[str, dict[str, Any]] = {}

    async def connect(self, uri: str) -> None:
        del uri
        return None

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
        self.create_calls += 1
        payload = {
            "namespace": namespace,
            "name": name,
            "workspace": workspace,
            "runtime_spec": dict(runtime_spec),
            "env_vars": dict(env_vars or {}),
            "mounts": list(mounts or []),
        }
        if trace_id:
            payload["trace_id"] = trace_id
        self.create_payloads.append(payload)
        sandbox_id = f"sbx-{self.create_calls}"
        self.sandbox_env_vars[sandbox_id] = dict(payload["env_vars"])
        return SandboxInfo(
            sandbox_id=sandbox_id,
            metadata=payload,
        )

    async def delete_sandbox(self, sandbox_id: str) -> None:
        self.delete_calls.append(sandbox_id)

    async def get_agent_info(self, instance_id: str) -> dict:
        status = "running"
        if self.get_info_statuses:
            status = self.get_info_statuses.pop(0)
        return {
            "instance_id": instance_id,
            "status": status,
            "node_ip": "127.0.0.1",
            "sandbox_ip": "127.0.0.1",
            "env_vars": dict(self.sandbox_env_vars.get(instance_id, {})),
        }

    async def wait_until_running(
        self, instance_id: str, *, expected_generation: str | None = None,
        deadline: float | None = None, confirmed_runtime_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict:
        self.wait_running_calls.append(instance_id)
        while True:
            info = await self.get_agent_info(instance_id)
            if str(info.get("status") or "").lower() in {"", "running"}:
                return info

    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        self.send_calls += 1
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
        )

    async def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        self.send_calls += 1
        yield AgentResponseChunk(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or ""),
            is_complete=True,
        )


class FakeAgentWsClient:
    """create 后 WS 直连 instance 的假客户端：send 委托给 FakeAdxControlClient 计数。"""

    def __init__(self, backend: FakeAdxControlClient) -> None:
        self._backend = backend
        self.connected_uris: list[str] = []
        self.disconnected = False
        self.push_handler = None

    def set_server_push_handler(self, handler) -> None:
        self.push_handler = handler

    def set_or_update_server_config(self, *, config, env=None) -> None:
        del config, env

    async def connect(self, uri: str) -> None:
        self.connected_uris.append(uri)
        self._backend.ws_connect_uris.append(uri)

    async def disconnect(self) -> None:
        self.disconnected = True

    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        return await self._backend.send_request(envelope)

    def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        return self._backend.send_request_stream(envelope)


class _Http502(Exception):
    status_code = 502


class FlakyAgentWsClient(FakeAgentWsClient):
    """前 N 次 connect 回 502，模拟 agentserver 冷启动未就绪."""

    fail_times = 2
    instances: list["FlakyAgentWsClient"] = []

    def __init__(self, backend: FakeAdxControlClient) -> None:
        super().__init__(backend)
        self.connect_attempts = 0
        self.connect_headers: list[dict] = []
        type(self).instances.append(self)

    async def connect(self, uri: str, extra_headers=None) -> None:
        self.connect_attempts += 1
        self.connect_headers.append(dict(extra_headers or {}))
        total = sum(c.connect_attempts for c in type(self).instances)
        if total <= self.fail_times:
            raise _Http502("server rejected WebSocket connection: HTTP 502")
        await super().connect(uri)


def _router_client(
    backend: FakeAdxControlClient,
    registry: FakeRegistryClient | None = None,
    agent_manager: AgentManager | None = None,
    **kwargs: Any,
) -> AgentOSRouterClient:
    kwargs.setdefault("ws_client_factory", lambda: FakeAgentWsClient(backend))
    return AgentOSRouterClient(
        backend,
        registry if registry is not None else FakeRegistryClient(),
        agent_manager if agent_manager is not None else AgentManager(),
        **kwargs,
    )


def test_managed_client_defaults_to_a_data_connection() -> None:
    router = _router_client(FakeAdxControlClient(), ws_client_factory=None)
    connection = router._ws_pool._factory()
    assert isinstance(connection, WebSocketConnection)
    assert not isinstance(connection, SouthboundAgentClient)


@pytest.mark.asyncio
async def test_register_web_handlers_binds_container_file_client_for_agentos_router() -> None:
    from agent_gateway.channel_manager.base import RobotMessageRouter
    from agent_gateway.channel_manager.web.app_web_handlers import WebHandlersBindParams, _register_web_handlers
    from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig

    router = _router_client(FakeAdxControlClient())
    router_channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    _register_web_handlers(WebHandlersBindParams(channel=router_channel, agent_client=router))
    assert router_channel.container_file_client is router
    methods = router_channel.registered_methods()
    assert "file.raw.read" not in methods
    assert "file.raw.write" not in methods
    assert "file.content.write" not in methods

    plain_channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    _register_web_handlers(WebHandlersBindParams(channel=plain_channel, agent_client=WebSocketConnection()))
    assert plain_channel.container_file_client is None


class FakeRegistryClient:
    def __init__(self) -> None:
        self.registered: list[AgentInfo] = []
        self.unregistered: list[dict[str, str]] = []
        self.unregistered_expected: list[str] = []
        self.updated_instances: list[dict] = []
        self.image_lookups = 0
        self.list_user_images_calls: list[str] = []

    async def get_image_info(self, image_name: str) -> ImageInfo:
        self.image_lookups += 1
        imageurl = f"harbor.local/adapted/{image_name}:latest"
        runtime_spec = {
            "runtime": "python3.11",
            "sandbox_type": "docker",
            "rootfs": {
                "imageurl": imageurl,
                "user": "agentos",
                "ports": ["tcp:22"],
            },
            "cpu": 1000,
            "memory": 2048,
        }
        return ImageInfo(
            image_name=image_name,
            image_uri=imageurl,
            metadata={
                "agent_type": image_name,
                "runtime_spec": runtime_spec,
                "env_vars": {},
                "source": "local_stub",
            },
        )

    async def list_user_images(self, user_id: str) -> list[ImageInfo]:
        self.list_user_images_calls.append(user_id)
        return [
            ImageInfo(
                image_name="opencode",
                image_uri="registry://opencode:latest",
                metadata={
                    "agent_type": "opencode",
                    "name": "opencode",
                    "user_id": user_id,
                    "access_mode": [
                        {"name": "tui", "port": "2222", "cmd": "opencode"},
                        {"name": "web", "port": "8080", "cmd": "serve"},
                        {"name": "web_svc_port", "port": "19101"},
                    ],
                },
            ),
        ]

    async def register_agent(self, agent_info: AgentInfo) -> None:
        self.registered.append(agent_info)

    async def unregister_agent(
        self,
        agent_id: str,
        *,
        user_id: str | None = None,
        agent_type: str | None = None,
        expected_instance_id: str = "",
    ) -> None:
        self.unregistered_expected.append(str(expected_instance_id or ""))
        self.unregistered.append(
            {
                "agent_id": str(agent_id or ""),
                "user_id": str(user_id or ""),
                "agent_type": str(agent_type or ""),
            }
        )

    async def update_instance(
        self,
        service_id: str,
        *,
        node: str | None = None,
        address: str | None = None,
        instance_id: str | None = None,
        status: str | None = None,
    ) -> None:
        self.updated_instances.append(
            {
                "service_id": service_id,
                "node": node,
                "address": address,
                "instance_id": instance_id,
                "status": status,
            }
        )

    async def close(self) -> None:
        return None


def _envelope(*, agent_type: str | None = None) -> E2AEnvelope:
    params = {"query": "hello"}
    if agent_type is not None:
        params["agent_type"] = agent_type
    return E2AEnvelope(
        request_id="req-1",
        channel="web",
        user_id="u1",
        session_id="sess-1",
        params=params,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_preparation_timeout_releases_runtime_without_retiring_it(stream: bool) -> None:
    backend = FakeAdxControlClient()
    prepare = AsyncMock(side_effect=TimeoutError("preparation failed"))
    router = _router_client(backend, prepare_envelope=prepare)
    try:
        with pytest.raises(TimeoutError, match="preparation failed"):
            if stream:
                await anext(router._send_request_stream_native(_envelope()))
            else:
                await router._send_request_native(_envelope())

        runtime = await router._agent_manager.get_agent("u1", "jiuwenswarm")
        assert runtime is not None and runtime.is_ready() and runtime.task_count == 0
        assert backend.send_calls == 0
        prepare.assert_awaited_once()
    finally:
        await router.disconnect()


@pytest.mark.asyncio
async def test_broadcast_request_prepares_outbound_envelope() -> None:
    backend = FakeAdxControlClient()
    prepared: list[E2AEnvelope] = []

    async def prepare(envelope: E2AEnvelope) -> None:
        prepared.append(envelope)
        envelope.channel_context["prepared"] = True

    client = _router_client(backend, prepare_envelope=prepare)
    try:
        created = await client.send_request(_envelope())
        assert created.ok
        prepared.clear()
        send_calls_before = backend.send_calls

        results = await client.broadcast_request(
            E2AEnvelope(
                request_id="quota-refresh-1",
                channel="gateway",
                method="workspace.quota_policy.refresh",
                params={},
            )
        )

        assert results and results[0].ok
        assert backend.send_calls == send_calls_before + 1
        assert len(prepared) == 1
        assert prepared[0].channel_context.get("prepared") is True
        assert prepared[0].method == "workspace.quota_policy.refresh"
    finally:
        await client.disconnect()


@pytest.mark.asyncio
async def test_swarm_request_creates_builtin_supervisor_runtime() -> None:
    """The builtin agent uses an inline supervisor runtime without a registry image lookup."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)
    envelope = _envelope()

    response = await client.send_request(envelope)
    # _register_agent is fire-and-forget; yield so it completes before assertions
    # (shutdown would cancel pending background tasks before they run).
    await asyncio.sleep(0.05)

    assert response.ok
    # Builtin path does not consult the image registry.
    assert registry.image_lookups == 0
    # Builtin path creates a supervisor sandbox instead of invoking a platform function.
    assert backend.create_calls == 1
    assert backend.send_calls == 1
    # The builtin runtime_spec uses supervisor + cmds (no registry image lookup).
    spec = backend.create_payloads[0]["runtime_spec"]
    assert spec["sandbox_type"] == "supervisor"
    assert spec["runtime"] == "python3.11"
    fixed_port = "18092"
    assert spec["probes"] == {
        "startup": {
            "tcpSocket": {"port": int(fixed_port)},
            "initialDelaySeconds": 3,
            "periodSeconds": 3,
            "timeoutSeconds": 2,
            "failureThreshold": 6,
        },
        "liveness": {
            "tcpSocket": {"port": int(fixed_port)},
            "timeoutSeconds": 2,
            "failureThreshold": 3,
        },
    }
    assert spec["cmds"] == [
        ["sh", "-c", f"exec jiuwenswarm-agentserver --port {fixed_port}"]
    ]
    assert spec["cpu"] == 2000
    assert spec["memory"] == 4096
    assert spec["rootfs"]["imageurl"] == "jiuwenswarm-agent-runtime:latest"
    assert spec["rootfs"]["user"] == "agentos"
    env = dict(backend.create_payloads[0]["env_vars"])
    generation = env.pop(AGENT_GENERATION_ENV)
    assert backend.create_payloads[0]["name"] == f"gateway-{generation}"
    # builtin 路径不注入 AGENT_SERVER_HOST: 留空让沙箱内 agentserver 自行检测
    # 沙箱本地非 loopback IP(ISOLATED 模式 bind veth 地址, 见
    # app_agentserver._resolve_bind_host); 单机版默认仍 127.0.0.1。
    assert "AGENT_SERVER_HOST" not in env
    assert env == {
        USER_DIRECTORY_ENV_KEY: backend.create_payloads[0]["workspace"],
        "JIUWENSWARM_RUNTIME_PROFILE": "agentos",
        "TOOL_SANDBOX_IDLE_TIMEOUT": "600",
        "TOOL_SANDBOX_CPU": "2000",
        "TOOL_SANDBOX_MEMORY": "4096",
    }
    # create 后通过 frontend WS 代理直连 instance（不走 invoke 链路）。
    assert backend.ws_connect_uris == [
        "ws://adx.test:8888/agent/ws"
        f"?target=urn%3Aadx%3Ainstance%3Asbx-1&port={fixed_port}"
    ]
    # WS 连前 wait running；后台注册再 wait 一次，把 placeholder address
    # PATCH 成 Environment/jiuwenbox 的实际 node/sandbox IP。
    assert backend.wait_running_calls == ["sbx-1", "sbx-1"]
    assert registry.updated_instances == [
        {
            "service_id": instance_service_id("u1", "jiuwenswarm"),
            "node": "127.0.0.1",
            "address": "127.0.0.1",
            "instance_id": "sbx-1",
            "status": None,
        }
    ]
    # Agent is registered with the registry (fire-and-forget background task).
    assert len(registry.registered) == 1
    assert registry.registered[0].agent_type == "jiuwenswarm"
    # A builtin runtime is tracked in the agent manager.
    agents = await agent_manager.list_user_agents("u1")
    assert len(agents) == 1
    assert agents[0].info.agent_type == "jiuwenswarm"
    assert agents[0].info.sandbox_id == "sbx-1"
    # attach_to_envelope populated the routing context.
    assert envelope.channel_context["agent_type"] == "jiuwenswarm"
    assert envelope.channel_context["agent_id"] == agents[0].info.agent_id
    assert envelope.channel_context["sandbox_id"] == "sbx-1"

    await client.shutdown()


@pytest.mark.asyncio
async def test_web_moa_status_routes_to_authenticated_user_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_gateway.channel_manager.web.app_web_handlers import (
        WebHandlersBindParams,
        _register_web_handlers,
    )

    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(backend, agent_manager=manager)
    client._server_ready = True
    payload = {"configured": True, "aggregator_model_name": "model-a", "aggregator_alias": "Alias a"}
    send_request = AsyncMock(return_value=AgentResponse(request_id="status", channel_id="web", payload=payload))
    monkeypatch.setattr(backend, "send_request", send_request)
    channel = SimpleNamespace(
        channel_id="web", methods={}, send_response=AsyncMock(),
        on_connect=lambda _: None, on_disconnect=lambda _: None,
    )
    channel.register_method = lambda method, callback, *, local_only=False: channel.methods.update({method: callback})
    _register_web_handlers(WebHandlersBindParams(channel=channel, agent_client=client))
    selection = {"kind": "model_group", "id": "mgp_moa"}
    ws = object()
    try:
        await channel.methods["config.moa_status"](
            ws, "status", {"model_selection": selection, "user_id": "u1"},
            "chat", "alice",
        )
        send_request.assert_awaited_once()
        envelope = send_request.await_args.args[0]
        assert envelope.method == ReqMethod.CONFIG_MOA_STATUS.value
        assert envelope.user_id == "alice"
        assert envelope.session_id == "chat"
        assert envelope.params == {"model_selection": selection}
        assert envelope.channel_context["sandbox_id"] == "sbx-1"
        agents = await manager.list_user_agents("alice")
        assert len(agents) == 1
        assert agents[0].info.sandbox_id == "sbx-1"
        assert await manager.list_user_agents("u1") == []
        channel.send_response.assert_awaited_once_with(
            ws, "status", ok=True, payload=payload, error=None, code=None,
        )
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_new_sandbox_uses_overridden_agent_sandbox_resources() -> None:
    """A management-plane override is passed to the next created sandbox."""
    backend = FakeAdxControlClient()
    client = _router_client(
        backend,
        agent_sandbox_cpu=2000,
        agent_sandbox_memory=4096,
    )

    client.apply_remote_overrides(
        {"agent_sandbox": {"cpu": 8000, "memory": 16384}}
    )
    response = await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    assert response.ok
    spec = backend.create_payloads[0]["runtime_spec"]
    assert spec["cpu"] == 8000
    assert spec["memory"] == 16384


@pytest.mark.asyncio
async def test_new_agentserver_instance_carries_tool_sandbox_env() -> None:
    """Tool Sandbox settings ride the builtin AgentServer create request."""
    backend = FakeAdxControlClient()
    client = _router_client(
        backend,
        tool_sandbox_idle_timeout_seconds=120,
        tool_sandbox_cpu=3000,
        tool_sandbox_memory=5000,
    )

    client.apply_remote_overrides(
        {"tool_sandbox": {"idle_timeout": 45, "cpu": 4000, "memory": 8192}}
    )
    response = await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    assert response.ok
    env_vars = backend.create_payloads[0]["env_vars"]
    assert env_vars["TOOL_SANDBOX_IDLE_TIMEOUT"] == "45"
    assert env_vars["TOOL_SANDBOX_CPU"] == "4000"
    assert env_vars["TOOL_SANDBOX_MEMORY"] == "8192"


@pytest.mark.asyncio
async def test_builtin_create_honors_probe_settings() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        AgentManager(),
        probe_settings=RuntimeProbeSettings(
            startup_initial_delay_seconds=5,
            startup_period_seconds=4,
            startup_timeout_seconds=1,
            startup_failure_threshold=8,
            liveness_timeout_seconds=3,
            liveness_failure_threshold=5,
        ),
    )
    try:
        await client.send_request(_envelope())
        await asyncio.sleep(0.05)
        assert backend.create_payloads[0]["runtime_spec"]["probes"] == {
            "startup": {
                "tcpSocket": {"port": 18092},
                "initialDelaySeconds": 5,
                "periodSeconds": 4,
                "timeoutSeconds": 1,
                "failureThreshold": 8,
            },
            "liveness": {
                "tcpSocket": {"port": 18092},
                "timeoutSeconds": 3,
                "failureThreshold": 5,
            },
        }
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_create_honors_probe_settings() -> None:
    backend = FakeAdxControlClient()
    custom = RuntimeProbeSettings(
        startup_initial_delay_seconds=5,
        startup_period_seconds=4,
        startup_timeout_seconds=1,
        startup_failure_threshold=8,
        liveness_timeout_seconds=3,
        liveness_failure_threshold=5,
    )
    client = _router_client(
        backend,
        FakeRegistryClient(),
        AgentManager(),
        probe_settings=custom,
    )
    try:
        await client.send_request(_envelope(agent_type="opencode"))
        assert backend.create_payloads[0]["runtime_spec"]["probes"] == {
            "startup": {
                "tcpSocket": {"port": 2222},
                "initialDelaySeconds": 5,
                "periodSeconds": 4,
                "timeoutSeconds": 1,
                "failureThreshold": 8,
            },
            "liveness": {
                "tcpSocket": {"port": 2222},
                "timeoutSeconds": 3,
                "failureThreshold": 5,
            },
        }
    finally:
        await client.shutdown()


def test_with_default_third_agent_probes_keeps_third_defaults_when_unconfigured() -> None:
    spec = {"rootfs": {"ports": ["tcp:22"]}}
    injected = _with_default_third_agent_probes(
        spec, ssh_port=2222, probe_settings=DEFAULT_RUNTIME_PROBE_SETTINGS
    )
    assert injected["probes"]["startup"]["initialDelaySeconds"] == 2
    assert injected["probes"]["startup"]["failureThreshold"] == 8

    custom = RuntimeProbeSettings(startup_failure_threshold=10)
    overridden = _with_default_third_agent_probes(
        spec, ssh_port=2222, probe_settings=custom
    )
    assert overridden["probes"]["startup"]["failureThreshold"] == 10
    assert overridden["probes"]["startup"]["initialDelaySeconds"] == 3


def test_with_web_access_cmds_fills_from_access_mode_web() -> None:
    spec = {"runtime": "python3.11"}
    filled = _with_web_access_cmds(
        spec,
        image_metadata={
            "access_mode": [
                {"name": "tui", "port": "2222", "cmd": "openclaw"},
                {
                    "name": "web",
                    "port": "18979",
                    "cmd": "openclaw gateway \\   --bind lan \\   --port 18979 run",
                },
            ]
        },
    )
    assert filled["cmds"] == [
        ["openclaw", "gateway", "--bind", "lan", "--port", "18979", "run"]
    ]


def test_with_web_access_cmds_prepends_registry_cmds() -> None:
    spec = {"cmds": [["echo", "keep"], ["sleep", "1"]]}
    filled = _with_web_access_cmds(
        spec,
        image_metadata={
            "access_mode": [{"name": "web", "port": "18979", "cmd": "serve"}],
        },
    )
    assert filled["cmds"] == [["serve"], ["echo", "keep"], ["sleep", "1"]]


def test_with_web_access_cmds_skips_without_web_cmd() -> None:
    spec = {"cmds": []}
    empty = _with_web_access_cmds(
        spec,
        image_metadata={"access_mode": [{"name": "tui", "port": "2222", "cmd": "cli"}]},
    )
    assert "cmds" not in empty


def test_is_ws_connect_retryable_for_cold_start_proxy_errors() -> None:
    assert _is_ws_connect_retryable(_Http502("HTTP 502"))
    assert _is_ws_connect_retryable(ConnectionRefusedError())
    assert not _is_ws_connect_retryable(ValueError("bad port"))


@pytest.mark.asyncio
async def test_get_ws_client_retries_http_502_until_ready(monkeypatch) -> None:
    """create 后首连 502 时，_get_ws_client 应退避重试直到 agentserver 就绪."""
    import agent_gateway.extensions.agentos.agentos_router.router_client as router_mod

    monkeypatch.setattr(router_mod, "_WS_CONNECT_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(router_mod, "_WS_CONNECT_READY_TIMEOUT_SECONDS", 2.0)

    backend = FakeAdxControlClient()
    FlakyAgentWsClient.instances = []
    FlakyAgentWsClient.fail_times = 2
    client = _router_client(
        backend,
        ws_client_factory=lambda: FlakyAgentWsClient(backend),
    )

    response = await client.send_request(_envelope())
    await client.shutdown()

    assert response.ok
    assert backend.send_calls == 1
    assert len(backend.ws_connect_uris) == 1
    assert sum(c.connect_attempts for c in FlakyAgentWsClient.instances) == 3
    trace_ids = [
        str(hdr.get("X-Trace-Id") or "")
        for client in FlakyAgentWsClient.instances
        for hdr in client.connect_headers
    ]
    assert len(trace_ids) == 3
    assert all(trace_ids)
    assert len(set(trace_ids)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("retire", ["instance", "shutdown", "runtime"])
async def test_ws_retry_stops_when_the_original_attempt_is_retired(monkeypatch, retire) -> None:
    from agent_gateway.southbound.data import managed_websocket

    backend = FakeAdxControlClient()
    sockets = []
    sleeping, resume = asyncio.Event(), asyncio.Event()

    async def backoff(delay):
        sleeping.set()
        await resume.wait()

    class ColdSocket(FakeAgentWsClient):
        async def connect(self, uri, extra_headers=None):
            if len(sockets) == 1:
                raise _Http502("HTTP 502")
            await super().connect(uri)

    def factory():
        sockets.append(ColdSocket(backend))
        return sockets[-1]

    pool_asyncio = SimpleNamespace(**vars(asyncio))
    pool_asyncio.sleep = backoff
    monkeypatch.setattr(managed_websocket, "asyncio", pool_asyncio)
    client = _router_client(backend, ws_client_factory=factory)
    sending = asyncio.create_task(client.send_request(_envelope()))
    try:
        await asyncio.wait_for(sleeping.wait(), 3)
        assert sockets[0].disconnected
        if retire == "instance":
            await client._close_ws_client("sbx-1")
        elif retire == "shutdown":
            await client.shutdown()
        else:
            await client._agent_manager.pop_agent("u1", "jiuwenswarm")
        resume.set()
        with pytest.raises(AgentDeleted):
            await asyncio.wait_for(sending, 3)
        assert len(sockets) == 1
        assert not backend.send_calls and not client._ws_pool.connecting and not client._ws_pool.clients
    finally:
        resume.set()
        await asyncio.gather(sending, return_exceptions=True)
        await client.shutdown()


@pytest.mark.asyncio
async def test_get_ws_client_waits_until_environment_status_running() -> None:
    """连 WS 前先 GET 等到 Environment status=running。"""
    backend = FakeAdxControlClient()
    backend.get_info_statuses = ["creating", "running"]
    client = _router_client(backend)

    response = await client.send_request(_envelope())
    await client.shutdown()

    assert response.ok
    assert backend.wait_running_calls
    assert set(backend.wait_running_calls) == {"sbx-1"}
    assert backend.ws_connect_uris


@pytest.mark.asyncio
async def test_get_ws_client_coalesces_concurrent_first_connect(monkeypatch) -> None:
    """同一 instance 并发首连只跑一轮就绪等待，其它请求等 Future."""
    import agent_gateway.extensions.agentos.agentos_router.router_client as router_mod

    monkeypatch.setattr(router_mod, "_WS_CONNECT_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(router_mod, "_WS_CONNECT_READY_TIMEOUT_SECONDS", 2.0)

    backend = FakeAdxControlClient()
    FlakyAgentWsClient.instances = []
    FlakyAgentWsClient.fail_times = 1
    client = _router_client(
        backend,
        ws_client_factory=lambda: FlakyAgentWsClient(backend),
    )

    results = await asyncio.gather(
        client.send_request(_envelope()),
        client.send_request(_envelope()),
    )
    await client.shutdown()

    assert all(r.ok for r in results)
    assert backend.create_calls == 1
    assert backend.send_calls == 2
    # leader 重试 2 次 connect；followers 共用结果，不再另起一轮 connect 风暴
    assert sum(c.connect_attempts for c in FlakyAgentWsClient.instances) == 2


@pytest.mark.asyncio
async def test_swarm_request_repeated_reuses_single_runtime() -> None:
    """Repeated jiuwenswarm requests reuse a single runtime (single-flight create)."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    await client.send_request(_envelope())
    await client.send_request(_envelope())
    await client.shutdown()

    assert registry.image_lookups == 0
    # Single-flight: only the first request creates the sandbox.
    assert backend.create_calls == 1
    assert backend.send_calls == 2
    # Only one runtime is tracked for the user.
    agents = await agent_manager.list_user_agents("u1")
    assert len(agents) == 1
    assert agents[0].info.agent_type == "jiuwenswarm"


@pytest.mark.asyncio
async def test_chat_interrupt_does_not_cold_start_when_no_runtime() -> None:
    """chat.interrupt 在没有就绪实例时不得冷启动沙箱（no-op 成功）。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    cancel = E2AEnvelope(
        request_id="req-cancel",
        channel="tui",
        user_id="u1",
        session_id="sess-1",
        method=ReqMethod.CHAT_CANCEL.value,
        params={"intent": "cancel", "session_id": "sess-1"},
    )

    response = await client.send_request(cancel)

    assert response.ok
    assert response.payload == {
        "event_type": "chat.interrupt_result",
        "success": True,
        "session_id": "sess-1",
    }
    assert backend.create_calls == 0
    assert await agent_manager.list_user_agents("u1") == []

    await client.shutdown()


@pytest.mark.asyncio
async def test_chat_interrupt_forwards_to_ready_runtime() -> None:
    """chat.interrupt 在已有 READY builtin 时正常转发，不额外建沙箱。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    # 正常 chat 先冷启动 builtin 实例。
    await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    cancel = E2AEnvelope(
        request_id="req-cancel",
        channel="tui",
        user_id="u1",
        session_id="sess-1",
        method=ReqMethod.CHAT_CANCEL.value,
        params={"intent": "cancel", "session_id": "sess-1"},
    )

    response = await client.send_request(cancel)

    assert response.ok
    assert backend.create_calls == 1
    assert backend.send_calls == 2
    await client.shutdown()


@pytest.mark.asyncio
async def test_webui_connection_closed_does_not_cold_start_when_no_runtime() -> None:
    """webui.connection.closed 在没有就绪实例时不得冷启动沙箱（no-op 成功）。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    cleanup = E2AEnvelope(
        request_id="req-closed",
        channel="web",
        user_id="u1",
        session_id=None,
        method=ReqMethod.WEBUI_CONNECTION_CLOSED.value,
        params={},
    )

    response = await client.send_request(cleanup)

    assert response.ok
    assert response.payload == {"status": "closed"}
    assert backend.create_calls == 0
    assert await agent_manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_webui_connection_closed_forwards_to_ready_runtime() -> None:
    """webui.connection.closed 在已有 READY builtin 时正常转发，不额外建沙箱。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    cleanup = E2AEnvelope(
        request_id="req-closed",
        channel="web",
        user_id="u1",
        session_id=None,
        method=ReqMethod.WEBUI_CONNECTION_CLOSED.value,
        params={},
    )

    response = await client.send_request(cleanup)

    assert response.ok
    assert backend.create_calls == 1
    assert backend.send_calls == 2
    await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [AgentStatus.CREATING, AgentStatus.FAILED])
async def test_webui_connection_closed_skips_non_ready_runtime(status: AgentStatus) -> None:
    """清理通知遇到未就绪实例时不等待、不新建，直接 no-op 成功。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client.send_request(_envelope())
    await asyncio.sleep(0.05)
    agents = await agent_manager.list_user_agents("u1")
    assert len(agents) == 1
    agent_manager._runtimes[agents[0].key].info.status = status

    cleanup = E2AEnvelope(
        request_id="req-closed",
        channel="web",
        user_id="u1",
        session_id=None,
        method=ReqMethod.WEBUI_CONNECTION_CLOSED.value,
        params={},
    )

    response = await client.send_request(cleanup)

    assert response.ok
    assert response.payload == {"status": "closed"}
    assert backend.create_calls == 1
    assert backend.send_calls == 1
    await client.shutdown()


def _cron_sessions_delete_envelope(*, user_id: str = "u1") -> E2AEnvelope:
    return E2AEnvelope(
        request_id="req-cron-sessions",
        channel="__cron__",
        user_id=user_id,
        session_id=None,
        method=ReqMethod.CRON_SESSIONS_DELETE.value,
        params={"cron_id": "job-1"},
    )


@pytest.mark.asyncio
async def test_cron_sessions_delete_does_not_cold_start_when_no_runtime() -> None:
    """cron.sessions.delete 在没有就绪实例时不得冷启动沙箱（no-op 成功）。

    A deleted account has no sandbox to hold any session. Starting one just to
    be told there is nothing to delete would bring the sandbox back.
    """
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    response = await client.send_request(_cron_sessions_delete_envelope())

    assert response.ok
    assert response.payload == {"status": "noop", "results": [], "failed_count": 0}
    assert backend.create_calls == 0
    assert await agent_manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_cron_sessions_delete_forwards_to_ready_runtime() -> None:
    """cron.sessions.delete 在已有 READY builtin 时正常转发，不额外建沙箱。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    response = await client.send_request(_cron_sessions_delete_envelope())

    assert response.ok
    assert backend.create_calls == 1
    assert backend.send_calls == 2
    await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [AgentStatus.CREATING, AgentStatus.FAILED])
async def test_cron_sessions_delete_skips_non_ready_runtime(status: AgentStatus) -> None:
    """删除会话遇到未就绪实例时不等待、不新建，直接 no-op 成功。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client.send_request(_envelope())
    await asyncio.sleep(0.05)
    agents = await agent_manager.list_user_agents("u1")
    assert len(agents) == 1
    agent_manager._runtimes[agents[0].key].info.status = status

    response = await client.send_request(_cron_sessions_delete_envelope())

    assert response.ok
    assert response.payload == {"status": "noop", "results": [], "failed_count": 0}
    assert backend.create_calls == 1
    assert backend.send_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_cron_sessions_delete_that_cannot_be_answered_is_a_routing_error() -> None:
    """删除会话的请求定位不到实例时必须失败，不能伪装成“没有会话可删”。

    The scheduler removes the cron job's record once this request succeeds, so
    a failure must stay a failure: the job is then tried again later.
    """
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())

    response = await client.send_request(_cron_sessions_delete_envelope(user_id=""))

    assert not response.ok
    assert "user_id is required" in response.payload["error"]
    assert backend.create_calls == 0
    assert backend.send_calls == 0
    await client.shutdown()


@pytest.mark.asyncio
async def test_cron_sessions_delete_fails_when_instances_are_keyed_by_session() -> None:
    """实例按会话划分时，不带会话的删除会话请求定位不到实例，同样必须失败。"""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager(key_fields=("user_id", "agent_type", "session_id"))
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client.send_request(_envelope())
    await asyncio.sleep(0.05)

    response = await client.send_request(_cron_sessions_delete_envelope())

    assert not response.ok
    assert "session_id is required" in response.payload["error"]
    assert backend.create_calls == 1  # The one from the chat request; nothing was started for the cleanup.
    assert backend.send_calls == 1  # And nothing was sent to it.
    await client.shutdown()


@pytest.mark.asyncio
async def test_webui_connection_closed_that_cannot_be_answered_is_still_a_noop() -> None:
    """连接关闭通知的处理不变：定位不到实例时直接成功。"""
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())

    cleanup = E2AEnvelope(
        request_id="req-closed",
        channel="web",
        user_id="",
        session_id=None,
        method=ReqMethod.WEBUI_CONNECTION_CLOSED.value,
        params={},
    )

    response = await client.send_request(cleanup)

    assert response.ok
    assert response.payload == {"status": "closed"}
    assert backend.create_calls == 0
    await client.shutdown()


def test_resolve_agent_workspace_requires_existing_writable_dir(tmp_path) -> None:
    workspace_root = tmp_path / "ws"
    alice = workspace_root / "alice"
    alice.mkdir(parents=True)
    alice.chmod(0o777)
    assert resolve_agent_workspace("alice", workspace_root=str(workspace_root)) == str(alice)
    # 路径穿越被安全化：sanitized 目录也必须已存在才能通过校验。
    sanitized = workspace_root / "alice_.._bob"
    sanitized.mkdir(parents=True)
    assert resolve_agent_workspace(
        "alice/../bob", workspace_root=str(workspace_root)
    ) == str(sanitized)


@pytest.mark.parametrize("user", [".", ".."])
def test_resolve_agent_workspace_requires_a_user_directory(tmp_path, user) -> None:
    with pytest.raises(ValueError, match="workspace name"):
        resolve_agent_workspace(user, workspace_root=str(tmp_path))


def test_resolve_agent_workspace_preserves_root_after_parent_traversal(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "home" / "child").mkdir(parents=True)
    link_workspace_directory(tmp_path / "link", tmp_path / "home" / "child")
    (tmp_path / "imports" / "alice").mkdir(parents=True)
    # Windows collapses link/.. before following link; POSIX follows it first.
    users = (tmp_path if os.name == "nt" else tmp_path / "home") / "users"
    link_workspace_directory(users, tmp_path / "imports")

    assert resolve_agent_workspace("alice", workspace_root="link/../users") == str(users / "alice")


def test_resolve_agent_workspace_checks_symlink_target(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    users = tmp_path / "users"
    target = tmp_path / "target"
    if os.name == "nt":
        # A directory junction cannot change into a file link. Redirect its parent.
        target.mkdir()
        link_workspace_directory(users, target)
        target = target / "alice"
    else:
        users.mkdir()
        (users / "alice").symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="does not exist"):
        resolve_agent_workspace("alice", workspace_root="users")
    target.touch()
    with pytest.raises(ValueError, match="not a directory"):
        resolve_agent_workspace("alice", workspace_root="users")


def test_resolve_agent_workspace_rejects_missing_dir(tmp_path) -> None:
    workspace_root = tmp_path / "ws"
    with pytest.raises(ValueError, match="does not exist"):
        resolve_agent_workspace("nobody", workspace_root=str(workspace_root))


def test_resolve_agent_workspace_rejects_non_directory(tmp_path) -> None:
    workspace_root = tmp_path / "ws"
    file_path = workspace_root / "file"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("x")
    with pytest.raises(ValueError, match="not a directory"):
        resolve_agent_workspace("file", workspace_root=str(workspace_root))


@pytest.mark.asyncio
async def test_missing_workspace_precreate_failure_is_retryable(tmp_path) -> None:
    """workspace 未就绪导致的 pre-create 失败不应被缓存为永久 FAILED。

    删除重建用户时，workspace 目录可能在首次请求瞬间尚未就绪；这类发生在
    ``create_sandbox`` 之前的失败应允许下一次请求重试，而不是一直回放错误。
    """
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    workspace_root = tmp_path / "ws"
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        workspace_root=str(workspace_root),
    )

    # 首次：workspace 目录缺失 → pre-create 失败，返回路由错误且不建沙箱。
    first = await client.send_request(_envelope())
    assert not first.ok
    assert "agent workspace does not exist" in str(first.payload.get("error"))
    assert backend.create_calls == 0
    # 不留下 FAILED runtime，下一次请求可重新创建。
    assert await agent_manager.list_user_agents("u1") == []

    # workspace 就绪后重试成功。
    (workspace_root / "u1").mkdir(parents=True)
    second = await client.send_request(_envelope())
    await asyncio.sleep(0.05)
    assert second.ok
    assert backend.create_calls == 1
    assert len(await agent_manager.list_user_agents("u1")) == 1

    await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("detail", [
    "name opencode has no image records",
    "framework opencode has no image records",
    "image opencode@v1 not found",
])
async def test_missing_image_is_not_retryable_and_can_be_registered_later(detail: str) -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    manager = AgentManager()
    client = _router_client(backend, registry, manager, ssh_channel_endpoint=_ssh_channel())
    missing = RegistryNotFoundError(detail, status_code=404, payload={"detail": detail})
    try:
        with patch.object(registry, "get_image_info", side_effect=missing):
            switched = await client.thirdagent_switch(user_id="u1", agent_type="opencode")
            assert not switched["ok"]
            assert switched["code"] == "IMAGE_NOT_FOUND"
            assert "AGENT_PRE_CREATE_RETRYABLE" not in switched["error"]

            direct = await client.send_request(_envelope(agent_type="opencode"))
            assert not direct.ok
            assert direct.payload["error"].startswith("IMAGE_NOT_FOUND:")

            channel = SimpleNamespace(web_resolver=client.resolve_web_endpoint)
            response = await _proxy_http(
                None, channel, None, agent_type="opencode", user_id="u1", session_token=None, tail="",
            )
            assert response.status_code == 502
            assert b"[IMAGE_NOT_FOUND]" in response.body
            assert "retry-after" not in response.headers
            assert backend.create_calls == 0
            assert await manager.list_user_agents("u1") == []

        assert (await client.thirdagent_switch(user_id="u1", agent_type="opencode"))["ok"]
        assert backend.create_calls == 1
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_image_module_404_is_not_a_missing_image() -> None:
    detail = "Image module not assembled (non-appliance mode). Set A2X_REGISTRY_MODE=appliance to enable."
    error = RegistryNotFoundError(detail, status_code=404, payload={"detail": detail})
    registry = FakeRegistryClient()
    client = _router_client(FakeAdxControlClient(), registry, ssh_channel_endpoint=_ssh_channel())
    try:
        with patch.object(registry, "get_image_info", side_effect=error):
            result = await client.thirdagent_switch(user_id="u1", agent_type="opencode")
        assert result["code"] == "INTERNAL_ERROR"
        assert "AGENT_PRE_CREATE_RETRYABLE" in result["error"]
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_image_lookup_failure_is_precreate_retryable(
    agentos_workspace_root: str,
) -> None:
    """A transient registry failure happens before create_sandbox and must not
    be cached as a permanent FAILED runtime."""

    class FlakyRegistry(FakeRegistryClient):
        def __init__(self) -> None:
            super().__init__()
            self.failures = 1

        async def get_image_info(self, image_name: str) -> ImageInfo:
            if self.failures:
                self.failures -= 1
                raise RegistryConnectionError("registry temporarily unavailable")
            return await super().get_image_info(image_name)

    backend = FakeAdxControlClient()
    registry = FlakyRegistry()
    manager = AgentManager()
    client = _router_client(backend, registry, manager)

    with pytest.raises(AgentPreCreateError, match="image lookup failed"):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=client._create_agent,
        )

    assert await manager.list_user_agents("u1") == []
    assert backend.create_calls == 0

    created = await manager.get_or_create_agent(
        "u1", "opencode", creator=client._create_agent,
    )
    assert created.info.status is AgentStatus.READY
    assert backend.create_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_create_429_is_precreate_retryable(
    agentos_workspace_root: str,
) -> None:
    """A first-attempt 429 explicitly rejected the create, so no sandbox exists."""

    class RateLimitedOnceAdxControlClient(FakeAdxControlClient):
        def __init__(self) -> None:
            super().__init__()
            self.rate_limited = True

        async def create_sandbox(self, **kwargs: Any) -> SandboxInfo:
            if self.rate_limited:
                self.rate_limited = False
                raise AgentApiError(
                    "create rate limited", status_code=429,
                )
            return await super().create_sandbox(**kwargs)

    backend = RateLimitedOnceAdxControlClient()
    manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), manager)

    with pytest.raises(AgentPreCreateError, match="rate limited"):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=client._create_agent,
        )

    assert await manager.list_user_agents("u1") == []
    assert backend.create_calls == 0

    created = await manager.get_or_create_agent(
        "u1", "opencode", creator=client._create_agent,
    )
    assert created.info.status is AgentStatus.READY
    assert backend.create_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_type_creates_via_backend(agentos_workspace_root: str) -> None:
    class RegistryWithEnvVars(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["env_vars"] = {"TRACE_ID": "registry-trace", "FEATURE_FLAG": 1}
            return info

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, RegistryWithEnvVars(), agent_manager)

    response = await client.send_request(_envelope(agent_type="opencode"))

    assert not response.ok
    assert "does not use websocket" in str(response.payload)
    assert backend.create_calls == 1
    assert backend.create_payloads[0]["workspace"] == str(
        Path(agentos_workspace_root) / "u1"
    )
    env_vars = dict(backend.create_payloads[0]["env_vars"])
    assert env_vars.pop(AGENT_GENERATION_ENV)
    assert env_vars == {
        "TRACE_ID": "registry-trace",
        "FEATURE_FLAG": "1",
    }
    assert USER_DIRECTORY_ENV_KEY not in backend.create_payloads[0]["env_vars"]
    spec = backend.create_payloads[0]["runtime_spec"]
    assert spec["rootfs"]["ports"] == ["tcp:22"]
    assert spec["probes"] == {
        "startup": {
            "tcpSocket": {"port": 2222},
            "initialDelaySeconds": 2,
            "periodSeconds": 3,
            "timeoutSeconds": 2,
            "failureThreshold": 8,
        },
        "liveness": {
            "tcpSocket": {"port": 2222},
            "timeoutSeconds": 2,
            "failureThreshold": 3,
        },
    }
    assert backend.send_calls == 0
    assert backend.ws_connect_uris == []
    agents = await agent_manager.list_user_agents("u1")
    assert agents[0].info.agent_type == "opencode"
    assert agents[0].info.status is AgentStatus.READY
    assert agents[0].info.sandbox_id == "sbx-1"
    assert agents[0].info.metadata["workspace"] == str(
        Path(agentos_workspace_root) / "u1"
    )


@pytest.mark.asyncio
async def test_third_party_keeps_registry_probes() -> None:
    class RegistryWithProbes(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            spec = dict(info.metadata["runtime_spec"])
            spec["probes"] = {
                "startup": {"tcpSocket": {"port": 22}, "initialDelaySeconds": 9},
            }
            info.metadata["runtime_spec"] = spec
            return info

    backend = FakeAdxControlClient()
    client = _router_client(backend, RegistryWithProbes(), AgentManager())
    try:
        await client.send_request(_envelope(agent_type="opencode"))
        assert backend.create_payloads[0]["runtime_spec"]["probes"] == {
            "startup": {"tcpSocket": {"port": 22}, "initialDelaySeconds": 9},
        }
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_web_access_mode_probes_web_port() -> None:
    class RegistryWithWeb(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["access_mode"] = [
                {"name": "web", "port": "18979", "cmd": "openclaw gateway"},
            ]
            return info

    backend = FakeAdxControlClient()
    client = _router_client(backend, RegistryWithWeb(), AgentManager())
    try:
        await client.send_request(_envelope(agent_type="openclaw"))
        probes = backend.create_payloads[0]["runtime_spec"]["probes"]
        assert probes["startup"]["tcpSocket"]["port"] == 18979
        assert probes["liveness"]["tcpSocket"]["port"] == 18979
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_third_party_web_access_mode_from_launch_spec_probes_web_port() -> None:
    class RegistryWithLaunchSpecWeb(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["launch_spec"] = {
                "access_mode": [
                    {"name": "tui", "port": "2222", "cmd": "ssh"},
                    {"name": "web", "port": "18979", "cmd": "openclaw gateway"},
                ],
            }
            return info

    backend = FakeAdxControlClient()
    client = _router_client(backend, RegistryWithLaunchSpecWeb(), AgentManager())
    try:
        await client.send_request(_envelope(agent_type="openclaw"))
        probes = backend.create_payloads[0]["runtime_spec"]["probes"]
        assert probes["startup"]["tcpSocket"]["port"] == 18979
        assert probes["liveness"]["tcpSocket"]["port"] == 18979
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_agent_switch_creates_without_forwarding_chat() -> None:
    class RegistryWithEnvVars(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["env_vars"] = {"TRACE_ID": "switch-trace", "ENABLE_FLAG": True}
            return info

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, RegistryWithEnvVars(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is True
    assert backend.create_calls == 1
    assert backend.send_calls == 0
    assert USER_DIRECTORY_ENV_KEY not in backend.create_payloads[0]["env_vars"]
    assert response["payload"]["agent_type"] == "opencode"
    assert response["payload"]["sandbox_id"] == "sbx-1"
    assert response["payload"]["ssh_ip"] == "0.0.0.0"
    assert response["payload"]["ssh_port"] == 2222
    env_vars = dict(backend.create_payloads[0]["env_vars"])
    assert env_vars.pop(AGENT_GENERATION_ENV)
    assert env_vars == {
        "TRACE_ID": "switch-trace",
        "ENABLE_FLAG": "True",
    }
    assert backend.create_payloads[0]["runtime_spec"]["rootfs"]["ports"] == ["tcp:22"]
    assert backend.create_payloads[0]["runtime_spec"]["probes"] == {
        "startup": {
            "tcpSocket": {"port": 2222},
            "initialDelaySeconds": 2,
            "periodSeconds": 3,
            "timeoutSeconds": 2,
            "failureThreshold": 8,
        },
        "liveness": {
            "tcpSocket": {"port": 2222},
            "timeoutSeconds": 2,
            "failureThreshold": 3,
        },
    }
    agents = await agent_manager.list_user_agents("u1")
    assert len(agents) == 1
    assert agents[0].info.agent_type == "opencode"


@pytest.mark.asyncio
async def test_agent_switch_fails_without_ssh_endpoint() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is False
    assert response["code"] == "SSH_ENDPOINT_UNAVAILABLE"
    assert "ssh" in response["error"].lower()
    assert backend.create_calls == 0


@pytest.mark.asyncio
async def test_agent_list_returns_registry_images_without_creating() -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    response = await client.thirdagent_list(
        user_id="u1",
        current_agent_type="jiuwenswarm",
        access_mode="tui",
    )
    await client.shutdown()

    assert response["ok"] is True
    assert backend.create_calls == 0
    assert backend.send_calls == 0
    assert registry.list_user_images_calls == ["u1"]
    assert response["payload"]["current_agent_type"] == "jiuwenswarm"
    assert [item["agent_type"] for item in response["payload"]["agents"]] == [
        "opencode",
    ]
    assert "image_name" not in response["payload"]["agents"][0]
    assert "name" not in response["payload"]["agents"][0]
    assert "image_uri" not in response["payload"]["agents"][0]
    assert "metadata" not in response["payload"]["agents"][0]
    assert response["payload"]["agents"][0]["cmd"] == "opencode"
    assert response["payload"]["agents"][0]["port"] == 19101
    assert await agent_manager.list_user_agents("u1") == []


@pytest.mark.asyncio
async def test_agent_list_cmd_follows_requested_access_mode() -> None:
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())

    tui = await client.thirdagent_list(
        user_id="u1", current_agent_type="jiuwenswarm", access_mode="tui"
    )
    web = await client.thirdagent_list(
        user_id="u1", current_agent_type="jiuwenswarm", access_mode="web"
    )
    none = await client.thirdagent_list(user_id="u1", current_agent_type="jiuwenswarm")
    await client.shutdown()

    assert tui["payload"]["agents"][0]["cmd"] == "opencode"
    assert web["payload"]["agents"][0]["cmd"] == "serve"
    assert none["payload"]["agents"][0]["cmd"] == ""


@pytest.mark.asyncio
async def test_agent_list_and_switch_preserve_registry_name_case() -> None:
    class MixedCaseRegistry(FakeRegistryClient):
        async def list_user_images(self, user_id: str) -> list[ImageInfo]:
            self.list_user_images_calls.append(user_id)
            return [
                ImageInfo(
                    image_name="Claude-Code",
                    image_uri="registry://Claude-Code:latest",
                    metadata={
                        "agent_type": "Claude-Code",
                        "name": "Claude-Code",
                        "user_id": user_id,
                        "access_mode": [
                            {"name": "tui", "port": "2222", "cmd": "claude"},
                        ],
                    },
                ),
            ]

        async def get_image_info(self, image_name: str) -> ImageInfo:
            assert image_name == "Claude-Code"
            return await super().get_image_info(image_name)

    backend = FakeAdxControlClient()
    registry = MixedCaseRegistry()
    client = _router_client(
        backend, registry, AgentManager(), ssh_channel_endpoint=_ssh_channel()
    )

    listed = await client.thirdagent_list(
        user_id="u1", current_agent_type="jiuwenswarm", access_mode="tui"
    )
    switched = await client.thirdagent_switch(
        user_id="u1",
        agent_type="Claude-Code",
        session_id="sess-1",
    )
    builtin = await client.thirdagent_switch(
        user_id="u1",
        agent_type="JiuwenSwarm",
        session_id="sess-1",
    )
    await client.shutdown()

    assert listed["payload"]["agents"][0]["agent_type"] == "Claude-Code"
    assert listed["payload"]["current_agent_type"] == "jiuwenswarm"
    assert listed["payload"]["agents"][0]["cmd"] == "claude"
    assert switched["ok"] is True
    assert switched["payload"]["agent_type"] == "Claude-Code"
    assert backend.create_payloads[0]["name"].startswith("gateway-")
    assert builtin["ok"] is True
    assert builtin["payload"]["agent_type"] == "jiuwenswarm"
    assert client.get_current_agent_type("u1") == "jiuwenswarm"


@pytest.mark.asyncio
async def test_agent_switch_reuses_existing_agent() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    first = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    second = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert first["ok"] and second["ok"]
    assert backend.create_calls == 1
    assert backend.send_calls == 0
    assert first["payload"]["agent_id"] == second["payload"]["agent_id"]
    assert first["payload"]["ssh_ip"] == second["payload"]["ssh_ip"]
    assert first["payload"]["ssh_port"] == second["payload"]["ssh_port"]


@pytest.mark.asyncio
async def test_chat_after_switch_reuses_agent() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    switch_resp = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    chat_envelope = _envelope(agent_type="opencode")
    chat_resp = await client.send_request(chat_envelope)
    await client.shutdown()

    assert switch_resp["ok"] is True
    # 3rdagent 交互走 SSH，chat/send_request 不再走 agentserver WS。
    assert not chat_resp.ok
    assert "does not use websocket" in str(chat_resp.payload)
    assert backend.create_calls == 1
    assert backend.send_calls == 0
    assert backend.ws_connect_uris == []
    assert chat_envelope.channel_context["agent_id"] == switch_resp["payload"]["agent_id"]
    assert chat_envelope.channel_context["agent_type"] == "opencode"


@pytest.mark.asyncio
async def test_switch_to_jiuwenswarm_is_direct_without_create() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="jiuwenswarm",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is True
    assert backend.create_calls == 0
    assert backend.send_calls == 0
    assert response["payload"]["agent_type"] == "jiuwenswarm"
    assert response["payload"]["sandbox_id"] == ""
    assert response["payload"]["ssh_ip"] == "0.0.0.0"
    assert response["payload"]["ssh_port"] == 2222
    assert client.get_current_agent_type("u1") == "jiuwenswarm"
    assert await agent_manager.list_user_agents("u1") == []
    assert "ssh_private_key" not in response["payload"]


@pytest.mark.asyncio
async def test_agent_switch_includes_ephemeral_ssh_private_key_when_issuer_set() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = AgentOSRouterClient(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    class _Issuer:
        def issue_ephemeral_key(self, *, user_id, username, session_id, ttl_sec):
            assert user_id == "u1"
            assert username == "u1"
            assert session_id == "sess-1"
            assert ttl_sec == 120.0
            return "-----BEGIN OPENSSH PRIVATE KEY-----\nTEST\n-----END OPENSSH PRIVATE KEY-----\n"

    client.set_key_issuer(_Issuer(), ephemeral_key_ttl_sec=120.0)
    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is True
    assert response["payload"]["ssh_private_key"].startswith("-----BEGIN OPENSSH PRIVATE KEY-----")


@pytest.mark.asyncio
async def test_agent_switch_fails_when_key_issuance_raises() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = AgentOSRouterClient(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )

    class _BrokenIssuer:
        def issue_ephemeral_key(self, *, user_id, username, session_id, ttl_sec):
            raise RuntimeError("asyncssh missing")

    client.set_key_issuer(_BrokenIssuer(), ephemeral_key_ttl_sec=120.0)
    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is False
    assert response["code"] == "SSH_KEY_ISSUE_FAILED"
    assert "asyncssh missing" in response["error"]
    # Fail fast: no sandbox is created for an unusable switch.
    assert backend.create_calls == 0


@pytest.mark.asyncio
async def test_agent_switch_fails_when_issuer_returns_empty_key() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = AgentOSRouterClient(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )
    client.set_key_issuer(
        SimpleNamespace(issue_ephemeral_key=lambda **kwargs: ""),
        ephemeral_key_ttl_sec=120.0,
    )

    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="jiuwenswarm",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is False
    assert response["code"] == "SSH_KEY_ISSUE_FAILED"


@pytest.mark.asyncio
async def test_agent_switch_omits_ssh_private_key_when_issuer_cleared() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = AgentOSRouterClient(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )
    client.set_key_issuer(
        SimpleNamespace(
            issue_ephemeral_key=lambda **kwargs: "KEY",
        ),
        ephemeral_key_ttl_sec=60.0,
    )
    client.set_key_issuer(None)
    response = await client.thirdagent_switch(
        user_id="u1",
        agent_type="opencode",
        session_id="sess-1",
    )
    await client.shutdown()

    assert response["ok"] is True
    assert "ssh_private_key" not in response["payload"]


@pytest.mark.asyncio
async def test_delete_agent_releases_sandbox() -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    await client.send_request(_envelope(agent_type="opencode"))
    agents = await agent_manager.list_user_agents("u1")
    assert agents[0].info.sandbox_id == "sbx-1"
    agent_id = agents[0].info.agent_id

    assert await client.delete_agent("u1", "opencode") is True

    assert backend.delete_calls == ["sbx-1"]
    assert await agent_manager.list_user_agents("u1") == []
    assert registry.unregistered == [
        {"agent_id": agent_id, "user_id": "u1", "agent_type": "opencode"}
    ]


@pytest.mark.asyncio
async def test_delete_agent_missing_is_noop() -> None:
    client = _router_client(
        FakeAdxControlClient(), FakeRegistryClient(), AgentManager()
    )
    assert await client.delete_agent("u1", "opencode") is False

class StubRelaySession:
    def __init__(self) -> None:
        self.session_id = "ssh_u1_test"
        self.exit_code: int | None = None
        self.done = asyncio.Event()
        self.relay_task = None


class StubSshRelay:
    """Stands in for SshRelay: run() blocks until released."""

    def __init__(self) -> None:
        self.run_instance_ids: list[str] = []
        self.failures: list[str] = []
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        # Match SshRelay: 3rdagent create reads this for the TCP probe.
        self.backend_port = 2222

    def fail_session(self, session: StubRelaySession, message: str) -> None:
        self.failures.append(message)
        session.exit_code = 1
        session.done.set()

    async def run(
        self,
        session: StubRelaySession,
        instance_id: str,
        *,
        user_id: str,
    ) -> None:
        del user_id
        self.run_instance_ids.append(instance_id)
        self.started.set()
        await self.finish.wait()
        session.exit_code = 0
        session.done.set()


def test_third_agent_ssh_probe_port_falls_back_without_backend_port() -> None:
    assert _third_agent_ssh_probe_port(None) == 2222
    assert _third_agent_ssh_probe_port(object()) == 2222
    assert _third_agent_ssh_probe_port(SimpleNamespace(backend_port=2200)) == 2200
    assert _third_agent_ssh_probe_port(SimpleNamespace(backend_port=0)) == 2222
    assert _third_agent_ssh_probe_port(SimpleNamespace(backend_port="bad")) == 2222
    assert _third_agent_ssh_probe_port(StubSshRelay()) == 2222


def test_third_agent_probe_port_prefers_web_access_mode() -> None:
    ssh = SimpleNamespace(backend_port=2222)
    assert _third_agent_probe_port(ssh) == 2222
    assert _third_agent_probe_port(
        ssh,
        image_metadata={"access_mode": [{"name": "tui", "port": "2222"}]},
    ) == 2222
    assert _third_agent_probe_port(
        ssh,
        image_metadata={
            "access_mode": [{"name": "web", "port": "18979", "cmd": "openclaw"}],
        },
    ) == 18979
    assert _third_agent_probe_port(
        ssh,
        image_metadata={
            "launch_spec": {
                "access_mode": [{"name": "web", "port": "18979"}],
            },
        },
    ) == 18979
    assert _third_agent_probe_port(
        ssh,
        image_metadata={"access_mode": [{"name": "web", "port": "0"}]},
    ) == 2222


@pytest.mark.asyncio
async def test_reap_idle_once_deletes_idle_sandbox() -> None:
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        registry,
        agent_manager,
        sandbox_idle_timeout_seconds=0.01,
    )

    await client.send_request(_envelope(agent_type="opencode"))
    assert backend.create_calls == 1
    agents = await agent_manager.list_user_agents("u1")
    agent_id = agents[0].info.agent_id

    await asyncio.sleep(0.05)
    reaped = await client._reap_idle_once()
    await client.shutdown()

    assert reaped == 1
    assert backend.delete_calls == ["sbx-1"]
    assert await agent_manager.list_user_agents("u1") == []
    assert registry.unregistered == [
        {"agent_id": agent_id, "user_id": "u1", "agent_type": "opencode"}
    ]

@pytest.mark.asyncio
async def test_reap_idle_once_skips_recently_active_and_held_agents() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        sandbox_idle_timeout_seconds=60.0,
    )

    # Recently active: idle clock has not expired.
    await client.send_request(_envelope(agent_type="opencode"))
    assert await client._reap_idle_once() == 0

    # Held: a live task pins the agent even when stale.
    held = await agent_manager.get_or_create_agent(
        "u1", "opencode", key_values={"session_id": "sess-1"}, acquire=True
    )
    client._sandbox_idle_timeout_seconds = 0.01
    await asyncio.sleep(0.05)
    assert await client._reap_idle_once() == 0
    assert backend.delete_calls == []

    # Released and stale: reclaimed.
    await agent_manager.release(held.key)
    await asyncio.sleep(0.05)
    assert await client._reap_idle_once() == 1
    assert backend.delete_calls == ["sbx-1"]
    await client.shutdown()


@pytest.mark.asyncio
async def test_ssh_relay_holds_sandbox_until_disconnect() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    ssh_relay = StubSshRelay()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        ssh_relay=ssh_relay,
        sandbox_idle_timeout_seconds=0.01,
    )
    relay_session = StubRelaySession()

    relay_task = asyncio.create_task(
        client._run_ssh_relay(_envelope(agent_type="opencode"), relay_session)
    )
    await ssh_relay.started.wait()
    assert backend.create_calls == 1

    # A silent-but-live SSH session holds the task count: never reclaimed.
    await asyncio.sleep(0.05)
    assert await client._reap_idle_once() == 0
    assert backend.delete_calls == []

    # Disconnect releases the hold; the idle clock starts now.
    ssh_relay.finish.set()
    await relay_task
    assert relay_session.done.is_set()
    await asyncio.sleep(0.05)
    assert await client._reap_idle_once() == 1
    assert backend.delete_calls == ["sbx-1"]
    assert await agent_manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_stale_failed_runtime_is_reclaimed_without_rebuild() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )

    async def failing_creator(agent_info: AgentInfo) -> AgentInfo:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=failing_creator,
        )
    runtime = (await manager.list_user_agents("u1"))[0]
    assert runtime.info.status is AgentStatus.FAILED
    manager._runtimes[runtime.key].info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 1

    assert await manager.list_user_agents("u1") == []
    assert backend.create_calls == 0
    assert backend.delete_calls == []

    async def good_creator(agent_info: AgentInfo) -> AgentInfo:
        agent_info.sandbox_id = "rebuilt-sbx"
        return agent_info

    rebuilt = await manager.get_or_create_agent(
        "u1", "opencode", creator=good_creator,
    )
    assert rebuilt.info.status is AgentStatus.READY
    assert rebuilt.info.sandbox_id == "rebuilt-sbx"
    await client.shutdown()


@pytest.mark.asyncio
async def test_stale_failed_runtime_retires_unused_provisioned_sandbox() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )

    async def failing_creator(agent_info: AgentInfo) -> AgentInfo:
        raise RuntimeError("publication failed")

    with pytest.raises(RuntimeError):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=failing_creator,
        )
    runtime = (await manager.list_user_agents("u1"))[0]
    async with client._sandbox_lifecycle(sandbox_name("u1", "opencode")) as lifecycle:
        lifecycle.provisioned_instance = "orphan-sbx"
    manager._runtimes[runtime.key].info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 1

    assert backend.delete_calls == ["orphan-sbx"]
    assert await manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("alias_status", [AgentStatus.READY, AgentStatus.CREATING])
async def test_stale_failed_runtime_keeps_sandbox_used_by_alias(alias_status) -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager(
        key_fields=["user_id", "agent_type", "session_id"],
    )
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )

    async def shared_creator(agent_info: AgentInfo) -> AgentInfo:
        agent_info.sandbox_id = "shared-sbx"
        return agent_info

    ready = await manager.get_or_create_agent(
        "u1",
        "opencode",
        key_values={"session_id": "one"},
        creator=shared_creator,
    )
    failed = await manager.get_or_create_agent(
        "u1",
        "opencode",
        key_values={"session_id": "two"},
        creator=shared_creator,
    )
    assert ready.info.sandbox_id == "shared-sbx"
    manager._runtimes[ready.key].info.status = alias_status
    async with client._sandbox_lifecycle(sandbox_name("u1", "opencode")) as lifecycle:
        lifecycle.provisioned_instance = "shared-sbx"
    stored = manager._runtimes[failed.key]
    stored.info.status = AgentStatus.FAILED
    stored.info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 1

    assert backend.delete_calls == []
    assert await manager.get_agent(
        "u1", "opencode", key_values={"session_id": "one"},
    ) is not None
    assert await manager.get_agent(
        "u1", "opencode", key_values={"session_id": "two"},
    ) is None
    await client.shutdown()


@pytest.mark.asyncio
async def test_stale_failed_runtime_keeps_unfinished_create_attempt() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )

    async def failing_creator(agent_info: AgentInfo) -> AgentInfo:
        raise RuntimeError("create failed")

    with pytest.raises(RuntimeError):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=failing_creator,
        )
    runtime = (await manager.list_user_agents("u1"))[0]

    async def noop_create(trace_id) -> SandboxInfo:
        return SandboxInfo(sandbox_id="unused", metadata={})

    async with client._sandbox_lifecycle(sandbox_name("u1", "opencode")) as lifecycle:
        lifecycle.provisioned_instance = "old-sbx"
        lifecycle.attempt = _SandboxAttempt("gen", "det", noop_create)
    manager._runtimes[runtime.key].info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 1

    assert backend.delete_calls == []
    assert await manager.list_user_agents("u1") == []
    lifecycle = client._sandbox_lifecycles.get(sandbox_name("u1", "opencode"))
    assert lifecycle is not None
    assert lifecycle.attempt is not None
    assert lifecycle.provisioned_instance == "old-sbx"
    await client.shutdown()


@pytest.mark.asyncio
async def test_stale_failed_runtime_defers_pop_while_sandbox_retiring() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )

    async def failing_creator(agent_info: AgentInfo) -> AgentInfo:
        raise RuntimeError("create failed")

    with pytest.raises(RuntimeError):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=failing_creator,
        )
    runtime = (await manager.list_user_agents("u1"))[0]

    lifecycle_name = sandbox_name("u1", "opencode")
    async with client._sandbox_lifecycle(lifecycle_name) as lifecycle:
        lifecycle.provisioned_instance = "new-sbx"
        lifecycle.retired_instance = "old-sbx"
    manager._runtimes[runtime.key].info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 0
    assert backend.delete_calls == []
    assert await manager.list_user_agents("u1") != []

    async with client._sandbox_lifecycle(lifecycle_name) as lifecycle:
        lifecycle.retired_instance = ""

    assert await client._reap_idle_once() == 1
    assert backend.delete_calls == ["new-sbx"]
    assert await manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_idle_delete_emits_idle_reaper_reason(caplog) -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=600.0,
    )
    try:
        response = await client.send_request(_envelope())
        await asyncio.sleep(0.05)
        assert response.ok

        runtime = await manager.get_agent("u1", "jiuwenswarm")
        assert runtime is not None
        manager._runtimes[runtime.key].last_active_at = time.time() - 100

        with caplog.at_level(logging.INFO):
            assert await client._delete_idle_agent(
                "u1",
                "jiuwenswarm",
                key_values={},
                idle_timeout_seconds=1,
                reason=DELETE_REASON_IDLE,
            )
        assert "agent.state.changed" in caplog.text
        assert "reason=idle_reaper" in caplog.text
        assert "to_status=deleted" in caplog.text
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_failed_reclaim_runs_when_idle_reaper_disabled() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        manager,
        sandbox_idle_timeout_seconds=0,
    )

    async def failing_creator(agent_info: AgentInfo) -> AgentInfo:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await manager.get_or_create_agent(
            "u1", "opencode", creator=failing_creator,
        )
    runtime = (await manager.list_user_agents("u1"))[0]
    manager._runtimes[runtime.key].info.updated_at = time.time() - 301

    assert await client._reap_idle_once() == 1
    assert await manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_idle_reaper_disabled_with_nonpositive_timeout() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        sandbox_idle_timeout_seconds=0,
    )

    await client.connect("http://adx.test")
    # The reaper loop also reclaims stale FAILED runtimes, so it stays alive
    # even when idle reclamation is disabled.
    assert client._idle_reaper_task is not None
    assert not client._idle_reaper_enabled()

    await client.send_request(_envelope(agent_type="opencode"))
    await asyncio.sleep(0.05)
    assert await client._reap_idle_once() == 0
    await client.shutdown()

    assert backend.delete_calls == []
    assert len(await agent_manager.list_user_agents("u1")) == 1


@pytest.mark.asyncio
async def test_connect_cannot_reopen_a_draining_or_shutdown_router() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_disconnect():
        entered.set()
        await release.wait()

    backend.disconnect = AsyncMock(side_effect=delayed_disconnect)
    await client.connect("")
    first = asyncio.create_task(client.disconnect())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        with pytest.raises(RuntimeError, match="closing"):
            await client.connect("")
        assert not client.server_ready
    finally:
        release.set()
        await asyncio.wait_for(first, 3)
    await client.connect("")
    assert client.server_ready
    await client.shutdown()
    assert backend.disconnect.await_count == 2
    with pytest.raises(RuntimeError, match="closed"):
        await client.connect("")
    assert not client.server_ready


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnect", [False, True])
async def test_disconnect_retires_connect_even_when_already_closed(reconnect) -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)
    if reconnect:
        await client.connect("")
        await client.disconnect()
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_connect(uri):
        entered.set()
        await release.wait()

    backend.connect = delayed_connect
    backend.disconnect = AsyncMock()
    connecting = asyncio.create_task(client.connect(""))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.wait_for(client.disconnect(), 3)
        release.set()
        with pytest.raises(RuntimeError, match="closed during connect"):
            await asyncio.wait_for(connecting, 3)
        backend.disconnect.assert_awaited_once()
        assert not client.server_ready and client._idle_reaper_task is None
    finally:
        release.set()
        await asyncio.gather(connecting, return_exceptions=True)
        await client.shutdown()


@pytest.mark.asyncio
async def test_connect_completion_cannot_overwrite_shutdown() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed_connect(uri):
        entered.set()
        await release.wait()

    backend.connect = delayed_connect
    connecting = asyncio.create_task(client.connect(""))
    await asyncio.wait_for(entered.wait(), 3)
    await client.shutdown()
    release.set()
    with pytest.raises(RuntimeError, match="closed"):
        await asyncio.wait_for(connecting, 3)
    assert not client.server_ready and client._idle_reaper_task is None


@pytest.mark.asyncio
async def test_idle_reaper_task_lifecycle_on_connect_disconnect() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        AgentManager(),
        sandbox_idle_timeout_seconds=600.0,
    )

    await client.connect("http://adx.test")
    task = client._idle_reaper_task
    assert task is not None and not task.done()

    await client.disconnect()
    assert client._idle_reaper_task is None
    assert task.cancelled() or task.done()


@pytest.mark.asyncio
async def test_sandbox_probe_task_lifecycle_on_connect_disconnect() -> None:
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())

    await client.connect("http://adx.test")
    task = client._sandbox_probe_task
    assert task is not None and not task.done()

    await client.disconnect()
    assert client._sandbox_probe_task is None
    assert task.cancelled() or task.done()


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "expected"), [
    ("failed", True),
    ("deleted", True),
    ("deleting", True),
    ("running", False),
    ("creating", False),
    ("paused", False),
    (None, False),
])
async def test_sandbox_probe_reclaims_only_terminal_status(
    monkeypatch, status, expected,
) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    runtime = await manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator,
    )
    manager.increment_user_connections("u1")
    query = AsyncMock(return_value={"status": status})
    delete = AsyncMock(return_value=True)
    scheduled: list[tuple[str, bool]] = []

    def _schedule(user_id: str, *, require_online: bool = False) -> None:
        scheduled.append((user_id, require_online))

    monkeypatch.setattr(client._managed_control, "query", query)
    monkeypatch.setattr(client, "delete_agent", delete)
    monkeypatch.setattr(client, "_schedule_connect_warmup", _schedule)
    try:
        cleaned = await client._probe_ready_sandboxes_once()
        assert cleaned == (1 if expected else 0)
        query.assert_awaited_once()
        if expected:
            delete.assert_awaited_once()
            assert delete.await_args.kwargs["idle_timeout_seconds"] == 1.0
            assert delete.await_args.kwargs["expected_agent_id"] == runtime.info.agent_id
            assert delete.await_args.kwargs["reason"] == DELETE_REASON_INSTANCE_UNAVAILABLE
            assert scheduled == [("u1", True)]
        else:
            delete.assert_not_awaited()
            assert scheduled == []
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_sandbox_probe_does_not_warm_when_delete_rejected(monkeypatch) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    runtime = await manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator,
    )
    manager.increment_user_connections("u1")
    query = AsyncMock(return_value={"status": "failed"})
    delete = AsyncMock(return_value=False)
    scheduled: list[tuple[str, bool]] = []

    def _schedule(user_id: str, *, require_online: bool = False) -> None:
        scheduled.append((user_id, require_online))

    monkeypatch.setattr(client._managed_control, "query", query)
    monkeypatch.setattr(client, "delete_agent", delete)
    monkeypatch.setattr(client, "_schedule_connect_warmup", _schedule)
    try:
        assert await client._probe_ready_sandboxes_once() == 0
        query.assert_awaited_once()
        delete.assert_awaited_once()
        assert scheduled == []
        current = await manager.get_agent("u1", "jiuwenswarm")
        assert current is not None
        assert current.info.agent_id == runtime.info.agent_id
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_sandbox_probe_reclaims_missing_instance(monkeypatch) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    await manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator,
    )
    manager.increment_user_connections("u1")
    monkeypatch.setattr(
        client._managed_control, "query",
        AsyncMock(side_effect=AgentNotFoundError("gone")),
    )
    delete = AsyncMock(return_value=True)
    scheduled: list[tuple[str, bool]] = []

    def _schedule(user_id: str, *, require_online: bool = False) -> None:
        scheduled.append((user_id, require_online))

    monkeypatch.setattr(client, "delete_agent", delete)
    monkeypatch.setattr(client, "_schedule_connect_warmup", _schedule)
    try:
        assert await client._probe_ready_sandboxes_once() == 1
        delete.assert_awaited_once()
        assert scheduled == [("u1", True)]
    finally:
        await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    AgentApiError("platform unavailable"),
    TimeoutError("query timeout"),
])
async def test_sandbox_probe_skips_transient_query_errors(monkeypatch, error, caplog) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    for user in ("u1", "u2"):
        await manager.get_or_create_agent(user, "jiuwenswarm", creator=_ready_creator)
        manager.increment_user_connections(user)
    monkeypatch.setattr(
        client._managed_control, "query",
        AsyncMock(side_effect=error),
    )
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "delete_agent", delete)
    try:
        assert await client._probe_ready_sandboxes_once() == 0
        delete.assert_not_awaited()
        warning, = _events(caplog, "sandbox.probe.query_failed")
        assert warning.levelno == logging.WARNING
        assert "failed=2" in warning.getMessage()
        assert "timeouts=" + ("2" if isinstance(error, TimeoutError) else "0") in warning.getMessage()
        assert "user_id" not in warning.getMessage()
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_sandbox_probe_skips_offline_and_busy(monkeypatch) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    await manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator,
    )
    query = AsyncMock(return_value={"status": "failed"})
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr(client._managed_control, "query", query)
    monkeypatch.setattr(client, "delete_agent", delete)
    try:
        assert await client._probe_ready_sandboxes_once() == 0
        query.assert_not_awaited()

        manager.increment_user_connections("u1")
        held = await manager.get_or_create_agent(
            "u1", "jiuwenswarm", creator=_ready_creator, acquire=True,
        )
        assert held.task_count == 1
        assert await client._probe_ready_sandboxes_once() == 0
        query.assert_not_awaited()
        await manager.release(held.key, expected_agent_id=held.info.agent_id)
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_unsupported_third_agent_returns_unsupported() -> None:
    from agent_gateway.routing.third_agent import get_unsupported_third_agent

    third = get_unsupported_third_agent()
    listed = await third.thirdagent_list(user_id="u1", current_agent_type="jiuwenswarm")
    switched = await third.thirdagent_switch(
        user_id="u1", agent_type="opencode", session_id="s1"
    )

    assert listed["ok"] is False
    assert listed["code"] == "UNSUPPORTED"
    assert switched["ok"] is False
    assert switched["code"] == "UNSUPPORTED"


@pytest.mark.asyncio
async def test_agentos_third_agent_list_and_switch() -> None:
    from agent_gateway.extensions.agentos.agentos_router.third_agent import (
        AgentOSThirdAgent,
    )

    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, registry, agent_manager, ssh_channel_endpoint=_ssh_channel(port=2223)
    )
    third = AgentOSThirdAgent(client)

    listed = await third.thirdagent_list(
        user_id="u1", current_agent_type="jiuwenswarm", access_mode="tui"
    )
    switched = await third.thirdagent_switch(
        user_id="u1", agent_type="opencode", session_id="sess-1"
    )
    await client.shutdown()

    assert listed["ok"] is True
    assert [item["agent_type"] for item in listed["payload"]["agents"]] == [
        "opencode",
    ]
    assert listed["payload"]["agents"][0]["cmd"] == "opencode"
    assert switched["ok"] is True
    assert switched["payload"]["agent_type"] == "opencode"
    assert switched["payload"]["ssh_ip"] == "0.0.0.0"
    assert switched["payload"]["ssh_port"] == 2223
    assert backend.create_calls == 1


# ---------------------------------------------------------------------------
# disconnect_cleanup_timeout_seconds: configurable + idle-aware delete path
# ---------------------------------------------------------------------------


async def _ready_creator(agent_info: AgentInfo) -> AgentInfo:
    """Minimal creator that marks the runtime READY with a stub sandbox id."""
    agent_info.sandbox_id = "fake-sbx"
    agent_info.status = AgentStatus.READY
    return agent_info


def _pre_reconnect_client(monkeypatch, manager=None, **kwargs):
    """Build a router with deterministic zero pre-reconnect delay."""
    resolved_manager = manager if manager is not None else AgentManager()
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), resolved_manager, **kwargs)
    monkeypatch.setattr(
        "agent_gateway.southbound.orchestration.managed.client.random.uniform",
        lambda _low, _high: 0.0,
    )
    return client, backend, resolved_manager


async def _ready_pre_reconnect_runtime(
    manager, user_id="u1", *, sandbox_id="fake-sbx", session_id="",
    online=True, agent_port=None,
):
    """Create one READY runtime and optionally mark its user online."""
    async def creator(agent_info: AgentInfo) -> AgentInfo:
        agent_info.sandbox_id = sandbox_id
        agent_info.status = AgentStatus.READY
        if agent_port is not None:
            agent_info.metadata["agent_port"] = agent_port
        return agent_info

    runtime = await manager.get_or_create_agent(
        user_id, "jiuwenswarm",
        key_values={"session_id": session_id} if session_id else None,
        creator=creator,
    )
    if online:
        manager.increment_user_connections(user_id)
    return runtime


async def _close_agent_ws(
    client, *, user_id="u1", session_id="", instance_id="fake-sbx",
    agent_type="jiuwenswarm",
):
    await client._handle_agent_ws_closed(
        object(), user_id=user_id, session_id=session_id,
        agent_type=agent_type, instance_id=instance_id, reason="test",
    )


@pytest.mark.asyncio
async def test_pre_reconnect_uses_real_ws_path_when_cleanup_disabled(monkeypatch) -> None:
    client, backend, manager = _pre_reconnect_client(
        monkeypatch, disconnect_cleanup_timeout_seconds=0,
    )
    runtime = await _ready_pre_reconnect_runtime(manager, agent_port=18092)
    # get_or_create_agent 返回分离快照，task_count / last_active_at 按值拷贝；
    # 断言快照等于恒真，必须取 manager 中存活的 runtime 才能守住
    # “预重连不占 task_count、不刷新空闲时钟”。
    live = manager._runtimes[runtime.key]
    assert live is not runtime
    assert live.task_count == 0
    last_active_at = live.last_active_at
    try:
        await _close_agent_ws(client)
        task = client._pre_reconnect_tasks.get("fake-sbx")
        assert task is not None
        await asyncio.wait_for(task, 2)

        assert backend.wait_running_calls == ["fake-sbx"]
        assert len(backend.ws_connect_uris) == 1
        assert live.task_count == 0
        assert live.last_active_at == last_active_at
    finally:
        await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("offline_after_schedule", [False, True])
async def test_pre_reconnect_skips_offline_user(monkeypatch, offline_after_schedule) -> None:
    client, _, manager = _pre_reconnect_client(
        monkeypatch, disconnect_cleanup_timeout_seconds=0,
    )
    await _ready_pre_reconnect_runtime(manager, online=offline_after_schedule)
    reconnect = AsyncMock()
    monkeypatch.setattr(client, "_get_ws_client", reconnect)
    try:
        await _close_agent_ws(client)
        task = client._pre_reconnect_tasks.get("fake-sbx")
        if offline_after_schedule:
            assert task is not None
            manager.decrement_user_connections("u1")
            await asyncio.wait_for(task, 2)
        else:
            assert task is None
        reconnect.assert_not_awaited()
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_skips_generation_change(monkeypatch) -> None:
    client, _, manager = _pre_reconnect_client(monkeypatch)
    runtime = await _ready_pre_reconnect_runtime(manager)
    reconnect = AsyncMock()
    monkeypatch.setattr(client, "_get_ws_client", reconnect)
    try:
        await _close_agent_ws(client)
        task = client._pre_reconnect_tasks.get("fake-sbx")
        assert task is not None
        manager._runtimes[runtime.key].info.agent_id = "replacement-agent"
        await asyncio.wait_for(task, 2)

        reconnect.assert_not_awaited()
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_deduplicates_the_same_instance(monkeypatch) -> None:
    client, _, manager = _pre_reconnect_client(monkeypatch)
    await _ready_pre_reconnect_runtime(manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def reconnect(_runtime):
        started.set()
        await release.wait()

    reconnect_mock = AsyncMock(side_effect=reconnect)
    monkeypatch.setattr(client, "_get_ws_client", reconnect_mock)
    try:
        await _close_agent_ws(client)
        await _close_agent_ws(client)
        tasks = list(client._pre_reconnect_tasks.values())
        assert len(tasks) == 1
        await asyncio.wait_for(started.wait(), 2)
        release.set()
        await asyncio.wait_for(tasks[0], 2)

        reconnect_mock.assert_awaited_once()
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_limits_global_concurrency(monkeypatch) -> None:
    client, _, manager = _pre_reconnect_client(monkeypatch)
    users = [f"u{index}" for index in range(1, 6)]
    for user_id in users:
        await _ready_pre_reconnect_runtime(
            manager, user_id, sandbox_id=f"sbx-{user_id}",
        )

    active = 0
    max_active = 0
    four_started, release = asyncio.Event(), asyncio.Event()

    async def reconnect(_runtime):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        if active == 4:
            four_started.set()
        await release.wait()
        active -= 1

    monkeypatch.setattr(client, "_get_ws_client", AsyncMock(side_effect=reconnect))
    try:
        for user_id in users:
            await _close_agent_ws(
                client, user_id=user_id, instance_id=f"sbx-{user_id}",
            )
        tasks = list(client._pre_reconnect_tasks.values())
        assert len(tasks) == 5
        await asyncio.wait_for(four_started.wait(), 2)
        assert max_active == 4
        release.set()
        await asyncio.gather(*tasks)
        assert max_active == 4
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_failure_does_not_delete_or_retry(monkeypatch) -> None:
    client, backend, manager = _pre_reconnect_client(monkeypatch)
    await _ready_pre_reconnect_runtime(manager)
    reconnect = AsyncMock(side_effect=RuntimeError("boom"))
    monkeypatch.setattr(client, "_get_ws_client", reconnect)
    try:
        await _close_agent_ws(client)
        task = client._pre_reconnect_tasks.get("fake-sbx")
        assert task is not None
        await asyncio.wait_for(task, 2)

        assert task.result() is None
        reconnect.assert_awaited_once()
        assert backend.delete_calls == []
        assert await manager.get_agent("u1", "jiuwenswarm") is not None
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_uses_session_key(monkeypatch) -> None:
    manager = AgentManager(key_fields=("user_id", "agent_type", "session_id"))
    client, _, _ = _pre_reconnect_client(monkeypatch, manager)
    runtime = await _ready_pre_reconnect_runtime(manager, session_id="session-1")
    reconnect = AsyncMock(return_value=SimpleNamespace())
    monkeypatch.setattr(client, "_get_ws_client", reconnect)
    try:
        await _close_agent_ws(client, session_id="session-1")
        task = client._pre_reconnect_tasks.get("fake-sbx")
        assert task is not None
        await asyncio.wait_for(task, 2)

        assert reconnect.await_args.args[0].key == runtime.key
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_schedule_failure_does_not_escape_disconnect(monkeypatch) -> None:
    manager = AgentManager(key_fields=("user_id", "agent_type", "session_id"))
    client, _, _ = _pre_reconnect_client(monkeypatch, manager)
    manager.increment_user_connections("u1")
    try:
        await _close_agent_ws(client)

        assert not client._pre_reconnect_tasks
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_pre_reconnect_is_cancelled_on_shutdown(monkeypatch) -> None:
    client, _, manager = _pre_reconnect_client(monkeypatch)
    await _ready_pre_reconnect_runtime(manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def reconnect(_runtime):
        started.set()
        await release.wait()

    monkeypatch.setattr(client, "_get_ws_client", AsyncMock(side_effect=reconnect))
    await _close_agent_ws(client)
    task = client._pre_reconnect_tasks.get("fake-sbx")
    assert task is not None
    await asyncio.wait_for(started.wait(), 2)

    await client.shutdown()

    assert task.cancelled()
    assert not client._pre_reconnect_tasks


@pytest.mark.asyncio
async def test_delayed_cleanup_uses_configured_timeout() -> None:
    """The wait must follow ``disconnect_cleanup_timeout_seconds``,
    not the old hardcoded 60s."""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        disconnect_cleanup_timeout_seconds=0.05,
    )
    await agent_manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator
    )

    start = asyncio.get_running_loop().time()
    await client._delayed_cleanup("u1")
    elapsed = asyncio.get_running_loop().time() - start

    # If the wait was still 60s this test would take 60s; assert the new knob
    # actually drove the sleep.
    assert elapsed < 5.0, f"delayed cleanup took {elapsed:.2f}s, expected ~0.05s"


@pytest.mark.asyncio
async def test_delayed_cleanup_skips_held_agents() -> None:
    """Like the idle reaper, a held agent (task_count > 0) must not be killed
    by the disconnect cleanup even after the timeout elapses."""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        disconnect_cleanup_timeout_seconds=0.01,
    )
    held = await agent_manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator, acquire=True
    )
    assert held.is_ready()
    assert held.task_count == 1

    await asyncio.sleep(0.05)
    await client._delayed_cleanup("u1")

    # pop_if_idle must have refused the held agent → nothing deleted.
    assert await agent_manager.get_agent("u1", "jiuwenswarm") is not None
    assert backend.delete_calls == []

    await agent_manager.release(held.key)
    await client.shutdown()


@pytest.mark.asyncio
async def test_delayed_cleanup_deletes_unheld_idle_builtin() -> None:
    """When the task is ended (task_count == 0) and idle past the timeout,
    the disconnect cleanup must delete the agent (mirroring the idle reaper)."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        registry,
        agent_manager,
        disconnect_cleanup_timeout_seconds=0.01,
    )
    runtime = await agent_manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator
    )
    assert runtime.task_count == 0

    await asyncio.sleep(0.05)
    await client._delayed_cleanup("u1")

    assert await agent_manager.get_agent("u1", "jiuwenswarm") is None
    assert backend.delete_calls == ["fake-sbx"]
    assert registry.unregistered == [
        {
            "agent_id": runtime.info.agent_id,
            "user_id": "u1",
            "agent_type": "jiuwenswarm",
        }
    ]
    await client.shutdown()


@pytest.mark.asyncio
async def test_delayed_cleanup_skips_creating_or_non_builtin_agents() -> None:
    """Cleanup is gated by the same READY+task_count==0+idle triple as the
    idle reaper, so non-READY runtimes are not force-deleted."""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        disconnect_cleanup_timeout_seconds=0.01,
    )
    # Seed a CREATING runtime directly: get_or_create_agent() without a
    # creator resolves to READY, so we must insert the runtime ourselves.
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="jiuwenswarm"
    )
    agent_manager._runtimes[key] = AgentRuntime.for_key(
        key, user_id="u1", agent_type="jiuwenswarm"
    )
    await asyncio.sleep(0.05)

    await client._delayed_cleanup("u1")

    # Still tracked, not deleted.
    assert await agent_manager.get_agent("u1", "jiuwenswarm") is not None
    assert backend.delete_calls == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_delayed_cleanup_cancelled_on_reconnect() -> None:
    """Reconnect during the wait window must cancel the pending cleanup task."""
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        # Long enough that the cleanup task is still asleep when we reconnect.
        disconnect_cleanup_timeout_seconds=10.0,
    )
    await agent_manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator
    )

    # Disconnect while connection count was 0 → schedules the pending task.
    await client._on_channel_event(
        SimpleNamespace(user_id="u1", event_type="disconnected")
    )
    pending = client._pending_cleanups.get("u1")
    assert pending is not None and not pending.done()

    # Reconnect before the timeout elapses → task must be cancelled.
    await client._on_channel_event(
        SimpleNamespace(user_id="u1", event_type="connected")
    )
    # Python 3.11+: even though _delayed_cleanup swallows CancelledError inside
    # its sleep() and returns cleanly, the task itself is still in the
    # "cancelled" state, so awaiting must re-raise CancelledError.
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert "u1" not in client._pending_cleanups
    assert backend.delete_calls == []
    await client.shutdown()


def _channel_event(
    user_id: str,
    event_type: str,
    channel_type: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        user_id=user_id,
        event_type=event_type,
        channel_type=channel_type,
    )


async def _await_warmup(client: AgentOSRouterClient, user_id: str) -> None:
    task = client._warmup_tasks.get(user_id)
    assert task is not None, f"warmup not scheduled for {user_id}"
    await task


@pytest.mark.asyncio
async def test_web_connect_warms_builtin_sandbox_and_ws() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    await _await_warmup(client, "u1")

    assert backend.create_calls == 1
    assert backend.ws_connect_uris == [
        "ws://adx.test:8888/agent/ws"
        "?target=urn%3Aadx%3Ainstance%3Asbx-1&port=18092"
    ]
    runtime = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert runtime is not None
    assert runtime.info.sandbox_id == "sbx-1"
    await client.shutdown()


@pytest.mark.asyncio
async def test_tui_connect_warms_builtin_sandbox() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)

    await client._on_channel_event(_channel_event("u1", "connected", "tui"))
    await _await_warmup(client, "u1")

    assert backend.create_calls == 1
    assert backend.ws_connect_uris
    await client.shutdown()


@pytest.mark.asyncio
async def test_ssh_connect_does_not_warmup() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)

    await client._on_channel_event(_channel_event("u1", "connected", "ssh"))

    assert backend.create_calls == 0
    assert client._warmup_tasks == {}
    await client.shutdown()


@pytest.mark.asyncio
async def test_connect_warmup_coalesces_inflight_for_same_user() -> None:
    class SlowControlClient(FakeAdxControlClient):
        def __init__(self) -> None:
            super().__init__()
            self.gate = asyncio.Event()

        async def create_sandbox(self, **kwargs: Any) -> SandboxInfo:
            await self.gate.wait()
            return await super().create_sandbox(**kwargs)

    backend = SlowControlClient()
    client = _router_client(backend)

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    first = client._warmup_tasks.get("u1")
    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    second = client._warmup_tasks.get("u1")
    assert first is not None and first is second

    backend.gate.set()
    await first
    assert backend.create_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_connect_warmup_disabled_skips_create() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend, connect_warmup_enabled=False)

    await client._on_channel_event(_channel_event("u1", "connected", "web"))

    assert backend.create_calls == 0
    assert client._warmup_tasks == {}
    await client.shutdown()


@pytest.mark.asyncio
async def test_connect_warmup_skips_when_session_id_in_key_fields() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(
        backend,
        agent_manager=AgentManager(
            key_fields=("user_id", "agent_type", "session_id")
        ),
    )

    await client._on_channel_event(_channel_event("u1", "connected", "web"))

    assert backend.create_calls == 0
    assert client._warmup_tasks == {}
    await client.shutdown()


@pytest.mark.asyncio
async def test_connect_warmup_failure_does_not_raise() -> None:
    class FailingControlClient(FakeAdxControlClient):
        async def create_sandbox(self, **kwargs: Any) -> SandboxInfo:
            raise RuntimeError("create failed")

    backend = FailingControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, agent_manager=agent_manager)

    await client._on_channel_event(_channel_event("u1", "connected", "tui"))
    await _await_warmup(client, "u1")

    assert backend.create_calls == 0
    assert await agent_manager.get_agent("u1", "jiuwenswarm") is None
    await client.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent_type", "online", "deleted", "expected"), [
    ("jiuwenswarm", True, True, True),
    ("jiuwenswarm", False, True, False),
    ("third", True, True, False),
    ("jiuwenswarm", True, False, False),
])
async def test_network_failure_cleanup_schedules_warmup(
    monkeypatch, agent_type, online, deleted, expected,
) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    runtime = await manager.get_or_create_agent(
        "u1", agent_type, creator=_ready_creator,
    )
    if online:
        manager.increment_user_connections("u1")
    scheduled: list[tuple[str, bool]] = []

    def _schedule(user_id: str, *, require_online: bool = False) -> None:
        scheduled.append((user_id, require_online))

    monkeypatch.setattr(client, "_schedule_connect_warmup", _schedule)
    monkeypatch.setattr(client, "delete_agent", AsyncMock(return_value=deleted))
    try:
        await client._run_network_failure_delete(runtime)
        assert scheduled == ([("u1", True)] if expected else [])
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_failure_warmup_rechecks_online_before_create() -> None:
    backend = FakeAdxControlClient()
    manager = AgentManager()
    client = _router_client(backend, agent_manager=manager)
    try:
        await client._warmup_user_agent("u1", require_online=True)
        assert backend.create_calls == 0

        manager.increment_user_connections("u1")
        await client._warmup_user_agent("u1", require_online=True)
        assert backend.create_calls == 1
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_network_failure_warmup_schedule_error_does_not_raise(monkeypatch) -> None:
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), agent_manager=manager)
    runtime = await manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_ready_creator,
    )
    manager.increment_user_connections("u1")
    monkeypatch.setattr(client, "delete_agent", AsyncMock(return_value=True))

    def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(client, "_schedule_connect_warmup", _boom)
    try:
        await client._run_network_failure_delete(runtime)
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_chat_after_failed_warmup_create_retries() -> None:
    """Warmup create failure must not pin a FAILED runtime that blocks chat."""

    class FailOnceEnvironment(FakeAdxControlClient):
        def __init__(self) -> None:
            super().__init__()
            self._fail_next = True

        async def create_sandbox(self, **kwargs: Any) -> SandboxInfo:
            if self._fail_next:
                self._fail_next = False
                raise RuntimeError("create failed")
            return await super().create_sandbox(**kwargs)

    backend = FailOnceEnvironment()
    agent_manager = AgentManager()
    client = _router_client(backend, agent_manager=agent_manager)

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    await _await_warmup(client, "u1")
    leftover = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert leftover is None

    response = await client.send_request(_envelope())
    assert response.ok
    assert backend.create_calls == 1
    runtime = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert runtime is not None
    assert runtime.is_ready()
    await client.shutdown()


@pytest.mark.asyncio
async def test_warmup_ws_failure_keeps_ready_runtime() -> None:
    """Instance WS warmup failure must not delete a successfully created sandbox."""

    class FailingWsClient(FakeAgentWsClient):
        async def connect(self, uri: str) -> None:
            raise RuntimeError("ws failed")

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        agent_manager=agent_manager,
        ws_client_factory=lambda: FailingWsClient(backend),
    )

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    await _await_warmup(client, "u1")

    runtime = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert runtime is not None
    assert runtime.is_ready()
    assert runtime.info.sandbox_id == "sbx-1"
    assert backend.create_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_sandbox_prewarm_lifecycle_protected_during_warmup(monkeypatch) -> None:
    """断开清理不得误删预热在途（create 已就绪、实例 WS 未打通）的沙箱。

    预热全程持有 task_count（acquire=True）：在途窗口内断开连接且延迟
    清理到点时，清理路径必须因 task_count>0 拒绝删除；预热终态释放后，
    保护交还给连接语义，再次清理可正常删除。
    """
    import agent_gateway.extensions.agentos.agentos_router.router_client as router_mod

    monkeypatch.setattr(router_mod, "_DISCONNECT_CLEANUP_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(router_mod, "_DISCONNECT_CLEANUP_IDLE_GRACE_SECONDS", 0.01)

    class GatedWsClient(FakeAgentWsClient):
        """connect 阻塞在 gate 上，模拟实例 WS 预热在途窗口。"""

        def __init__(self, backend: FakeAdxControlClient) -> None:
            super().__init__(backend)
            self.gate = asyncio.Event()

        async def connect(self, uri: str) -> None:
            await self.gate.wait()
            await super().connect(uri)

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    gated_clients: list[GatedWsClient] = []

    def ws_factory() -> GatedWsClient:
        gated = GatedWsClient(backend)
        gated_clients.append(gated)
        return gated

    client = _router_client(
        backend,
        agent_manager=agent_manager,
        ws_client_factory=ws_factory,
        disconnect_cleanup_timeout_seconds=0.01,
    )

    # 建连触发预热：create 立即完成（READY），WS 打通被 gate 卡住。
    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    warmup_task = client._warmup_tasks.get("u1")
    assert warmup_task is not None

    runtime = None
    for _ in range(500):
        runtime = await agent_manager.get_agent("u1", "jiuwenswarm")
        if runtime is not None and runtime.is_ready():
            break
        await asyncio.sleep(0.01)
    assert runtime is not None and runtime.is_ready()
    # 处于在途窗口：WS 未打通，且预热持有 task_count 保护。
    assert gated_clients and not gated_clients[0].connected_uris
    assert runtime.task_count == 1

    # 断开连接 → 延迟清理到点：task_count>0 必须拒绝删除（重试耗尽后放弃）。
    await client._on_channel_event(_channel_event("u1", "disconnected"))
    cleanup = client._pending_cleanups.get("u1")
    assert cleanup is not None
    await cleanup

    survived = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert survived is not None and survived.is_ready()
    assert backend.delete_calls == []

    # 预热终态（WS 打通）→ 释放 task_count → 再次清理可正常删除。
    for gated in gated_clients:
        gated.gate.set()
    await warmup_task
    released = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert released is not None and released.task_count == 0

    await asyncio.sleep(0.05)
    await client._delayed_cleanup("u1")

    assert await agent_manager.get_agent("u1", "jiuwenswarm") is None
    assert backend.delete_calls == ["sbx-1"]
    await client.shutdown()


@pytest.mark.asyncio
async def test_leader_cancel_wakes_follower_and_clears_inflight() -> None:
    """Cancelling a leader must settle the inflight Future and wake followers."""

    gate = asyncio.Event()

    class GatedWsClient(FakeAgentWsClient):
        def __init__(self, backend: FakeAdxControlClient) -> None:
            super().__init__(backend)
            self.gate = gate

        async def connect(self, uri: str) -> None:
            await self.gate.wait()
            await super().connect(uri)

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    gated_clients: list[GatedWsClient] = []

    def ws_factory() -> GatedWsClient:
        gated = GatedWsClient(backend)
        gated_clients.append(gated)
        return gated

    client = _router_client(
        backend,
        agent_manager=agent_manager,
        ws_client_factory=ws_factory,
    )

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    warmup_task = client._warmup_tasks.get("u1")
    assert warmup_task is not None

    runtime = None
    for _ in range(500):
        runtime = await agent_manager.get_agent("u1", "jiuwenswarm")
        if runtime is not None and runtime.is_ready():
            break
        await asyncio.sleep(0.01)
    assert runtime is not None and runtime.is_ready()
    assert gated_clients

    follower_task = asyncio.create_task(client._get_ws_client(runtime))
    await asyncio.sleep(0.05)
    assert not follower_task.done()
    assert client._ws_pool.connecting

    warmup_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await warmup_task

    with pytest.raises(RuntimeError, match="leader cancelled"):
        await asyncio.wait_for(follower_task, timeout=1.0)

    assert gated_clients[0].disconnected is True
    assert client._ws_pool.connecting == {}

    gate.set()
    connected = await asyncio.wait_for(client._get_ws_client(runtime), timeout=1.0)
    assert connected is not None
    await client.shutdown()


@pytest.mark.asyncio
async def test_chat_after_connect_warmup_reuses_sandbox() -> None:
    backend = FakeAdxControlClient()
    client = _router_client(backend)

    await client._on_channel_event(_channel_event("u1", "connected", "web"))
    await _await_warmup(client, "u1")
    response = await client.send_request(_envelope())

    assert response.ok
    assert backend.create_calls == 1
    assert backend.send_calls == 1
    assert len(backend.ws_connect_uris) == 1
    await client.shutdown()


class FlakyRegistryClient(FakeRegistryClient):
    """register_agent 前若干次抛指定异常，之后成功。"""

    def __init__(self, failures: list[BaseException]) -> None:
        super().__init__()
        self.failures = list(failures)
        self.register_calls = 0

    async def register_agent(self, agent_info: AgentInfo) -> None:
        self.register_calls += 1
        if self.failures:
            raise self.failures.pop(0)
        await super().register_agent(agent_info)


async def _seed_ready_runtime(agent_manager: AgentManager) -> AgentInfo:
    """在 manager 中放一个 READY runtime，模拟 _create_agent 已完成。"""

    async def _creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-1"
        return info

    runtime = await agent_manager.get_or_create_agent(
        "u1", "jiuwenswarm", creator=_creator
    )
    return runtime.info


@pytest.mark.asyncio
async def test_register_agent_retries_connection_error_until_success() -> None:
    """连接类错误按指数退避持续重试，恢复后注册 + placement 更新收敛。"""
    registry = FlakyRegistryClient(
        [RegistryConnectionError("boom"), RegistryConnectionError("boom")]
    )
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(FakeAdxControlClient(), registry, agent_manager)

    with patch(
        "agent_gateway.extensions.agentos.agentos_router.router_client.asyncio.sleep",
        new=AsyncMock(),
    ):
        await client._register_agent(info)

    assert registry.register_calls == 3
    assert len(registry.registered) == 1
    # placement 更新（FakeAdxControlClient.get_agent_info 返回 node/sandbox ip）
    assert len(registry.updated_instances) == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_conflict_retries_once() -> None:
    """409 冲突立即重试一次（幂等 upsert 覆盖），不进入退避。"""
    registry = FlakyRegistryClient(
        [RegistryConflictError("conflict", status_code=409, payload=None)]
    )
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(FakeAdxControlClient(), registry, agent_manager)

    await client._register_agent(info)

    assert registry.register_calls == 2
    assert len(registry.registered) == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_validation_fails_fast() -> None:
    """语义错误快速失败：不重试、不做 placement 更新。"""
    registry = FlakyRegistryClient(
        [RegistryValidationError("bad payload", status_code=400, payload=None)]
    )
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(FakeAdxControlClient(), registry, agent_manager)

    await client._register_agent(info)

    assert registry.register_calls == 1
    assert registry.registered == []
    assert registry.updated_instances == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_stops_when_agent_deleted_mid_retry() -> None:
    """退避重试期间 agent 被删除：终止重试，不把已清理实例写回注册中心。"""
    registry = FlakyRegistryClient([RegistryConnectionError("boom")])
    agent_manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), registry, agent_manager)
    info = await _seed_ready_runtime(agent_manager)

    release = asyncio.Event()
    first_attempt_seen = asyncio.Event()
    original_register = registry.register_agent

    async def _register_once(agent_info: AgentInfo) -> None:
        first_attempt_seen.set()
        await original_register(agent_info)

    registry.register_agent = _register_once  # type: ignore[method-assign]

    async def _gated_sleep(delay: float) -> None:
        await release.wait()

    with patch(
        "agent_gateway.extensions.agentos.agentos_router.router_client.asyncio.sleep",
        new=_gated_sleep,
    ):
        task = asyncio.create_task(client._register_agent(info))
        await first_attempt_seen.wait()
        # 重试等待期间 agent 被强制清理（内存 runtime 移除）
        await agent_manager.delete_agent("u1", "jiuwenswarm")
        release.set()
        await task

    assert registry.register_calls == 1
    assert registry.registered == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_gives_up_at_backoff_cap() -> None:
    """连接类错误退避达到 30s 封顶后不再重试：视为注册中心本轮不可恢复并放弃。"""
    # 退避序列 1s,2s,4s,8s,16s；下一次尝试（attempt=6）的退避即达 30s 封顶 → 放弃。
    registry = FlakyRegistryClient(
        [RegistryConnectionError("boom") for _ in range(10)]
    )
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(FakeAdxControlClient(), registry, agent_manager)

    with patch(
        "agent_gateway.extensions.agentos.agentos_router.router_client.asyncio.sleep",
        new=AsyncMock(),
    ):
        await client._register_agent(info)

    # 共 5 次退避重试 + 第 6 次达封顶后放弃，不再追加尝试；未成功注册、无 placement 更新。
    assert registry.register_calls == 6
    assert registry.registered == []
    assert registry.updated_instances == []
    await client.shutdown()


def test_extract_placement_ips_accepts_jiuwenbox_aliases() -> None:
    assert _extract_placement_ips(None) == ("", "")
    assert _extract_placement_ips({}) == ("", "")
    assert _extract_placement_ips(
        {"node_ip": "10.0.0.5", "sandbox_ip": "10.64.0.2"}
    ) == ("10.0.0.5", "10.64.0.2")
    assert _extract_placement_ips(
        {"nodeIp": "10.0.0.5", "ip_address": "10.64.0.2"}
    ) == ("10.0.0.5", "10.64.0.2")
    assert _extract_placement_ips(
        {"sandboxIp": "10.64.0.2", "ipAddress": "198.51.100.9"}
    ) == ("", "10.64.0.2")


class DelayedPlacementAdxControlClient(FakeAdxControlClient):
    """GET before running has no IPs; wait_until_running then returns real IPs."""

    def __init__(self) -> None:
        super().__init__()
        self._running = False
        self.get_info_calls = 0

    async def get_agent_info(self, instance_id: str) -> dict:
        self.get_info_calls += 1
        if not self._running:
            return {"instance_id": instance_id, "status": "creating"}
        return {
            "instance_id": instance_id,
            "status": "running",
            "node_ip": "10.0.0.5",
            "sandbox_ip": "10.64.0.2",
        }

    async def wait_until_running(self, instance_id: str) -> dict:
        self.wait_running_calls.append(instance_id)
        self._running = True
        return await self.get_agent_info(instance_id)


class JiuwenboxIpAdxControlClient(FakeAdxControlClient):
    """Environment GET exposes jiuwenbox ``ip_address`` instead of sandbox_ip."""

    async def get_agent_info(self, instance_id: str) -> dict:
        return {
            "instance_id": instance_id,
            "status": "running",
            "node_ip": "192.168.1.10",
            "ip_address": "10.64.12.34",
        }

    async def wait_until_running(self, instance_id: str) -> dict:
        self.wait_running_calls.append(instance_id)
        return await self.get_agent_info(instance_id)


@pytest.mark.asyncio
async def test_register_agent_patches_placement_after_running() -> None:
    """create 后立即 GET 没有 IP；等到 running 再 PATCH 真实 node/sandbox IP."""
    backend = DelayedPlacementAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(backend, registry, agent_manager)

    await client._register_agent(info)

    assert backend.wait_running_calls == ["sbx-1"]
    assert registry.updated_instances == [
        {
            "service_id": instance_service_id("u1", "jiuwenswarm"),
            "node": "10.0.0.5",
            "address": "10.64.0.2",
            "instance_id": "sbx-1",
            "status": None,
        }
    ]
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_patches_jiuwenbox_ip_address() -> None:
    """Environment 透传 jiuwenbox ip_address 时，注册中心 address 仍 patch 为实际 IP."""
    backend = JiuwenboxIpAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(backend, registry, agent_manager)

    await client._register_agent(info)

    assert registry.updated_instances == [
        {
            "service_id": instance_service_id("u1", "jiuwenswarm"),
            "node": "192.168.1.10",
            "address": "10.64.12.34",
            "instance_id": "sbx-1",
            "status": None,
        }
    ]
    await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_skips_placement_when_ips_missing() -> None:
    """running 后仍无 IP：不 PATCH，保留注册时的 placeholder address."""
    backend = FakeAdxControlClient()

    async def _empty_info(instance_id: str) -> dict:
        return {"instance_id": instance_id, "status": "running"}

    backend.get_agent_info = _empty_info  # type: ignore[method-assign]
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    client = _router_client(backend, registry, agent_manager)

    await client._register_agent(info)

    assert len(registry.registered) == 1
    assert registry.updated_instances == []
    await client.shutdown()


class NeverRunningAdxControlClient(FakeAdxControlClient):
    async def wait_until_running(self, instance_id: str, **_kwargs: Any) -> dict:
        self.wait_running_calls.append(instance_id)
        raise AgentApiError(
            f"agent instance not running after 60s: instance_id={instance_id}"
        )


@pytest.mark.asyncio
async def test_register_agent_deletes_sandbox_and_registry_when_never_running() -> None:
    """create 已登记但一直未 running：删 Environment 沙箱并注销注册中心条目。"""
    backend = NeverRunningAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    info = await _seed_ready_runtime(agent_manager)
    live = (await agent_manager.list_user_agents("u1"))[0]
    agent_id = live.info.agent_id
    client = _router_client(backend, registry, agent_manager)

    await client._register_agent(info)

    assert backend.wait_running_calls == ["sbx-1"]
    assert backend.delete_calls == ["sbx-1"]
    assert len(registry.registered) == 1
    assert registry.unregistered == [
        {
            "agent_id": agent_id,
            "user_id": "u1",
            "agent_type": "jiuwenswarm",
        }
    ]
    assert registry.updated_instances == []
    assert await agent_manager.list_user_agents("u1") == []
    await client.shutdown()


@pytest.mark.asyncio
async def test_send_request_cleans_up_when_create_never_reaches_running() -> None:
    """请求路径 create 成功后探针不过：删沙箱、注销登记、不留下 READY runtime。"""
    backend = NeverRunningAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)
    try:
        response = await client.send_request(_envelope())
        await asyncio.sleep(0.05)

        assert not response.ok
        assert "agent instance unavailable" in str(response.payload.get("error"))
        assert "sbx-1" in backend.delete_calls
        assert registry.unregistered
        assert await agent_manager.list_user_agents("u1") == []
    finally:
        await client.shutdown()


# ── Environment 删除幂等 + 强制清理不被中断（issue #3497 §7.3） ────────────────


class FailingDeleteAdxControlClient(FakeAdxControlClient):
    async def delete_sandbox(self, sandbox_id: str) -> None:
        self.delete_calls.append(sandbox_id)
        raise AgentApiError(
            "agent API failed: http_status=500, code=500, message='boom'"
        )


@pytest.mark.asyncio
async def test_delete_agent_survives_environment_delete_failure() -> None:
    """强制删除路径：Environment 删除失败不阻断内存 runtime 移除与注册中心注销。"""
    backend = FailingDeleteAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    await client.send_request(_envelope())
    agents = await agent_manager.list_user_agents("u1")
    assert agents[0].info.sandbox_id == "sbx-1"
    agent_id = agents[0].info.agent_id

    assert await client.delete_agent("u1", "jiuwenswarm") is True

    assert backend.delete_calls == ["sbx-1"]
    assert await agent_manager.list_user_agents("u1") == []
    assert registry.unregistered == [
        {"agent_id": agent_id, "user_id": "u1", "agent_type": "jiuwenswarm"}
    ]
    await client.shutdown()


# ── create 超时幂等回查（issue #3497 §7.2） ────────────────────────────────


class TimeoutOnceAdxControlClient(FakeAdxControlClient):
    """首次 create 抛超时（半成功模拟），重试（同名幂等回查）成功。"""

    def __init__(self) -> None:
        super().__init__()
        self.attempt_payloads: list[dict[str, Any]] = []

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
        self.attempt_payloads.append(
            {"namespace": namespace, "name": name, "workspace": workspace}
        )
        if len(self.attempt_payloads) == 1:
            raise AgentTimeoutError("request timeout after 300s")
        return await super().create_sandbox(
            namespace=namespace,
            name=name,
            workspace=workspace,
            runtime_spec=runtime_spec,
            env_vars=env_vars,
            mounts=mounts,
            builtin=builtin,
            web_port=web_port,
            trace_id=trace_id,
        )


class AlwaysTimeoutAdxControlClient(FakeAdxControlClient):
    def __init__(self) -> None:
        super().__init__()
        self.create_attempts = 0

    async def create_sandbox(self, **kwargs: Any) -> SandboxInfo:
        self.create_attempts += 1
        raise AgentTimeoutError("request timeout after 300s")


@pytest.mark.asyncio
async def test_create_agent_timeout_auto_resumes_with_same_name(monkeypatch) -> None:
    """One business request may resume an idempotent create, never replay the message."""
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        lambda _: 0.001,
    )
    backend = TimeoutOnceAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    response = await client.send_request(_envelope())

    assert response.ok
    assert len(backend.attempt_payloads) == 2
    assert backend.attempt_payloads[1] == backend.attempt_payloads[0]
    assert backend.attempt_payloads[0]["name"].startswith("gateway-")
    assert backend.send_calls == 1
    await client.shutdown()


@pytest.mark.asyncio
async def test_create_agent_repeated_timeout_fails_after_bounded_auto_resume(monkeypatch) -> None:
    """Persistent uncertain creates stop at the shared hard limit."""
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        lambda _: 0.001,
    )
    backend = AlwaysTimeoutAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)

    response = await client.send_request(_envelope())

    assert not response.ok
    assert backend.create_attempts == _MAX_UNCERTAIN_CREATE_ATTEMPTS
    assert backend.send_calls == 0
    runtimes = await agent_manager.list_user_agents("u1")
    assert len(runtimes) == 1 and runtimes[0].is_failed()
    await client.shutdown()


def test_load_router_config_disconnect_cleanup_knobs(monkeypatch) -> None:
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }
    monkeypatch.delenv("DISCONNECT_CLEANUP_TIMEOUT_SECONDS", raising=False)

    # Default keeps the historical 60s.
    defaults = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert defaults.disconnect_cleanup_timeout_seconds == 60.0

    # Explicit yaml value is honored.
    loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"disconnect_cleanup_timeout_seconds": 120},
            }
        }
    )
    assert loaded.disconnect_cleanup_timeout_seconds == 120.0

    # Env overrides yaml (incl. yaml=0).
    monkeypatch.setenv("DISCONNECT_CLEANUP_TIMEOUT_SECONDS", "30")
    env_loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"disconnect_cleanup_timeout_seconds": 0},
            }
        }
    )
    assert env_loaded.disconnect_cleanup_timeout_seconds == 30.0

    # Env explicit 0 disables.
    monkeypatch.setenv("DISCONNECT_CLEANUP_TIMEOUT_SECONDS", "0")
    assert (
        load_router_config(
            {"gateway": {"agent_client": base_agent_client}}
        ).disconnect_cleanup_timeout_seconds
        == 0.0
    )


def test_load_router_config_connect_warmup_knobs() -> None:
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }

    defaults = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert defaults.connect_warmup_enabled is True

    disabled = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"connect_warmup_enabled": False},
            }
        }
    )
    assert disabled.connect_warmup_enabled is False

    disabled_str = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"connect_warmup_enabled": "0"},
            }
        }
    )
    assert disabled_str.connect_warmup_enabled is False


def test_agentos_selected_by_agent_client_type() -> None:
    assert agentos_router_selected(
        {
            "gateway": {
                "agent_client": {"type": "agentos_router"},
            }
        }
    )
    assert not agentos_router_selected(
        {
            "gateway": {
                "agent_client": {"type": "websocket"},
            }
        }
    )


def test_load_router_config_agent_key_fields() -> None:
    config = {
        "gateway": {
            "agent_client": {
                "type": "agentos_router",
                "frontend_endpoint": "http://adx.test",
            },
            "agentos": {
                "agent_key_fields": ["user_id", "agent_type", "session_id"],
                "workspace_root": "/data/agentos/users",
                "ssh": {"client_keys_dir": "/data/agentos/.ssh"},
                "registry": {
                    "endpoint": "http://127.0.0.1:8000",
                    "node": "192.168.0.12",
                },
            },
        }
    }
    loaded = load_router_config(config)
    assert loaded.agent_key_fields == ("user_id", "agent_type", "session_id")
    assert loaded.workspace_root == "/data/agentos/users"
    assert loaded.ssh.client_keys_dir == "/data/agentos/.ssh"
    assert loaded.registry.endpoint == "http://127.0.0.1:8000"
    assert loaded.registry.node == "192.168.0.12"

    default_loaded = load_router_config(
        {
            "gateway": {
                "agent_client": {
                    "frontend_endpoint": "http://adx.test",
                }
            }
        }
    )
    assert default_loaded.agent_key_fields == ("user_id", "agent_type")
    assert default_loaded.workspace_root == DEFAULT_AGENT_WORKSPACE_ROOT
    assert default_loaded.ssh.client_keys_dir == "/root/.ssh"


def test_load_router_config_sandbox_idle_knobs(monkeypatch) -> None:
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }
    monkeypatch.delenv("SANDBOX_IDLE_TIMEOUT_SECONDS", raising=False)

    defaults = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert defaults.sandbox_idle_timeout_seconds == 600.0
    assert defaults.sandbox_idle_check_interval_seconds == 30.0

    loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {
                    "sandbox_idle_timeout_seconds": 0,
                    "sandbox_idle_check_interval_seconds": 5,
                },
            }
        }
    )
    # Explicit 0 must be honored (disables reclamation), not swallowed.
    assert loaded.sandbox_idle_timeout_seconds == 0.0
    assert loaded.sandbox_idle_check_interval_seconds == 5.0

    # Env overrides the persisted value for the startup seed.
    monkeypatch.setenv("SANDBOX_IDLE_TIMEOUT_SECONDS", "120")
    env_loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"sandbox_idle_timeout_seconds": 0},
            }
        }
    )
    assert env_loaded.sandbox_idle_timeout_seconds == 120.0

    monkeypatch.delenv("SANDBOX_IDLE_TIMEOUT_SECONDS")
    negative_loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {"sandbox_idle_timeout_seconds": -1},
            }
        }
    )
    assert negative_loaded.sandbox_idle_timeout_seconds == -1.0

    # Env remains the fallback when the persisted field is absent.
    monkeypatch.setenv("SANDBOX_IDLE_TIMEOUT_SECONDS", "0")
    assert (
        load_router_config(
            {"gateway": {"agent_client": base_agent_client}}
        ).sandbox_idle_timeout_seconds
        == 0.0
    )


def test_load_router_config_agent_sandbox_resources(monkeypatch) -> None:
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }
    monkeypatch.delenv("AGENTOS_BUILTIN_AGENT_CPU", raising=False)
    monkeypatch.delenv("AGENTOS_BUILTIN_AGENT_MEMORY", raising=False)

    # Defaults.
    defaults = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert defaults.agent_sandbox_cpu == 2000
    assert defaults.agent_sandbox_memory == 4096

    # Env seeds the startup value.
    monkeypatch.setenv("AGENTOS_BUILTIN_AGENT_CPU", "3000")
    monkeypatch.setenv("AGENTOS_BUILTIN_AGENT_MEMORY", "8192")
    from_env = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert from_env.agent_sandbox_cpu == 3000
    assert from_env.agent_sandbox_memory == 8192

    # CPU/memory are not read from config.yaml.
    yaml_ignored = load_router_config(
        {
            "gateway": {"agent_client": base_agent_client},
            "agent_sandbox": {"cpu": 1000, "memory": 2048},
        }
    )
    assert yaml_ignored.agent_sandbox_cpu == 3000
    assert yaml_ignored.agent_sandbox_memory == 8192

    # Without env, defaults apply even if config.yaml carries values.
    monkeypatch.delenv("AGENTOS_BUILTIN_AGENT_CPU")
    monkeypatch.delenv("AGENTOS_BUILTIN_AGENT_MEMORY")
    defaulted = load_router_config(
        {
            "gateway": {"agent_client": base_agent_client},
            "agent_sandbox": {"cpu": 1000, "memory": 2048},
        }
    )
    assert defaulted.agent_sandbox_cpu == 2000
    assert defaulted.agent_sandbox_memory == 4096

    tool_seeded = load_router_config(
        {"gateway": {"agent_client": base_agent_client}}
    )
    assert tool_seeded.tool_sandbox_idle_timeout_seconds == 600
    assert tool_seeded.tool_sandbox_cpu == 2000
    assert tool_seeded.tool_sandbox_memory == 4096


def test_read_optional_float() -> None:
    assert read_optional_float({"timeout": 12}, "timeout") == 12.0
    assert read_optional_float({"timeout": "2.5"}, "timeout") == 2.5
    assert read_optional_float({"timeout": 0}, "timeout") == 0.0
    assert read_optional_float({"timeout": "  "}, "timeout") is None
    assert read_optional_float({}, "timeout") is None
    assert read_optional_float(None, "timeout") is None


def test_resolve_float_setting_env_yaml_default(monkeypatch) -> None:
    monkeypatch.setenv("TEST_FLOAT_SETTING", "200")
    assert resolve_float_setting({"timeout": 100}, "timeout", "TEST_FLOAT_SETTING", 300) == 200
    assert resolve_float_setting({}, "timeout", "TEST_FLOAT_SETTING", 300) == 200
    monkeypatch.delenv("TEST_FLOAT_SETTING")
    assert resolve_float_setting({}, "timeout", "TEST_FLOAT_SETTING", 300) == 300


@pytest.mark.parametrize(
    ("config", "path", "expected"),
    [
        (
            {"gateway": {"agentos": {"sandbox_idle_timeout_seconds": 120}}},
            ("gateway", "agentos"),
            {"sandbox_idle_timeout_seconds": 120},
        ),
        (
            {"gateway": {"agentos": {"registry": {"endpoint": "test"}}}},
            ("gateway", "agentos", "registry"),
            {"endpoint": "test"},
        ),
        ({"gateway": {"agentos": None}}, ("gateway", "agentos"), {}),
        ({"gateway": "invalid"}, ("gateway", "agentos"), {}),
        (None, ("gateway",), {}),
    ],
)
def test_read_mapping_path(config, path, expected) -> None:
    assert dict(read_mapping_path(config, *path)) == expected


def test_load_router_config_probe_knobs(monkeypatch) -> None:
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }
    for name in (
        "AGENTOS_WAIT_RUNNING_TIMEOUT_SECONDS",
        "AGENTOS_WAIT_RUNNING_INTERVAL_SECONDS",
        "AGENTOS_PROBE_STARTUP_INITIAL_DELAY_SECONDS",
        "AGENTOS_PROBE_STARTUP_PERIOD_SECONDS",
        "AGENTOS_PROBE_STARTUP_TIMEOUT_SECONDS",
        "AGENTOS_PROBE_STARTUP_FAILURE_THRESHOLD",
        "AGENTOS_PROBE_LIVENESS_TIMEOUT_SECONDS",
        "AGENTOS_PROBE_LIVENESS_FAILURE_THRESHOLD",
    ):
        monkeypatch.delenv(name, raising=False)

    defaults = load_router_config({"gateway": {"agent_client": base_agent_client}})
    assert defaults.probes.startup_initial_delay_seconds == 3
    assert defaults.probes.startup_period_seconds == 3
    assert defaults.probes.startup_timeout_seconds == 2
    assert defaults.probes.startup_failure_threshold == 6
    assert defaults.probes.liveness_timeout_seconds == 2
    assert defaults.probes.liveness_failure_threshold == 3
    assert defaults.probes.wait_running_timeout_seconds == 90.0
    assert defaults.probes.wait_running_interval_seconds == 1.0

    loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {
                    "wait_running_timeout_seconds": 120,
                    "wait_running_interval_seconds": 2.5,
                    "probes": {
                        "startup": {
                            "initial_delay_seconds": 5,
                            "period_seconds": 4,
                            "timeout_seconds": 1,
                            "failure_threshold": 8,
                        },
                        "liveness": {
                            "timeout_seconds": 3,
                            "failure_threshold": 5,
                        },
                    },
                },
            }
        }
    )
    assert loaded.probes.startup_initial_delay_seconds == 5
    assert loaded.probes.startup_period_seconds == 4
    assert loaded.probes.startup_timeout_seconds == 1
    assert loaded.probes.startup_failure_threshold == 8
    assert loaded.probes.liveness_timeout_seconds == 3
    assert loaded.probes.liveness_failure_threshold == 5
    assert loaded.probes.wait_running_timeout_seconds == 120.0
    assert loaded.probes.wait_running_interval_seconds == 2.5

    monkeypatch.setenv("AGENTOS_PROBE_STARTUP_INITIAL_DELAY_SECONDS", "7")
    monkeypatch.setenv("AGENTOS_WAIT_RUNNING_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("AGENTOS_WAIT_RUNNING_INTERVAL_SECONDS", "0.5")
    env_loaded = load_router_config(
        {
            "gateway": {
                "agent_client": base_agent_client,
                "agentos": {
                    "wait_running_timeout_seconds": 90,
                    "wait_running_interval_seconds": 2.5,
                    "probes": {"startup": {"initial_delay_seconds": 5}},
                },
            }
        }
    )
    assert env_loaded.probes.startup_initial_delay_seconds == 7
    assert env_loaded.probes.wait_running_timeout_seconds == 45.0
    assert env_loaded.probes.wait_running_interval_seconds == 0.5

    monkeypatch.delenv("AGENTOS_WAIT_RUNNING_INTERVAL_SECONDS", raising=False)
    monkeypatch.delenv("AGENTOS_WAIT_RUNNING_TIMEOUT_SECONDS", raising=False)

    with pytest.raises(ValueError, match="failure_threshold"):
        load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {
                        "probes": {"startup": {"failure_threshold": 0}},
                    },
                }
            }
        )

    with pytest.raises(ValueError, match="wait_running_interval_seconds"):
        load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {"wait_running_interval_seconds": 0},
                }
            }
        )


def test_load_router_config_clamps_wait_running_below_probe_budget(
    monkeypatch,
) -> None:
    """GET wait shorter than startup probe budget is warned and raised."""
    base_agent_client = {
        "type": "agentos_router",
        "frontend_endpoint": "http://adx.test",
    }
    for name in (
        "AGENTOS_WAIT_RUNNING_TIMEOUT_SECONDS",
        "AGENTOS_WAIT_RUNNING_INTERVAL_SECONDS",
        "AGENTOS_PROBE_STARTUP_INITIAL_DELAY_SECONDS",
        "AGENTOS_PROBE_STARTUP_PERIOD_SECONDS",
        "AGENTOS_PROBE_STARTUP_TIMEOUT_SECONDS",
        "AGENTOS_PROBE_STARTUP_FAILURE_THRESHOLD",
        "AGENTOS_PROBE_LIVENESS_TIMEOUT_SECONDS",
        "AGENTOS_PROBE_LIVENESS_FAILURE_THRESHOLD",
    ):
        monkeypatch.delenv(name, raising=False)

    third_budget = DEFAULT_THIRD_AGENT_PROBE_SETTINGS.startup_budget_seconds()
    assert third_budget == 26.0
    log_path = "agent_gateway.extensions.agentos.agentos_router.config.log_agentos"

    with patch(log_path) as logged:
        too_small = load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {"wait_running_timeout_seconds": 10},
                }
            }
        )
    assert too_small.probes.wait_running_timeout_seconds == third_budget
    assert logged.call_count == 1
    assert logged.call_args.args[2] == "config.wait_running.clamp"

    with patch(log_path) as logged:
        builtin_heavier = load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {
                        "wait_running_timeout_seconds": 20,
                        "probes": {
                            "startup": {
                                "initial_delay_seconds": 3,
                                "period_seconds": 3,
                                "failure_threshold": 12,
                            }
                        },
                    },
                }
            }
        )
    # builtin 3+3*12=39 > 3rdagent 26
    assert builtin_heavier.probes.wait_running_timeout_seconds == 39.0
    assert logged.call_count == 1

    with patch(log_path) as logged:
        customized_light = load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {
                        "wait_running_timeout_seconds": 10,
                        "probes": {
                            "startup": {"failure_threshold": 4},
                        },
                    },
                }
            }
        )
    # yaml 已改 TCP 时序：3rdagent 共用配置，预算 3+3*4=15，不再抬到 26
    assert customized_light.probes.wait_running_timeout_seconds == 15.0
    assert logged.call_count == 1

    with patch(log_path) as logged:
        ample = load_router_config(
            {
                "gateway": {
                    "agent_client": base_agent_client,
                    "agentos": {"wait_running_timeout_seconds": 45},
                }
            }
        )
    assert ample.probes.wait_running_timeout_seconds == 45.0
    logged.assert_not_called()


@pytest.mark.asyncio
async def test_create_uses_configured_workspace_root(tmp_path) -> None:
    backend = FakeAdxControlClient()
    ws_user = tmp_path / "ws" / "u1"
    ws_user.mkdir(parents=True)
    ws_user.chmod(0o777)
    client = _router_client(
        backend,
        FakeRegistryClient(),
        AgentManager(),
        ssh_channel_endpoint=_ssh_channel(),
        workspace_root=str(tmp_path / "ws"),
    )
    try:
        response = await client.thirdagent_switch(
            user_id="u1",
            agent_type="opencode",
            session_id="sess-1",
        )
        assert response["ok"] is True
        assert backend.create_payloads[0]["workspace"] == str(ws_user)
        assert USER_DIRECTORY_ENV_KEY not in backend.create_payloads[0]["env_vars"]
    finally:
        await client.shutdown()


@pytest.mark.parametrize("selector", ["agentos_router", "adx_router"])
@pytest.mark.asyncio
async def test_agentos_extension_registers_when_selected(
    monkeypatch, tmp_path, selector,
) -> None:
    import yaml
    from agent_gateway.common import config as gateway_config
    from agent_gateway.agent_client_mode import _validate_agent_client_registration
    from agent_gateway.extensions.loader import ExtensionLoader
    from agent_gateway.extensions.manager import _enabled_extension_filter
    from agent_gateway.extensions.agentos import extension as agentos_extension

    config = {
        "gateway": {
            "agent_client": {
                "type": selector,
                "frontend_endpoint": "http://adx.test",
            },
        }
    }
    monkeypatch.setenv("ROUTER_ONLY_TEST_TOKEN", "test-token")
    config["gateway"]["adx"] = {"ingress_url": "https://adx.example", "tenant": "test", "token_env": "ROUTER_ONLY_TEST_TOKEN"}
    config["extensions"] = {"enabled": ["ADX Router" if selector == "adx_router" else "AgentOS Router"]}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setattr(gateway_config, "get_config_file", lambda: path)

    class Registry:
        registered = None
        third_agent = None

        def register_agent_server_client(self, extension) -> None:
            self.registered = extension

        def register_third_agent(self, extension) -> None:
            self.third_agent = extension

    registry = Registry()
    registered = await ExtensionLoader(registry).load_extension(Path(agentos_extension.__file__).parent)

    assert len(registered) == 1
    assert isinstance(registered[0], AgentOSRouter)
    effective = gateway_config.get_config()
    assert registered[0].metadata.name in _enabled_extension_filter(effective)
    _validate_agent_client_registration(effective, registered[0])
    assert registry.registered is registered[0]
    assert registry.third_agent is registered[0]
    assert registry.third_agent.get_third_agent() is registered[0].get_third_agent()
    await registered[0].shutdown()


# ---------- network-failure cleanup (sandbox + registry instance) ----------


class NeverReadyWsClient(FakeAgentWsClient):
    """connect 永远抛 502：模拟 WS 连接重试耗尽（instance 不可达）."""

    async def connect(self, uri: str) -> None:
        raise _Http502("server rejected WebSocket connection: HTTP 502")


class SendFailsWsClient(FakeAgentWsClient):
    """connect 成功但 send 抛网络层错误：模拟请求阶段连接断开/超时."""

    send_error: BaseException | None = None

    async def send_request(
        self, envelope: E2AEnvelope, *, timeout: float | None = None
    ) -> AgentResponse:
        assert self.send_error is not None
        raise self.send_error

    def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        async def _gen():
            assert self.send_error is not None
            raise self.send_error
            yield  # pragma: no cover - unreachable, makes this a generator

        return _gen()


def test_is_agent_network_error_classifies_transport_failures() -> None:
    # 请求阶段被 WebSocketConnection 包装的网络错误
    assert _is_agent_network_error(
        RuntimeError("AgentServer WebSocket connection closed")
    )
    assert _is_agent_network_error(
        RuntimeError("AgentServer 非流式请求超时 (request_id=r1, timeout=300s)")
    )
    # 连接阶段重试耗尽后的原始网络异常
    assert _is_agent_network_error(_Http502("HTTP 502"))
    assert _is_agent_network_error(ConnectionRefusedError())
    assert _is_agent_network_error(asyncio.TimeoutError())
    # 业务层错误不触发清理
    assert not _is_agent_network_error(
        RuntimeError("duplicate in-flight request_id='r1'; refusing to register queue")
    )
    assert not _is_agent_network_error(ValueError("bad port"))


@pytest.mark.asyncio
async def test_send_request_cleans_up_when_ws_connect_exhausted(monkeypatch) -> None:
    """连接重试耗尽（instance 不可达）→ 删沙箱 + 注销注册中心 + 错误响应."""
    import agent_gateway.extensions.agentos.agentos_router.router_client as router_mod

    monkeypatch.setattr(router_mod, "_WS_CONNECT_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(router_mod, "_WS_CONNECT_READY_TIMEOUT_SECONDS", 0.05)

    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        registry,
        agent_manager,
        ws_client_factory=lambda: NeverReadyWsClient(backend),
    )
    try:
        response = await client.send_request(_envelope())
        await asyncio.sleep(0.05)

        assert not response.ok
        assert "agent server unreachable" in str(response.payload.get("error"))
        assert backend.delete_calls == ["sbx-1"]
        assert len(registry.unregistered) == 1
        assert registry.unregistered[0]["agent_type"] == "jiuwenswarm"
        agents = await agent_manager.list_user_agents("u1")
        assert agents == []
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_send_request_cleans_up_on_network_error_during_send() -> None:
    """请求阶段连接断开（connection closed）→ 强制清理沙箱与注册条目."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    shared: dict[str, SendFailsWsClient] = {}

    def _factory() -> SendFailsWsClient:
        ws_client = SendFailsWsClient(backend)
        ws_client.send_error = RuntimeError("AgentServer WebSocket connection closed")
        shared["client"] = ws_client
        return ws_client

    client = _router_client(
        backend, registry, agent_manager, ws_client_factory=_factory
    )
    try:
        response = await client.send_request(_envelope())
        await asyncio.sleep(0.05)

        assert not response.ok
        assert "agent server request failed" in str(response.payload.get("error"))
        # 强制清理：沙箱删除 + 注册中心注销 + 内存 runtime 移除
        assert backend.delete_calls == ["sbx-1"]
        assert len(registry.unregistered) == 1
        agents = await agent_manager.list_user_agents("u1")
        assert agents == []
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_send_request_stream_cleans_up_on_unary_timeout() -> None:
    """流式请求遇网络层超时 → 清理 + 产出错误 chunk（不裸抛）."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()

    def _factory() -> SendFailsWsClient:
        ws_client = SendFailsWsClient(backend)
        ws_client.send_error = RuntimeError(
            "AgentServer 非流式请求超时 (request_id=req-1, timeout=300s)"
        )
        return ws_client

    client = _router_client(
        backend, registry, agent_manager, ws_client_factory=_factory
    )
    try:
        chunks = [chunk async for chunk in client.send_request_stream(_envelope())]
        await asyncio.sleep(0.05)

        assert len(chunks) == 1
        assert chunks[0].is_complete
        assert "agent server request failed" in str(chunks[0].payload.get("error"))
        assert backend.delete_calls == ["sbx-1"]
        assert len(registry.unregistered) == 1
        agents = await agent_manager.list_user_agents("u1")
        assert agents == []
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_send_request_non_network_error_not_cleaned_up() -> None:
    """业务层错误（非网络）原样抛出，不触发清理."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()

    def _factory() -> SendFailsWsClient:
        ws_client = SendFailsWsClient(backend)
        ws_client.send_error = RuntimeError(
            "duplicate in-flight request_id='req-1'; refusing to register queue"
        )
        return ws_client

    client = _router_client(
        backend, registry, agent_manager, ws_client_factory=_factory
    )
    try:
        with pytest.raises(RuntimeError, match="duplicate in-flight"):
            await client.send_request(_envelope())
        await asyncio.sleep(0.05)

        assert backend.delete_calls == []
        assert registry.unregistered == []
        agents = await agent_manager.list_user_agents("u1")
        assert len(agents) == 1
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_register_agent_skips_when_runtime_already_cleaned() -> None:
    """清理先于后台注册执行时，迟到的注册不得把僵尸条目写回注册中心."""
    backend = FakeAdxControlClient()
    registry = FakeRegistryClient()
    agent_manager = AgentManager()
    client = _router_client(backend, registry, agent_manager)
    try:
        response = await client.send_request(_envelope())
        await asyncio.sleep(0.05)
        assert response.ok
        assert len(registry.registered) == 1

        # 模拟网络失败清理（delete_agent 强制路径 pop 掉 runtime）
        await client.delete_agent("u1", "jiuwenswarm")
        assert registry.unregistered

        # 迟到的后台注册任务：runtime 已不存在 → 跳过
        late_info = registry.registered[0].copy()
        await client._register_agent(late_info)
        assert len(registry.registered) == 1  # 无新增
    finally:
        await client.shutdown()


# --------------------------------------------------------------------------
# apply_remote_overrides (data-plane config sync)
# --------------------------------------------------------------------------

def test_apply_remote_overrides_updates_idle_timeout() -> None:
    client = _router_client(FakeAdxControlClient(), sandbox_idle_timeout_seconds=600.0)

    client.apply_remote_overrides(
        {"agent_sandbox": {"idle_timeout": 120}}
    )

    assert client._sandbox_idle_timeout_seconds == 120.0


def test_apply_remote_overrides_updates_agent_sandbox_resources() -> None:
    client = _router_client(
        FakeAdxControlClient(),
        agent_sandbox_cpu=2000,
        agent_sandbox_memory=4096,
    )

    client.apply_remote_overrides(
        {"agent_sandbox": {"cpu": 4000, "memory": 8192}}
    )

    assert client._agent_sandbox_cpu == 4000
    assert client._agent_sandbox_memory == 8192


def test_apply_remote_overrides_logs_tool_sandbox_only_on_change() -> None:
    client = _router_client(FakeAdxControlClient())
    log_path = "agent_gateway.extensions.agentos.agentos_router.router_client.log_agentos"
    overrides = {"tool_sandbox": {"idle_timeout": 45, "cpu": 4000, "memory": 8192}}

    with patch(log_path) as logged:
        client.apply_remote_overrides(overrides)
    keys = [call.args[2] for call in logged.call_args_list]
    assert "config.tool_sandbox.idle_timeout.update" in keys
    assert "config.tool_sandbox.cpu.update" in keys
    assert "config.tool_sandbox.memory.update" in keys

    # Same values on a later push must not log again (no-change guard).
    with patch(log_path) as logged:
        client.apply_remote_overrides(overrides)
    assert logged.call_count == 0


def test_apply_remote_overrides_ignores_unrelated_sections() -> None:
    client = _router_client(
        FakeAdxControlClient(),
        sandbox_idle_timeout_seconds=600.0,
        agent_sandbox_cpu=2000,
        agent_sandbox_memory=4096,
    )

    client.apply_remote_overrides(
        {"tool_sandbox": {"cpu": 3000, "memory": 5000, "idle_timeout": 120}}
    )

    assert client._sandbox_idle_timeout_seconds == 600.0
    assert client._agent_sandbox_cpu == 2000
    assert client._agent_sandbox_memory == 4096
    assert client._tool_sandbox_cpu == 3000
    assert client._tool_sandbox_memory == 5000
    assert client._tool_sandbox_idle_timeout_seconds == 120


def test_apply_remote_overrides_tolerates_missing_path() -> None:
    client = _router_client(
        FakeAdxControlClient(),
        sandbox_idle_timeout_seconds=600.0,
        agent_sandbox_cpu=2000,
        agent_sandbox_memory=4096,
    )

    client.apply_remote_overrides({})
    client.apply_remote_overrides({})

    assert client._sandbox_idle_timeout_seconds == 600.0
    assert client._agent_sandbox_cpu == 2000
    assert client._agent_sandbox_memory == 4096


def test_apply_remote_overrides_env_does_not_win_over_remote(monkeypatch) -> None:
    # Management plane outranks env at runtime: env only seeds the startup value.
    monkeypatch.setenv("SANDBOX_IDLE_TIMEOUT_SECONDS", "45")
    monkeypatch.setenv("AGENTOS_BUILTIN_AGENT_CPU", "1111")
    monkeypatch.setenv("AGENTOS_BUILTIN_AGENT_MEMORY", "2222")
    client = _router_client(
        FakeAdxControlClient(),
        sandbox_idle_timeout_seconds=600.0,
        agent_sandbox_cpu=1111,
        agent_sandbox_memory=2222,
    )

    client.apply_remote_overrides(
        {
            "agent_sandbox": {"idle_timeout": 120, "cpu": 4000, "memory": 8192},
        }
    )

    assert client._sandbox_idle_timeout_seconds == 120.0
    assert client._agent_sandbox_cpu == 4000
    assert client._agent_sandbox_memory == 8192


def test_apply_remote_overrides_absent_field_does_not_roll_back() -> None:
    # Deleting the field from the remote doc must not reset to the default:
    # the last pushed value stays (last-known-good), it is not treated as a
    # signal to fall back to env/yaml.
    client = _router_client(
        FakeAdxControlClient(),
        sandbox_idle_timeout_seconds=600.0,
        agent_sandbox_cpu=2000,
        agent_sandbox_memory=4096,
    )
    client.apply_remote_overrides(
        {
            "agent_sandbox": {"idle_timeout": 120, "cpu": 4000, "memory": 8192}
        }
    )
    assert client._sandbox_idle_timeout_seconds == 120.0
    assert client._agent_sandbox_cpu == 4000
    assert client._agent_sandbox_memory == 8192

    client.apply_remote_overrides({"agent_sandbox": {}})

    assert client._sandbox_idle_timeout_seconds == 120.0
    assert client._agent_sandbox_cpu == 4000
    assert client._agent_sandbox_memory == 8192


@pytest.mark.asyncio
async def test_apply_remote_overrides_disables_idle_reclaim_but_keeps_reaper() -> None:
    client = _router_client(FakeAdxControlClient(), sandbox_idle_timeout_seconds=600.0)
    client._closed = False
    client._ensure_idle_reaper_task()
    task = client._idle_reaper_task
    assert task is not None

    client.apply_remote_overrides(
        {"agent_sandbox": {"idle_timeout": 0}}
    )

    assert client._sandbox_idle_timeout_seconds == 0.0
    assert not client._idle_reaper_enabled()
    assert client._idle_reaper_task is task
    await client._stop_idle_reaper_task()


@pytest.mark.asyncio
async def test_apply_remote_overrides_starts_reaper_when_enabled() -> None:
    client = _router_client(FakeAdxControlClient(), sandbox_idle_timeout_seconds=0)
    client._closed = False
    assert client._idle_reaper_task is None

    client.apply_remote_overrides(
        {"agent_sandbox": {"idle_timeout": 300}}
    )

    assert client._sandbox_idle_timeout_seconds == 300.0
    assert client._idle_reaper_task is not None
    await client._stop_idle_reaper_task()


@pytest.mark.asyncio
async def test_apply_remote_overrides_keeps_reaper_running_on_value_change() -> None:
    client = _router_client(FakeAdxControlClient(), sandbox_idle_timeout_seconds=600.0)
    client._closed = False
    client._ensure_idle_reaper_task()
    existing = client._idle_reaper_task

    client.apply_remote_overrides(
        {"agent_sandbox": {"idle_timeout": 120}}
    )

    assert client._sandbox_idle_timeout_seconds == 120.0
    assert client._idle_reaper_task is existing  # same task, not restarted
    await client._stop_idle_reaper_task()


@pytest.mark.asyncio
async def test_openclaw_create_does_not_default_web_port() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend, FakeRegistryClient(), agent_manager, ssh_channel_endpoint=_ssh_channel()
    )
    try:
        response = await client.thirdagent_switch(
            user_id="u1",
            agent_type="openclaw",
        )
        assert response["ok"] is True
        ports = backend.create_payloads[0]["runtime_spec"]["rootfs"]["ports"]
        assert "tcp:22" in ports
        runtime = await agent_manager.get_agent("u1", "openclaw")
        assert runtime is not None
        assert "web_port" not in runtime.info.metadata
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_http_web_access_mode_records_web_port() -> None:
    class RegistryWithHttpWeb(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["access_mode"] = [
                {"name": "tui", "port": "2222", "cmd": "claude"},
                {"name": "web", "port": "18789", "protocol": "http", "cmd": "serve"},
            ]
            return info

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        RegistryWithHttpWeb(),
        agent_manager,
        ssh_channel_endpoint=_ssh_channel(),
    )
    try:
        response = await client.thirdagent_switch(
            user_id="u1",
            agent_type="claude-code",
        )
        assert response["ok"] is True
        ports = backend.create_payloads[0]["runtime_spec"]["rootfs"]["ports"]
        assert "tcp:22" in ports
        assert "tcp:18789" not in ports
        assert backend.create_payloads[0]["runtime_spec"]["cmds"] == [["serve"]]
        runtime = await agent_manager.get_agent("u1", "claude-code")
        assert runtime is not None
        assert runtime.info.metadata.get("web_port") == 18789
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_http_and_ws() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    info = AgentInfo(
        user_id="u1",
        agent_type="openclaw",
        status=AgentStatus.READY,
        sandbox_id="sbx-web",
        metadata={"web_port": 18789},
    )
    agent_manager._runtimes[key] = AgentRuntime(info=info, key=key)
    try:
        http_url = await client.resolve_web_endpoint("u1", "openclaw", "http")
        ws_url = await client.resolve_web_endpoint("u1", "openclaw", "ws")
        assert http_url == (
            "http://adx.test:8888/agent/http"
            "?target=urn%3Aadx%3Ainstance%3Asbx-web&port=18789"
        )
        assert ws_url == (
            "ws://adx.test:8888/agent/ws"
            "?target=urn%3Aadx%3Ainstance%3Asbx-web&port=18789"
        )
        assert "/agent/http" not in ws_url
        stored = agent_manager._runtimes[key]
        assert stored.task_count == 0
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_unknown_protocol_and_wss_scheme() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    agent_manager._runtimes[key] = AgentRuntime(
        info=AgentInfo(
            user_id="u1",
            agent_type="openclaw",
            status=AgentStatus.READY,
            sandbox_id="sbx-web",
            metadata={"web_port": 18789},
        ),
        key=key,
    )
    try:
        assert await client.resolve_web_endpoint("u1", "openclaw", "tcp") is None
        # https ingress → wss, using the ADX WebSocket tunnel
        backend.frontend_endpoint = "https://adx.test:8888"
        wss_url = await client.resolve_web_endpoint("u1", "openclaw", "ws")
        assert wss_url == (
            "wss://adx.test:8888/agent/ws"
            "?target=urn%3Aadx%3Ainstance%3Asbx-web&port=18789"
        )
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_acquire_holds_idle_reaper() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(
        backend,
        FakeRegistryClient(),
        agent_manager,
        sandbox_idle_timeout_seconds=0.01,
    )
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    info = AgentInfo(
        user_id="u1",
        agent_type="openclaw",
        status=AgentStatus.READY,
        sandbox_id="sbx-web",
        metadata={"web_port": 18789},
    )
    runtime = AgentRuntime(info=info, key=key)
    runtime.last_active_at = 0.0
    agent_manager._runtimes[key] = runtime
    try:
        url = await client.resolve_web_endpoint(
            "u1", "openclaw", "http", acquire=True
        )
        assert url is not None
        assert agent_manager._runtimes[key].task_count == 1
        await asyncio.sleep(0.05)
        assert await client._reap_idle_once() == 0
        assert "sbx-web" not in backend.delete_calls
        await client.release_web_endpoint("u1", "openclaw")
        assert agent_manager._runtimes[key].task_count == 0
        agent_manager._runtimes[key].last_active_at = 0.0
        await asyncio.sleep(0.05)
        assert await client._reap_idle_once() == 1
        assert backend.delete_calls == ["sbx-web"]
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_acquire_without_port_does_not_hold() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    info = AgentInfo(
        user_id="u1",
        agent_type="openclaw",
        status=AgentStatus.READY,
        sandbox_id="sbx-web",
        metadata={},
    )
    agent_manager._runtimes[key] = AgentRuntime(info=info, key=key)
    try:
        assert await client.resolve_web_endpoint(
            "u1", "openclaw", "http", acquire=True
        ) is None
        assert agent_manager._runtimes[key].task_count == 0
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_requires_web_port() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    info = AgentInfo(
        user_id="u1",
        agent_type="openclaw",
        status=AgentStatus.READY,
        sandbox_id="sbx-web",
        metadata={},
    )
    agent_manager._runtimes[key] = AgentRuntime(info=info, key=key)
    try:
        assert await client.resolve_web_endpoint("u1", "openclaw", "http") is None
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_creates_when_missing() -> None:
    class RegistryWithHttpWeb(FakeRegistryClient):
        async def get_image_info(self, image_name: str) -> ImageInfo:
            info = await super().get_image_info(image_name)
            info.metadata["access_mode"] = [
                {"name": "web", "port": "18789", "protocol": "http", "cmd": "serve"},
            ]
            return info

    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, RegistryWithHttpWeb(), agent_manager)
    try:
        url = await client.resolve_web_endpoint("u1", "claude-code", "http")
        assert backend.create_calls == 1
        assert url == (
            "http://adx.test:8888/agent/http"
            "?target=urn%3Aadx%3Ainstance%3Asbx-1&port=18789"
        )
        runtime = await agent_manager.get_agent("u1", "claude-code")
        assert runtime is not None
        assert runtime.info.metadata.get("web_port") == 18789
        again = await client.resolve_web_endpoint("u1", "claude-code", "http")
        assert again == url
        assert backend.create_calls == 1
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_creating_raises_busy() -> None:
    backend = FakeAdxControlClient()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    info = AgentInfo(
        user_id="u1",
        agent_type="openclaw",
        status=AgentStatus.CREATING,
        metadata={},
    )
    agent_manager._runtimes[key] = AgentRuntime(info=info, key=key)
    try:
        with pytest.raises(AgentCreating) as exc_info:
            await client.resolve_web_endpoint("u1", "openclaw", "http")
        assert exc_info.value.retry_after_seconds == 5
        assert backend.create_calls == 0
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_agentos_router_extension_delegates_web_endpoint() -> None:
    captured: dict[str, Any] = {}

    class _FakeClient:
        async def resolve_web_endpoint(
            self, user_id: str, agent_type: str, protocol: str, *, acquire: bool = False
        ) -> str | None:
            captured["args"] = (user_id, agent_type, protocol, acquire)
            return "http://example/http"

    ext = AgentOSRouter.__new__(AgentOSRouter)
    ext._router_client = _FakeClient()  # type: ignore[attr-defined]
    url = await ext.resolve_web_endpoint("u1", "openclaw", "http", acquire=True)
    assert url == "http://example/http"
    assert captured["args"] == ("u1", "openclaw", "http", True)


class _GatedEnvironment(FakeAdxControlClient):
    """Blocks ``wait_until_running`` until released; queues one token per entry."""

    def __init__(self) -> None:
        super().__init__()
        self.wait_entries: asyncio.Queue[str] = asyncio.Queue()
        self._gate = asyncio.Event()

    async def wait_until_running(self, instance_id: str, **_kwargs: Any) -> dict:
        self.wait_entries.put_nowait(instance_id)
        await self._gate.wait()
        return {"instance_id": instance_id, "status": "running"}

    def release(self) -> None:
        self._gate.set()


class _RegistryWithHttpWeb(FakeRegistryClient):
    """Registry image carrying an HTTP ``web`` access_mode (port 18789)."""

    async def get_image_info(self, image_name: str) -> ImageInfo:
        info = await super().get_image_info(image_name)
        info.metadata["access_mode"] = [
            {"name": "web", "port": "18789", "protocol": "http", "cmd": "serve"},
        ]
        return info


_WEB_HTTP_URL = (
    "http://adx.test:8888/agent/http"
    "?target=urn%3Aadx%3Ainstance%3Asbx-web&port=18789"
)


def _seed_ready_web_runtime(agent_manager: AgentManager) -> None:
    """Pre-seed a READY runtime whose sandbox is not running yet (web_port set)."""
    key = AgentRuntime.build_key(
        agent_manager.key_fields, user_id="u1", agent_type="openclaw"
    )
    agent_manager._runtimes[key] = AgentRuntime(
        info=AgentInfo(
            user_id="u1",
            agent_type="openclaw",
            status=AgentStatus.READY,
            sandbox_id="sbx-web",
            metadata={"web_port": 18789},
        ),
        key=key,
    )


async def _drain_tasks(tasks: list[asyncio.Task]) -> None:
    """Cancel any task still pending and await them, so none outlives the test."""
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_resolve_web_endpoint_concurrent_requests_share_readiness() -> None:
    """All requests for one sandbox wait the same readiness, not just the creator."""
    backend = _GatedEnvironment()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    _seed_ready_web_runtime(agent_manager)
    tasks: list[asyncio.Task] = []
    try:
        tasks.append(
            asyncio.create_task(client.resolve_web_endpoint("u1", "openclaw", "http"))
        )
        tasks.append(
            asyncio.create_task(client.resolve_web_endpoint("u1", "openclaw", "http"))
        )
        # Both requests must reach the readiness wait (one token each).
        await asyncio.wait_for(backend.wait_entries.get(), timeout=2)
        await asyncio.wait_for(backend.wait_entries.get(), timeout=2)
        assert not tasks[0].done()
        assert not tasks[1].done()

        backend.release()
        assert await tasks[0] == _WEB_HTTP_URL
        assert await tasks[1] == _WEB_HTTP_URL
    finally:
        backend.release()
        await _drain_tasks(tasks)
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_cancel_releases_activity_hold() -> None:
    """Cancelling the readiness wait must release the acquired activity hold."""
    backend = _GatedEnvironment()
    agent_manager = AgentManager()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)
    _seed_ready_web_runtime(agent_manager)
    tasks: list[asyncio.Task] = []
    try:
        task = asyncio.create_task(
            client.resolve_web_endpoint("u1", "openclaw", "http", acquire=True)
        )
        tasks.append(task)
        await asyncio.wait_for(backend.wait_entries.get(), timeout=2)
        assert not task.done()
        runtime = await agent_manager.get_agent("u1", "openclaw")
        assert runtime is not None and runtime.task_count == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        runtime = await agent_manager.get_agent("u1", "openclaw")
        assert runtime is not None and runtime.task_count == 0
    finally:
        backend.release()
        await _drain_tasks(tasks)
        await client.shutdown()


@pytest.mark.asyncio
async def test_resolve_web_endpoint_waits_for_running_after_create() -> None:
    """Real create path: the resolving request only returns once the sandbox runs."""
    backend = _GatedEnvironment()
    agent_manager = AgentManager()
    client = _router_client(backend, _RegistryWithHttpWeb(), agent_manager)
    tasks: list[asyncio.Task] = []
    try:
        task = asyncio.create_task(
            client.resolve_web_endpoint("u1", "claude-code", "http")
        )
        tasks.append(task)
        await asyncio.wait_for(backend.wait_entries.get(), timeout=2)
        assert backend.create_calls == 1
        assert not task.done()

        backend.release()
        assert await task == (
            "http://adx.test:8888/agent/http"
            "?target=urn%3Aadx%3Ainstance%3Asbx-1&port=18789"
        )
    finally:
        backend.release()
        await _drain_tasks(tasks)
        await client.shutdown()


def test_launch_spec_uses_version_when_framework_version_missing() -> None:
    spec = LaunchSpec.from_dict(
        {
            "framework": "dsh",
            "version": "0.2.0-rc.2-20261013T091246Z",
        }
    )
    assert spec.framework_version == "0.2.0-rc.2-20261013T091246Z"


def test_launch_spec_prefers_framework_version() -> None:
    spec = LaunchSpec.from_dict(
        {
            "framework": "dsh",
            "version": "registry-version",
            "framework_version": "card-version",
        }
    )
    assert spec.framework_version == "card-version"


async def test_delete_waits_for_creation_before_lifecycle_lock(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    entered, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def image_info(_agent_type):
        entered.set()
        await release.wait()
        return SimpleNamespace(metadata={
            'runtime_spec': {
                'runtime': 'python3.11',
                'rootfs': {'imageurl': 'test-runtime:latest'},
            },
        })

    frontend = SimpleNamespace(
        agent_namespace='default', frontend_endpoint='http://frontend.test',
        create_sandbox=AsyncMock(return_value=SandboxInfo(sandbox_id='same-id', metadata={})),
        delete_sandbox=AsyncMock(), disconnect=AsyncMock(),
        wait_until_running=AsyncMock(return_value={'status': 'running'}),
        get_agent_info=AsyncMock(return_value={'status': 'running'}),
    )
    registry = SimpleNamespace(get_image_info=image_info, unregister_agent=AsyncMock(), close=AsyncMock())
    manager = AgentManager()
    router = AgentOSRouterClient(frontend, registry, manager, workspace_root=str(tmp_path))
    monkeypatch.setattr(router, '_register_agent_traced', AsyncMock())
    wait_for_creation = manager.wait_for_creation

    async def observe_wait(*args, **kwargs):
        waiting.set()
        return await wait_for_creation(*args, **kwargs)

    monkeypatch.setattr(manager, 'wait_for_creation', observe_wait)
    creation = asyncio.create_task(manager.get_or_create_agent('u1', 'third', creator=router._create_agent))
    deletion = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        deletion = asyncio.create_task(router.delete_agent('u1', 'third'))
        await asyncio.wait_for(waiting.wait(), 5)
        assert not deletion.done()
        release.set()
        await asyncio.wait_for(creation, 5)
        assert await asyncio.wait_for(deletion, 5)
        frontend.delete_sandbox.assert_awaited_once_with('same-id')
        assert await manager.get_agent('u1', 'third') is None
    finally:
        release.set()
        for task in (creation, deletion):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (creation, deletion) if task), return_exceptions=True)
        await router.shutdown()


@pytest.mark.parametrize(('error', 'status'), [
    (AgentRebuildPending('pending'), 503),
    (AgentPreCreateError('missing workspace'), 503),
])
async def test_web_rebuild_pending_and_precreate_failure_are_retryable(error, status):
    frontend = SimpleNamespace(agent_namespace='default', frontend_endpoint='http://frontend.test', disconnect=AsyncMock())
    registry = SimpleNamespace(close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, AgentManager())
    router._create_agent = AsyncMock(side_effect=error)
    channel = SimpleNamespace(web_resolver=router.resolve_web_endpoint)
    try:
        response = await _proxy_http(None, channel, None, agent_type='third', user_id='u1', session_token=None, tail='')
        assert response.status_code == status
        assert response.headers['retry-after'] == '5'
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_web_missing_endpoint_is_still_404():
    frontend = SimpleNamespace(agent_namespace='default', frontend_endpoint='http://frontend.test', disconnect=AsyncMock())
    registry = SimpleNamespace(close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, AgentManager())
    router._create_agent = AsyncMock(return_value=None)
    channel = SimpleNamespace(web_resolver=router.resolve_web_endpoint)
    try:
        response = await _proxy_http(None, channel, None, agent_type='third', user_id='u1', session_token=None, tail='')
        assert response.status_code == 404
        assert 'no http endpoint' in response.body.decode()
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_web_creation_failure_keeps_structured_failure():
    frontend = SimpleNamespace(agent_namespace='default', frontend_endpoint='http://frontend.test', disconnect=AsyncMock())
    registry = SimpleNamespace(close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, AgentManager())
    router._create_agent = AsyncMock(
        side_effect=AgentCreateFailed(
            "failed",
            failure=AgentFailure(
                code="PLATFORM_REJECTED",
                message="quota exceeded",
                retryable=False,
            ),
        )
    )
    channel = SimpleNamespace(web_resolver=router.resolve_web_endpoint)
    try:
        response = await _proxy_http(None, channel, None, agent_type='third', user_id='u1', session_token=None, tail='')
        assert response.status_code == 502
        body = response.body.decode()
        assert "agent creation failed [PLATFORM_REJECTED]" in body
        assert "quota exceeded" in body
    finally:
        await router.shutdown()


async def test_delete_does_not_remove_replacement_after_creation_settles(monkeypatch):
    entered, release, waiting, settled, resume = (asyncio.Event() for _ in range(5))
    manager = AgentManager()
    frontend = SimpleNamespace(agent_namespace='default', frontend_endpoint='http://frontend.test', disconnect=AsyncMock())
    router = AgentOSRouterClient(frontend, SimpleNamespace(close=AsyncMock()), manager)

    async def first_creator(_info):
        entered.set()
        await release.wait()
        raise AgentPreCreateError('retry')

    async def replacement_creator(info):
        info.sandbox_id = 'replacement'
        return info

    wait_for_creation = manager.wait_for_creation

    async def pause_after_settled(*args, **kwargs):
        waiting.set()
        result = await wait_for_creation(*args, **kwargs)
        settled.set()
        await resume.wait()
        return result

    monkeypatch.setattr(manager, 'wait_for_creation', pause_after_settled)
    first = asyncio.create_task(manager.get_or_create_agent('u1', 'third', creator=first_creator))
    deletion = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        deletion = asyncio.create_task(router.delete_agent('u1', 'third'))
        await asyncio.wait_for(waiting.wait(), 5)
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        await asyncio.wait_for(settled.wait(), 5)
        replacement = await manager.get_or_create_agent('u1', 'third', creator=replacement_creator)
        resume.set()
        assert not await asyncio.wait_for(deletion, 5)
        assert (await manager.get_agent('u1', 'third')).info.agent_id == replacement.info.agent_id
    finally:
        release.set()
        resume.set()
        for task in (first, deletion):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (first, deletion) if task), return_exceptions=True)
        await router.shutdown()


async def test_delete_returns_when_create_wait_times_out():
    entered, release = asyncio.Event(), asyncio.Event()
    manager = AgentManager(creating_timeout_seconds=0.1)
    frontend = SimpleNamespace(
        agent_namespace='default', frontend_endpoint='http://frontend.test',
        delete_sandbox=AsyncMock(), disconnect=AsyncMock(),
    )
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, manager)

    async def creator(info):
        entered.set()
        await release.wait()
        info.sandbox_id = 'slow-instance'
        return info

    creation = asyncio.create_task(manager.get_or_create_agent('u1', 'third', creator=creator))
    deletion = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        deletion = asyncio.create_task(router.delete_agent('u1', 'third'))
        assert await asyncio.wait_for(deletion, 1) is False
        assert not creation.done()
        release.set()
        await asyncio.wait_for(creation, 5)
        frontend.delete_sandbox.assert_not_awaited()
    finally:
        release.set()
        await asyncio.gather(*(task for task in (creation, deletion) if task), return_exceptions=True)
        await router.shutdown()


async def test_delete_then_rebuild_uses_distinct_physical_ids(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    old_get_entered, release_old_get = asyncio.Event(), asyncio.Event()
    posts, live, deletes = [], set(), []

    class Frontend:
        agent_namespace = 'default'
        frontend_endpoint = 'http://frontend.test'

        async def create_sandbox(self, **kwargs):
            posts.append(kwargs)
            instance_id = deterministic_agent_instance_id(self.agent_namespace, kwargs['name'])
            live.add(instance_id)
            return SandboxInfo(sandbox_id=instance_id, metadata={})

        async def delete_sandbox(self, instance_id):
            deletes.append(instance_id)
            live.discard(instance_id)

        async def get_agent_info(self, instance_id):
            old_get_entered.set()
            await release_old_get.wait()
            if instance_id not in live:
                raise AgentNotFoundError('gone')
            return {'status': 'running'}

        async def wait_until_running(self, instance_id, *, expected_generation=None, **kwargs):
            assert instance_id in live
            assert expected_generation == posts[-1]['env_vars'][AGENT_GENERATION_ENV]
            return {'status': 'running'}

        async def disconnect(self):
            pass

    frontend = Frontend()
    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, manager, workspace_root=str(tmp_path))
    monkeypatch.setattr(router, '_register_agent_traced', AsyncMock())
    task = None
    try:
        previous = await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        assert await router.delete_agent('u1', 'jiuwenswarm')
        task = asyncio.create_task(manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent))
        await asyncio.wait_for(old_get_entered.wait(), 5)
        assert len(posts) == 1
        release_old_get.set()
        replacement = await asyncio.wait_for(task, 5)
        assert len(posts) == 2
        assert posts[0]['name'] != posts[1]['name']
        assert previous.info.sandbox_id != replacement.info.sandbox_id
        assert posts[0]['env_vars'][AGENT_GENERATION_ENV] != posts[1]['env_vars'][AGENT_GENERATION_ENV]
        # A late completion of the old DELETE cannot remove the replacement.
        await frontend.delete_sandbox(previous.info.sandbox_id)
        assert replacement.info.sandbox_id in live
        await router._run_network_failure_delete(previous)
        assert deletes == [previous.info.sandbox_id, previous.info.sandbox_id]
        assert (await manager.get_agent('u1', 'jiuwenswarm')).info.agent_id == replacement.info.agent_id
    finally:
        release_old_get.set()
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await router.shutdown()


async def test_replacement_reusing_retired_id_is_never_published(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    frontend = SimpleNamespace(
        agent_namespace='default', frontend_endpoint='http://frontend.test',
        create_sandbox=AsyncMock(return_value=SandboxInfo('reused-id')),
        delete_sandbox=AsyncMock(),
        get_agent_info=AsyncMock(side_effect=AgentNotFoundError('gone')),
        wait_until_running=AsyncMock(return_value={'status': 'running'}),
        disconnect=AsyncMock(),
    )
    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, manager, workspace_root=str(tmp_path))
    register = AsyncMock()
    monkeypatch.setattr(router, '_register_agent_traced', register)
    try:
        await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        assert await router.delete_agent('u1', 'jiuwenswarm')
        for _ in range(2):
            with pytest.raises(AgentRebuildPending, match='reused the retired sandbox ID'):
                await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        assert frontend.create_sandbox.await_count == 2
        frontend.wait_until_running.assert_not_awaited()
        register.assert_awaited_once()
    finally:
        await router.shutdown()


async def test_mismatched_replacement_generation_stays_pending(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    frontend = SimpleNamespace(
        agent_namespace='default', frontend_endpoint='http://frontend.test',
        create_sandbox=AsyncMock(side_effect=lambda **kwargs: SandboxInfo(
            deterministic_agent_instance_id('default', kwargs['name'])
        )),
        delete_sandbox=AsyncMock(),
        get_agent_info=AsyncMock(side_effect=AgentNotFoundError('gone')),
        wait_until_running=AsyncMock(side_effect=AgentGenerationMismatchError('wrong generation')),
        disconnect=AsyncMock(),
    )
    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, manager, workspace_root=str(tmp_path))
    register = AsyncMock()
    monkeypatch.setattr(router, '_register_agent_traced', register)
    try:
        old = await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        assert await router.delete_agent('u1', 'jiuwenswarm')
        for _ in range(2):
            with pytest.raises(AgentRebuildPending):
                await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        assert frontend.create_sandbox.await_count == 2
        frontend.delete_sandbox.assert_awaited_once_with(old.info.sandbox_id)
        register.assert_awaited_once()
    finally:
        await router.shutdown()


@pytest.mark.parametrize("recovered", [False, True])
async def test_ambiguous_create_timeout_replays_only_the_same_name(tmp_path, recovered, monkeypatch):
    (tmp_path / 'u1').mkdir()
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        lambda _: 0.001,
    )
    posts = []

    class Frontend:
        agent_namespace = 'default'
        frontend_endpoint = 'http://frontend.test'

        async def create_sandbox(self, **kwargs):
            posts.append(kwargs)
            if len(posts) == 1 or not recovered:
                raise AgentTimeoutError('response lost')
            return SandboxInfo(deterministic_agent_instance_id('default', kwargs['name']))

        async def wait_until_running(
            self, candidate, *, expected_generation, deadline, confirmed_runtime_id=None, trace_id=None,
        ):
            assert candidate == deterministic_agent_instance_id('default', posts[0]['name'])
            assert expected_generation == posts[0]['env_vars'][AGENT_GENERATION_ENV]
            assert trace_id == posts[0]["trace_id"]
            return {'status': 'running'}

        async def disconnect(self):
            pass

    manager = AgentManager()
    registry = SimpleNamespace(close=AsyncMock())
    router = AgentOSRouterClient(Frontend(), registry, manager, workspace_root=str(tmp_path))
    router._register_agent_traced = AsyncMock()
    try:
        if recovered:
            result = await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
            assert result.info.sandbox_id == deterministic_agent_instance_id('default', posts[0]['name'])
        else:
            with pytest.raises(AgentCreateFailed, match="stayed uncertain"):
                await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)
        # Automatic resumes never mint a generation that could orphan the first POST.
        assert len(posts) == (2 if recovered else _MAX_UNCERTAIN_CREATE_ATTEMPTS)
        assert all(post == posts[0] for post in posts)
    finally:
        await router.shutdown()


async def test_delete_joins_inflight_creation_before_reclaim(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    entered, release = asyncio.Event(), asyncio.Event()
    deletes = []

    class Frontend:
        agent_namespace = 'default'
        frontend_endpoint = 'http://frontend.test'

        async def create_sandbox(self, **kwargs):
            entered.set()
            await release.wait()
            return SandboxInfo(sandbox_id='same-id', metadata={})

        async def delete_sandbox(self, instance_id):
            deletes.append(instance_id)

        async def disconnect(self):
            pass

    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(Frontend(), registry, manager, workspace_root=str(tmp_path))
    monkeypatch.setattr(router, '_register_agent_traced', AsyncMock())
    creation = asyncio.create_task(manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent))
    deletion = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        deletion = asyncio.create_task(router.delete_agent('u1', 'jiuwenswarm'))
        await asyncio.sleep(0)
        assert not deletion.done()
        release.set()
        await asyncio.wait_for(creation, 5)
        assert await asyncio.wait_for(deletion, 5)
        assert deletes == ['same-id']
        assert await manager.get_agent('u1', 'jiuwenswarm') is None
    finally:
        release.set()
        for task in (creation, deletion):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (creation, deletion) if t), return_exceptions=True)
        await router.shutdown()


@pytest.mark.parametrize("all_absent", [False, True])
async def test_pending_candidate_recovery(monkeypatch, tmp_path, all_absent):
    (tmp_path / 'u1').mkdir()
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        lambda _: 0.001,
    )
    posts, expected = [], []

    class Frontend:
        agent_namespace = 'default'
        frontend_endpoint = 'http://frontend.test'

        async def create_sandbox(self, **kwargs):
            posts.append(kwargs)
            return SandboxInfo(sandbox_id=deterministic_agent_instance_id('default', kwargs['name']), metadata={})

        async def get_agent_info(self, _):
            raise AgentNotFoundError('gone')

        async def wait_until_running(self, _, *, expected_generation=None, **kwargs):
            expected.append(expected_generation)
            if len(expected) == 1:
                if all_absent:
                    raise AgentNotVisibleError('only observed explicit absence')
                raise AgentTimeoutError('still starting')
            return {'status': 'running', 'env_vars': {AGENT_GENERATION_ENV: expected_generation}}

        async def delete_sandbox(self, _):
            pass

        async def disconnect(self):
            pass

    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(Frontend(), registry, manager, workspace_root=str(tmp_path))
    monkeypatch.setattr(router, '_register_agent_traced', AsyncMock())

    async def create():
        return await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)

    try:
        await create()
        assert await router.delete_agent('u1', 'jiuwenswarm')
        recovered = await create()
        # Explicit absence replays the same create; a still-starting candidate
        # only repeats verification. Both stay within this business request.
        assert len(posts) == (3 if all_absent else 2)
        assert recovered.info.sandbox_id == deterministic_agent_instance_id('default', posts[-1]['name'])
        assert expected == [posts[-1]['env_vars'][AGENT_GENERATION_ENV]] * 2
    finally:
        await router.shutdown()


async def test_cancelled_rebuild_wait_can_be_resumed(monkeypatch, tmp_path):
    (tmp_path / 'u1').mkdir()
    waiting_for_old = asyncio.Event()
    old_gone = asyncio.Event()
    frontend = SimpleNamespace(
        agent_namespace='default',
        frontend_endpoint='http://frontend.test',
        create_sandbox=AsyncMock(side_effect=lambda **kwargs: SandboxInfo(deterministic_agent_instance_id('default', kwargs['name']))),
        delete_sandbox=AsyncMock(),
        wait_until_running=AsyncMock(return_value={'status': 'running'}),
        disconnect=AsyncMock(),
    )

    async def get_agent_info(_):
        waiting_for_old.set()
        await old_gone.wait()
        raise AgentNotFoundError('gone')

    frontend.get_agent_info = get_agent_info
    manager = AgentManager()
    registry = SimpleNamespace(unregister_agent=AsyncMock(), close=AsyncMock())
    router = AgentOSRouterClient(frontend, registry, manager, workspace_root=str(tmp_path))
    monkeypatch.setattr(router, '_register_agent_traced', AsyncMock())

    async def create():
        return await manager.get_or_create_agent('u1', 'jiuwenswarm', creator=router._create_agent)

    try:
        await create()
        assert await router.delete_agent('u1', 'jiuwenswarm')
        interrupted = asyncio.create_task(create())
        await asyncio.wait_for(waiting_for_old.wait(), 5)
        interrupted.cancel()
        with pytest.raises(asyncio.CancelledError):
            await interrupted
        frontend.create_sandbox.assert_awaited_once()
        old_gone.set()
        replacement = await create()
        assert replacement.info.sandbox_id == deterministic_agent_instance_id('default', frontend.create_sandbox.await_args.kwargs['name'])
        assert frontend.create_sandbox.await_count == 2
    finally:
        await router.shutdown()


@pytest.fixture
def recovery_router(tmp_path, monkeypatch):
    (tmp_path / "user").mkdir()
    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        lambda _: 0.001,
    )

    def build():
        frontend = SimpleNamespace(
            agent_namespace="default",
            frontend_endpoint="http://frontend.test",
            create_sandbox=AsyncMock(side_effect=lambda **kwargs: SandboxInfo(
                deterministic_agent_instance_id("default", kwargs["name"])
            )),
            delete_sandbox=AsyncMock(),
            get_agent_info=AsyncMock(side_effect=AgentNotFoundError("gone")),
            wait_until_running=AsyncMock(return_value={"status": "running"}),
            disconnect=AsyncMock(),
        )
        registry = SimpleNamespace(
            enabled=True,
            list_instances=AsyncMock(return_value=[]),
            unregister_instance=AsyncMock(return_value={"deleted": True}),
            unregister_agent=AsyncMock(),
            close=AsyncMock(),
        )
        manager = AgentManager()
        router = AgentOSRouterClient(
            frontend, registry, manager, workspace_root=str(tmp_path),
            probe_settings=replace(
                DEFAULT_RUNTIME_PROBE_SETTINGS,
                wait_running_interval_seconds=0.001, wait_running_timeout_seconds=0.25,
            ),
        )
        monkeypatch.setattr(router, "_register_agent_traced", AsyncMock())
        return router, frontend, registry

    return build


async def _create_recovery_runtime(router, *, trace_id=None):
    return await router._agent_manager.get_or_create_agent(
        "user", "jiuwenswarm", creator=router._create_agent, trace_id=trace_id,
    )


@pytest.mark.parametrize("startup", [False, True])
@pytest.mark.parametrize("error_type", [AgentRequestNotSentError, AgentDeleteRejectedError])
async def test_rejected_delete_is_retried_before_replacement(recovery_router, startup, error_type):
    router, frontend, registry = recovery_router()
    router._probe_settings = replace(router._probe_settings, wait_running_timeout_seconds=2)
    frontend.delete_sandbox.side_effect = [error_type("old instance was not scheduled for delete"), None]
    try:
        if startup:
            registry.list_instances.return_value = [
                InstanceRecord("old-service", user="user", framework="jiuwenswarm", instance_id="instance"),
            ]
            await router._startup_cleanup_sandboxes()
        else:
            await _create_recovery_runtime(router)
            assert await router.delete_agent("user", "jiuwenswarm")
        previous_post_count = frontend.create_sandbox.await_count

        async def get_old(_):
            assert frontend.create_sandbox.await_count == previous_post_count
            if frontend.delete_sandbox.await_count == 1:
                return {"status": "running"}
            raise AgentNotFoundError("gone")

        frontend.get_agent_info.side_effect = get_old
        replacement = await _create_recovery_runtime(router)
        assert replacement.info.sandbox_id == deterministic_agent_instance_id(
            "default", frontend.create_sandbox.await_args.kwargs["name"]
        )
        assert frontend.delete_sandbox.await_count == 2
        assert frontend.create_sandbox.await_count == previous_post_count + 1
    finally:
        await router.shutdown()


@pytest.mark.parametrize("first_delete", ["ambiguous", "acknowledged"])
async def test_visible_old_instance_is_deleted_again_before_replacement(recovery_router, first_delete):
    router, frontend, _ = recovery_router()
    router._probe_settings = replace(router._probe_settings, wait_running_timeout_seconds=2, wait_running_interval_seconds=0.05)
    old_visible = True
    events = []

    async def delete(instance_id):
        nonlocal old_visible
        events.append(("delete", instance_id))
        if len([e for e in events if e[0] == "delete"]) == 1:
            if first_delete == "ambiguous":
                raise AgentTimeoutError("response lost before delete")
            return  # Acknowledged, but still visible.
        old_visible = False

    async def get(instance_id):
        events.append(("get", instance_id))
        assert frontend.create_sandbox.await_count == 1
        if old_visible:
            return {"status": "running"}
        raise AgentNotFoundError("gone")

    frontend.delete_sandbox.side_effect = delete
    frontend.get_agent_info.side_effect = get
    try:
        old = await _create_recovery_runtime(router)
        assert await router.delete_agent("user", "jiuwenswarm")
        replacement = await _create_recovery_runtime(router)
        assert replacement.info.sandbox_id != old.info.sandbox_id
        assert events[0] == ("delete", old.info.sandbox_id)
        assert all(instance_id == old.info.sandbox_id for _, instance_id in events)
        delete_positions = [i for i, (op, _) in enumerate(events) if op == "delete"]
        assert len(delete_positions) == 2
        assert "get" in [op for op, _ in events[1:delete_positions[1]]]
        assert events[-1] == ("get", old.info.sandbox_id)
        assert frontend.create_sandbox.await_count == 2
    finally:
        await router.shutdown()


async def test_background_retirement_retries_without_new_create(recovery_router):
    router, frontend, _ = recovery_router()
    visible = True
    poll_flags = []

    async def delete(_):
        nonlocal visible
        if frontend.delete_sandbox.await_count == 1:
            raise AgentTimeoutError("response lost before delete")
        visible = False

    async def get(_):
        parent = telemetry.inject_request_headers({}).get("traceparent", "")
        poll_flags.append(parent.rsplit("-", 1)[-1])
        if visible:
            return {"status": "running"}
        raise AgentNotFoundError("gone")

    frontend.delete_sandbox.side_effect = delete
    frontend.get_agent_info.side_effect = get
    try:
        old = await _create_recovery_runtime(router)
        assert await router.delete_agent("user", "jiuwenswarm")
        lifecycle = router._sandbox_lifecycles["user+jiuwenswarm"]
        task = lifecycle.retirement_task
        assert task is not None
        await asyncio.wait_for(asyncio.shield(task), 5)
        assert poll_flags == ["00", "00"]
        assert frontend.delete_sandbox.await_count == 2
        frontend.delete_sandbox.assert_awaited_with(old.info.sandbox_id)
        assert not lifecycle.retired_instance
        frontend.create_sandbox.assert_awaited_once()
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_retired_sandbox_exhausts_after_round_budget(recovery_router, caplog):
    router, frontend, _ = recovery_router()
    frontend.get_agent_info = AsyncMock(return_value={"status": "running"})
    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            lifecycle.retired_cleanup_rounds = _RETIRED_SANDBOX_MAX_CLEANUP_ROUNDS
            lifecycle.delete_retry_at = asyncio.get_running_loop().time() + 999
            with caplog.at_level(logging.ERROR):
                assert await router._observe_retired_sandbox(
                    lifecycle, allow_retry=False,
                ) is False
            assert lifecycle.retired_exhausted
            assert lifecycle.retired_instance == "old-sbx"
            assert lifecycle.delete_retry_at is None
            assert "sandbox.retire.exhausted" in caplog.text
            router._mark_retired_exhausted(lifecycle)
            assert caplog.text.count("sandbox.retire.exhausted") == 1
            router._schedule_retired_sandbox_cleanup("user+jiuwenswarm", lifecycle)
            assert lifecycle.retirement_task is None
            router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_background_cleanup_stops_after_round_budget(
    recovery_router, monkeypatch,
):
    router, frontend, _ = recovery_router()
    frontend.get_agent_info = AsyncMock(return_value={"status": "running"})
    monkeypatch.setattr(
        "agent_gateway.southbound.orchestration.managed.client"
        "._RETIRED_SANDBOX_MAX_CLEANUP_ROUNDS",
        2,
    )
    monkeypatch.setattr(
        "agent_gateway.southbound.orchestration.managed.client"
        "._RETIRED_SANDBOX_BUDGET_SECONDS",
        3600.0,
    )
    monkeypatch.setattr(router, "_schedule_retired_sandbox_cleanup", lambda *_: None)
    name = sandbox_name("user", "jiuwenswarm")
    try:
        async with router._sandbox_lifecycle(name) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            lifecycle.delete_retry_at = asyncio.get_running_loop().time()
        await asyncio.wait_for(
            router._retry_retired_sandbox_cleanup(name, lifecycle), timeout=10,
        )
        assert lifecycle.retired_exhausted
        assert lifecycle.retired_cleanup_rounds == 2
        assert lifecycle.retired_instance == "old-sbx"
        assert frontend.delete_sandbox.await_count == 2
        router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_retired_sandbox_exhausts_after_age_budget(recovery_router):
    router, frontend, _ = recovery_router()
    frontend.get_agent_info = AsyncMock(return_value={"status": "running"})
    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            lifecycle.retired_started_at -= _RETIRED_SANDBOX_BUDGET_SECONDS + 1
            lifecycle.delete_retry_at = asyncio.get_running_loop().time() + 999
            assert await router._observe_retired_sandbox(
                lifecycle, allow_retry=False,
            ) is False
            assert lifecycle.retired_exhausted
            router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_exhausted_retirement_fails_fast(recovery_router):
    router, frontend, _ = recovery_router()
    frontend.get_agent_info = AsyncMock(return_value={"status": "running"})
    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            router._mark_retired_exhausted(lifecycle)
            start = asyncio.get_running_loop().time()
            with pytest.raises(AgentSandboxCleanupExhausted, match="AGENT_CLEANUP_EXHAUSTED"):
                await router._wait_for_retired_sandbox(lifecycle, start + 90)
            assert asyncio.get_running_loop().time() - start < 1
            assert lifecycle.attempt is None
            router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_exhausted_retirement_recovers_after_manual_delete(recovery_router):
    router, frontend, _ = recovery_router()
    frontend.get_agent_info = AsyncMock(side_effect=AgentNotFoundError("gone"))

    async def create(trace_id):
        return SandboxInfo("new-sbx", metadata={})

    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            router._mark_retired_exhausted(lifecycle)
            sandbox = await router._provision_sandbox(
                lifecycle,
                _SandboxAttempt("generation-new", "old-sbx", create),
                asyncio.get_running_loop().time() + 1,
            )
            assert sandbox.sandbox_id == "new-sbx"
            assert lifecycle.retired_instance == ""
            assert not lifecycle.retired_exhausted
            assert lifecycle.retired_delete_attempts == 0
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_new_retirement_resets_exhausted_state(recovery_router):
    router, _, _ = recovery_router()
    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            lifecycle.retired_exhausted = True
            lifecycle.retired_cleanup_rounds = 5
            lifecycle.retired_delete_attempts = 7
            lifecycle.retired_last_error = "boom"
            router._fence_retired_instance(lifecycle, "new-sbx")
            assert lifecycle.retired_instance == "new-sbx"
            assert not lifecycle.retired_exhausted
            assert lifecycle.retired_cleanup_rounds == 0
            assert lifecycle.retired_delete_attempts == 0
            assert lifecycle.retired_last_error == ""
            assert lifecycle.retired_started_at > 0
            router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_retired_delete_failure_logs_are_sparse(recovery_router, caplog):
    router, frontend, _ = recovery_router()
    frontend.delete_sandbox = AsyncMock(
        side_effect=AgentDeleteRejectedError("rejected"),
    )
    try:
        async with router._sandbox_lifecycle(
            sandbox_name("user", "jiuwenswarm"),
        ) as lifecycle:
            router._fence_retired_instance(lifecycle, "old-sbx")
            with caplog.at_level(logging.ERROR):
                for _ in range(11):
                    await router._request_sandbox_delete(lifecycle)
            assert lifecycle.retired_delete_attempts == 11
            assert caplog.text.count("Environment sandbox delete failed") == 2
            router._clear_retired_instance(lifecycle)
    finally:
        await router.shutdown()


async def test_create_that_was_not_sent_is_retried_in_current_request(recovery_router):
    router, frontend, _ = recovery_router()
    frontend.create_sandbox.side_effect = [
        AgentRequestNotSentError("connection refused"), SandboxInfo("instance"),
    ]
    try:
        runtime = await _create_recovery_runtime(router)
        assert runtime.info.sandbox_id == "instance"
        assert frontend.create_sandbox.await_count == 2
        assert frontend.create_sandbox.await_args_list[0] == frontend.create_sandbox.await_args_list[1]
        assert frontend.wait_until_running.await_count == 1
    finally:
        await router.shutdown()


@pytest.mark.parametrize("failures", [1, 3])
@pytest.mark.parametrize("error", [
    AgentTimeoutError("response lost"),
    # A definite rejection (e.g. workspace not prepared) also arrives as an
    # uncertain HTTP 500 with an empty body.
    AgentCreateUncertainError("create agent result uncertain: http_status=500"),
    # ADX surfaces HTTP status directly on its API error.
    AgentApiError("create agent failed: http_status=503", status_code=503),
])
async def test_uncertain_create_is_replayed_with_the_same_name(recovery_router, failures, error):
    router, frontend, _ = recovery_router()
    posts = []

    async def create(**kwargs):
        posts.append(kwargs)
        if len(posts) <= failures:
            raise error
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = create
    try:
        runtime = await _create_recovery_runtime(router)
        # One business request resumes the same name, payload and generation.
        assert len(posts) == failures + 1
        assert all(post == posts[0] for post in posts)
        instance_id = deterministic_agent_instance_id("default", posts[0]["name"])
        assert runtime.info.sandbox_id == instance_id
        assert [call.args for call in frontend.wait_until_running.await_args_list] == [(instance_id,)]
        lifecycle = router._sandbox_lifecycles.get("user+jiuwenswarm")
        assert lifecycle is None or lifecycle.attempt is None
    finally:
        await router.shutdown()


@pytest.mark.parametrize("error", [
    AgentTimeoutError("response lost"),
    AgentApiError("create agent failed: http_status=503", status_code=503),
])
async def test_persistent_uncertain_create_fails_after_replay_limit(recovery_router, error):
    router, frontend, _ = recovery_router()
    posts = []

    async def create(**kwargs):
        posts.append(kwargs)
        raise error

    frontend.create_sandbox.side_effect = create
    try:
        with pytest.raises(AgentCreateFailed, match="stayed uncertain"):
            await _create_recovery_runtime(router)

        assert len(posts) == _MAX_UNCERTAIN_CREATE_ATTEMPTS
        assert all(post == posts[0] for post in posts)
        retired_id = deterministic_agent_instance_id("default", posts[0]["name"])
        assert any(call.args == (retired_id,) for call in frontend.delete_sandbox.await_args_list)

        runtime = await router._agent_manager.get_agent("user", "jiuwenswarm")
        assert runtime is not None and runtime.is_failed()
        assert str(error) in (runtime.info.error or "")
        lifecycle = router._sandbox_lifecycles.get("user+jiuwenswarm")
        assert lifecycle is not None
        assert lifecycle.attempt is None
    finally:
        await router.shutdown()


async def test_rejected_replay_retires_the_name_and_starts_a_new_generation(recovery_router):
    router, frontend, _ = recovery_router()
    posts = []

    async def create(**kwargs):
        posts.append(kwargs)
        if len(posts) == 1:
            raise AgentTimeoutError("response lost")
        if len(posts) == 2:
            raise AgentApiError("agent API failed: http_status=400")
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = create
    try:
        # The uncertain create resumes once in this request; the definite 400
        # then stops the loop because a new generation is required.
        with pytest.raises(AgentRebuildPending, match="rejected"):
            await _create_recovery_runtime(router)
        assert posts[1] == posts[0]
        retired_id = deterministic_agent_instance_id("default", posts[0]["name"])
        assert (retired_id,) in [call.args for call in frontend.delete_sandbox.await_args_list]

        runtime = await _create_recovery_runtime(router)
        assert posts[2]["name"] != posts[0]["name"]
        assert runtime.info.sandbox_id == deterministic_agent_instance_id("default", posts[2]["name"])
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_rate_limited_replay_keeps_the_original_attempt(recovery_router):
    router, frontend, _ = recovery_router()
    posts = []

    async def create(**kwargs):
        posts.append(kwargs)
        if len(posts) == 1:
            raise AgentTimeoutError("response lost")
        if len(posts) == 2:
            raise AgentApiError(
                "agent API failed: http_status=429",
                status_code=429,
            )
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = create
    try:
        runtime = await _create_recovery_runtime(router)
        assert len(posts) == 3
        assert all(post == posts[0] for post in posts)
        assert runtime.info.sandbox_id == deterministic_agent_instance_id("default", posts[0]["name"])
        assert frontend.delete_sandbox.await_count == 0
        lifecycle = router._sandbox_lifecycles["user+jiuwenswarm"]
        assert lifecycle.attempt is None
    finally:
        await router.shutdown()


@pytest.mark.parametrize("next_trace_id", [None, "caller-B"])
async def test_auto_resume_retry_limit_preserves_attempt_for_next_request(recovery_router, monkeypatch, next_trace_id):
    monkeypatch.setattr(telemetry, "_runtime", None)
    router, frontend, _ = recovery_router()
    posts = []
    recovered = False

    async def create(**kwargs):
        posts.append(kwargs)
        if len(posts) == 1:
            raise AgentTimeoutError("response lost")
        if not recovered:
            raise AgentApiError("rate limited", status_code=429)
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = create
    try:
        with pytest.raises(AgentRebuildPending, match="rate limited"):
            await _create_recovery_runtime(router, trace_id="caller-A")
        assert len(posts) == _AUTO_RESUME_MAX_RETRIES + 1
        assert all(post["trace_id"] == "caller-A" for post in posts)
        lifecycle = router._sandbox_lifecycles["user+jiuwenswarm"]
        assert lifecycle.attempt is not None
        assert frontend.delete_sandbox.await_count == 0

        recovered = True
        runtime = await _create_recovery_runtime(router, trace_id=next_trace_id)
        assert runtime.is_ready()
        assert len(posts) == _AUTO_RESUME_MAX_RETRIES + 2
        assert all(post == posts[0] for post in posts[:-1])
        assert posts[-1] == {**posts[0], "trace_id": next_trace_id}
        assert frontend.wait_until_running.await_args.kwargs["trace_id"] == next_trace_id
        assert lifecycle.attempt is None
    finally:
        await router.shutdown()


@pytest.mark.parametrize("next_trace_id", [None, "caller-B"])
async def test_resume_wait_does_not_log_the_first_callers_trace(recovery_router, monkeypatch, caplog, next_trace_id):
    """The instance already exists. Only readiness polling belongs to the new caller."""
    monkeypatch.setattr(telemetry, "_runtime", None)
    router, frontend, _ = recovery_router()

    async def create(**kwargs):
        if frontend.create_sandbox.await_count == 1:
            raise AgentTimeoutError("response lost")
        return SandboxInfo(
            deterministic_agent_instance_id("default", kwargs["name"]),
            metadata={"trace_id": kwargs["trace_id"], "runtime_id": "original-runtime"},
        )

    frontend.create_sandbox.side_effect = create
    frontend.wait_until_running.side_effect = AgentApiError("unavailable", status_code=503)
    try:
        with pytest.raises(AgentRebuildPending):
            await _create_recovery_runtime(router, trace_id="caller-A")
        frontend.wait_until_running.side_effect = None
        with caplog.at_level(logging.INFO):
            runtime = await _create_recovery_runtime(router, trace_id=next_trace_id)
        assert frontend.create_sandbox.await_count == 2
        assert runtime.info.metadata["sandbox"]["trace_id"] == "caller-A"
        assert frontend.wait_until_running.await_args.kwargs["trace_id"] == next_trace_id
        assert frontend.wait_until_running.await_args.kwargs["confirmed_runtime_id"] == "original-runtime"
        event, = _events(caplog, "sandbox.create.ok")
        assert "caller-A" not in event.getMessage()
        if next_trace_id:
            assert f"trace_id={next_trace_id}" in event.getMessage()
    finally:
        await router.shutdown()


async def test_auto_resume_shares_deadline_and_stops_overdue_backoff(
    recovery_router, monkeypatch,
):
    router, _, _ = recovery_router()
    deadlines = []

    async with router._sandbox_lifecycle("user+jiuwenswarm") as lifecycle:
        attempt = _SandboxAttempt("generation", "instance", AsyncMock())

        async def pending(lifecycle_arg, attempt_arg, deadline, *, trace_id=None):
            deadlines.append(deadline)
            lifecycle_arg.attempt = attempt_arg
            raise AgentRebuildPending("pending", resume_same_attempt=True)

        monkeypatch.setattr(router, "_provision_sandbox", pending)
        info = AgentInfo(user_id="user", agent_type="jiuwenswarm")
        with pytest.raises(AgentRebuildPending):
            await router._provision_sandbox_with_auto_resume(
                lifecycle, attempt, agent_info=info, operation=None,
            )
        assert len(deadlines) == _AUTO_RESUME_MAX_RETRIES + 1
        assert len(set(deadlines)) == 1

        deadlines.clear()
        router._probe_settings = replace(
            router._probe_settings, wait_running_timeout_seconds=0.001,
        )
        monkeypatch.setattr(
            "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
            lambda _: 1,
        )
        with pytest.raises(AgentRebuildPending):
            await router._provision_sandbox_with_auto_resume(
                lifecycle, attempt, agent_info=info, operation=None,
            )
        assert len(deadlines) == 1


async def test_initial_create_keeps_backend_timeout_beyond_resume_budget(recovery_router):
    router, frontend, _ = recovery_router()
    router._probe_settings = replace(
        router._probe_settings, wait_running_timeout_seconds=0.02,
    )
    posts = []

    async def slow_create(**kwargs):
        posts.append(kwargs)
        await asyncio.sleep(0.05)
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = slow_create
    try:
        runtime = await asyncio.wait_for(_create_recovery_runtime(router), 1)
        assert runtime.is_ready()
        assert runtime.info.sandbox_id == deterministic_agent_instance_id(
            "default", posts[0]["name"],
        )
        assert len(posts) == 1
        frontend.delete_sandbox.assert_not_awaited()
        frontend.wait_until_running.assert_not_awaited()
        lifecycle = router._sandbox_lifecycles.get("user+jiuwenswarm")
        assert lifecycle is None or lifecycle.attempt is None
    finally:
        await router.shutdown()


async def test_auto_resume_cancellation_preserves_attempt(recovery_router, monkeypatch):
    router, frontend, _ = recovery_router()
    router._probe_settings = replace(
        router._probe_settings, wait_running_timeout_seconds=120,
    )
    scheduled = asyncio.Event()
    posts = []

    def long_delay(_):
        scheduled.set()
        return 60

    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        long_delay,
    )

    async def create(**kwargs):
        posts.append(kwargs)
        raise AgentTimeoutError("response lost")

    frontend.create_sandbox.side_effect = create
    task = None
    try:
        task = asyncio.create_task(_create_recovery_runtime(router))
        await asyncio.wait_for(scheduled.wait(), 1)
        # Let the creator reach the 60-second sleep before cancelling it.
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        outcomes = await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        assert isinstance(outcomes[0], asyncio.CancelledError)
        assert len(posts) == 1
        assert await router._agent_manager.get_agent("user", "jiuwenswarm") is None
        lifecycle = router._sandbox_lifecycles["user+jiuwenswarm"]
        assert lifecycle.attempt is not None

        async def succeed(**kwargs):
            posts.append(kwargs)
            return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

        frontend.create_sandbox.side_effect = succeed
        monkeypatch.setattr(
            "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
            lambda _: 0.001,
        )
        runtime = await _create_recovery_runtime(router)
        assert runtime.is_ready()
        assert len(posts) == 2
        assert posts[1] == posts[0]
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await router.shutdown()


async def test_concurrent_requests_share_auto_resume(recovery_router, monkeypatch):
    router, frontend, _ = recovery_router()
    router._probe_settings = replace(
        router._probe_settings, wait_running_timeout_seconds=2,
    )
    scheduled = asyncio.Event()
    posts = []

    def delayed(_):
        scheduled.set()
        return 0.1

    monkeypatch.setattr(
        "agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay",
        delayed,
    )

    async def create(**kwargs):
        posts.append(kwargs)
        if len(posts) == 1:
            raise AgentTimeoutError("response lost")
        return SandboxInfo(deterministic_agent_instance_id("default", kwargs["name"]))

    frontend.create_sandbox.side_effect = create
    try:
        first = asyncio.create_task(_create_recovery_runtime(router))
        await asyncio.wait_for(scheduled.wait(), 1)
        second = asyncio.create_task(_create_recovery_runtime(router))
        first_runtime, second_runtime = await asyncio.gather(first, second)
        assert first_runtime.info.agent_id == second_runtime.info.agent_id
        assert first_runtime.info.sandbox_id == second_runtime.info.sandbox_id
        assert len(posts) == 2
        assert posts[1] == posts[0]
    finally:
        await router.shutdown()


async def _ready_web_runtime(manager):
    async def create(info):
        info.sandbox_id = 'same-id'
        info.metadata['web_port'] = 8080
        return info

    return await manager.get_or_create_agent('u1', 'third-party', creator=create)


def _web_router(manager):
    return AgentOSRouterClient(
        SimpleNamespace(frontend_endpoint='http://frontend.test', agent_namespace='default'),
        SimpleNamespace(), manager,
    )


@pytest.mark.parametrize("outcome", ["cancel", "error", "retained"])
async def test_web_hold_during_instance_cleanup(outcome: str) -> None:
    manager = AgentManager()
    runtime = await _ready_web_runtime(manager)
    backend = FakeAdxControlClient()
    backend.resolve_runtime_class = lambda spec, *, builtin: "runsc"
    backend.wait_until_running = AsyncMock(side_effect=AgentApiError("unavailable"))
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def lookup(instance_id: str) -> dict:
        assert instance_id == runtime.info.sandbox_id
        entered.set()
        await resume.wait()
        if outcome == "error":
            raise RuntimeError("lookup failed")
        return {"status": "running"}

    backend.get_agent_info = lookup
    client = _router_client(backend, agent_manager=manager)
    extension = AgentOSRouter.__new__(AgentOSRouter)
    extension._router_client = client
    request = asyncio.create_task(extension.acquire_web_endpoint("u1", "third-party", "http"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await manager.get_agent("u1", "third-party")).task_count == 1
        if outcome == "cancel":
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            # The platform lookup outlives the cancelled request.
            pending = list(client._background_tasks)
            assert pending
            resume.set()
            await asyncio.wait_for(asyncio.gather(*pending), 2)
        else:
            resume.set()
            if outcome == "error":
                with pytest.raises(RuntimeError, match="lookup failed"):
                    await request
            else:
                assert await request is None

        current = await manager.get_agent("u1", "third-party")
        assert current is not None and current.is_ready() and current.task_count == 0
        assert not backend.delete_calls
        manager._runtimes[runtime.key].last_active_at = 0.0
        assert await manager.pop_if_idle(runtime.key, 60, expected_agent_id=runtime.info.agent_id)
    finally:
        resume.set()
        await _drain_tasks([request])
        await client.shutdown()


@pytest.mark.parametrize("stage", ["current", "http", "ws", "unsupported", "no-acquire"])
async def test_web_hold_failed_resolution_preserves_other_request(stage: str, monkeypatch) -> None:
    manager = AgentManager()
    client = _web_router(manager)
    await _ready_web_runtime(manager)
    client._wait_environment_running = AsyncMock()
    _, release = await client.resolve_web_endpoint(
        "u1", "third-party", "http", acquire=True, return_hold=True,
    )
    try:
        if stage == "unsupported":
            assert await client.resolve_web_endpoint("u1", "third-party", "tcp", acquire=True) is None
        else:
            if stage == "current":
                monkeypatch.setattr(manager, "is_current", AsyncMock(side_effect=RuntimeError("check failed")))
            else:
                client._managed_control.backend.frontend_endpoint = "http://["
            with pytest.raises(RuntimeError if stage == "current" else ValueError):
                await client.resolve_web_endpoint(
                    "u1", "third-party", "ws" if stage == "ws" else "http", acquire=stage != "no-acquire",
                )
        assert (await manager.get_agent("u1", "third-party")).task_count == 1
    finally:
        await release()
    assert (await manager.get_agent("u1", "third-party")).task_count == 0


async def test_web_hold_new_runtime_without_usable_url(monkeypatch) -> None:
    manager = AgentManager()
    client = _web_router(manager)

    async def create(info):
        info.sandbox_id = "new"
        info.metadata["web_port"] = 8080
        return info

    monkeypatch.setattr(client, "_create_agent", create)
    monkeypatch.setattr(client, "_wait_environment_running", AsyncMock())
    monkeypatch.setattr(client._managed_control, "http_url", lambda instance_id, port: "")
    assert await client.resolve_web_endpoint(
        "u1", "third-party", "http", acquire=True, return_hold=True,
    ) is None
    runtime = await manager.get_agent("u1", "third-party")
    assert runtime is not None and runtime.is_ready() and runtime.task_count == 0


async def test_web_hold_releases_original_runtime_after_replacement():
    manager = AgentManager()
    router = _web_router(manager)
    await _ready_web_runtime(manager)
    router._wait_environment_running = AsyncMock()
    _, old_hold = await router.resolve_web_endpoint(
        'u1', 'third-party', 'http', acquire=True, return_hold=True,
    )
    await manager.pop_agent('u1', 'third-party')
    await _ready_web_runtime(manager)
    _, new_hold = await router.resolve_web_endpoint(
        'u1', 'third-party', 'http', acquire=True, return_hold=True,
    )
    await old_hold()
    assert (await manager.get_agent('u1', 'third-party')).task_count == 1
    await new_hold()
    assert (await manager.get_agent('u1', 'third-party')).task_count == 0
    assert router._wait_environment_running.await_count == 2


async def test_old_web_probe_cannot_mark_replacement_ready():
    manager = AgentManager()
    router = _web_router(manager)
    await _ready_web_runtime(manager)
    started = asyncio.Event()
    resume = asyncio.Event()

    async def wait(*args, **kwargs):
        started.set()
        await resume.wait()

    router._wait_environment_running = AsyncMock(side_effect=wait)
    old = asyncio.create_task(router.resolve_web_endpoint(
        'u1', 'third-party', 'http', acquire=True, return_hold=True,
    ))
    await started.wait()
    await manager.pop_agent('u1', 'third-party')
    await _ready_web_runtime(manager)
    resume.set()
    assert await old is None
    router._wait_environment_running = AsyncMock()
    endpoint, hold = await router.resolve_web_endpoint(
        'u1', 'third-party', 'http', acquire=True, return_hold=True,
    )
    assert endpoint
    router._wait_environment_running.assert_awaited_once()
    await hold()


async def test_web_proxy_release_uses_request_callback_and_legacy_fallback():
    from agent_gateway.channel_manager.protocol.web_proxy.web_proxy_connect import _release_web_runtime

    legacy = AsyncMock()
    hold = AsyncMock()
    channel = SimpleNamespace(web_runtime_release=legacy)
    await _release_web_runtime(channel, 'u1', 'third-party', hold)
    hold.assert_awaited_once_with()
    legacy.assert_not_awaited()
    await _release_web_runtime(channel, 'u1', 'third-party')
    legacy.assert_awaited_once_with('u1', 'third-party')


def _shared_manager():
    return AgentManager(key_fields=["user_id", "agent_type", "session_id"])


@pytest.mark.parametrize("deterministic", [True, False])
async def test_session_creates_share_only_verified_deterministic_sandbox(monkeypatch, tmp_path, deterministic):
    (tmp_path / "user").mkdir()
    posted_generations = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def create_sandbox(**kwargs):
        posted_generations.append(kwargs["env_vars"][AGENT_GENERATION_ENV])
        entered.set()
        await release.wait()
        instance_id = (
            deterministic_agent_instance_id(kwargs["namespace"], kwargs["name"])
            if deterministic else f"old-{len(posted_generations)}"
        )
        return SandboxInfo(instance_id, metadata={"instance_id": instance_id})

    frontend = SimpleNamespace(agent_namespace="default", frontend_endpoint="http://frontend.test",
                               create_sandbox=AsyncMock(side_effect=create_sandbox), disconnect=AsyncMock())
    manager = _shared_manager()
    router = AgentOSRouterClient(frontend, SimpleNamespace(close=AsyncMock()), manager,
                                 workspace_root=str(tmp_path))
    monkeypatch.setattr(router, "_register_agent_traced", AsyncMock())

    async def create(session):
        return await manager.get_or_create_agent("user", "jiuwenswarm", key_values={"session_id": session},
                                                 creator=router._create_agent)

    try:
        first = asyncio.create_task(create("one"))
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(create("two"))
        await asyncio.sleep(0)
        release.set()
        a, b = await asyncio.gather(first, second)
        if deterministic:
            post = frontend.create_sandbox.await_args.kwargs
            sandbox_id = deterministic_agent_instance_id(post["namespace"], post["name"])
            assert a.info.sandbox_id == b.info.sandbox_id == sandbox_id
            assert len(posted_generations) == 1
            assert posted_generations[0] == a.info.agent_id
        else:
            assert a.info.sandbox_id != b.info.sandbox_id
            assert len(posted_generations) == 2
    finally:
        await router.shutdown()


async def test_cached_sandbox_is_not_reused_after_owner_disappears(monkeypatch, tmp_path):
    (tmp_path / "user").mkdir()

    async def create_sandbox(*, namespace, name, **kwargs):
        return SandboxInfo(deterministic_agent_instance_id(namespace, name))

    frontend = SimpleNamespace(agent_namespace="default", frontend_endpoint="http://frontend.test",
                               create_sandbox=AsyncMock(side_effect=create_sandbox), disconnect=AsyncMock())
    manager = _shared_manager()
    router = AgentOSRouterClient(frontend, SimpleNamespace(close=AsyncMock()), manager,
                                 workspace_root=str(tmp_path))
    monkeypatch.setattr(router, "_register_agent_traced", AsyncMock())
    try:
        first = await manager.get_or_create_agent("user", "jiuwenswarm", key_values={"session_id": "one"}, creator=router._create_agent)
        await manager.pop_agent("user", "jiuwenswarm", key_values={"session_id": "one"})
        second = await manager.get_or_create_agent("user", "jiuwenswarm", key_values={"session_id": "two"}, creator=router._create_agent)
        assert frontend.create_sandbox.await_count == 2
        assert first.info.sandbox_id != second.info.sandbox_id
    finally:
        await router.shutdown()


async def test_startup_guard_normalizes_instance_id():
    frontend = SimpleNamespace(
        delete_sandbox=AsyncMock(),
        get_agent_info=AsyncMock(side_effect=AgentNotFoundError("gone")),
        disconnect=AsyncMock(),
    )
    router = AgentOSRouterClient(
        frontend, SimpleNamespace(close=AsyncMock()), AgentManager(),
    )
    record = InstanceRecord(
        "service", user="user", framework="jiuwenswarm", instance_id="  sandbox  ",
    )
    try:
        async with router._startup_sandbox_guard(record) as retire:
            assert retire is not None
            assert await retire() is True
        frontend.delete_sandbox.assert_awaited_once_with("sandbox")
    finally:
        await router.shutdown()


# --------------------------------------------------------------------------
# 可靠性可观测：结构化日志埋点（重连/清理/删除重试/FAILED 时长/沙箱存量）
# --------------------------------------------------------------------------

def _events(caplog, name: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if name in r.getMessage()]


async def _wait_for_events(
    caplog, name: str, expected: int, timeout: float = 2.0,
) -> list[logging.LogRecord]:
    """Poll until ``expected`` events of ``name`` were emitted, instead of sleeping.

    A fixed sleep races the loop's first pass under load.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        lines = _events(caplog, name)
        if len(lines) >= expected:
            return lines
        await asyncio.sleep(0.01)
    return _events(caplog, name)


@pytest.mark.asyncio
async def test_live_sandbox_counts_are_read_only_and_keep_idle_clock() -> None:
    """统计存量不得影响空闲回收判定。

    空闲回收看 READY + task_count==0 + last_active_at，统计只读快照，
    因此不得 touch 空闲时钟，否则沙箱会被永久判定为不空闲。
    """
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-idle"
        info.status = AgentStatus.READY
        return info

    runtime = await manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)
    live = manager._runtimes[runtime.key]
    live.last_active_at = 1000.0
    before_count = live.task_count
    before_active = live.last_active_at
    try:
        await client._live_sandbox_counts()
        await client._live_sandbox_counts()
    finally:
        await client.shutdown()

    assert live.task_count == before_count
    assert live.last_active_at == before_active


@pytest.mark.asyncio
async def test_delayed_cleanup_emits_trigger_event(caplog) -> None:
    """延迟清理只有在真正删除沙箱后才计数。

    排定时就计数会把「页面刷新取消的清理」也算进去，使 delayed 与
    network_failure 的口径不可比。
    """
    agent_manager = AgentManager()
    client = _router_client(
        FakeAdxControlClient(), FakeRegistryClient(), agent_manager,
        disconnect_cleanup_timeout_seconds=0.01,
    )
    await agent_manager.get_or_create_agent("u1", "jiuwenswarm", creator=_ready_creator)
    await asyncio.sleep(0.05)
    try:
        with caplog.at_level(logging.INFO):
            await client._delayed_cleanup("u1")
    finally:
        await client.shutdown()

    events = _events(caplog, "sandbox.cleanup.triggered")
    assert events, "delayed cleanup did not emit a trigger event on actual delete"
    assert "cleanup_level=delayed" in events[0].getMessage()


@pytest.mark.asyncio
async def test_delayed_cleanup_not_counted_when_user_reconnects(caplog) -> None:
    """用户重连后取消的清理不得计入触发次数。"""
    agent_manager = AgentManager()
    client = _router_client(
        FakeAdxControlClient(), FakeRegistryClient(), agent_manager,
        disconnect_cleanup_timeout_seconds=0.01,
    )
    await agent_manager.get_or_create_agent("u1", "jiuwenswarm", creator=_ready_creator)
    # 用户在延迟窗口内重连：清理任务应放弃，不删除、不计数。
    agent_manager.increment_user_connections("u1")
    try:
        with caplog.at_level(logging.INFO):
            await client._delayed_cleanup("u1")
    finally:
        await client.shutdown()

    assert not _events(caplog, "sandbox.cleanup.triggered"), (
        "cleanup cancelled by reconnect must not be counted"
    )


@pytest.mark.asyncio
async def test_network_failure_cleanup_emits_trigger_event(caplog) -> None:
    """网络失败清理触发时必须留下可统计的事件。"""
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-net"
        info.status = AgentStatus.READY
        return info

    runtime = await manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)
    try:
        with caplog.at_level(logging.INFO):
            await client._cleanup_agent_on_network_failure(runtime, reason="test")
    finally:
        await client.shutdown()

    events = _events(caplog, "sandbox.cleanup.triggered")
    assert events, "network failure cleanup did not emit a trigger event"
    assert "cleanup_level=network_failure" in events[0].getMessage()


@pytest.mark.asyncio
async def test_retired_sandbox_delete_logs_sparsely_and_keeps_count(caplog) -> None:
    """中间重试降为 DEBUG（不刷屏），但计数仍逐次递增。

    重试循环无上限，若每轮都打 INFO，卡住的旧沙箱会持续刷屏。
    """
    from agent_gateway.southbound.orchestration.managed import client as managed_client_module

    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    lifecycle = SimpleNamespace(
        retired_instance="sbx-old",
        retired_delete_attempts=0,
        retired_last_error="",
    )
    try:
        with caplog.at_level(logging.DEBUG):
            for _ in range(managed_client_module._RETIRED_SANDBOX_LOG_EVERY + 1):
                await client._delete_retired_sandbox(lifecycle)
    finally:
        await client.shutdown()

    assert lifecycle.retired_delete_attempts == managed_client_module._RETIRED_SANDBOX_LOG_EVERY + 1
    info_events = [
        r for r in caplog.records
        if "sandbox.delete.retry" in r.getMessage() and r.levelno == logging.INFO
    ]
    debug_events = [
        r for r in caplog.records
        if "sandbox.delete.retry" in r.getMessage() and r.levelno == logging.DEBUG
    ]
    # attempt 1 与每第 10 次为 INFO，其余降 DEBUG。
    assert len(info_events) == 2, [r.getMessage() for r in info_events]
    assert len(debug_events) == managed_client_module._RETIRED_SANDBOX_LOG_EVERY - 1


@pytest.mark.asyncio
async def test_retired_sandbox_delete_done_event_carries_total_attempts(caplog) -> None:
    """删除成功的终态事件必须带累计次数，弥补稀疏化丢失的中间计数。"""
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    lifecycle = SimpleNamespace(
        retired_instance="sbx-old",
        retired_delete_attempts=4,
        retired_last_error="",
    )
    try:
        with caplog.at_level(logging.INFO):
            await client._delete_retired_sandbox(lifecycle)
    finally:
        await client.shutdown()

    done = _events(caplog, "sandbox.delete.done")
    assert done, "no terminal done event on successful delete"
    assert "attempts=5" in done[0].getMessage(), done[0].getMessage()


@pytest.mark.asyncio
async def test_sandbox_observability_loop_reports_baseline_then_only_changes(caplog) -> None:
    """周期报告必须先出基线，之后仅在存量变化时输出。

    直接驱动 ``_sandbox_observability_loop``（而非只测 ``_live_sandbox_counts``），否则
    "变化才输出" 的判定被改坏时测试仍会全绿。
    """
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    # 缩短周期，避免测试等待 5 分钟。
    from agent_gateway.southbound.orchestration.managed import client as managed_client_module
    try:
        with caplog.at_level(logging.INFO):
            with patch.object(
                managed_client_module, "_SANDBOX_INVENTORY_INTERVAL_SECONDS", 0.02
            ):
                task = asyncio.create_task(client._sandbox_observability_loop())
                await asyncio.sleep(0.12)
                # 存量未变：只应有启动基线这一行。
                stable = len(_events(caplog, "sandbox.inventory"))

                async def creator(info: AgentInfo) -> AgentInfo:
                    info.sandbox_id = "sbx-new"
                    info.status = AgentStatus.READY
                    return info

                await manager.get_or_create_agent("u2", "jiuwenswarm", creator=creator)
                await asyncio.sleep(0.12)
                after_change = len(_events(caplog, "sandbox.inventory"))
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await client.shutdown()

    # 稳定期只允许一行基线：无条件输出会随周期累加，这里必然失败。
    assert stable == 1, f"expected exactly one baseline line while stable, got {stable}"
    assert after_change == 2, f"expected one extra line on change, got {after_change}"


@pytest.mark.asyncio
async def test_live_sandbox_counts_cover_creating_and_failed() -> None:
    """分桶必须覆盖 creating / failed，且各状态之和不超过 total。"""
    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)

    async def ready_creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-ready"
        info.status = AgentStatus.READY
        return info

    await manager.get_or_create_agent("u1", "jiuwenswarm", creator=ready_creator)

    # creating：creator 一直挂起，runtime 停在 CREATING。
    creating_gate = asyncio.Event()

    async def creating_creator(info: AgentInfo) -> AgentInfo:
        await creating_gate.wait()
        return info

    create_task = asyncio.create_task(
        manager.get_or_create_agent("u2", "jiuwenswarm", creator=creating_creator)
    )
    await asyncio.sleep(0.02)

    # failed：creator 抛错，runtime 落到 FAILED（异常由 manager 内部消化）。
    async def failing_creator(info: AgentInfo) -> AgentInfo:
        raise RuntimeError("boom")

    with pytest.raises(Exception):
        await manager.get_or_create_agent("u3", "jiuwenswarm", creator=failing_creator)

    try:
        counts = await client._live_sandbox_counts()
    finally:
        creating_gate.set()
        await asyncio.gather(create_task, return_exceptions=True)
        await client.shutdown()

    assert counts["ready"] == 1, counts
    assert counts["creating"] == 1, counts
    assert counts["failed"] == 1, counts
    assert counts["total"] == 3, counts


@pytest.mark.asyncio
async def test_idle_reclaim_emits_trigger_event(caplog) -> None:
    """真正的空闲回收（第二级清理）必须发出触发事件。

    早期版本只在 FAILED 超龄回收后发事件，导致最常见的空闲回收路径完全
    不产生事件，「三级清理各自的触发次数」中第二级恒为 0。
    """
    agent_manager = AgentManager()
    client = _router_client(
        FakeAdxControlClient(), FakeRegistryClient(), agent_manager,
        sandbox_idle_timeout_seconds=0.01,
    )
    await client.send_request(_envelope(agent_type="opencode"))
    await asyncio.sleep(0.05)
    try:
        with caplog.at_level(logging.INFO):
            reaped = await client._reap_idle_once()
    finally:
        await client.shutdown()

    assert reaped == 1
    events = _events(caplog, "sandbox.cleanup.triggered")
    assert events, "idle reclaim did not emit a trigger event"
    message = events[0].getMessage()
    assert "cleanup_level=idle_reaper" in message
    assert "reaped_idle=1" in message, message
    assert "reaped_failed=0" in message, message


@pytest.mark.asyncio
async def test_idle_reaper_event_not_emitted_without_any_reclaim(caplog) -> None:
    """本轮无任何回收时不得发出事件。"""
    agent_manager = AgentManager()
    client = _router_client(
        FakeAdxControlClient(), FakeRegistryClient(), agent_manager,
        sandbox_idle_timeout_seconds=60.0,
    )
    await client.send_request(_envelope(agent_type="opencode"))
    try:
        with caplog.at_level(logging.INFO):
            reaped = await client._reap_idle_once()
    finally:
        await client.shutdown()

    assert reaped == 0
    assert not _events(caplog, "sandbox.cleanup.triggered"), (
        "no reclaim happened, no trigger event expected"
    )


@pytest.mark.asyncio
async def test_network_failure_not_counted_when_sandbox_retained(caplog) -> None:
    """retain_after_disconnect 保留的沙箱不得计入清理次数。

    network_failure 与 delayed 现在都按「实际删除」计数，否则三级清理数字
    不可比。保留路径仍须留痕：它是「抖动发生但沙箱被保留」的那一半信号，
    缺少它消费方会把 network_failure 误读为网络故障总数。
    """
    agent_manager = AgentManager()
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-retain"
        info.status = AgentStatus.READY
        return info

    runtime = await agent_manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)
    # 平台侧保留沙箱：清理路径提前返回，不删除。router 内部包装了 backend，
    # 因此必须打桩在 _managed_control 上，打在 backend 上不生效。
    client._managed_control.retain_after_disconnect = AsyncMock(return_value=True)
    try:
        with caplog.at_level(logging.INFO):
            await client._cleanup_agent_on_network_failure(runtime, reason="test")
    finally:
        await client.shutdown()

    assert not _events(caplog, "sandbox.cleanup.triggered"), (
        "retained sandbox must not be counted as a cleanup"
    )
    retained = _events(caplog, "sandbox.cleanup.retained")
    assert retained, "retained path must stay visible in structured logs"
    assert "sandbox_id=sbx-retain" in retained[0].getMessage()


@pytest.mark.asyncio
async def test_network_failure_not_counted_when_delete_rejected(caplog) -> None:
    """delete_agent 返回 False（未真正删除）时不得计入清理次数。

    这条覆盖「走到删除逻辑但未删成」的路径：retain 分支会提前 return，
    永远到不了发事件的位置，因此必须单独验证。
    """
    agent_manager = AgentManager()
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), agent_manager)

    async def creator(info: AgentInfo) -> AgentInfo:
        info.sandbox_id = "sbx-busy"
        info.status = AgentStatus.READY
        return info

    runtime = await agent_manager.get_or_create_agent("u1", "jiuwenswarm", creator=creator)
    # 平台不保留，但 delete_agent 判定不可删（仍在用 / 非 READY）→ False。
    client._managed_control.retain_after_disconnect = AsyncMock(return_value=False)
    client.delete_agent = AsyncMock(return_value=False)
    try:
        with caplog.at_level(logging.INFO):
            await client._cleanup_agent_on_network_failure(runtime, reason="test")
    finally:
        await client.shutdown()

    assert not _events(caplog, "sandbox.cleanup.triggered"), (
        "a delete that did not happen must not be counted"
    )


@pytest.mark.asyncio
async def test_warmup_discard_reports_failed_duration(caplog) -> None:
    """预热丢弃 FAILED runtime 时必须记录存续时长。

    这是 FAILED 的第二条出口（另一条是空闲回收的 pop_failed_if_expired）。
    缺少此处埋点会让「FAILED 存续时长」对预热丢弃的沙箱完全不可观测。
    """
    agent_manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), agent_manager)

    # 直接构造一个 FAILED runtime，并让它"失败了一会儿"。
    async def failing_creator(info: AgentInfo) -> AgentInfo:
        raise RuntimeError("create failed")

    with pytest.raises(AgentCreateFailed):
        await agent_manager.get_or_create_agent("u1", "jiuwenswarm", creator=failing_creator)
    failed = await agent_manager.get_agent("u1", "jiuwenswarm")
    assert failed is not None and failed.is_failed(), "FAILED runtime was not created"
    agent_manager._runtimes[failed.key].info.updated_at = time.time() - 42.0

    try:
        with caplog.at_level(logging.INFO):
            # 预热重新 create 时遇到已有 FAILED runtime → 抛错 → 走 discard_failed 分支。
            client._create_agent = AsyncMock(side_effect=RuntimeError("warmup create failed"))
            await client._warmup_user_agent_impl("u1")
    finally:
        await client.shutdown()

    events = _events(caplog, "agent.state.failed_duration")
    assert events, "warmup discard did not report the FAILED duration"
    message = events[0].getMessage()
    assert "path=warmup_discard" in message, message
    assert "seconds=4" in message, message


@pytest.mark.asyncio
async def test_orphan_detected_event_carries_detect_latency(caplog) -> None:
    """孤儿产生时必须记录检出时延。

    retired_started_at 用 loop.time()，不能跨进程比较，也不能直接报给运维，
    因此检出时延需要单独计算。
    """
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    lifecycle = SimpleNamespace(
        name="sandbox-u1-jiuwenswarm",
        retired_instance="sbx-orphan",
        retired_started_at=asyncio.get_running_loop().time() - 120.0,
        retired_delete_attempts=20,
        retired_exhausted=False,
        retired_last_error="platform rejected",
        delete_retry_at=None,
        orphan_detected_at=0.0,
    )
    try:
        with caplog.at_level(logging.INFO):
            client._mark_retired_exhausted(lifecycle)
    finally:
        await client.shutdown()

    events = _events(caplog, "sandbox.orphan.detected")
    assert events, "no orphan detected event"
    message = events[0].getMessage()
    assert "detect_latency_s=120." in message, message
    assert "attempts=20" in message, message
    assert lifecycle.orphan_detected_at > 0, "wall-clock stamp not recorded"


@pytest.mark.asyncio
async def test_orphan_inventory_reports_leak_age() -> None:
    """孤儿清单必须带泄漏时长，且只统计真正放弃的沙箱。"""
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    now = time.time()
    client._sandbox_lifecycles["a"] = SimpleNamespace(
        retired_instance="sbx-leak", retired_exhausted=True,
        orphan_detected_at=now - 300.0, retired_delete_attempts=20,
    )
    client._sandbox_lifecycles["b"] = SimpleNamespace(
        retired_instance="sbx-normal", retired_exhausted=False,
        orphan_detected_at=0.0, retired_delete_attempts=3,
    )
    try:
        orphans = client._orphan_sandbox_details()
    finally:
        await client.shutdown()

    assert len(orphans) == 1, orphans
    assert orphans[0]["sandbox_id"] == "sbx-leak"
    assert 299.0 <= orphans[0]["age_since_detected_s"] <= 301.0, orphans


@pytest.mark.asyncio
async def test_orphan_delete_retry_is_attempted_and_counted() -> None:
    """巡检遇到孤儿必须再试一次删除，并累计重试轮数。

    孤儿只在删除预算耗尽后产生，通常意味着平台当时不可达；它留下的
    retired_instance 栅栏会挡住该用户后续所有创建，因此平台恢复后必须
    还有机会重试，否则用户永久卡在“正在创建”。
    """
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())
    client._sandbox_lifecycles["a"] = SimpleNamespace(
        retired_instance="sbx-leak", retired_exhausted=True,
        orphan_detected_at=time.time() - 300.0, retired_delete_attempts=20,
        orphan_retry_rounds=0, retired_last_error="", delete_retry_at=None,
    )
    # 平台仍持有该沙箱：observe 不会清栅栏，必须真的发删除请求。
    client._managed_control.query = AsyncMock(return_value={"status": "running"})
    try:
        attempted = await client._retry_orphan_deletes_once(
            asyncio.get_running_loop().time() + 60.0
        )
        rounds = client._sandbox_lifecycles["a"].orphan_retry_rounds
    finally:
        await client.shutdown()

    assert attempted == 1, attempted
    assert rounds == 1, rounds
    assert "sbx-leak" in backend.delete_calls, backend.delete_calls


@pytest.mark.asyncio
async def test_orphan_retry_skips_delete_when_platform_reports_absence() -> None:
    """平台已确认沙箱消失时不得再发删除请求。

    明确的“不存在”是唯一能安全清栅栏的结果，此时多发一次删除只会给
    正在恢复的平台增加无谓负载。
    """
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())
    lifecycle = SimpleNamespace(
        retired_instance="sbx-gone", retired_exhausted=True,
        orphan_detected_at=time.time() - 60.0, retired_delete_attempts=20,
        orphan_retry_rounds=0, retired_last_error="", delete_retry_at=None,
    )
    client._sandbox_lifecycles["a"] = lifecycle
    client._managed_control.query = AsyncMock(side_effect=AgentNotFoundError("gone"))
    try:
        attempted = await client._retry_orphan_deletes_once(
            asyncio.get_running_loop().time() + 60.0
        )
    finally:
        await client.shutdown()

    assert attempted == 1, attempted
    assert backend.delete_calls == [], backend.delete_calls


@pytest.mark.asyncio
async def test_orphan_retry_never_gives_up_on_an_orphan() -> None:
    """孤儿重试不得设总轮数上限。

    放弃一个孤儿的代价是该用户永久不可用，远高于每 5 分钟一次删除请求；
    因此上限只约束单轮耗时（deadline），不约束累计轮数。
    """
    backend = FakeAdxControlClient()
    client = _router_client(backend, FakeRegistryClient(), AgentManager())
    client._sandbox_lifecycles["a"] = SimpleNamespace(
        retired_instance="sbx-stuck", retired_exhausted=True,
        orphan_detected_at=time.time() - 3600.0, retired_delete_attempts=20,
        orphan_retry_rounds=500, retired_last_error="", delete_retry_at=None,
    )
    client._managed_control.query = AsyncMock(return_value={"status": "running"})
    try:
        for _ in range(3):
            await client._retry_orphan_deletes_once(
                asyncio.get_running_loop().time() + 60.0
            )
        rounds = client._sandbox_lifecycles["a"].orphan_retry_rounds
    finally:
        await client.shutdown()

    assert rounds == 503, rounds
    assert backend.delete_calls.count("sbx-stuck") == 3, backend.delete_calls


@pytest.mark.asyncio
async def test_orphan_retry_stops_at_pass_deadline() -> None:
    """单轮重试必须受 deadline 约束，不能把巡检周期撑爆。

    平台侧堆积出大量删不掉的沙箱时，本轮只处理到时间上限为止，其余留给
    下一轮 —— 这不是放弃，只是避免单轮耗时超过 5 分钟的巡检间隔。
    """
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    for i in range(5):
        client._sandbox_lifecycles[f"k{i}"] = SimpleNamespace(
            retired_instance=f"sbx-{i}", retired_exhausted=True,
            orphan_detected_at=time.time() - 60.0, retired_delete_attempts=20,
            orphan_retry_rounds=0, retired_last_error="", delete_retry_at=None,
        )
    client._managed_control.query = AsyncMock(return_value={"status": "running"})
    try:
        # deadline 已过：本轮一个都不该处理。
        attempted = await client._retry_orphan_deletes_once(
            asyncio.get_running_loop().time() - 1.0
        )
    finally:
        await client.shutdown()

    assert attempted == 0, attempted


@pytest.mark.asyncio
async def test_orphan_inventory_empty_without_orphans() -> None:
    """无孤儿时清单为空。"""
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    try:
        orphans = client._orphan_sandbox_details()
    finally:
        await client.shutdown()

    assert orphans == []


@pytest.mark.asyncio
async def test_clear_retired_instance_resets_orphan_stamp() -> None:
    """清理退役信息时必须重置孤儿时间戳，否则泄漏时长会虚高。"""
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), AgentManager())
    lifecycle = SimpleNamespace(
        retired_instance="sbx-old", retired_started_at=1.0,
        retired_cleanup_rounds=5, retired_delete_attempts=20,
        retired_exhausted=True, orphan_detected_at=time.time(),
        retired_last_error="x", delete_retry_at=1.0,
    )
    try:
        client._clear_retired_instance(lifecycle)
    finally:
        await client.shutdown()

    assert lifecycle.orphan_detected_at == 0.0
    assert lifecycle.retired_exhausted is False


@pytest.mark.asyncio
async def test_orphan_inventory_reports_replacement_with_same_count(caplog) -> None:
    """孤儿「同数量换人」时必须输出，否则新孤儿会静默漏报。

    一个孤儿消失同时另一个出现，数量不变；只比较数量会让新孤儿及其
    时长从未进入日志，上一行仍在描述已消失的那个。
    """
    from agent_gateway.southbound.orchestration.managed import client as managed_client_module

    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    now = time.time()
    client._sandbox_lifecycles["a"] = SimpleNamespace(
        retired_instance="sbx-A", retired_exhausted=True,
        orphan_detected_at=now - 600.0, retired_delete_attempts=20,
    )

    try:
        with caplog.at_level(logging.INFO):
            with patch.object(
                managed_client_module, "_SANDBOX_INVENTORY_INTERVAL_SECONDS", 0.02
            ), patch.object(
                managed_client_module, "_ORPHAN_REPORT_EVERY_PASSES", 1000
            ):
                task = asyncio.create_task(client._sandbox_observability_loop())
                first = await _wait_for_events(caplog, "sandbox.orphan.inventory", 1)

                # A 消失，B 出现：数量仍是 1。
                client._sandbox_lifecycles.pop("a")
                client._sandbox_lifecycles["b"] = SimpleNamespace(
                    retired_instance="sbx-B", retired_exhausted=True,
                    orphan_detected_at=now, retired_delete_attempts=20,
                )
                second = await _wait_for_events(caplog, "sandbox.orphan.inventory", 2)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await client.shutdown()

    assert len(first) == 1, "baseline orphan line missing"
    assert len(second) == 2, "replacement with equal count was silently dropped"
    message = second[1].getMessage()
    assert "sandbox_ids=sbx-B" in message, message
    assert "added=sbx-B" in message, message
    assert "removed=sbx-A" in message, message


@pytest.mark.asyncio
async def test_steady_orphan_is_reported_periodically(caplog) -> None:
    """稳态孤儿必须定期重报，否则泄漏时长停在首次上报的数值。

    只在集合变化时输出会让时长永远是产生瞬间的 ≈0，与「暴露泄漏时长」目标
    相悖。周期重报用 INFO，不按 5 分钟节奏告警。
    """
    from agent_gateway.southbound.orchestration.managed import client as managed_client_module

    manager = AgentManager()
    client = _router_client(FakeAdxControlClient(), FakeRegistryClient(), manager)
    client._sandbox_lifecycles["a"] = SimpleNamespace(
        retired_instance="sbx-steady", retired_exhausted=True,
        orphan_detected_at=time.time() - 3600.0, retired_delete_attempts=20,
    )

    try:
        with caplog.at_level(logging.INFO):
            with patch.object(
                managed_client_module, "_SANDBOX_INVENTORY_INTERVAL_SECONDS", 0.02
            ), patch.object(
                managed_client_module, "_ORPHAN_REPORT_EVERY_PASSES", 3
            ):
                task = asyncio.create_task(client._sandbox_observability_loop())
                lines = await _wait_for_events(caplog, "sandbox.orphan.inventory", 2)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        await client.shutdown()

    assert len(lines) >= 2, "steady orphan was not re-reported"
    # 首次出现用 WARNING 告警，后续周期重报降为 INFO。
    assert lines[0].levelno == logging.WARNING, lines[0].getMessage()
    assert lines[1].levelno == logging.INFO, lines[1].getMessage()


def _install_runtime(manager: AgentManager, info: AgentInfo) -> None:
    """让代次校验能通过：runtime 存在且 agent_id 与待补登记录一致。"""
    key = AgentRuntime.build_key(manager.key_fields, user_id=info.user_id, agent_type=info.agent_type)
    manager._runtimes[key] = AgentRuntime(info=info, key=key)


@pytest.mark.asyncio
async def test_pending_register_is_retried_and_cleared() -> None:
    """登记失败后巡检必须补登，成功后清除待补登标记。

    登记是沙箱就绪后的后台任务，注册中心不可用时放弃本轮。若不补登，
    Gateway 重启后启动清扫只认登记表，该沙箱会成为平台孤儿。
    """
    registry = FakeRegistryClient()
    client = _router_client(FakeAdxControlClient(), registry, AgentManager())
    info = AgentInfo(user_id="u1", agent_type="jiuwenswarm", sandbox_id="sbx-1")
    _install_runtime(client._agent_manager, info)
    client._pending_registers[sandbox_name("u1", "jiuwenswarm")] = info
    try:
        succeeded = await client._retry_pending_registers_once()
        registered = [a.sandbox_id for a in registry.registered]
        remaining = dict(client._pending_registers)
    finally:
        await client.shutdown()

    assert succeeded == 1, succeeded
    assert registered == ["sbx-1"], registered
    assert remaining == {}, remaining


@pytest.mark.asyncio
async def test_pending_register_survives_registry_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """注册中心持续不可用时保留标记，恢复后补登成功。

    不能因一次重试失败就放弃：补登的代价是一次 HTTP 请求，而放弃意味着
    该沙箱在 Gateway 重启后永久无人清理。
    """
    backoff_globals = AgentOSRouterClient._call_registry_with_backoff.__globals__
    delays: list[float] = []
    real_asyncio = backoff_globals["asyncio"]

    class _AsyncioWithoutRealSleep:
        def __getattr__(self, name: str) -> Any:
            return getattr(real_asyncio, name)

        async def sleep(self, delay: float) -> None:
            delays.append(delay)

    monkeypatch.setitem(backoff_globals, "asyncio", _AsyncioWithoutRealSleep())
    registry = FakeRegistryClient()
    client = _router_client(FakeAdxControlClient(), registry, AgentManager())
    info = AgentInfo(user_id="u1", agent_type="jiuwenswarm", sandbox_id="sbx-1")
    key = sandbox_name("u1", "jiuwenswarm")
    _install_runtime(client._agent_manager, info)
    client._pending_registers[key] = info
    try:
        with patch.object(registry, "register_agent", AsyncMock(side_effect=RegistryConnectionError("down"))):
            first = await client._retry_pending_registers_once()
        kept = key in client._pending_registers
        # 恢复后补登成功
        second = await client._retry_pending_registers_once()
        cleared = key not in client._pending_registers
    finally:
        await client.shutdown()

    assert first == 0 and kept, (first, kept)
    assert delays == [1, 2, 4, 8, 16], delays
    assert second == 1 and cleared, (second, cleared)


@pytest.mark.asyncio
async def test_pending_register_is_dropped_when_runtime_is_gone() -> None:
    """runtime 已删或已换代时清除标记，不得把已退役的实例写回注册中心。

    复用 _call_registry_with_backoff 的代次校验（agent_id 比对）：
    沙箱已换代时补登旧记录会让注册中心指向一个已被替换的实例。
    """
    registry = FakeRegistryClient()
    client = _router_client(FakeAdxControlClient(), registry, AgentManager())
    info = AgentInfo(user_id="u1", agent_type="jiuwenswarm", sandbox_id="sbx-old")
    key = sandbox_name("u1", "jiuwenswarm")
    client._pending_registers[key] = info
    # runtime 不存在 → _call_registry_with_backoff 判为 skipped_deleted
    try:
        succeeded = await client._retry_pending_registers_once()
        cleared = key not in client._pending_registers
    finally:
        await client.shutdown()

    assert succeeded == 0, succeeded
    assert cleared, "runtime 已删，标记应被清除"
    assert registry.registered == [], registry.registered


@pytest.mark.asyncio
async def test_pending_register_runs_even_when_idle_reaper_disabled() -> None:
    """补登必须在空闲回收关闭时也执行。

    登记缺口与空闲回收是否启用无关：未登记的沙箱在 Gateway 重启后同样
    会成为平台孤儿，因此补登放在 idle 开关判断之前。
    """
    registry = FakeRegistryClient()
    client = _router_client(FakeAdxControlClient(), registry, AgentManager())
    info = AgentInfo(user_id="u1", agent_type="jiuwenswarm", sandbox_id="sbx-1")
    _install_runtime(client._agent_manager, info)
    client._pending_registers[sandbox_name("u1", "jiuwenswarm")] = info
    try:
        with patch.object(client, "_idle_reaper_enabled", return_value=False):
            await client._reap_idle_once()
        registered = [a.sandbox_id for a in registry.registered]
    finally:
        await client.shutdown()

    assert registered == ["sbx-1"], registered
