# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Common client capabilities and deployment assembly."""

from __future__ import annotations

import ssl
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from agent_gateway.southbound.orchestration.mode import resolve_agent_server_client
from agent_gateway.southbound.client import AgentServerClient, SouthboundAgentClient as SouthboundAgentClient
from agent_gateway.southbound.control.local import RestartAgentServer

if TYPE_CHECKING:
    from e2a.models import E2AEnvelope

    from agent_gateway.startup.deployment_profile import DeploymentProfile


def resolve_envelope_preparer() -> Callable[[E2AEnvelope], Awaitable[None]] | None:
    """Select outbound E2A preparation without loading enterprise capabilities for personal deployments."""
    from agent_gateway.enterprise.edition import is_enterprise

    if not is_enterprise():
        return None
    from agent_gateway.enterprise.capabilities.experts.outbound_packages import stamp_expert_packages

    return stamp_expert_packages


def assemble_client(
    extension: Any, *, profile: DeploymentProfile, uri: str,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
) -> AgentServerClient:
    """Reuse extension-owned clients and select the profile-declared fixed deployment.

    Preserve extension-declared layout capabilities, except for the legacy
    WebSocket client whose layout is determined by the deployment profile.
    """
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient
    from agent_gateway.startup.deployment_profile import fixed_client_shared_directory_layout

    shared_directory_layout = (
        fixed_client_shared_directory_layout(profile)
        if extension is None
        else profile.shared_directory_layout
    )

    def websocket_factory() -> AgentServerClient:
        if not profile.is_enterprise:
            from agent_gateway.southbound.orchestration.static.client import build_static_client

            return build_static_client(
                uri, shared_directory_layout=shared_directory_layout,
                ssl_context=ssl_context, restart_agentserver=restart_agentserver,
            )
        client = WebSocketAgentServerClient(
            ping_interval=20.0, ping_timeout=600.0, ssl_context=ssl_context,
        )
        client.shared_directory_layout = shared_directory_layout
        return client

    client = resolve_agent_server_client(
        extension, mode=profile.client_mode, websocket_factory=websocket_factory,
    )
    if extension is not None and isinstance(client, WebSocketAgentServerClient):
        client.shared_directory_layout = shared_directory_layout
    return client


async def start_client(
    client: AgentServerClient,
    uri: str,
    *,
    connect_with_retry: Callable[..., Awaitable[None]],
    max_retries: int,
    interval: float,
    requires_initial_connection: bool | None = None,
) -> None:
    """Start the assembled client, including older duck-typed extensions."""
    start = getattr(client, "start", None)
    if callable(start):
        await start(uri, connect_with_retry=connect_with_retry, max_retries=max_retries, interval=interval)
        return
    if requires_initial_connection is None:
        requires_initial_connection = getattr(client, "requires_initial_connection", False) is True
    if requires_initial_connection:
        await connect_with_retry(client, uri, max_retries=max_retries, interval=interval)
    else:
        await client.connect("")
