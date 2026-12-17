# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Common client capabilities and deployment assembly."""

import ssl
from functools import partial
from typing import Any, Awaitable, Callable

from agent_gateway.southbound.orchestration.mode import resolve_agent_server_client
from agent_gateway.southbound.client import AgentServerClient, SouthboundAgentClient as SouthboundAgentClient
from agent_gateway.southbound.control.local import RestartAgentServer


def assemble_client(
    extension: Any, *, mode: str, enterprise: bool, uri: str,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
) -> AgentServerClient:
    """Reuse extension-owned clients and select the default fixed deployment.

    Preserve extension-declared layout capabilities, except for the legacy
    WebSocket client whose layout is determined by deployment assembly.
    """
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    def websocket_factory() -> AgentServerClient:
        if not enterprise:
            from agent_gateway.southbound.orchestration.static.client import build_static_client

            return build_static_client(
                uri, shared_directory_layout=True, ssl_context=ssl_context,
                restart_agentserver=restart_agentserver,
            )
        client = WebSocketAgentServerClient(
            ping_interval=20.0, ping_timeout=600.0, ssl_context=ssl_context,
        )
        client.shared_directory_layout = False
        return client

    client = resolve_agent_server_client(extension, mode=mode, websocket_factory=websocket_factory)
    if extension is not None and isinstance(client, WebSocketAgentServerClient):
        client.shared_directory_layout = False
    return client


async def start_client(
    client: AgentServerClient,
    uri: str,
    *,
    connect_with_retry: Callable[..., Awaitable[None]],
    max_retries: int,
    interval: float,
) -> None:
    """Start the assembled client, including older duck-typed extensions."""
    start = getattr(client, "start", None)
    if not callable(start):
        start = partial(AgentServerClient.start, client)
    await start(uri, connect_with_retry=connect_with_retry, max_retries=max_retries, interval=interval)
