# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fixed-target requests with optional envelope preparation and personal process recovery."""

import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.southbound.contracts import (
    ConnectionTarget,
    PushEvent,
    TransportError,
    TransportKind,
)
from agent_gateway.southbound.control.interfaces import StaticControl
from agent_gateway.southbound.control.local import (
    FixedTargetControl,
    PersonalRecoveryControl,
    RestartAgentServer,
)
from agent_gateway.southbound.data.transport import StaticWebSocketTransport
from agent_gateway.southbound.data.websocket import RequestNotSentError
from agent_gateway.southbound.client import SouthboundAgentClient
from agent_gateway.southbound.orchestration.route_policy import RoutePolicy
from agent_gateway.southbound.orchestration.static.recovery import _PersonalRecovery
from agent_gateway.southbound.orchestration.static.router import (
    RouteRequest,
    RouteSelection,
    StaticRouter,
)


class StaticAgentClient(SouthboundAgentClient):
    """Fixed-target orchestration using an immutable AgentServer target."""

    agent_client_mode = "websocket"
    requires_initial_connection = True

    def __init__(
        self,
        control: StaticControl,
        router: RoutePolicy[RouteRequest, RouteSelection],
        transport: StaticWebSocketTransport,
        *,
        shared_directory_layout: bool = False,
        restart_agentserver: RestartAgentServer | None = None,
        prepare_envelope: Callable[[E2AEnvelope], Awaitable[None]] | None = None,
    ) -> None:
        self._control = control
        self._router = router
        self._transport = transport
        self._prepare_envelope = prepare_envelope
        self.shared_directory_layout = shared_directory_layout
        self._lifecycle = (
            _PersonalRecovery(transport, control.get_target(), PersonalRecoveryControl(restart_agentserver))
            if restart_agentserver is not None else None
        )

    def lifecycle_status(self) -> dict[str, Any] | None:
        return self._lifecycle.status() if self._lifecycle else None

    @property
    def _lifecycle_available(self) -> bool:
        return self._lifecycle is None or self._lifecycle.available

    def _check_recovery(self) -> None:
        if not self._lifecycle_available:
            raise RequestNotSentError("AgentServer unavailable during lifecycle recovery")

    @asynccontextmanager
    async def _resolved_target(
        self,
        envelope: E2AEnvelope,
    ) -> AsyncIterator[ConnectionTarget]:
        self._check_recovery()
        async with self._router.resolve(
            RouteRequest(envelope, allow_create=False)
        ) as route:
            # Prepare only the final envelope that business dispatch sends to the fixed target.
            if self._prepare_envelope is not None:
                await self._prepare_envelope(envelope)
            try:
                yield route.targets[0]
            except TransportError as exc:
                if exc.__cause__ is not None:
                    raise exc.__cause__
                raise

    @property
    def server_ready(self) -> bool:
        return self._lifecycle_available and self._transport.server_ready

    @property
    def agent_ready(self) -> bool:
        return self._lifecycle_available and self._transport.agent_ready

    @property
    def can_reconnect(self) -> bool:
        return self._lifecycle_available and self._transport.can_reconnect

    async def connect(self, uri: str) -> None:
        target = self._control.get_target()
        if uri != target.endpoint:
            raise ValueError("connection URL does not match the configured AgentServer")
        await self._transport.start()
        try:
            await self._transport.connect(target)
        except BaseException:
            await self._transport.close()
            raise

    async def disconnect(self) -> None:
        if self._lifecycle is not None:
            await self._lifecycle.close()
        await self._transport.close()

    def set_or_update_server_config(self, *, config: dict[str, Any],
                                    env: dict[str, str] | None = None) -> None:
        """The fixed local AgentServer does not consume config snapshots."""

    def set_server_push_handler(self, handler: Callable[[dict[str, Any]], Awaitable[None]] | None) -> None:
        if handler is None:
            self._transport.set_push_handler(None)
            return

        async def receive(event: PushEvent) -> None:
            await handler(event.payload)

        self._transport.set_push_handler(receive)

    async def _send_request_native(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        async with self._resolved_target(envelope) as target:
            result = await self._transport.send_request(
                target,
                envelope,
                timeout=timeout,
            )
            return result.payload

    async def _send_request_stream_native(self, envelope: E2AEnvelope) -> AsyncIterator[AgentResponseChunk]:
        async with (
            self._resolved_target(envelope) as target,
            aclosing(self._transport.send_request_stream(target, envelope)) as stream,
        ):
            async for result in stream:
                yield result.payload


def build_static_client(
    uri: str, *, shared_directory_layout: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
    prepare_envelope: Callable[[E2AEnvelope], Awaitable[None]] | None = None,
) -> SouthboundAgentClient:
    target = ConnectionTarget(TransportKind.WEBSOCKET, uri)
    control = FixedTargetControl(target)
    return StaticAgentClient(
        control, StaticRouter(control), StaticWebSocketTransport(target, ssl_context=ssl_context),
        shared_directory_layout=shared_directory_layout, restart_agentserver=restart_agentserver,
        prepare_envelope=prepare_envelope,
    )
