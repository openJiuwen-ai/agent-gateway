# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Fixed-target requests with optional envelope preparation and personal process recovery."""

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from websockets.exceptions import ConnectionClosed, InvalidHandshake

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
from agent_gateway.southbound.orchestration.static.router import (
    RoutePolicy,
    RouteRequest,
    StaticRouter,
)

logger = logging.getLogger(__name__)

# Operation params a cancel handler needs to tell requests apart and locate
# targets; ``CancelInput`` cannot carry them, so the trusted context keeps them.
_CANCEL_OPERATION_PARAMS = ("intent", "mode", "target_request_id", "target_team_id", "wait_for_stop")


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
                 restart_agentserver: RestartAgentServer | None = None,
                 prepare_envelope: Callable[[E2AEnvelope], Awaitable[None]] | None = None) -> None:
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
        from e2a.message import ReqMethod

        if str(envelope.method or "") == ReqMethod.CHAT_CANCEL.value:
            return await self._send_cancel_business(envelope, timeout=timeout)
        return await self._send_fixed_request(envelope, timeout=timeout)

    async def _send_fixed_request(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        async with self._resolved_target(envelope) as target:
            result = await self._transport.send_request(
                target,
                envelope,
                timeout=timeout,
            )
            return result.payload

    async def _send_cancel_business(self, envelope, *, timeout=None):
        from copy import deepcopy
        from dataclasses import replace
        from agent_gateway.extensions_v2.business_models import (
            AlreadyTerminal, BusinessContext, CancelInput, Cancelled, CancelNotFound, Rejected,
        )
        from agent_gateway.extensions_v2.business_runtime import invoke_business

        response = None
        native_result = None
        native_called = False
        native_error: BaseException | None = None
        source_params = dict(envelope.params) if isinstance(envelope.params, Mapping) else {}
        initial_run_id = source_params.get("run_id")
        initial_reason = str(source_params.get("reason") or "")

        async def execute_native(current):
            nonlocal response, native_result
            params_changed = current.run_id != initial_run_id or current.reason != initial_reason
            if params_changed:
                if current.run_id is not None and not isinstance(current.run_id, str):
                    return Rejected("INVALID_ARGUMENT", "run_id must be a string")
                if not isinstance(current.reason, str):
                    return Rejected("INVALID_ARGUMENT", "reason must be a string")
                params = deepcopy(source_params)
                if current.run_id != initial_run_id:
                    if current.run_id is None:
                        params.pop("run_id", None)
                    else:
                        params["run_id"] = current.run_id
                if current.reason != initial_reason:
                    params["reason"] = current.reason
                # The pinned context cannot change the session, so the envelope
                # session and its params are not rewritten here.
                rewritten = replace(envelope, params=params)
            else:
                rewritten = envelope
            response = await self._send_fixed_request(rewritten, timeout=timeout)
            payload = response.payload if isinstance(response.payload, dict) else {}
            if not response.ok or payload.get("success") is False:
                native_result = Rejected(str(payload.get("code") or "CANCEL_REJECTED"),
                                         str(payload.get("error") or "cancel rejected"))
            # AgentServer does not currently return these two keys.
            elif payload.get("already_terminal"):
                native_result = AlreadyTerminal(current.run_id)
            elif payload.get("not_found"):
                native_result = CancelNotFound(current.run_id)
            else:
                # A queued or unconfirmed stop stays visible to handlers.
                native_result = Cancelled(({
                    "session_id": current.context.session_id,
                    "run_id": current.run_id,
                    "queued": payload.get("queued") is True,
                    "stop_confirmed": payload.get("stop_confirmed"),
                    "outcome": payload.get("outcome"),
                },))
            return native_result

        async def native(current):
            nonlocal native_result, native_called, native_error
            if native_called:
                # ``ops.gateway.cancel`` bypasses the runtime result cache, so a
                # second native call would send a second cancel to AgentServer.
                if native_error is not None:
                    raise native_error
                return native_result
            native_called = True
            try:
                native_result = await execute_native(current)
            except BaseException as exc:
                native_error = exc
                raise
            native_error = None
            return native_result

        value = CancelInput(
            BusinessContext(protocol=str(envelope.channel or "e2a"), phase="southbound_cancel",
                            principal_id=str(envelope.user_id or "").strip() or None,
                            session_id=envelope.session_id,
                            attributes={key: source_params[key] for key in _CANCEL_OPERATION_PARAMS
                                        if key in source_params}),
            source="static_router", request_id=str(envelope.request_id or ""),
            run_id=initial_run_id, reason=initial_reason,
        )
        if self._is_cancel_intent(envelope):
            result = await invoke_business("gateway.southbound_cancel", value, native)
        else:
            # Pause, resume, supplement and organization stop reuse
            # chat.interrupt with their own operation params: they never
            # become a cancel event and keep the plain native path.
            result = await native(value)
        if result is native_result and response is not None:
            return response
        if not isinstance(result, (Cancelled, AlreadyTerminal, CancelNotFound, Rejected)):
            result = Rejected("INVALID_ARGUMENT", "unsupported cancel result")
        if isinstance(result, Rejected):
            return AgentResponse(request_id=str(envelope.request_id or ""), channel_id=str(envelope.channel or ""),
                                 ok=False, payload={"code": result.code, "error": result.message})
        payload = {"event_type": "chat.interrupt_result", "success": True,
                   "session_id": str(envelope.session_id or "")}
        if isinstance(result, AlreadyTerminal):
            payload["already_terminal"] = True
        elif isinstance(result, CancelNotFound):
            payload["not_found"] = True
        else:
            targets = result.targets
            if not isinstance(targets, (list, tuple)) or not all(isinstance(target, Mapping) for target in targets):
                return AgentResponse(request_id=str(envelope.request_id or ""),
                                     channel_id=str(envelope.channel or ""), ok=False,
                                     payload={"code": "INVALID_ARGUMENT", "error": "invalid cancel targets"})
            payload["cancelled_runs"] = [dict(target) for target in targets]
        # A rewritten result keeps the AgentServer verdict so downstream consumers
        # can still confirm the stop.
        verdict = response.payload if response is not None and isinstance(response.payload, Mapping) else {}
        for key in ("intent", "target_request_id", "stop_confirmed", "work_stopped",
                    "outcome", "message", "has_active_task", "resumable", "cancelled_tools"):
            if key in verdict:
                payload[key] = verdict[key]
        target_request_id = value.context.attributes.get("target_request_id")
        if payload.get("target_request_id") is None and isinstance(target_request_id, str) and target_request_id:
            # A handler may take over without calling native; AG-UI matches
            # targeted cancels by the request id from the trusted request.
            payload["target_request_id"] = target_request_id
        return AgentResponse(request_id=str(envelope.request_id or ""), channel_id=str(envelope.channel or ""),
                             ok=True, payload=payload)

    @staticmethod
    def _is_cancel_intent(envelope: E2AEnvelope) -> bool:
        """Only a plain cancel request may enter ``gateway.southbound_cancel``.

        Pause, resume, supplement and organization stop reuse the same
        chat.interrupt protocol and keep their own operation params.
        """
        params = envelope.params if isinstance(envelope.params, Mapping) else {}
        if params.get("organization_owner_stop") is True or params.get("organization_stop") is True:
            return False
        intent = params.get("intent")
        if intent is None:
            return True
        return isinstance(intent, str) and intent.strip().lower() == "cancel"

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
