# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServerClient - 与 AgentServer 通信的客户端接口（南北向契约）。

本契约以 Gateway 为唯一实现；母仓 ``jiuwenswarm.common.client.agent_client``
保留转发别名。实现方（WebSocket / AgentOS Router 等）各自持有。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Awaitable, Callable

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope


def is_failed_agent_chunk(chunk: object) -> bool:
    """Recognize runtime, chat and legacy terminal errors without mutating the payload."""
    if getattr(chunk, "ok", True) is False:
        return True
    payload = getattr(chunk, "payload", None)
    if not isinstance(payload, dict):
        return False
    event = payload.get("event_type")
    return event in ("chat.error", "runtime.error") or (
        event in (None, "") and bool(getattr(chunk, "is_complete", False)) and "error" in payload
    )


class AgentServerClient(ABC):
    """Client contract for sending E2A requests to AgentServer."""

    async def start(
        self,
        uri: str,
        *,
        connect_with_retry: Callable[..., Awaitable[None]],
        max_retries: int,
        interval: float,
    ) -> None:
        """Initialize the client using its startup connection policy."""
        if getattr(self, "requires_initial_connection", False) is True:
            await connect_with_retry(self, uri, max_retries=max_retries, interval=interval)
        else:
            await self.connect("")

    @abstractmethod
    async def connect(self, uri: str) -> None:
        """Initialize the transport for the supplied target, if required."""
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """断开连接."""
        ...

    @abstractmethod
    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        """缓存或更新服务端配置快照，供自定义 client 后续使用."""
        ...

    @abstractmethod
    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        """发送 E2A 信封，等待完整响应.

        Args:
            envelope: E2A 信封.
            timeout: 等待响应的上限（秒）。``None`` 时使用客户端默认值。
                调用方可传入更大的值以覆盖默认上限（例如 cron 任务的
                ``timeout_seconds``），使任务自身的超时真正生效，而非被内层
                默认值提前截断.
        """
        ...

    async def update_channel_config(self, channels: dict[str, Any]) -> bool:
        """Synchronize selected channel settings with the target AgentServer."""
        from uuid import uuid4

        from e2a.message import ReqMethod

        response = await self.send_request(E2AEnvelope(
            request_id=uuid4().hex,
            channel="web",
            method=ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value,
            params={"channels": channels},
        ))
        return bool(getattr(response, "ok", False))

    @abstractmethod
    async def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        """发送 E2A 信封，流式接收响应."""
        ...


class SouthboundAgentClient(AgentServerClient):
    """Common northbound entry point with explicit deployment capabilities.

    agent_client_mode identifies the mode for application assembly and
    deployment configuration validation.
    Extension registration still validates configuration against extension IDs.

    shared_directory_layout indicates a shared single-user directory and is
    consumed during application business-policy selection.
    requires_initial_connection selects the fixed-target handshake policy
    used by AgentServerClient.start().
    managed_routing identifies managed per-user routing when selecting
    application policies.
    """

    agent_client_mode: str | None = None

    shared_directory_layout = False
    requires_initial_connection = False
    managed_routing = False


async def update_agent_channel_config(client: Any, channels: dict[str, Any]) -> bool:
    """Invoke the update contract, adapting clients from older extensions."""
    update = getattr(client, "update_channel_config", None)
    # Older managed extensions expose fanout without implementing the update
    # contract. Explicit overrides take precedence over this compatibility path.
    inherited_update = getattr(update, "__func__", None) is AgentServerClient.update_channel_config
    if not callable(update) or inherited_update:
        if getattr(client, "managed_routing", False) is True:
            fanout = getattr(client, "sync_channel_config", None)
            return bool(await fanout(channels)) if callable(fanout) else False
    if callable(update):
        return await update(channels)
    return await AgentServerClient.update_channel_config(client, channels)
