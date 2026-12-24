# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-owned synchronization of the enabled channels with AgentServer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from e2a.gateway_normalize import e2a_from_agent_fields

from agent_gateway.common.protocol_methods import ReqMethod

if TYPE_CHECKING:
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.southbound.client import AgentServerClient

logger = logging.getLogger("gateway")


class AgentPrewarmSync:
    """Share one debounce across startup, channel changes and local saves."""

    def __init__(
        self,
        client: AgentServerClient,
        channel_manager: ChannelManager,
        *,
        enabled: Callable[[], bool],
        excluded_channels: frozenset[str],
    ) -> None:
        self._client = client
        self._channel_manager = channel_manager
        self._enabled = enabled
        self._excluded_channels = excluded_channels
        self._periodic: asyncio.Task[None] | None = None
        self._pending: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._periodic is None and self._enabled():
            self._periodic = asyncio.create_task(self._run_periodic(), name="agent-prewarm-periodic-sync")

    def schedule(self, name: str, *, delay_seconds: float = 1.0) -> None:
        if not self._enabled():
            return
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()
        self._pending = asyncio.create_task(self._run_delayed(delay_seconds), name=name)

    async def stop(self) -> None:
        for task in (self._pending, self._periodic):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _run_periodic(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self._sync()

    async def _run_delayed(self, delay_seconds: float) -> None:
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(max(0.0, delay_seconds))
            await self._sync()

    async def _sync(self) -> None:
        # The switch and registrations can change while a sync is waiting.
        if not self._enabled():
            return
        try:
            channels = {
                channel for channel in self._channel_manager.enabled_channels
                if channel.lower() not in self._excluded_channels
            }
            envelope = e2a_from_agent_fields(
                request_id=f"agent-prewarm-sync-{uuid4().hex[:8]}",
                channel_id="",
                req_method=ReqMethod.AGENT_PREWARM_SYNC,
                params={"enabled_channels": sorted(channels)},
            )
            response = await self._client.send_request(envelope)
            if not getattr(response, "ok", False):
                logger.warning(
                    "[App] agent.prewarm.sync failed (non-fatal): agent.prewarm.sync rejected: %s",
                    getattr(response, "payload", None),
                )
        except Exception as exc:  # noqa: BLE001 - prewarming must not block Gateway configuration
            logger.warning("[App] agent.prewarm.sync failed (non-fatal): %s", exc)
