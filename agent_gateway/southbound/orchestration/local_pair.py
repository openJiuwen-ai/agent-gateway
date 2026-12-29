# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deterministic multi-instance local AgentServer client sharding for static enterprise deployments."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import aclosing
from typing import Any
from urllib.parse import urlsplit

from agent_gateway.common.request_identity import web_routing_identity
from agent_gateway.southbound.client import SouthboundAgentClient


class LocalAgentPair(SouthboundAgentClient):
    """Shard web user requests deterministically across N local AgentServer WebSocket backends."""

    agent_client_mode = "websocket"
    requires_initial_connection = True

    def __init__(self, *clients: Any) -> None:
        if len(clients) < 2:
            raise ValueError("LocalAgentPair requires at least two backend clients")
        self._clients = tuple(clients)

    def _owner(self, envelope: Any) -> Any:
        user = envelope.user_id or web_routing_identity(envelope.channel_context or {}).get("user_id")
        if not user or envelope.channel != "web":
            return self._clients[0]
        idx = hashlib.sha256(str(user).encode("utf-8")).digest()[0] % len(self._clients)
        return self._clients[idx]

    async def connect(self, uri: str) -> None:
        address = urlsplit(uri)
        if address.port is None or address.scheme not in {"ws", "wss"}:
            raise ValueError("Local AgentServer pair requires explicit ws/wss port")
        host_part = address.netloc.rsplit(":", 1)[0]
        targets = [
            uri if idx == 0 else address._replace(netloc=f"{host_part}:{address.port + idx}").geturl()
            for idx in range(len(self._clients))
        ]
        try:
            for client, target in zip(self._clients, targets, strict=True):
                await client.connect(target)
        except BaseException:
            await self.disconnect()
            raise

    async def disconnect(self) -> None:
        await asyncio.gather(*(client.disconnect() for client in self._clients))

    @property
    def server_ready(self) -> bool:
        return all(client.server_ready for client in self._clients)

    @property
    def agent_ready(self) -> bool:
        return all(client.agent_ready for client in self._clients)

    @property
    def can_reconnect(self) -> bool:
        return any(client.can_reconnect for client in self._clients)

    def set_server_push_handler(self, handler: Any) -> None:
        for client in self._clients:
            client.set_server_push_handler(handler)

    def set_or_update_server_config(self, *, config: Any, env: Any = None) -> None:
        for client in self._clients:
            client.set_or_update_server_config(config=config, env=env)

    async def update_channel_config(self, channels: Any) -> bool:
        return all(await asyncio.gather(*(client.update_channel_config(channels) for client in self._clients)))

    async def send_request(self, envelope: Any, *, timeout: float | None = None) -> Any:
        return await self._owner(envelope).send_request(envelope, timeout=timeout)

    async def send_request_stream(self, envelope: Any):
        async with aclosing(self._owner(envelope).send_request_stream(envelope)) as stream:
            async for chunk in stream:
                yield chunk

    async def _send_request_native(self, envelope: Any, *, timeout: float | None = None) -> Any:
        return await self.send_request(envelope, timeout=timeout)

    async def _send_request_stream_native(self, envelope: Any):
        async with aclosing(self.send_request_stream(envelope)) as stream:
            async for chunk in stream:
                yield chunk
