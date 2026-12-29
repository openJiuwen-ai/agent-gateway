# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select, assemble and start the southbound client."""

from __future__ import annotations

import os
import ssl
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from agent_gateway.southbound.client import AgentServerClient, SouthboundAgentClient as SouthboundAgentClient
from agent_gateway.southbound.control.local import RestartAgentServer
from agent_gateway.southbound.orchestration.mode import AgentClientModeError, is_runtime_agent_client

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


def resolve_agent_server_client(
    extension: Any,
    *,
    mode: str,
    websocket_factory: Callable[[], Any],
) -> Any:
    """按环境变量选出往 Agent 发消息的客户端。

    没写、websocket，以及其他不是 http / runtime 的值：有扩展就用扩展，否则用 WebSocket。
    runtime：注册表里的客户端必须显式声明 agent_client_mode="runtime"，否则启动失败；
    扩展未加载、get_client() 返回空、客户端缺能力标记三种情况分别给出可定位的报错。
    http：没有单独的 HTTP 客户端，启动失败。
    """
    if mode == "http":
        raise AgentClientModeError(
            "GATEWAY_AGENT_CLIENT_MODE=http 不能启动：没有单独的 HTTP 客户端。"
            "发给 Pod 的网页请求由 runtime 客户端在内部完成，请改成 runtime 或 websocket。"
        )
    if mode == "runtime":
        if extension is None:
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，但 runtime 扩展包未加载，启动失败。"
                "请确认 runtime_management_extension 已放在扩展搜索目录里。"
            )
        client = extension.get_client()
        if client is None:
            metadata = getattr(extension, "metadata", None)
            label = str(getattr(metadata, "id", None) or type(extension).__name__)
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，runtime 扩展包已加载但没有返回客户端，启动失败。"
                f"扩展：{label}；请检查该扩展的 get_client() 实现。"
            )
        if not is_runtime_agent_client(client):
            raise AgentClientModeError(
                "GATEWAY_AGENT_CLIENT_MODE=runtime，但已加载的客户端没有声明 "
                f'agent_client_mode="runtime"，启动失败。客户端：{type(client).__name__}'
                f"（{type(client).__module__}）。这通常说明 gateway 与扩展版本不匹配："
                "请升级 runtime_management_extension，或确认该扩展就是 runtime 客户端。"
            )
        return client
    if extension is not None:
        return extension.get_client()
    return websocket_factory()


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
