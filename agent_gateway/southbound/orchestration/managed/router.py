# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select a managed AgentServer for an E2A request."""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from e2a.models import E2AEnvelope

from agent_gateway.southbound.orchestration.managed.agent_manager import (
    BUILTIN_AGENT_TYPE,
    AgentCreateFailed,
    AgentCreatingTimeout,
    AgentCreator,
    AgentManager,
    AgentRuntime,
)
from agent_gateway.southbound.orchestration.route_policy import RoutePolicy


logger = logging.getLogger(__name__)

ws_readiness_required: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "agentos_ws_readiness_required", default=False,
)


class ManagedRouteEntryError(Exception):
    """An ordinary request could not acquire or prepare its instance."""


def uses_websocket(agent_type: str) -> bool:
    """Builtin swarm requests use the AgentServer WebSocket connection."""
    return str(agent_type or "").strip().lower() == BUILTIN_AGENT_TYPE


class UnsupportedAgentType(ValueError):
    pass


def extract_agent_type(envelope: E2AEnvelope) -> str:
    raw = envelope.params.get("agent_type")
    if raw is None:
        raw = envelope.channel_context.get("agent_type")
    try:
        return AgentRuntime.normalize_agent_type(raw)
    except ValueError as exc:
        raise UnsupportedAgentType(str(exc)) from exc


@dataclass(frozen=True)
class InstanceRequest:
    """Routing fields shared by instance selection and client readiness tracing."""

    user_id: str
    agent_type: str
    session_id: str | None

    @classmethod
    def from_envelope(cls, envelope: E2AEnvelope) -> InstanceRequest:
        user_id = str(envelope.user_id or "").strip()
        if not user_id:
            raise ValueError("user_id is required for AgentOS routing")
        return cls(user_id, extract_agent_type(envelope), envelope.session_id)


@dataclass(frozen=True)
class ManagedRouteRequest:
    """Routing inputs and platform hooks for a request that may start an agent."""

    envelope: E2AEnvelope
    creator: AgentCreator
    prepare: Callable[[AgentRuntime], Awaitable[None]]
    map_error: Callable[[Exception], AgentCreateFailed | None]
    trace_id: str | None = None


class ManagedRouter(RoutePolicy[ManagedRouteRequest, AgentRuntime]):
    """Select instances and scope activity holds for managed sends."""

    def __init__(self, agent_manager: AgentManager) -> None:
        self._agent_manager = agent_manager

    @asynccontextmanager
    async def resolve(self, request: ManagedRouteRequest) -> AsyncIterator[AgentRuntime]:
        """Yield a prepared instance and keep its hold until the response or stream ends."""
        # Only entry errors are routing failures. Sending and releasing can also raise ValueError.
        try:
            runtime = await self.resolve_or_create(request, acquire=True, ws_ready=True)
        except (ValueError, AgentCreatingTimeout, AgentCreateFailed) as exc:
            raise ManagedRouteEntryError(str(exc)) from exc

        try:
            yield runtime
        finally:
            await self._release(runtime)

    async def resolve_or_create(
        self, request: ManagedRouteRequest, *, acquire: bool, ws_ready: bool,
    ) -> AgentRuntime:
        """Hand the hold to the caller only after platform preparation succeeds."""
        runtime = await self._select_instance(request, acquire=acquire, ws_ready=ws_ready)
        try:
            await request.prepare(runtime)
        except BaseException:
            # No context has been entered yet. Undo the hold even if preparation was cancelled.
            if acquire:
                await asyncio.shield(self._release_after_prepare_failure(runtime))
            raise
        return runtime

    async def _select_instance(
        self, request: ManagedRouteRequest, *, acquire: bool, ws_ready: bool,
    ) -> AgentRuntime:
        """Limit readiness tracing and creation-error mapping to instance selection."""
        try:
            instance = InstanceRequest.from_envelope(request.envelope)
            token = ws_readiness_required.set(ws_ready and uses_websocket(instance.agent_type))
            try:
                return await self._agent_manager.get_or_create_agent(
                    instance.user_id,
                    instance.agent_type,
                    key_values={"session_id": instance.session_id},
                    creator=request.creator,
                    metadata={"session_id": instance.session_id},
                    acquire=acquire,
                    trace_id=request.trace_id,
                )
            finally:
                ws_readiness_required.reset(token)
        except Exception as exc:
            mapped = request.map_error(exc)
            if mapped is None:
                raise
            raise mapped from exc

    async def _release(self, runtime: AgentRuntime) -> None:
        await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def _release_after_prepare_failure(self, runtime: AgentRuntime) -> None:
        try:
            await self._release(runtime)
        except Exception:
            logger.exception("Failed to release AgentServer activity after runtime preparation failed")

    async def resolve_existing(self, envelope: E2AEnvelope) -> AgentRuntime | None:
        """Acquire only a READY instance. Missing key fields still raise ValueError."""
        request = InstanceRequest.from_envelope(envelope)
        # AgentManager builds the key using only its configured fields.
        runtime = await self._agent_manager.get_agent(
            request.user_id,
            request.agent_type,
            key_values={"session_id": request.session_id},
            acquire=True,
        )
        if runtime is None or not runtime.is_ready():
            return None
        return runtime
