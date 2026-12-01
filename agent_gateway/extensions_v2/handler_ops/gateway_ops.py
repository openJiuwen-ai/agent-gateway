# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.build`` handler that exposes the ``gateway`` namespace."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from openjiuwen.core.events import (
    Event,
    EventHandler,
    EventHandlerOps,
    EventHandlerOpsBuilder,
    EventNext,
    ExtensionEventBus,
)

from agent_gateway.extensions_v2.models import EVENT_GATEWAY_REQUEST, GatewayRequestInput


def _current_runtime() -> Any | None:
    # Imported lazily: assembly builds the ops handler, so a module-level import cycles.
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    return get_gateway_runtime()


def _caller_user_id(ops_view: EventHandlerOps) -> str | None:
    session_context = getattr(ops_view, "session_context", None)
    metadata = getattr(session_context, "metadata", None)
    if isinstance(metadata, Mapping):
        user_id = metadata.get("user_id")
        if isinstance(user_id, str) and user_id:
            return user_id
    return None


def build_gateway_ops_build_handler(bus: ExtensionEventBus) -> EventHandler:
    """Publish ``ops.gateway.request`` and the read-only connection capabilities."""

    async def gateway_request(ops_view: EventHandlerOps, request: GatewayRequestInput) -> object:
        return await bus.trigger(Event(EVENT_GATEWAY_REQUEST, request), ops_view.session_context)

    async def gateway_connections(ops_view: EventHandlerOps, user_id: str | None = None) -> object:
        runtime = _current_runtime()
        caller = _caller_user_id(ops_view)
        if runtime is None or not caller:
            return []
        # Same scope as send/close/identity: a package may only inspect the
        # connections of the authenticated caller, never another user's.
        if isinstance(user_id, str) and user_id and user_id != caller:
            return []
        return runtime.connection_views(caller)

    async def gateway_identity(ops_view: EventHandlerOps, connection_id: str | None = None) -> object:
        runtime = _current_runtime()
        caller = _caller_user_id(ops_view)
        if runtime is None or not caller:
            # Handshake (HS-05) and contexts without an authenticated caller must
            # not read another connection's signed claims.
            return {"connection_id": str(connection_id or ""), "user_id": None, "claims": {}}
        identity = runtime.connection_identity(connection_id, caller)
        if identity.get("user_id") not in (None, caller):
            return {"connection_id": str(connection_id or ""), "user_id": None, "claims": {}}
        return identity

    async def gateway_send(
        ops_view: EventHandlerOps,
        connection_id: str,
        event: str,
        payload: Mapping[str, Any] | None = None,
    ) -> object:
        if payload is not None and not isinstance(payload, Mapping):
            return {"ok": False, "code": "INVALID_PAYLOAD"}
        runtime = _current_runtime()
        caller = _caller_user_id(ops_view)
        if runtime is None:
            return {"ok": False, "code": "UNAVAILABLE"}
        if not caller:
            return {"ok": False, "code": "FORBIDDEN"}
        identity = runtime.connection_identity(connection_id, caller)
        if identity.get("user_id") != caller:
            return {"ok": False, "code": "FORBIDDEN"}
        return await runtime.send_connection_event(connection_id, event, payload)

    async def gateway_close(
        ops_view: EventHandlerOps,
        connection_id: str,
        code: int = 1000,
        reason: str = "",
    ) -> object:
        runtime = _current_runtime()
        caller = _caller_user_id(ops_view)
        if runtime is None:
            return {"ok": False, "code": "UNAVAILABLE"}
        if not caller:
            return {"ok": False, "code": "FORBIDDEN"}
        identity = runtime.connection_identity(connection_id, caller)
        if identity.get("user_id") != caller:
            return {"ok": False, "code": "FORBIDDEN"}
        return await runtime.close_connection(connection_id, code, reason)

    async def gateway_ops_build(
        event: Event,
        ops: EventHandlerOps | None,
        next_handler: EventNext,
    ) -> EventHandlerOpsBuilder:
        del ops
        builder = await next_handler(event)
        if not isinstance(builder, EventHandlerOpsBuilder):
            raise TypeError("ops.build must return EventHandlerOpsBuilder")
        builder.add_namespace("gateway")
        builder.add_method("gateway", "request", gateway_request)
        builder.add_method("gateway", "connections", gateway_connections)
        builder.add_method("gateway", "identity", gateway_identity)
        builder.add_method("gateway", "send", gateway_send)
        builder.add_method("gateway", "close", gateway_close)
        return builder

    return gateway_ops_build
