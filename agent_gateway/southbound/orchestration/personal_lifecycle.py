# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Terminal-event recovery for one fixed personal AgentServer deployment."""

import asyncio
import logging
from typing import Any, Awaitable, Callable

from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatusCode

from agent_gateway.southbound.contracts import ConnectionTarget
from agent_gateway.southbound.data.transport import StaticWebSocketTransport

logger = logging.getLogger(__name__)

# The deployment adapter accepts a recovery request for the observed instance.
# It owns idempotency and the order of stopping and starting the process.
RestartAgentServer = Callable[[str | None], Awaitable[None]]


class PersonalLifecycle:
    def __init__(self, transport: StaticWebSocketTransport, target: ConnectionTarget,
                 restart: RestartAgentServer, *, timeout: float = 60.0,
                 retry_interval: float = 0.25) -> None:
        self._transport = transport
        self._target = target
        self._restart = restart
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
                await self._restart(instance)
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
            except Exception:
                logger.warning("Personal AgentServer reconnect stopped", exc_info=True)
                return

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
            except InvalidStatusCode as exc:
                if exc.status_code < 500:
                    raise
                await asyncio.sleep(self._retry_interval)
            except (OSError, ConnectionClosed, InvalidHandshake):
                await asyncio.sleep(self._retry_interval)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
