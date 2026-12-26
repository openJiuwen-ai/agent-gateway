# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Common client capabilities and deployment assembly."""

from __future__ import annotations

import os
import ssl
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from agent_gateway.southbound.orchestration.mode import resolve_agent_server_client
from agent_gateway.southbound.client import AgentServerClient, SouthboundAgentClient as SouthboundAgentClient
from agent_gateway.southbound.control.local import RestartAgentServer

if TYPE_CHECKING:
    from e2a.models import E2AEnvelope

    from agent_gateway.startup.deployment_profile import DeploymentProfile


def resolve_envelope_preparer(*, enterprise: bool | None = None) -> Callable[[E2AEnvelope], Awaitable[None]] | None:
    """Prefer the finalized profile. Managed extensions can also be constructed without one."""
    if enterprise is None:
        from agent_gateway.enterprise.edition import is_enterprise

        enterprise = is_enterprise()
    if not enterprise:
        return None
    from agent_gateway.enterprise.capabilities.experts.outbound_packages import stamp_expert_packages

    return stamp_expert_packages


def assemble_client(
    extension: Any, *, profile: DeploymentProfile, uri: str,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
) -> AgentServerClient:
    """Keep extension clients intact and build a fixed client only for direct connections."""

    def websocket_factory() -> AgentServerClient:
        from agent_gateway.southbound.orchestration.static.client import build_static_client
        from agent_gateway.startup.deployment_profile import fixed_client_shared_directory_layout

        return build_static_client(
            uri, shared_directory_layout=fixed_client_shared_directory_layout(profile),
            ssl_context=ssl_context,
            restart_agentserver=None if profile.is_enterprise else restart_agentserver,
            prepare_envelope=resolve_envelope_preparer(enterprise=profile.is_enterprise),
        )

    client = resolve_agent_server_client(
        extension, mode=profile.client_mode, websocket_factory=websocket_factory,
    )
    raw_instances = (os.getenv("AGENT_GATEWAY_LOCAL_AGENTSERVER_INSTANCES") or "1").strip()
    try:
        instances = int(raw_instances)
    except ValueError as exc:
        raise ValueError("AGENT_GATEWAY_LOCAL_AGENTSERVER_INSTANCES must be an integer") from exc
    if profile.is_enterprise and instances > 1:
        if extension is not None or profile.client_mode not in {"", "websocket"}:
            raise ValueError("A local AgentServer pair requires direct WebSocket mode")
        from agent_gateway.southbound.orchestration.local_pair import LocalAgentPair

        return LocalAgentPair(client, *(websocket_factory() for _ in range(instances - 1)))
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
