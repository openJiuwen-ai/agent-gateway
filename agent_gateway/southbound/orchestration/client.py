# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Common client capabilities and deployment assembly."""

import ssl
from typing import Any

from agent_gateway.agent_client_mode import resolve_agent_server_client
from agent_gateway.common.client.agent_client import AgentServerClient
from agent_gateway.southbound.control.local import RestartAgentServer


class SouthboundAgentClient(AgentServerClient):
    """Common northbound entry point with explicit deployment capabilities.

    agent_client_mode identifies the mode for application assembly and
    deployment configuration validation.
    Extension registration still validates configuration against extension IDs.

    shared_directory_layout indicates a shared single-user directory and is
    consumed during application business-policy selection.
    requires_initial_connection tells application.services to connect to the
    configured URI with retries during startup.
    managed_routing identifies managed per-user routing when selecting
    application policies.
    """

    agent_client_mode: str | None = None

    shared_directory_layout = False
    requires_initial_connection = False
    managed_routing = False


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
