# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``ops.build`` handler that exposes the ``gateway`` namespace."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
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

logger = logging.getLogger(__name__)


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

    # Cursors are opaque, short-lived tokens signed by this process. Another
    # gateway worker rejects them as INVALID_CURSOR because it holds no key.
    cursor_key = secrets.token_bytes(32)

    async def resource_query(ops_view, kind, query=None, cursor=None):
        from agent_gateway.extensions_v2 import business_models as bm
        from agent_gateway.extensions_v2.business_runtime import _HANDLER_OWNER, current_invocation

        query = bm.ResourceQuery() if query is None else query
        if not isinstance(query, bm.ResourceQuery):
            return bm.Rejected("INVALID_ARGUMENT", "expected ResourceQuery")
        if type(query.limit) is not int or not 1 <= query.limit <= 1000:
            return bm.Rejected("INVALID_ARGUMENT", "limit must be between 1 and 1000")
        connection_id = getattr(query, "connection_id", None)
        session_id = getattr(query, "session_id", None)
        instance_id = getattr(query, "instance_id", None)
        protocol_filter = getattr(query, "protocol", None)
        for value in (connection_id, session_id, instance_id, protocol_filter):
            if value is not None and (not isinstance(value, str) or not value):
                return bm.Rejected("INVALID_ARGUMENT", "query filters must be nonempty text")
        allowed = {
            "connections": {"connection_id", "session_id"},
            "sessions": {"connection_id", "session_id"},
            "recipients": {"connection_id", "session_id", "protocol"},
            "targets": {"instance_id"},
        }[kind]
        if any(value is not None and name not in allowed
               for name, value in (
                   ("connection_id", connection_id),
                   ("session_id", session_id),
                   ("instance_id", instance_id),
                   ("protocol", protocol_filter),
               )):
            return bm.Rejected("NOT_SUPPORTED", "filter has no host resource fact")
        invocation = current_invocation()
        if invocation is not None:
            if not invocation.active:
                return bm.Rejected("FORBIDDEN", "business invocation has ended")
            binding = invocation.bindings.get(ops_view)
            if binding is None:
                return bm.Rejected("FORBIDDEN", "handler is no longer active")
            activation, value = binding
            if getattr(activation, "_released", False):
                return bm.Rejected("INACTIVE_PACKAGE")
            if _HANDLER_OWNER.get() != (activation, ops_view) or value.context != invocation.trusted_context:
                return bm.Rejected("FORBIDDEN")
            if invocation.event_type == "gateway.identity_resolve":
                return bm.Rejected("FORBIDDEN", "identity has not been established")
        runtime = _current_runtime()
        if runtime is None:
            return bm.Rejected("UNAVAILABLE")
        scope, error = _caller_scope(ops_view, runtime)
        if scope is None:
            return bm.Rejected(error)
        source_id, identity = scope
        owner = identity["user_id"]
        rows = []
        try:
            if kind == "targets":
                from agent_gateway.southbound.orchestration.managed.router import ManagedRouter

                client = getattr(runtime.channel, "agent_client", None)
                if not isinstance(client, ManagedRouter):
                    return bm.Rejected("NOT_SUPPORTED", "no managed target catalog is bound")
                if identity.get("identity_source") != "verified":
                    return bm.Rejected("FORBIDDEN")
                for record in await client._agent_manager.list_user_agents(owner):
                    info = record.info
                    if info.user_id != owner or not info.sandbox_id:
                        continue
                    if instance_id is not None and info.sandbox_id != instance_id:
                        continue
                    rows.append(bm.TargetResourceView(info.sandbox_id, info.agent_type, info.status.value))
                page_type = bm.TargetPage
            else:
                channel = runtime.channel
                if not isinstance(getattr(channel, "clients", None), (set, frozenset, list, tuple)):
                    return bm.Rejected("NOT_SUPPORTED", "no connection catalog is bound")
                connections = []
                sessions = {}
                for view in runtime.connection_views(owner):
                    cid = None
                    try:
                        cid = view["connection_id"]
                        if not _may_operate(source_id, identity, cid, runtime.connection_identity(cid)):
                            continue
                        if connection_id is not None and cid != connection_id:
                            continue
                        ws = runtime._connection_by_id(cid)
                        keys_for = getattr(channel, "routing_keys_for", None)
                        if callable(keys_for):
                            sids = {key.session_id for key in keys_for(ws) if key.session_id}
                        else:
                            sids = set()
                        if view.get("session_id"):
                            sids.add(view["session_id"])
                        if session_id is not None and session_id not in sids:
                            continue
                        connections.append(bm.ConnectionResourceView(
                            cid, view.get("session_id"), view.get("app_id"),
                            view.get("agent_mode"), view.get("agent_id"),
                        ))
                        for sid in sids:
                            if session_id is None or sid == session_id:
                                sessions.setdefault(sid, set()).add(cid)
                    except Exception:
                        logger.warning("failed to read gateway connection %s", cid, exc_info=True)
                        continue
                if kind == "connections":
                    rows = connections
                    page_type = bm.ConnectionPage
                elif kind == "sessions":
                    rows = [bm.SessionResourceView(sid, tuple(sorted(cids))) for sid, cids in sessions.items()]
                    page_type = bm.SessionPage
                else:
                    protocol = getattr(channel, "channel_id", None)
                    if not isinstance(protocol, str) or not protocol:
                        return bm.Rejected("NOT_SUPPORTED", "no recipient protocol fact is bound")
                    if protocol_filter is None or protocol_filter == protocol:
                        for view in connections:
                            bound = [sid for sid, cids in sessions.items() if view.connection_id in cids]
                            for sid in sorted(bound) if bound else [None]:
                                rows.append(bm.RecipientResourceView(protocol, view.connection_id, sid))
                    page_type = bm.RecipientPage
        except Exception:
            logger.warning("failed to read gateway resource catalog", exc_info=True)
            return bm.Rejected("UNAVAILABLE", "resource catalog could not be read")
        rows.sort(key=repr)
        caller = runtime.caller_for(ops_view)
        fingerprint = hashlib.sha256(repr((
            kind, connection_id, session_id, instance_id, protocol_filter,
            source_id, identity.get("identity_source"), owner,
            id(getattr(caller, "activation", ops_view)), rows,
        )).encode()).hexdigest()
        offset = 0
        if cursor is not None:
            if not isinstance(cursor, str):
                return bm.Rejected("INVALID_CURSOR")
            parts = cursor.split(":")
            if (len(parts) != 2 or not parts[0].isascii() or not parts[0].isdigit()
                    or len(parts[0]) > 10 or len(parts[1]) != 64
                    or any(char not in "0123456789abcdef" for char in parts[1])):
                return bm.Rejected("INVALID_CURSOR")
            offset = int(parts[0])
            expected = hmac.new(cursor_key, f"{fingerprint}:{offset}".encode(), "sha256").hexdigest()
            if not hmac.compare_digest(parts[1], expected) or not 0 < offset < len(rows):
                return bm.Rejected("INVALID_CURSOR", "cursor is unknown or stale")
        end = offset + query.limit
        next_cursor = None
        if end < len(rows):
            signature = hmac.new(cursor_key, f"{fingerprint}:{end}".encode(), "sha256").hexdigest()
            next_cursor = f"{end}:{signature}"
        return page_type(tuple(rows[offset:end]), next_cursor)

    async def connections(ops_view, query=None, cursor=None):
        return await resource_query(ops_view, "connections", query, cursor)

    async def sessions(ops_view, query=None, cursor=None):
        return await resource_query(ops_view, "sessions", query, cursor)

    async def recipients(ops_view, query=None, cursor=None):
        return await resource_query(ops_view, "recipients", query, cursor)

    async def targets(ops_view, query=None, cursor=None):
        return await resource_query(ops_view, "targets", query, cursor)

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

    async def admission_check(ops_view: EventHandlerOps, intent: str | None = None) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {} if intent is None else {"intent": intent}
        return await execute_operation(ops_view, "gateway.admission_decide", changes)

    async def identity_resolve(ops_view: EventHandlerOps, hint: Mapping[str, Any] | None = None) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {} if hint is None else {"hint": hint}
        return await execute_operation(ops_view, "gateway.identity_resolve", changes)

    async def identity_verify(
        ops_view: EventHandlerOps, provider: str, credential_ref: str | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_service

        return await execute_service(ops_view, "identity_verify", {
            "provider": provider, "credential_ref": credential_ref,
        })

    async def session_bind(
        ops_view: EventHandlerOps,
        intent: str,
        session_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"intent": intent}
        if session_id is not None:
            changes["session_id"] = session_id
        if metadata is not None:
            changes["metadata"] = metadata
        return await execute_operation(ops_view, "gateway.session_bind_decide", changes)

    async def method_route(
        ops_view: EventHandlerOps, method: str, params: Mapping[str, Any] | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"method": method}
        if params is not None:
            changes["params"] = params
        return await execute_operation(ops_view, "gateway.method_route", changes)

    async def target_resolve(
        ops_view: EventHandlerOps, purpose: str, target: Any = None, create: bool | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"purpose": purpose}
        if target is not None:
            changes["target"] = target
        if create is not None:
            changes["create"] = create
        return await execute_operation(ops_view, "gateway.southbound_target", changes)

    async def dispatch(
        ops_view: EventHandlerOps, method: str, params: Mapping[str, Any] | None = None,
        timeout: float | None = None, mode: str | None = None, target: Any = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"method": method}
        if params is not None:
            changes["params"] = params
        if timeout is not None:
            changes["timeout"] = timeout
        if mode is not None:
            changes["mode"] = mode
        if target is not None:
            changes["target"] = target
        return await execute_operation(ops_view, "gateway.southbound_dispatch", changes)

    async def cancel(
        ops_view: EventHandlerOps, run_id: str | None = None, reason: str | None = None,
        request_id: str | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {}
        if run_id is not None:
            changes["run_id"] = run_id
        if request_id is not None:
            changes["request_id"] = request_id
        if reason is not None:
            changes["reason"] = reason
        return await execute_operation(ops_view, "gateway.southbound_cancel", changes)

    async def file(
        ops_view: EventHandlerOps, operation: str, path: str,
        content: Any = None, options: Mapping[str, Any] | None = None,
        target: Any = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"operation": operation, "path": path}
        if content is not None:
            changes["content"] = content
        if options is not None:
            changes["options"] = options
        if target is not None:
            changes["target"] = target
        return await execute_operation(ops_view, "gateway.southbound_file", changes)

    async def control(
        ops_view: EventHandlerOps, operation: str, params: Mapping[str, Any] | None = None,
        target: Any = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes: dict[str, Any] = {"operation": operation}
        if params is not None:
            changes["args"] = params
        if target is not None:
            changes["target"] = target
        return await execute_operation(ops_view, "gateway.southbound_control", changes)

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

    async def event_project(
        ops_view: EventHandlerOps,
        event: str,
        payload: Any,
        recipient: Any = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {"event": event, "payload": payload}
        if recipient is not None:
            changes["recipient"] = recipient
        return await execute_operation(ops_view, "gateway.event_project", changes)

    async def delivery_plan(
        ops_view: EventHandlerOps,
        event: str,
        payload: Any,
        targets: tuple[Any, ...] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> object:
        from agent_gateway.extensions_v2.business_runtime import execute_operation

        changes = {"event": event, "payload": payload}
        if targets is not None:
            changes["targets"] = targets
        if options is not None:
            changes["options"] = options
        return await execute_operation(ops_view, "gateway.delivery_decide", changes)

    async def notify(
        ops_view: EventHandlerOps,
        event: str,
        payload: Any,
        targets: tuple[Any, ...] = (),
        options: Mapping[str, Any] | None = None,
    ) -> object:
        """Send a host-bound notification for the current invocation.

        No host boundary binds the ``notify`` service yet, so this action stays
        ``NOT_SUPPORTED`` until a boundary declares it.
        """
        from agent_gateway.extensions_v2.business_runtime import execute_service

        return await execute_service(ops_view, "notify", {
            "event": event, "payload": payload, "targets": targets, "options": options or {},
        })

    return make_namespace_ops_build_handler(
        "gateway",
        {
            "message_normalize": gateway_normalize,
            "authorization_check": authorization_check,
            "authorize": authorize,
            "request": gateway_request,
            "connections": gateway_connections,
            "query_connections": connections,
            "sessions": sessions,
            "recipients": recipients,
            "targets": targets,
            "identity": gateway_identity,
            "send": gateway_send,
            "close": gateway_close,
            "admission_check": admission_check,
            "identity_resolve": identity_resolve,
            "identity_verify": identity_verify,
            "session_bind": session_bind,
            "method_route": method_route,
            "target_resolve": target_resolve,
            "dispatch": dispatch,
            "cancel": cancel,
            "file": file,
            "control": control,
            "event_project": event_project,
            "delivery_plan": delivery_plan,
            "notify": notify,
        },
    )
