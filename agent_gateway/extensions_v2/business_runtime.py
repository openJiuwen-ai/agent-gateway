# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Private invocation binding for replaceable Gateway business boundaries."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from agent_gateway.extensions_v2._business_invocation import Invocation, current_invocation
from agent_gateway.extensions_v2.business_models import (
    EVENT_CONTRACTS,
    EVENT_MESSAGE_NORMALIZE,
    AdmissionInput,
    Admitted,
    AnonymousPrincipal,
    BusinessContext,
    DirectResponse,
    IdentityVerifyInput,
    NormalizedMessages,
    Rejected,
    ResolvedPrincipal,
    VerifiedEvidence,
)
from agent_gateway.extensions_v2.business_streams import release_invocation_streams

logger = logging.getLogger(__name__)

EVENT_IDENTITY_RESOLVE = "gateway.identity_resolve"


@dataclass
class _CancelReceipt:
    """Private mutable outcome shared by parent and copied task contexts."""

    value: Any = None
    result: Any = None
    owner: "Invocation | None" = None


_CANCEL_RECEIPT: ContextVar[_CancelReceipt | None] = ContextVar("gateway_cancel_receipt", default=None)

_HANDLER_OWNER: ContextVar[tuple[Any, Any] | None] = ContextVar("gateway_business_handler_owner", default=None)

_NOTIFY_ACTIVE: ContextVar[bool] = ContextVar("gateway_notify_active", default=False)


def _activation_released(activation: Any) -> bool:
    return bool(getattr(activation, "released", False) or getattr(activation, "_released", False))


def validate_input(event_type: str, value: Any) -> bool:
    if event_type not in EVENT_CONTRACTS or not isinstance(value, EVENT_CONTRACTS[event_type][0]):
        return False
    if not isinstance(value.context, BusinessContext):
        return False
    if event_type == EVENT_MESSAGE_NORMALIZE:
        from agent_gateway.extensions_v2.business_models import BusinessMessage

        return (
            isinstance(value.message, BusinessMessage)
            and isinstance(value.message.text, str)
            and isinstance(value.message.parts, tuple)
        )
    return True


def validate_result(event_type: str, value: Any) -> bool:
    if event_type not in EVENT_CONTRACTS or not isinstance(value, EVENT_CONTRACTS[event_type][1]):
        return False
    if isinstance(value, DirectResponse):
        return isinstance(value.value, str) and (value.reason is None or isinstance(value.reason, str))
    if event_type == EVENT_MESSAGE_NORMALIZE and isinstance(value, NormalizedMessages):
        from agent_gateway.extensions_v2.business_models import BusinessMessage

        return isinstance(value.messages, tuple) and all(
            isinstance(message, BusinessMessage) and isinstance(message.text, str)
            and isinstance(message.parts, tuple) for message in value.messages
        )
    return True


def _handler_failure(event_type: str) -> Rejected:
    label = "normalization" if event_type == EVENT_MESSAGE_NORMALIZE else "business"
    return Rejected("INTERNAL_ERROR", f"{label} handler failed")


def register_business_events(bus: Any) -> None:
    from agent_gateway.extensions_v2.event_types.matching import match_pattern_subset

    async def core(event: Any, ops: Any, next_handler: Any) -> Any:
        del next_handler
        invocation = ops.trigger_context
        if not isinstance(invocation, Invocation) or not invocation.active:
            return Rejected("FORBIDDEN", "missing business scope")
        if invocation.event_type != event.event_type or not validate_input(event.event_type, event.event_input):
            return Rejected("INVALID_ARGUMENT", "invalid business input")
        if event.event_input.context != invocation.trusted_context:
            return Rejected("FORBIDDEN", "trusted context cannot be replaced")
        result = await invocation.execute(event.event_input)
        if not validate_result(event.event_type, result):
            raise TypeError("invalid native business result")
        return result

    for event_type in EVENT_CONTRACTS:
        bus.register_event_type(event_type, match_pattern_subset, core)


def make_identity_verify(
    *,
    provider: str,
    resolve: Callable[[], Awaitable[ResolvedPrincipal | AnonymousPrincipal | Rejected]],
) -> Callable[[IdentityVerifyInput], Awaitable[VerifiedEvidence | Rejected]]:
    """Bind verification to this invocation, leaving principal caching to the caller."""
    async def identity_verify(value: IdentityVerifyInput) -> VerifiedEvidence | Rejected:
        if value.provider != provider:
            return Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")
        if value.credential_ref is not None:
            return Rejected("FORBIDDEN", "credential reference does not belong to this invocation")
        principal = await resolve()
        if isinstance(principal, Rejected):
            return principal
        if not isinstance(principal, ResolvedPrincipal):
            return Rejected("UNAUTHENTICATED", "current request has no verified identity")
        return VerifiedEvidence(
            provider=value.provider, subject=principal.principal_id,
            claims=principal.attributes, provenance=principal.provenance,
        )

    return identity_verify


def make_native_admission(
    *,
    intent: str,
    attributes: Mapping[str, Any],
    label: str,
) -> Callable[[AdmissionInput], Awaitable[Admitted | Rejected]]:
    """Compare against the entry point's original mapping or its explicit snapshot."""
    async def native_admission(value: AdmissionInput) -> Admitted | Rejected:
        if value.intent != intent or value.attributes != attributes:
            return Rejected("NOT_SUPPORTED", f"native {label} admission does not support input changes")
        return Admitted()

    return native_admission


def has_active_user_handler(event_type: str, *, runtime: Any = None) -> bool:
    """True when a published USER handler may observe ``event_type``.

    ``GatewayRuntime.active`` checks for USER handlers across all events;
    ``has_user_handler`` narrows that check to this event. For older runtimes
    or test doubles without the event check, an explicit ``active=False``
    still skips the boundary. Otherwise, enabled and started runtimes without
    that check fall back to the full business boundary.
    """
    if runtime is None:
        from agent_gateway.extensions_v2.assembly import get_gateway_runtime

        runtime = get_gateway_runtime()
    if runtime is None:
        return False
    config = getattr(runtime, "config", None)
    if not getattr(config, "enabled", True) or not getattr(runtime, "_started", True):
        return False
    if getattr(runtime, "active", None) is False:
        return False
    checker = getattr(runtime, "has_user_handler", None)
    if callable(checker):
        return bool(checker(event_type))
    return True


async def invoke_business(
    event_type: str,
    value: Any,
    native: Callable[[Any], Awaitable[Any]],
    *,
    runtime: Any = None,
    operations: dict[str, tuple[Any, Callable[[Any], Awaitable[Any]]]] | None = None,
    services: dict[str, Callable[[Any], Awaitable[Any]]] | None = None,
) -> Any:
    """Execute one boundary, including when extensions are disabled."""
    if not validate_input(event_type, value):
        return Rejected("INVALID_ARGUMENT", "invalid business input")
    if runtime is None:
        from agent_gateway.extensions_v2.assembly import get_gateway_runtime

        runtime = get_gateway_runtime()
    original_value = value
    value = deepcopy(value)
    invocation = Invocation(event_type, native, value=value, trusted_context=deepcopy(value.context))
    for operation_type, (operation_input, executor) in (operations or {}).items():
        if not validate_input(operation_type, operation_input) or operation_input.context != value.context:
            return Rejected("FORBIDDEN", "operation does not match the trusted invocation scope")
        invocation.operations[operation_type] = (deepcopy(operation_input), executor)
    invocation.services.update(services or {})
    receipt = _CANCEL_RECEIPT.get()
    if (
        event_type == "gateway.southbound_cancel"
        and receipt is not None
        and receipt.owner is None
    ):
        receipt.owner = invocation
    token = invocation.bind()
    result = None
    try:
        if runtime is None or not runtime.config.enabled or not runtime._started:
            result = await invocation.execute(value)
        else:
            from openjiuwen.core.events import Event, SessionContext

            context = value.context
            result = await runtime.bus.trigger(
                Event(event_type, value),
                SessionContext(context.session_id or "gateway:business", None, {}),
                trigger_context=invocation,
            )
        if value.context != invocation.trusted_context:
            result = Rejected("FORBIDDEN", "trusted context cannot be modified")
        elif value != original_value:
            result = Rejected("FORBIDDEN", "authorized resource cannot be modified")
        if not validate_result(event_type, result):
            result = Rejected("INTERNAL_ERROR", "invalid business result")
        receipt = _CANCEL_RECEIPT.get()
        # Only the host cancel boundary that claimed this receipt may record
        # its outcome. Nested or inherited cancels — even when another business
        # event replaced ``_CURRENT`` — must never replace the host result.
        if (
            event_type == "gateway.southbound_cancel"
            and receipt is not None
            and receipt.owner is invocation
        ):
            receipt.value = value
            receipt.result = result
        return result
    finally:
        invocation.deactivate()
        try:
            await release_invocation_streams(invocation, result if validate_result(event_type, result) else None)
        finally:
            invocation.reset(token)


async def execute_operation(ops: Any, event_type: str, changes: dict[str, Any]) -> Any:
    """Run an independent native action in the handler's existing trusted scope."""
    invocation = current_invocation()
    if invocation is None or not invocation.active:
        return Rejected("FORBIDDEN", "business invocation has ended")
    binding = invocation.bindings.get(ops)
    if binding is None:
        return Rejected("FORBIDDEN", "handler scope has ended")
    activation, current_value = binding
    if _HANDLER_OWNER.get() != (activation, ops):
        return Rejected("FORBIDDEN", "operation belongs to another handler activation")
    if _activation_released(activation):
        return Rejected("INACTIVE_PACKAGE", "package activation is no longer active")
    if current_value.context != invocation.trusted_context:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    executor = invocation.native
    if event_type != invocation.event_type:
        operation = invocation.operations.get(event_type)
        if operation is None:
            return Rejected("NOT_SUPPORTED", "operation is not bound at this business boundary")
        if invocation.event_type == EVENT_IDENTITY_RESOLVE:
            return Rejected("FORBIDDEN", "identity has not been established")
        current_value, executor = operation
        if current_value.context != invocation.trusted_context:
            return Rejected("FORBIDDEN", "operation scope has changed")
    if "context" in changes:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    try:
        value = replace(deepcopy(current_value), **changes)
    except TypeError:
        return Rejected("INVALID_ARGUMENT", "invalid operation arguments")
    if not validate_input(event_type, value):
        return Rejected("INVALID_ARGUMENT", "invalid business input")
    result = await executor(value)
    if value.context != invocation.trusted_context:
        return Rejected("FORBIDDEN", "trusted context cannot be modified")
    if not validate_result(event_type, result):
        return Rejected("INTERNAL_ERROR", "invalid native operation result")
    return result


async def execute_service(ops: Any, service: str, changes: dict[str, Any]) -> Any:
    """Execute a host-bound output action without registering another event."""
    from agent_gateway.extensions_v2.business_models import DeliveryInput, DeliveryReceipt

    invocation = current_invocation()
    if invocation is None or not invocation.active:
        return Rejected("FORBIDDEN", "business invocation has ended")
    binding = invocation.bindings.get(ops)
    if binding is None:
        return Rejected("FORBIDDEN", "handler is no longer active")
    activation, current_value = binding
    if _HANDLER_OWNER.get() != (activation, ops):
        return Rejected("FORBIDDEN", "service belongs to another handler activation")
    if _activation_released(activation):
        return Rejected("INACTIVE_PACKAGE", "package activation is no longer active")
    if current_value.context != invocation.trusted_context or "context" in changes:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    if invocation.event_type == EVENT_IDENTITY_RESOLVE:
        return Rejected("FORBIDDEN", "identity has not been established")
    executor = invocation.services.get(service)
    if service not in ("notify", "identity_verify") or executor is None:
        return Rejected("NOT_SUPPORTED", "service is not bound at this boundary")
    if service == "identity_verify":
        context = deepcopy(invocation.trusted_context)
        try:
            value = IdentityVerifyInput(context=context, **deepcopy(changes))
        except TypeError:
            return Rejected("INVALID_ARGUMENT", "invalid identity verification arguments")
        if not isinstance(value.provider, str) or not value.provider:
            return Rejected("INVALID_ARGUMENT", "provider is required")
        if value.credential_ref is not None and not isinstance(value.credential_ref, str):
            return Rejected("INVALID_ARGUMENT", "credential reference must be opaque text")
        try:
            result = await executor(value)
        except Exception:
            logger.warning("identity verification service failed", exc_info=True)
            return Rejected("IDENTITY_VERIFICATION_FAILED", "identity verification failed")
        if invocation.trusted_context != context:
            return Rejected("FORBIDDEN", "trusted context cannot be modified")
        if not isinstance(result, (VerifiedEvidence, Rejected)):
            return Rejected("INTERNAL_ERROR", "invalid identity evidence")
        return result
    if _NOTIFY_ACTIVE.get():
        return Rejected("RECURSIVE_NOTIFY", "notify action cannot notify recursively")
    try:
        attributes = deepcopy(dict(invocation.trusted_context.attributes))
        attributes["parent_trace"] = {
            "event": invocation.event_type,
            "session_id": invocation.trusted_context.session_id,
            "request_id": str(getattr(current_value, "payload", {}).get("id", ""))
            if isinstance(getattr(current_value, "payload", None), dict) else "",
        }
        context = replace(deepcopy(invocation.trusted_context), attributes=attributes)
        value = DeliveryInput(context=context, **deepcopy(changes))
    except TypeError:
        return Rejected("INVALID_ARGUMENT", "invalid notify arguments")
    token = _NOTIFY_ACTIVE.set(True)
    try:
        result = await executor(value)
        if not isinstance(result, (DeliveryReceipt, Rejected)):
            return Rejected("INTERNAL_ERROR", "invalid notify receipt")
        return result
    except Exception:
        logger.warning("notify business service failed", exc_info=True)
        return Rejected("DELIVERY_FAILED", "notify output failed")
    finally:
        _NOTIFY_ACTIVE.reset(token)


async def run_business_handler(handler: Any, activation: Any, event: Any, ops: Any, event_next: Any) -> Any:
    """Prevent Core's handler skip policy from turning a failed decision into allow."""
    invocation = current_invocation()
    if invocation is None or not invocation.active:
        return Rejected("FORBIDDEN", "missing business scope")
    if not validate_input(event.event_type, event.event_input):
        return Rejected("INVALID_ARGUMENT", "invalid business input")
    if event.event_input.context != invocation.trusted_context:
        return Rejected("FORBIDDEN", "trusted context cannot be replaced")
    previous_binding = invocation.bindings.get(ops)
    binding = (activation, event.event_input)
    invocation.bindings[ops] = binding
    token = _HANDLER_OWNER.set((activation, ops))
    next_failed = False

    async def guarded_next(*args: Any, **kwargs: Any) -> Any:
        nonlocal next_failed
        try:
            result = event_next(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
            return result
        except BaseException:
            next_failed = True
            raise

    try:
        result = handler(event, ops, guarded_next)
        if inspect.isawaitable(result):
            result = await result
        if not validate_result(event.event_type, result):
            return Rejected("INTERNAL_ERROR", "invalid extension result")
        return result
    except Exception:
        # Errors raised by the core/native path are domain errors (for example
        # AG-UI request validation) and must keep propagating so transports can
        # map them to their own status codes.
        if next_failed:
            raise
        return _handler_failure(event.event_type)
    finally:
        _HANDLER_OWNER.reset(token)
        if invocation.bindings.get(ops) is binding:
            if previous_binding is None:
                invocation.bindings.pop(ops, None)
            else:
                invocation.bindings[ops] = previous_binding
