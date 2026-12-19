# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Routing policy for one configured, fixed AgentServer."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from secrets import token_urlsafe
from typing import AsyncContextManager, AsyncIterator, Protocol
from urllib.parse import urlsplit

from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    Rejected,
    ResolvedTarget,
    TargetInput,
    TargetRef,
    TargetSpec,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.southbound.contracts import ConnectionTarget, Source, TransportKind
from agent_gateway.southbound.control.interfaces import StaticControl, TargetRequest


@dataclass(frozen=True)
class RouteRequest:
    """Keep E2A identity/routing context intact; never infer tenant from URL."""

    envelope: E2AEnvelope
    allow_create: bool
    # Reverse RPC must use the recorded origin, never a fresh routing lookup.
    origin: Source | None = None
    target_spec: TargetSpec | None = None


@dataclass(frozen=True)
class RouteSelection:
    """One execution target normally; interrupt may select multiple targets.

    An empty selection means no existing target for a no-create operation.
    The routing strategy retains authoritative manager/runtime state.
    """

    targets: tuple[ConnectionTarget, ...]
    session_id: str | None = None
    route_request_id: str | None = None


class RoutePolicy(Protocol):
    def resolve(self, request: RouteRequest) -> AsyncContextManager[RouteSelection]:
        """Resolve and protect targets for the duration of execution.

        Enter acquires any needed activity references, exit releases them on
        success, failure or cancellation. Static routing can be a no-op context;
        delegated routing may coordinate touch without owning a local agent.
        A failed entry must clean up partially acquired resources itself.
        A supplied origin must be honored or rejected; it must not silently
        fall back to a different target. allow_create=False forbids cold start.
        """
        ...


class TargetResolutionError(ValueError):
    def __init__(self, rejection: Rejected) -> None:
        super().__init__(f"{rejection.code}: {rejection.message}")
        self.code = rejection.code


class StaticRouter:
    def __init__(self, control: StaticControl) -> None:
        self._control = control

    @asynccontextmanager
    async def resolve(self, request: RouteRequest) -> AsyncIterator[RouteSelection]:
        configured = self._control.get_target()
        credential_ref = token_urlsafe(32) if configured.headers else None
        description = TargetSpec(
            instance_id=configured.instance_id, transport=configured.transport.value,
            credential_ref=credential_ref,
        )
        reference = TargetRef(token_urlsafe(32))
        registry = {
            reference.token: RouteSelection((configured,), session_id=request.envelope.session_id),
        }
        value = TargetInput(
            context=BusinessContext(
                protocol=str(request.envelope.channel or "e2a"),
                phase="southbound_target",
                session_id=request.envelope.session_id or None,
                attributes={"target_reference": reference},
            ),
            purpose=request.envelope.method,
            target=request.target_spec or description,
            create=request.allow_create,
        )

        def connection(spec: TargetSpec | None) -> ConnectionTarget:
            if spec is None:
                return configured
            if spec.attributes:
                raise TargetResolutionError(Rejected("NOT_SUPPORTED", "target attributes are not supported"))
            if spec.credential_ref is not None:
                if spec.credential_ref != credential_ref:
                    raise TargetResolutionError(
                        Rejected("FORBIDDEN", "credential reference is not bound to this invocation")
                    )
                if spec.service_url is not None or spec.instance_id not in (None, configured.instance_id):
                    raise TargetResolutionError(
                        Rejected("FORBIDDEN", "configured credentials cannot be transferred to another target")
                    )
            transport = spec.transport or TransportKind.WEBSOCKET.value
            if transport not in (TransportKind.WEBSOCKET.value, TransportKind.HTTP_SSE.value):
                raise TargetResolutionError(
                    Rejected("NOT_SUPPORTED", "target requires websocket or http_sse transport")
                )
            if spec.service_url is None:
                if spec.instance_id not in (None, description.instance_id):
                    raise TargetResolutionError(Rejected("NOT_SUPPORTED", "unknown configured instance"))
                if spec.transport is not None and spec.transport != configured.transport.value:
                    raise TargetResolutionError(
                        Rejected("NOT_SUPPORTED", "configured target transport cannot be relabeled")
                    )
                return configured
            schemes = ("http", "https") if transport == TransportKind.HTTP_SSE.value else ("ws", "wss")
            try:
                parsed = urlsplit(spec.service_url)
                valid = (
                    parsed.scheme in schemes and bool(parsed.hostname)
                    and parsed.username is None and parsed.password is None
                    and not parsed.fragment and "#" not in spec.service_url
                    and not any(char.isspace() or ord(char) < 32 for char in spec.service_url)
                )
                parsed.port
            except ValueError:
                valid = False
            if not valid:
                raise TargetResolutionError(
                    Rejected("NOT_SUPPORTED", "target URL must match transport without credentials or fragment")
                )
            return ConnectionTarget(TransportKind(transport), spec.service_url, instance_id=spec.instance_id)

        async def native(current: TargetInput) -> ResolvedTarget | Rejected:
            if current.purpose != value.purpose:
                return Rejected("NOT_SUPPORTED", "static routing cannot override purpose")
            if current.create != value.create:
                return Rejected("NOT_SUPPORTED", "static routing cannot override creation policy")
            try:
                target = connection(current.target)
            except TargetResolutionError as exc:
                return Rejected(exc.code, str(exc))
            selected_reference = reference
            if current.target is not None and current.target.service_url is not None:
                selected_reference = TargetRef(token_urlsafe(32))
                registry[selected_reference.token] = RouteSelection(
                    (target,), session_id=request.envelope.session_id,
                )
            else:
                resolved = await self._control.resolve_target(
                    TargetRequest(session_id=request.envelope.session_id or "")
                )
                if resolved.target != configured:
                    return Rejected("NOT_SUPPORTED", "static control returned an unregistered target")
                registry[reference.token] = RouteSelection(
                    (resolved.target,), session_id=request.envelope.session_id,
                    route_request_id=resolved.route_request_id,
                )
            return ResolvedTarget(current.target or description, selected_reference)

        try:
            result = await invoke_business("gateway.southbound_target", value, native)
            if isinstance(result, Rejected):
                raise TargetResolutionError(result)
            target = connection(result.target)
            if not isinstance(result.reference, TargetRef):
                raise TargetResolutionError(Rejected("INVALID_ARGUMENT", "invalid target reference"))
            selection = registry.get(result.reference.token)
            if selection is None:
                raise TargetResolutionError(
                    Rejected("FORBIDDEN", "target reference is not bound to this invocation")
                )
            if selection.targets != (target,):
                raise TargetResolutionError(Rejected("FORBIDDEN", "target reference cannot be relabeled"))
            if request.origin is not None and request.origin.target != selection.targets[0]:
                raise ValueError("request origin does not match the configured AgentServer")
            yield selection
        finally:
            registry.clear()
