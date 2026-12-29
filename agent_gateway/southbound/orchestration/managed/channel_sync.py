# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Synchronize channel settings with managed, built-in AgentServers."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from e2a.models import E2AEnvelope
from e2a.message import ReqMethod

from agent_gateway.southbound.orchestration.managed.agent_manager import BUILTIN_AGENT_TYPE, AgentRuntime

if TYPE_CHECKING:
    from e2a.agent_models import AgentResponse

    from agent_gateway.southbound.data.websocket import WebSocketConnection

logger = logging.getLogger("agent_gateway.extensions.agentos.agentos_router.router_client")
_INITIAL_FAILURE_LIMIT = 3


class ManagedChannelSync:
    """Track the current snapshot and delivery results for one managed client."""

    def __init__(
        self,
        send: Callable[[AgentRuntime, E2AEnvelope, WebSocketConnection | None], Awaitable[AgentResponse]],
    ) -> None:
        self._send = send
        self._select_snapshot: Callable[[Any], dict[str, Any]] | None = None
        self._merge_snapshot: Callable[..., dict[str, Any]] | None = None
        self._configured_channels: Any = None
        self._last_snapshot: dict[str, Any] = {}
        self._synced_sandboxes: set[str] = set()
        self._failures: dict[str, int] = {}
        self._generation = 0

    def bind(
        self,
        select_snapshot: Callable[[Any], dict[str, Any]],
        merge_snapshot: Callable[..., dict[str, Any]],
    ) -> None:
        self._select_snapshot = select_snapshot
        self._merge_snapshot = merge_snapshot

    def reset(self, configured_channels: Any) -> None:
        """Invalidate in-flight results and all delivery marks after a global save."""
        self._generation += 1
        self._configured_channels = configured_channels
        self._last_snapshot = {}
        self._synced_sandboxes.clear()
        self._failures.clear()

    def forget(self, sandbox_id: str) -> None:
        self._synced_sandboxes.discard(sandbox_id)
        self._failures.pop(sandbox_id, None)

    @staticmethod
    def _envelope(runtime: AgentRuntime, channels: dict[str, Any]) -> E2AEnvelope:
        envelope = E2AEnvelope(
            request_id=uuid.uuid4().hex,
            channel="web",
            user_id=runtime.info.user_id,
            method=ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value,
            params={"channels": channels},
        )
        runtime.attach_to_envelope(envelope)
        return envelope

    def _mark_synced(self, sandbox_id: str, generation: int) -> None:
        if sandbox_id and generation == self._generation:
            self._failures.pop(sandbox_id, None)
            self._synced_sandboxes.add(sandbox_id)

    def _record_failure(self, sandbox_id: str, generation: int) -> None:
        if generation != self._generation:
            return
        failures = self._failures.get(sandbox_id, 0) + 1
        self._failures[sandbox_id] = failures
        if failures == _INITIAL_FAILURE_LIMIT:
            logger.warning(
                "[ChannelSync] initial sync disabled after %d failures sandbox=%s",
                failures, sandbox_id,
            )

    async def ensure_current(self, runtime: AgentRuntime, ws_client: WebSocketConnection) -> None:
        """Send the full snapshot on the request's connection before first use."""
        if runtime.info.agent_type != BUILTIN_AGENT_TYPE or self._merge_snapshot is None:
            return
        sandbox_id = str(runtime.info.sandbox_id or "").strip()
        if not sandbox_id or sandbox_id in self._synced_sandboxes:
            return
        if self._failures.get(sandbox_id, 0) >= _INITIAL_FAILURE_LIMIT:
            return
        channels = self._merge_snapshot(self._configured_channels, self._last_snapshot)
        if not channels:
            return

        generation = self._generation
        envelope = self._envelope(runtime, channels)
        try:
            response = await self._send(runtime, envelope, ws_client)
        except Exception as exc:  # noqa: BLE001 - retry on the next request
            self._record_failure(sandbox_id, generation)
            logger.warning(
                "[ChannelSync] initial sync failed user=%s: %s",
                runtime.info.user_id, type(exc).__name__,
            )
            return
        if not getattr(response, "ok", False):
            self._record_failure(sandbox_id, generation)
            logger.warning("[ChannelSync] initial sync rejected user=%s", runtime.info.user_id)
            return
        self._mark_synced(sandbox_id, generation)

    async def broadcast(
        self,
        channels: Mapping[str, Any],
        *,
        list_agents: Callable[[], Awaitable[list[AgentRuntime]]],
    ) -> bool:
        """Send only changes to ready instances. Cache the full snapshot on success."""
        if not isinstance(channels, Mapping) or not channels:
            return False
        if self._select_snapshot is None or self._merge_snapshot is None:
            return False
        changes = self._select_snapshot(channels)
        if not changes:
            return False
        snapshot = self._merge_snapshot(self._configured_channels, self._last_snapshot, changes)
        if not snapshot:
            return False

        generation = self._generation
        try:
            runtimes = await list_agents()
        except Exception:  # noqa: BLE001
            logger.warning("[ChannelSync] cannot enumerate AgentOS runtimes", exc_info=True)
            return False
        targets = [
            runtime for runtime in runtimes
            if runtime.is_ready() and runtime.info.agent_type == BUILTIN_AGENT_TYPE
        ]

        async def send_one(runtime: AgentRuntime) -> bool:
            envelope = self._envelope(runtime, changes)
            response = await self._send(runtime, envelope, None)
            if not getattr(response, "ok", False):
                logger.warning(
                    "[ChannelSync] AgentOS AS rejected channel snapshot user=%s",
                    runtime.info.user_id,
                )
                return False
            self._mark_synced(str(runtime.info.sandbox_id or "").strip(), generation)
            return True

        # With no ready instances, keep the snapshot for the next initial sync.
        results = await asyncio.gather(
            *(send_one(runtime) for runtime in targets), return_exceptions=True,
        )
        if generation != self._generation:
            # A later save owns the snapshot and all delivery marks.
            return False
        failed = 0
        for runtime, result in zip(targets, results):
            if result is not True:
                failed += 1
                # A failed broadcast allows a later request to retry this sandbox.
                self._synced_sandboxes.discard(str(runtime.info.sandbox_id or "").strip())
        if failed:
            logger.warning("[ChannelSync] AgentOS fanout partial failure: %d/%d", failed, len(targets))
            return False
        self._last_snapshot = snapshot
        return True
