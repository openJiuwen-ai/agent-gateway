# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Target-oriented data-plane adapter for the extracted connection engines."""

from __future__ import annotations

import ssl
from contextlib import aclosing
from typing import TYPE_CHECKING, AsyncIterator, Callable

from e2a.models import E2AEnvelope
from agent_gateway.southbound.contracts import (
    ConnectionTarget, DeliveryState, Source, Sourced, StreamResult,
    TransportError, TransportKind, UnaryResult,
)
from agent_gateway.southbound.data.connection_pool import ConnectionPool
from agent_gateway.southbound.data.interfaces import PushHandler
from agent_gateway.southbound.data.push_hub import sourced_push_handler
from agent_gateway.southbound.data.websocket import DuplicateRequestIdError, RequestNotSentError, WebSocketConnection

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile

    from agent_gateway.southbound.data.http_sse import HttpSseConnection

    Connection = WebSocketConnection | HttpSseConnection


class AgentDataTransport:
    """No platform lookup, request replay or business retry decisions."""

    def __init__(
        self,
        *,
        websocket_factory: Callable[[], WebSocketConnection] = WebSocketConnection,
        link_profile: LinkProfile | None = None,
    ) -> None:
        self._websocket_factory = websocket_factory
        self._link_profile = link_profile
        self._pool = ConnectionPool(self._open, self._disconnect)

    async def start(self) -> None:
        await self._pool.start()

    async def _open(self, target: ConnectionTarget) -> Connection:
        if target.transport is TransportKind.WEBSOCKET:
            if target.binding is not None:
                raise ValueError("WebSocket binding is not supported by this connection engine")
            client = self._websocket_factory()
        elif target.transport is TransportKind.HTTP_SSE:
            from agent_gateway.southbound.data.http_sse import HttpSseConnection

            profile = self._link_profile
            binding = target.binding
            if binding is not None and (
                profile is None
                or binding.mtls_deployment_id != profile.mtls_deployment_id
                or binding.mtls_binding_id != profile.mtls_binding_id
                or binding.mtls_binding_epoch != profile.mtls_binding_epoch
            ):
                raise ValueError("target binding does not match configured identity")
            client = HttpSseConnection(link_profile=profile, extra_headers=dict(target.headers))
        else:
            raise ValueError("unsupported agent transport")
        try:
            if isinstance(client, WebSocketConnection):
                await client.connect(target.endpoint, extra_headers=dict(target.headers))
            else:
                await client.connect(target.endpoint)
            return client
        except BaseException:
            await client.disconnect()
            raise

    @staticmethod
    async def _disconnect(client: Connection) -> None:
        await client.disconnect()

    async def connect(self, target: ConnectionTarget) -> None:
        await self._pool.get(target)

    async def disconnect(self, target: ConnectionTarget) -> None:
        await self._pool.disconnect(target)

    async def close(self) -> None:
        await self._pool.close()

    @staticmethod
    def _source(target: ConnectionTarget, envelope: E2AEnvelope) -> Source:
        return Source(target, str(envelope.request_id or "") or None,
                      str(envelope.session_id or "") or None)

    async def _get_for_request(self, target: ConnectionTarget, source: Source) -> Connection:
        try:
            return await self._pool.get(target)
        except Exception as exc:
            raise TransportError("connection setup failed", delivery=DeliveryState.NOT_SENT,
                                 source=source) from exc

    @staticmethod
    def _failure(exc: Exception, source: Source) -> TransportError:
        state = DeliveryState.MAY_HAVE_EXECUTED
        if isinstance(exc, (DuplicateRequestIdError, RequestNotSentError)):
            state = DeliveryState.NOT_SENT
        return TransportError("request transport failed", delivery=state, source=source)

    async def send_request(self, target: ConnectionTarget, envelope: E2AEnvelope,
                           *, timeout: float | None = None) -> UnaryResult:
        source = self._source(target, envelope)
        client = await self._get_for_request(target, source)
        try:
            if target.transport is TransportKind.HTTP_SSE:
                payload = await client.send_request(envelope, base_url=target.endpoint, timeout=timeout)
            else:
                payload = await client.send_request(envelope, timeout=timeout)
        except Exception as exc:
            raise self._failure(exc, source) from exc
        return Sourced(payload, source)

    async def send_request_stream(self, target: ConnectionTarget,
                                  envelope: E2AEnvelope) -> AsyncIterator[StreamResult]:
        source = self._source(target, envelope)
        client = await self._get_for_request(target, source)
        try:
            if target.transport is TransportKind.HTTP_SSE:
                iterator = client.send_request_stream(envelope, base_url=target.endpoint)
            else:
                iterator = client.send_request_stream(envelope)
            async with aclosing(iterator) as stream:
                async for chunk in stream:
                    yield Sourced(chunk, Source(target, str(chunk.request_id or "") or source.request_id,
                                                source.session_id))
        except Exception as exc:
            raise self._failure(exc, source) from exc

    async def subscribe(self, target: ConnectionTarget, handler: PushHandler) -> None:
        client = await self._pool.get(target)
        client.set_server_push_handler(sourced_push_handler(target, handler))
        if target.transport is TransportKind.HTTP_SSE:
            try:
                await client.wait_push_ready()
            except BaseException:
                await client.stop_push()
                raise

    async def unsubscribe(self, target: ConnectionTarget) -> None:
        client = self._pool.peek(target)
        if client is not None:
            await client.stop_push()


class StaticWebSocketTransport(AgentDataTransport):
    """One fixed WebSocket connection with synchronous readiness and push hooks."""

    def __init__(self, target: ConnectionTarget, *, ping_interval: float = 20.0,
                 ping_timeout: float = 600.0,
                 ssl_context: ssl.SSLContext | None = None) -> None:
        self._target = target
        self._connection = WebSocketConnection(
            ping_interval=ping_interval, ping_timeout=ping_timeout, ssl_context=ssl_context,
        )
        super().__init__(websocket_factory=lambda: self._connection)

    async def _open(self, target: ConnectionTarget) -> Connection:
        if target != self._target:
            raise ValueError("transport target does not match the configured AgentServer")
        return await super()._open(target)

    @property
    def server_ready(self) -> bool:
        return self._connection.server_ready

    @property
    def agent_ready(self) -> bool:
        return self._connection.agent_ready

    @property
    def can_reconnect(self) -> bool:
        return self._connection.can_reconnect

    @property
    def socket_connected(self) -> bool:
        return self._connection.socket_connected

    def set_runtime_state_handler(self, handler: Callable[[dict, bool], None],
                                  admit_request: Callable[[], bool]) -> None:
        self._connection.runtime_state_handler = handler
        self._connection.admit_request = admit_request

    def set_push_handler(self, handler: PushHandler | None) -> None:
        self._connection.set_server_push_handler(
            sourced_push_handler(self._target, handler) if handler is not None else None,
        )
