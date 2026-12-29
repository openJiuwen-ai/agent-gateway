# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Recover the personal AgentServer and wait for a ready replacement connection."""

import asyncio
import logging
from typing import Any

from websockets.exceptions import ConnectionClosed, InvalidHandshake

from agent_gateway.southbound.contracts import ConnectionTarget
from agent_gateway.southbound.control.local import PersonalRecoveryControl
from agent_gateway.southbound.data.transport import StaticWebSocketTransport

# Keep recovery warnings under the original client logger.
logger = logging.getLogger("agent_gateway.southbound.orchestration.static.client")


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
