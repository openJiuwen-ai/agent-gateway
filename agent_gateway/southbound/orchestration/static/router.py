# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Routing policy for one configured, fixed AgentServer."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator

from e2a.models import E2AEnvelope

from agent_gateway.southbound.contracts import ConnectionTarget, Source
from agent_gateway.southbound.orchestration.route_policy import RoutePolicy


@dataclass(frozen=True)
class RouteRequest:
    """Keep E2A identity/routing context intact; never infer tenant from URL."""

    envelope: E2AEnvelope
    allow_create: bool
    # Reverse RPC must use the recorded origin, never a fresh routing lookup.
    origin: Source | None = None


@dataclass(frozen=True)
class RouteSelection:
    """One execution target normally; interrupt may select multiple targets.

    An empty selection means no existing target for a no-create operation.
    The routing strategy retains authoritative manager/runtime state.
    """

    targets: tuple[ConnectionTarget, ...]
    session_id: str | None = None
    route_request_id: str | None = None


class StaticRouter(RoutePolicy[RouteRequest, RouteSelection]):
    def __init__(self, target: ConnectionTarget) -> None:
        self._target = target

    @property
    def target(self) -> ConnectionTarget:
        """Fixed target for connection setup and recovery outside a request."""
        return self._target

    @asynccontextmanager
    async def resolve(self, request: RouteRequest) -> AsyncIterator[RouteSelection]:
        if request.origin is not None and request.origin.target != self._target:
            raise ValueError("request origin does not match the configured AgentServer")
        yield RouteSelection((self._target,), session_id=request.envelope.session_id)
