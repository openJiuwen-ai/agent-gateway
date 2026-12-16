# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.build`` handler that exposes the ``gateway`` namespace."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from openjiuwen.core.events import (
    Event,
    EventHandler,
    EventHandlerOps,
    ExtensionEventBus,
)

from agent_gateway.extensions_v2.handler_ops import make_namespace_ops_build_handler
from agent_gateway.extensions_v2.models import (
    EVENT_GATEWAY_REQUEST,
    GatewayRequestInput,
)
from agent_gateway.extensions_v2.webui.call_context import trusted_connection


def _current_runtime() -> Any | None:
    # Imported lazily: assembly builds the ops handler, so a module-level import cycles.
    from agent_gateway.extensions_v2.assembly import get_gateway_runtime

    return get_gateway_runtime()


def _caller_scope(
    ops_view: EventHandlerOps,
    runtime: Any,
) -> tuple[tuple[str, dict[str, Any]] | None, str | None]:
    """Return the calling connection and identity, or an error code.

    The scoped connection comes from the activation that issued ``ops``, so a
    package that outlives its activation (reload, uninstall) loses every
    connection capability.
    """

    caller = runtime.caller_for(ops_view)
    if caller is None or not caller.current():
        return None, "INACTIVE_PACKAGE"
    connection_id = str(caller.connection_id or trusted_connection(ops_view) or "")
    if not connection_id:
        return None, "FORBIDDEN"
    identity = runtime.connection_identity(connection_id)
    if not identity.get("found") or not identity.get("user_id"):
        return None, "FORBIDDEN"
    return (connection_id, identity), None


def _may_operate(
    source_id: str,
    source_identity: Mapping[str, Any],
    target_id: str,
    target_identity: Mapping[str, Any],
) -> bool:
    """Check whether source may reach target (self or verified shared principal)."""

    if not target_identity.get("found"):
        return False
    if target_id == source_id:
        return True
    if source_identity.get("identity_source") != "verified":
        return False
    return (
        target_identity.get("identity_source") == "verified"
        and target_identity.get("user_id") == source_identity.get("user_id")
    )


def _authorize_target_connection(
    ops_view: EventHandlerOps,
    connection_id: str | None,
    *,
    default_to_caller: bool = False,
) -> tuple[tuple[Any, str, dict[str, Any]] | None, str | None]:
    """Resolve runtime, caller scope, and authorized target connection."""
    runtime = _current_runtime()
    if runtime is None:
        return None, "UNAVAILABLE"
    scope, error = _caller_scope(ops_view, runtime)
    if scope is None:
        return None, error
    source_id, source_identity = scope
    wanted = str(connection_id or "")
    target_id = wanted or (source_id if default_to_caller else "")
    if target_id == source_id:
        return (runtime, target_id, source_identity), None
    target_identity = runtime.connection_identity(target_id)
    if not target_identity.get("found"):
        return None, "CONNECTION_NOT_FOUND"
    if not _may_operate(source_id, source_identity, target_id, target_identity):
        return None, "FORBIDDEN"
    return (runtime, target_id, target_identity), None


def build_gateway_ops_build_handler(bus: ExtensionEventBus) -> EventHandler:
    """Publish ``ops.gateway.request``, ``ops.gateway.message_normalize`` and the
    read-only connection capabilities."""

    async def gateway_request(
        ops_view: EventHandlerOps,
        request: GatewayRequestInput,
    ) -> object:
        return await bus.trigger(
            Event(EVENT_GATEWAY_REQUEST, request),
            ops_view.session_context,
        )

    async def gateway_connections(
        ops_view: EventHandlerOps,
        user_id: str | None = None,
    ) -> object:
        runtime = _current_runtime()
        if runtime is None:
            return []
        scope, _error = _caller_scope(ops_view, runtime)
        if scope is None:
            return []
        source_id, source_identity = scope
        caller_user = str(source_identity.get("user_id") or "")
        if isinstance(user_id, str) and user_id and user_id != caller_user:
            return []
        views: list[dict[str, Any]] = []
        for view in runtime.connection_views(caller_user):
            target_id = str(view.get("connection_id") or "")
            if target_id == source_id:
                views.append(view)
                continue
            if _may_operate(
                source_id,
                source_identity,
                target_id,
                runtime.connection_identity(target_id),
            ):
                views.append(view)
        return views

    async def gateway_identity(
        ops_view: EventHandlerOps,
        connection_id: str | None = None,
    ) -> object:
        wanted = str(connection_id or "")
        empty = {
            "connection_id": wanted,
            "user_id": None,
            "claims": {},
            "found": False,
            "identity_source": "none",
        }
        authorized, _error = _authorize_target_connection(
            ops_view,
            wanted,
            default_to_caller=True,
        )
        if authorized is None:
            return empty
        _runtime, _target_id, target_identity = authorized
        return target_identity

    async def gateway_send(
        ops_view: EventHandlerOps,
        connection_id: str,
        event: str,
        payload: Mapping[str, Any] | None = None,
    ) -> object:
        if payload is not None and not isinstance(payload, Mapping):
            return {"ok": False, "code": "INVALID_PAYLOAD"}
        authorized, error = _authorize_target_connection(ops_view, connection_id)
        if authorized is None:
            return {"ok": False, "code": error}
        runtime, target_id, _target_identity = authorized
        return await runtime.send_connection_event(target_id, event, payload)

    async def gateway_close(
        ops_view: EventHandlerOps,
        connection_id: str,
        code: int = 1000,
        reason: str = "",
    ) -> object:
        authorized, error = _authorize_target_connection(ops_view, connection_id)
        if authorized is None:
            return {"ok": False, "code": error}
        runtime, target_id, _target_identity = authorized
        return await runtime.close_connection(target_id, code, reason)

    async def gateway_normalize(ops_view: EventHandlerOps, message: Any = None) -> object:
        from agent_gateway.extensions_v2.business_models import EVENT_MESSAGE_NORMALIZE
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {} if message is None else {"message": message}
        return await execute_operation(ops_view, EVENT_MESSAGE_NORMALIZE, changes)

    async def authorization_check(ops_view: EventHandlerOps) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        return await execute_operation(ops_view, "gateway.authorization_decide", {})

    async def authorize(
        ops_view: EventHandlerOps,
        action: str,
        resource: Mapping[str, Any],
        attributes: Mapping[str, Any] | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {"action": action, "resource": resource}
        if attributes is not None:
            changes["attributes"] = attributes
        return await execute_operation(ops_view, "gateway.authorization_decide", changes)

    return make_namespace_ops_build_handler(
        "gateway",
        {
            "message_normalize": gateway_normalize,
            "authorization_check": authorization_check,
            "authorize": authorize,
            "request": gateway_request,
            "connections": gateway_connections,
            "identity": gateway_identity,
            "send": gateway_send,
            "close": gateway_close,
        },
    )
