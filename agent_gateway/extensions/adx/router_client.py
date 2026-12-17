# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""ADX-specific capabilities composed with the shared managed router."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import aclosing
from functools import partial
from pathlib import Path
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.common.agentos_runtime import is_agentos_runtime
from agent_gateway.common.security.link_tls import ClientTLS
from agent_gateway.routing.agent_client import WebSocketAgentServerClient
from agent_gateway.southbound.orchestration.client import SouthboundAgentClient
from agent_gateway.extensions.adx.ssh_relay import AdxSshRelay
from agent_gateway.channel_manager.base import ChannelType
from agent_gateway.extensions.adx.config import AdxRouterConfig
from agent_gateway.extensions.adx.control_client import AdxControlClient, AdxControlError
from agent_gateway.extensions.adx.control_adapter import AdxControl
from agent_gateway.extensions.adx.errors import AdxRoutingError
from agent_gateway.extensions.adx.file_client import AdxFileMixin
from agent_gateway.extensions.agentos.agentos_router.agentos_authenticator import AgentOSAuthenticator
from agent_gateway.extensions.agentos.agentos_router.registry_client import RegistryClient
from agent_gateway.extensions.auth.credential_authenticator import AuthResult
from agent_gateway.health_check import HEALTH_CHECK_CHANNEL_ID, HEALTH_CHECK_OK
from agent_gateway.southbound.orchestration.managed.agent_manager import (
    AgentCreateFailed,
    AgentFailure,
    AgentManager,
    AgentPreCreateError,
    AgentRuntime,
    BUILTIN_AGENT_TYPE,
    classify_failure,
    format_failure,
)
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter, resolve_agent_workspace, sandbox_name
from agent_gateway.trace_context import outbound_trace_headers


logger = logging.getLogger(__name__)


class _AdxManagedRouter(ManagedRouter):
    def _sandbox_physical_name(self, agent_info) -> str:
        return f'{sandbox_name(agent_info.user_id, agent_info.agent_type)}-{agent_info.agent_id[:12]}'

    async def _create_agent_impl(self, agent_info, operation, trace_id: str = ""):
        if agent_info.agent_type == BUILTIN_AGENT_TYPE:
            from agent_gateway.extensions.adx.workspace import check_workspace_config
            try:
                workspace = resolve_agent_workspace(agent_info.user_id, workspace_root=self._workspace_root)
                await asyncio.to_thread(check_workspace_config,
                    Path(workspace) / '.jiuwenswarm/config/config.yaml',
                    require_prepared=is_agentos_runtime())
            except ValueError as exc:
                # No Environment was requested. A later successful deployment
                # can admit this user without restarting Gateway or clearing caches.
                raise AgentPreCreateError(str(exc)) from exc
        return await super()._create_agent_impl(agent_info, operation, trace_id)

    async def _resolve_agent(
        self, envelope: E2AEnvelope, *, acquire: bool = False, ws_ready: bool = False,
    ) -> AgentRuntime:
        try:
            runtime = await super()._resolve_agent(envelope, acquire=acquire, ws_ready=ws_ready)
        except AdxControlError as exc:
            failure = classify_failure(exc)
            raise AgentCreateFailed(
                format_failure(failure), failure=failure,
            ) from exc
        try:
            launch = self._managed_control.backend.config.builtin_launch or {}
            if 'network' in launch and runtime.info.agent_type == BUILTIN_AGENT_TYPE:
                workspace = resolve_agent_workspace(runtime.info.user_id, workspace_root=self._workspace_root)
                await self._managed_control.backend.ensure_builtin_network(runtime.info.sandbox_id, workspace)
        except (Exception, asyncio.CancelledError) as exc:
            if acquire:
                await asyncio.shield(self._release_after_network_failure(runtime))
            if isinstance(exc, AdxControlError):
                classified = classify_failure(exc, stage="network_update")
                failure = AgentFailure(
                    code="NETWORK_UPDATE_FAILED",
                    message=classified.message,
                    occurred_at=classified.occurred_at,
                    attempts=classified.attempts,
                    stage="network_update",
                    retryable=classified.retryable,
                )
                raise AgentCreateFailed(
                    format_failure(failure), failure=failure,
                ) from exc
            raise
        return runtime

    async def _release_after_network_failure(self, runtime: AgentRuntime) -> None:
        try:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)
        except Exception:
            logger.exception("Failed to release AgentServer activity after network update failure")


class AdxRouterClient(AdxFileMixin, SouthboundAgentClient):
    """ADX platform entry point, with lifecycle and request coordination delegated."""

    agent_client_mode = "adx_router"
    managed_routing = True

    def __init__(self, config: AdxRouterConfig, *, ws_client_factory: Callable | None = None,
                 control_client: AdxControlClient | None = None,
                 registry_client: RegistryClient | None = None,
                 auth_client: AgentOSAuthenticator | None = None) -> None:
        self._config = config
        # Control, data, SSH and web-proxy traffic all go to the ingress URL.
        self.ingress_ssl_context = ClientTLS.from_env("adx").ssl_context(config.ingress_url)
        settings = config.router
        if ws_client_factory is None:
            ws_client_factory = partial(
                WebSocketAgentServerClient, ssl_context=self.ingress_ssl_context,
                # The transport replaces the router parent with gw.agent.ws.connect.
                # Keep only the sampled bit on the final ADX handshake too.
                inject_handshake_trace=outbound_trace_headers,
            )
        if registry_client is None:
            endpoints = [settings.registry.endpoint] if settings.registry.endpoint else []
            registry_client = RegistryClient(
                settings.registry, ssl_context=ClientTLS.from_env("registry").ssl_context(*endpoints),
            )
        self._control = control_client or AdxControlClient(config, ssl_context=self.ingress_ssl_context)
        self._router = _AdxManagedRouter(
            AdxControl(self._control, config),
            registry_client,
            AgentManager(
                creating_timeout_seconds=settings.creating_timeout_seconds, key_fields=settings.agent_key_fields,
            ),
            workspace_root=settings.workspace_root, agent_sandbox_cpu=settings.agent_sandbox_cpu,
            agent_sandbox_memory=settings.agent_sandbox_memory,
            tool_sandbox_idle_timeout_seconds=settings.tool_sandbox_idle_timeout_seconds,
            tool_sandbox_cpu=settings.tool_sandbox_cpu, tool_sandbox_memory=settings.tool_sandbox_memory,
            sandbox_idle_timeout_seconds=settings.sandbox_idle_timeout_seconds,
            sandbox_idle_check_interval_seconds=settings.sandbox_idle_check_interval_seconds,
            disconnect_cleanup_timeout_seconds=settings.disconnect_cleanup_timeout_seconds,
            max_instances_per_node=settings.max_instances_per_node,
            connect_warmup_enabled=settings.connect_warmup_enabled,
            probe_settings=settings.probes, auth_client=auth_client,
            ssh_relay=AdxSshRelay(config, ssl_context=self.ingress_ssl_context),
            ssh_channel_endpoint=settings.ssh_channel,
            ws_client_factory=ws_client_factory,
            strict_ws_headers=True,
        )
        self._router._closed = True
        self.set_or_update_server_config(config={})

    def __getattr__(self, name):
        """Retain optional managed-client capabilities for existing callers."""
        return getattr(object.__getattribute__(self, "_router"), name)

    async def connect(self, uri: str) -> None:
        await self._router.connect(uri)

    async def disconnect(self) -> None:
        await self._router.disconnect()

    async def shutdown(self) -> None:
        await self._router.shutdown()
        await self._control.close()

    def set_channel_manager(self, channel_manager) -> None:
        self._router.set_channel_manager(channel_manager, authenticate_http=self.authenticate_http)
        channel = channel_manager.get_channel(ChannelType.WEB)
        if channel is not None:
            channel.container_file_client = self

    async def authenticate_http(self, *, path: str, headers: Mapping[str, str], remote: str = '',
                                channel: str = 'file-api', allow_query_token: bool = True) -> AuthResult:
        if channel == 'file-api':
            self._begin_file_transfer()
        return await self._router.authenticate_http(
            path=path, headers=headers, remote=remote, channel=channel,
            allow_query_token=allow_query_token,
        )

    def set_or_update_server_config(self, *, config: dict, env: dict | None = None) -> None:
        self._router.set_or_update_server_config(config=config, env=env)
        self._control.agent_idle_timeout_seconds = self._router._sandbox_idle_timeout_seconds

    async def update_channel_config(self, channels: dict[str, Any]) -> bool:
        return await self._router.update_channel_config(channels)

    async def send_request(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        if envelope.channel == HEALTH_CHECK_CHANNEL_ID:
            if self._router._closed:
                raise AdxRoutingError('ADX router is closed', code='ADX_ROUTER_CLOSED')
            return AgentResponse(
                envelope.request_id, envelope.channel,
                payload={"health_check": f"{HEALTH_CHECK_OK}: mocked by ADX backend"},
            )
        return await self._router.send_request(envelope, timeout=timeout)

    async def send_request_stream(self, envelope: E2AEnvelope) -> AsyncIterator[AgentResponseChunk]:
        async with aclosing(self._router.send_request_stream(envelope)) as stream:
            async for chunk in stream:
                yield chunk
