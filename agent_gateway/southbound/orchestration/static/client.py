# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fixed-target requests and optional recovery for personal AgentServer."""

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from agent_gateway.extensions_v2.business_models import TargetSpec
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
from agent_gateway.southbound.data.transport import AgentDataTransport, StaticWebSocketTransport
from agent_gateway.southbound.data.websocket import RequestNotSentError
from agent_gateway.southbound.orchestration.client import SouthboundAgentClient
from agent_gateway.southbound.orchestration.static.router import (
    RoutePolicy,
    RouteRequest,
    StaticRouter,
)

logger = logging.getLogger(__name__)


def _handshake_status(exc: InvalidHandshake) -> int | None:
    """Read the HTTP status from either WebSocket client implementation."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


class _PersonalRecovery:
    def __init__(self, transport: StaticWebSocketTransport, target: ConnectionTarget,
                 control: PersonalRecoveryControl, *, timeout: float = 60.0,
                 retry_interval: float = 0.25) -> None:
        self._transport = transport
        self._target = target
        self._control = control
        self._timeout = timeout
        self._retry_interval = retry_interval
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._phase: str | None = None
        self._snapshot: dict[str, Any] = {}
        transport.set_runtime_state_handler(self._observe, lambda: self.available)

    @property
    def available(self) -> bool:
        return not self._closed and self._phase not in {"restarting", "recovery_failed"}

    def status(self) -> dict[str, Any]:
        connected = self._transport.server_ready
        ready = self.available and self._transport.agent_ready
        phase = self._phase
        if phase is None and ready:
            phase = "ready"
        return {
            "agentserver_connected": connected,
            "runtime_ready": ready,
            "runtime_state": (
                self._snapshot.get("runtime_state", self._snapshot.get("readiness")) if connected else None
            ),
            "instance_state": self._snapshot.get("instance_state") if connected else None,
            "recovery_state": phase,
        }

    def _observe(self, payload: dict[str, Any], new_connection: bool) -> None:
        if self._closed:
            return
        if new_connection:
            self._snapshot.clear()
        if payload.get("instance_state") != "terminal_failed":
            self._snapshot.update(payload)
            return
        # Synchronous observation fences new calls before scheduling recovery.
        if self._snapshot.get("instance_state") == "terminal_failed":
            return
        self._snapshot.update(payload)
        if self._task is not None and not self._task.done():
            return
        instance = self._snapshot.get("agentserver_instance_id")
        self._phase = "restarting"
        self._task = asyncio.create_task(
            self._recover(instance if isinstance(instance, str) else None),
            name="personal-agentserver-recovery",
        )

    async def _recover(self, instance: str | None) -> None:
        try:
            async with asyncio.timeout(self._timeout):
                await self._control.recover(instance)
                await self._reconnect(instance)
                return
        except Exception:
            self._phase = "recovery_failed"
            logger.warning("Personal AgentServer recovery failed", exc_info=True)

        # A failed restart request can still have reached Swarm. Keep checking
        # the data plane without issuing another process operation.
        delay = 1.0
        while True:
            await asyncio.sleep(delay)
            try:
                async with asyncio.timeout(self._timeout):
                    await self._reconnect(instance)
                return
            except TimeoutError:
                delay = min(delay * 2, 30.0)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Personal AgentServer reconnect failed; retrying with backoff: %s", type(exc).__name__)
                delay = min(delay * 2, 30.0)

    async def _reconnect(self, instance: str | None) -> None:
        # Keep the current socket if it already belongs to a ready replacement.
        while True:
            while self._transport.socket_connected:
                current = self._snapshot.get("agentserver_instance_id")
                if (self._transport.agent_ready
                        and self._snapshot.get("instance_state") != "terminal_failed"
                        and (instance is None or (isinstance(current, str) and current != instance))):
                    self._phase = None
                    return
                await asyncio.sleep(self._retry_interval)
            await self._transport.disconnect(self._target)
            try:
                await self._transport.connect(self._target)
            except InvalidHandshake as exc:
                status = _handshake_status(exc)
                if status is not None and status < 500:
                    raise  # Leave the fast retry loop; recovery will back off.
                await asyncio.sleep(self._retry_interval)
            except (OSError, ConnectionClosed):
                await asyncio.sleep(self._retry_interval)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


class StaticAgentClient(SouthboundAgentClient):
    """Fixed-target orchestration using an immutable AgentServer target."""

    agent_client_mode = "websocket"
    requires_initial_connection = True

    def __init__(self, control: StaticControl, router: RoutePolicy, transport: StaticWebSocketTransport,
                 *, shared_directory_layout: bool = False,
                 restart_agentserver: RestartAgentServer | None = None) -> None:
        self._control = control
        self._router = router
        self._transport = transport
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
    async def _execution_transport(self, target: ConnectionTarget) -> AsyncIterator[AgentDataTransport]:
        # A custom target must never reuse the configured socket.
        if not isinstance(self._router, StaticRouter) or target == self._control.get_target():
            yield self._transport
            return
        transport = AgentDataTransport()
        try:
            await transport.start()
            yield transport
        finally:
            await transport.close()

    async def _send_request_native(
        self, envelope: E2AEnvelope, *, timeout: float | None = None, target_spec: TargetSpec | None = None,
    ) -> AgentResponse:
        from e2a.message import ReqMethod

        if str(envelope.method or "") == ReqMethod.CHAT_CANCEL.value:
            return await self._send_cancel_business(envelope, timeout=timeout, target_spec=target_spec)
        return await self._send_fixed_request(envelope, timeout=timeout, target_spec=target_spec)

    async def _send_cancel_business(self, envelope, *, timeout=None, target_spec=None):
        from agent_gateway.extensions_v2.business_models import (
            AlreadyTerminal, CancelInput, Cancelled, CancelNotFound, Rejected,
        )
        from agent_gateway.extensions_v2.business_runtime import invoke_business

        response = None
        native_result = None

        async def native(current):
            nonlocal response, native_result
            params = deepcopy(envelope.params)
            params["reason"] = current.reason
            if current.run_id is None:
                params.pop("run_id", None)
            else:
                params["run_id"] = current.run_id
            if "session_id" in params:
                params["session_id"] = current.context.session_id
            rewritten = replace(envelope, session_id=current.context.session_id, params=params)
            response = await self._send_fixed_request(rewritten, timeout=timeout, target_spec=target_spec)
            payload = response.payload if isinstance(response.payload, dict) else {}
            if not response.ok or payload.get("success") is False:
                native_result = Rejected(str(payload.get("code") or "CANCEL_REJECTED"),
                                         str(payload.get("error") or "cancel rejected"))
            elif payload.get("already_terminal"):
                native_result = AlreadyTerminal(current.run_id)
            elif payload.get("not_found"):
                native_result = CancelNotFound(current.run_id)
            else:
                native_result = Cancelled(({"session_id": current.context.session_id,
                                            "run_id": current.run_id},))
            return native_result

        from agent_gateway.extensions_v2.business_models import BusinessContext

        result = await invoke_business(
            "gateway.southbound_cancel",
            CancelInput(BusinessContext(protocol="e2a", phase="southbound_cancel",
                                        session_id=envelope.session_id),
                        source="static_router", request_id=str(envelope.request_id or ""),
                        run_id=envelope.params.get("run_id"), reason=str(envelope.params.get("reason") or "")),
            native,
        )
        if isinstance(result, Rejected):
            return AgentResponse(request_id=str(envelope.request_id or ""), channel_id=str(envelope.channel or ""),
                                 ok=False, payload={"code": result.code, "error": result.message})
        if result is native_result and response is not None:
            return response
        payload = {"event_type": "chat.interrupt_result", "success": True,
                   "session_id": str(envelope.session_id or "")}
        if isinstance(result, AlreadyTerminal):
            payload["already_terminal"] = True
        elif isinstance(result, CancelNotFound):
            payload["not_found"] = True
        elif isinstance(result, Cancelled):
            payload["cancelled_runs"] = list(result.targets)
        return AgentResponse(request_id=str(envelope.request_id or ""), channel_id=str(envelope.channel or ""),
                             ok=True, payload=payload)

    async def _send_fixed_request(
        self, envelope: E2AEnvelope, *, timeout: float | None = None, target_spec: TargetSpec | None = None,
    ) -> AgentResponse:
        self._check_recovery()
        async with self._router.resolve(RouteRequest(envelope, allow_create=False, target_spec=target_spec)) as route:
            try:
                async with self._execution_transport(route.targets[0]) as transport:
                    result = await transport.send_request(route.targets[0], envelope, timeout=timeout)
            except TransportError as exc:
                if exc.__cause__ is not None:
                    raise exc.__cause__
                raise
            return result.payload

    async def _send_request_stream_native(
        self, envelope: E2AEnvelope, *, target_spec: TargetSpec | None = None,
    ) -> AsyncIterator[AgentResponseChunk]:
        self._check_recovery()
        async with self._router.resolve(RouteRequest(envelope, allow_create=False, target_spec=target_spec)) as route:
            try:
                async with self._execution_transport(route.targets[0]) as transport:
                    async with aclosing(transport.send_request_stream(route.targets[0], envelope)) as stream:
                        async for result in stream:
                            yield result.payload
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


def build_static_client(
    uri: str, *, shared_directory_layout: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
) -> SouthboundAgentClient:
    target = ConnectionTarget(TransportKind.WEBSOCKET, uri)
    control = FixedTargetControl(target)
    return StaticAgentClient(
        control, StaticRouter(control), StaticWebSocketTransport(target, ssl_context=ssl_context),
        shared_directory_layout=shared_directory_layout, restart_agentserver=restart_agentserver,
    )
