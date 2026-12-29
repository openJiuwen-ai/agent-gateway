# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Select a managed AgentServer for an E2A request."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from e2a.models import E2AEnvelope

from agent_gateway.southbound.orchestration.managed.agent_manager import (
    AgentCreator,
    AgentManager,
    AgentRuntime,
)
from agent_gateway.southbound.orchestration.route_policy import RoutePolicy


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
    """Instance identity and creation inputs for a request that can start an agent."""

    instance: InstanceRequest
    creator: AgentCreator
    trace_id: str | None = None


class ManagedRouter(RoutePolicy[ManagedRouteRequest, AgentRuntime]):
    """Select instances and scope activity holds for managed sends."""

    def __init__(self, agent_manager: AgentManager) -> None:
        self._agent_manager = agent_manager

    @asynccontextmanager
    async def resolve(self, request: ManagedRouteRequest) -> AsyncIterator[AgentRuntime]:
        """Hold this generation until the caller finishes using the selected instance."""
        runtime = await self.resolve_or_create(
            request.instance, creator=request.creator, acquire=True, trace_id=request.trace_id,
        )
        try:
            yield runtime
        finally:
            await self._agent_manager.release(runtime.key, expected_agent_id=runtime.info.agent_id)

    async def resolve_or_create(
        self,
        request: InstanceRequest,
        *,
        creator: AgentCreator,
        acquire: bool,
        trace_id: str | None,
    ) -> AgentRuntime:
        """Allow creation for ordinary requests and SSH relays."""
        return await self._agent_manager.get_or_create_agent(
            request.user_id,
            request.agent_type,
            key_values={"session_id": request.session_id},
            creator=creator,
            metadata={"session_id": request.session_id},
            acquire=acquire,
            trace_id=trace_id,
        )

    async def resolve_existing(self, request: InstanceRequest) -> AgentRuntime | None:
        """Acquire only a READY instance. Missing key fields still raise ValueError."""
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
