# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Business boundary substitution and at-most-once effects."""

from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, get_type_hints
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE, SessionContext

from agent_gateway.extensions_v2.business_models import (
    EVENT_MESSAGE_NORMALIZE,
    Admitted, AdmissionInput, AnonymousPrincipal, BusinessContext, DeliveryInput, DeliveryReceipt, DirectResponse, DirectValue,
    IdentityInput, IdentityVerifyInput, MethodRouteInput, Rejected, ResolvedPrincipal, VerifiedEvidence,
)
from agent_gateway.extensions_v2.business_runtime import (
    Invocation, current_invocation, execute_operation, execute_service, has_active_user_handler,
    invoke_business, make_identity_verify, make_native_admission, register_business_events,
    run_business_handler, validate_result,
)


async def _runtime():
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)


def _input():
    return AdmissionInput(BusinessContext("test", "request"), "original")


async def _invoke_admission(handler, *, value=None, services=None, operations=None, activation=None):
    runtime = await _runtime()
    activation = activation or SimpleNamespace(released=False)

    async def native(value):
        return Admitted()

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, activation, event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    return await invoke_business(
        "gateway.admission_decide", _input() if value is None else value, native, runtime=runtime,
        operations=operations, services=services,
    )


async def _verify(ops, credential_ref, provider="oidc"):
    return await execute_service(ops, "identity_verify", {"provider": provider, "credential_ref": credential_ref})


@pytest.mark.parametrize(("provider", "credential_ref", "expected"), [
    ("other", None, Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")),
    ("other", "ref", Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")),
    ("native", "ref", Rejected("FORBIDDEN", "credential reference does not belong to this invocation")),
])
async def test_identity_verify_rejects_foreign_input_before_lookup(provider, credential_ref, expected):
    resolve = AsyncMock()
    verify = make_identity_verify(provider="native", resolve=resolve)
    value = IdentityVerifyInput(BusinessContext("test", "identity"), provider, credential_ref)

    assert await verify(value) == expected
    resolve.assert_not_called()


async def test_identity_verify_rejects_an_anonymous_principal():
    verify = make_identity_verify(provider="native", resolve=AsyncMock(return_value=AnonymousPrincipal()))
    value = IdentityVerifyInput(BusinessContext("test", "identity"), "native")

    assert await verify(value) == Rejected("UNAUTHENTICATED", "current request has no verified identity")


async def test_identity_verify_leaves_caching_to_the_caller_and_preserves_rejections():
    principal = ResolvedPrincipal("u-1", provenance="native", attributes={"scope": {"read"}})
    rejection = Rejected("UPSTREAM", "identity service unavailable")
    resolve = AsyncMock(side_effect=[principal, rejection])
    verify = make_identity_verify(provider="native", resolve=resolve)
    value = IdentityVerifyInput(BusinessContext("test", "identity"), "native")

    assert await verify(value) == VerifiedEvidence("native", "u-1", claims={"scope": {"read"}}, provenance="native")
    assert await verify(value) is rejection
    assert resolve.await_count == 2


@pytest.mark.parametrize("label", ["HTTP", "WS", "A2A", "IM"])
@pytest.mark.parametrize("changes", [{"intent": "changed"}, {"attributes": {"scope": "write"}}])
async def test_native_admission_rejects_changed_input(label, changes):
    value = _input()
    admit = make_native_admission(intent=value.intent, attributes=value.attributes, label=label)

    assert await admit(replace(value, **changes)) == Rejected(
        "NOT_SUPPORTED", f"native {label} admission does not support input changes",
    )


@pytest.mark.parametrize(("label", "snapshot"), [("HTTP", True), ("A2A", True), ("WS", False), ("IM", False)])
async def test_native_admission_respects_the_entry_points_attribute_mapping(label, snapshot):
    attributes = {"scope": ["read"]}
    value = replace(_input(), attributes=attributes)
    admit = make_native_admission(
        intent=value.intent, attributes=dict(attributes) if snapshot else attributes, label=label,
    )

    assert await admit(replace(value, attributes={"scope": ["read"]})) == Admitted()
    attributes["scope"] = ["write"]
    if snapshot:
        assert await admit(value) == Rejected("NOT_SUPPORTED", f"native {label} admission does not support input changes")
    else:
        assert await admit(value) == Admitted()


def test_invocation_type_hints_resolve_at_runtime():
    assert get_type_hints(Invocation)["streams"] == list[Any]


async def test_native_frozen_error_propagates_unchanged_after_scope_cleanup():
    @dataclass(frozen=True)
    class DomainError(Exception):
        code: str

    error = DomainError("denied")
    runtime = SimpleNamespace(config=SimpleNamespace(enabled=False))

    async def native(value):
        raise error

    with pytest.raises(DomainError) as raised:
        await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert raised.value is error
    assert current_invocation() is None


async def test_business_event_preserves_core_session_scope():
    runtime = await _runtime()
    calls = []
    value = AdmissionInput(BusinessContext("test", "request", session_id="session-probe"), "original")

    async def native(current):
        calls.append(current)
        return Admitted()

    async def handler(event, ops, next_handler):
        assert isinstance(event, Event)
        assert isinstance(ops.session_context, SessionContext)
        assert ops.session_context.session_id == "session-probe"
        assert ops.trigger_context is current_invocation()
        assert event.event_input.context == value.context
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", value, native, runtime=runtime)
    assert isinstance(result, Admitted)
    assert calls == [value]
    assert current_invocation() is None


async def test_cross_boundary_service_cannot_capture_another_scope():
    from agent_gateway.extensions_v2.business_models import SessionBindInput

    async def native(current):
        raise AssertionError("mismatched binding must not execute")

    result = await invoke_business(
        "gateway.admission_decide", _input(), native,
        operations={"gateway.session_bind_decide": (
            SessionBindInput(BusinessContext("other", "request"), "new"), native,
        )},
    )
    assert result.code == "FORBIDDEN"


async def test_native_uses_current_input_and_runs_once():
    runtime = await _runtime()
    seen = []

    async def native(value):
        seen.append(value.intent)
        return Admitted({"intent": value.intent})

    async def handler(event, ops, next_handler):
        changed = Event(event.event_type, replace(event.event_input, intent="changed"))
        first = await next_handler(changed)
        second = await next_handler(changed)
        assert first is second
        return second

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert result.attributes == {"intent": "changed"}
    assert seen == ["changed"]


async def test_direct_result_does_not_execute_native():
    runtime = await _runtime()

    async def native(value):
        raise AssertionError("native must not execute")

    async def handler(event, ops, next_handler):
        return Rejected("FORBIDDEN")

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert result == Rejected("FORBIDDEN")


async def test_failed_packaged_handler_does_not_fail_open():
    runtime = await _runtime()
    calls = []

    async def native(value):
        calls.append(value)
        return Admitted()

    async def failing(event, ops, next_handler):
        raise ValueError("failure before next")

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(failing, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Rejected)
    assert not calls


async def test_failure_after_next_does_not_repeat_effect():
    runtime = await _runtime()
    calls = []

    async def native(value):
        calls.append(value)
        return Admitted()

    async def failing(event, ops, next_handler):
        await next_handler(event)
        raise ValueError("failure after next")

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(failing, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Rejected)
    assert len(calls) == 1


async def test_next_cannot_change_trusted_context():
    runtime = await _runtime()
    calls = []

    async def native(value):
        calls.append(value)
        return Admitted()

    async def handler(event, ops, next_handler):
        forged = replace(event.event_input, context=BusinessContext("web", "request", principal_id="admin"))
        return await next_handler(event.__class__(event.event_type, forged))

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Rejected)
    assert result.code == "FORBIDDEN"
    assert calls == []


async def test_nested_context_mutation_is_rejected_without_changing_host():
    runtime = await _runtime()
    original = AdmissionInput(BusinessContext("test", "request", attributes={"identity": {"role": "user"}}), "original")

    async def native(value):
        raise AssertionError("direct takeover must not run native")

    async def handler(event, ops, next_handler):
        event.event_input.context.attributes["identity"]["role"] = "admin"
        return Admitted()

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", original, native, runtime=runtime)
    assert result.code == "FORBIDDEN"
    assert original.context.attributes == {"identity": {"role": "user"}}


async def test_context_mutation_after_next_is_rejected():
    runtime = await _runtime()
    original = AdmissionInput(BusinessContext("test", "request", attributes={"roles": ["user"]}), "original")
    calls = []

    async def native(value):
        calls.append(tuple(value.context.attributes["roles"]))
        return Admitted()

    async def handler(event, ops, next_handler):
        result = await next_handler(event)
        event.event_input.context.attributes["roles"].append("admin")
        return result

    runtime.bus.register_event_handler("gateway.admission_decide", handler, {})
    result = await invoke_business("gateway.admission_decide", original, native, runtime=runtime)
    assert result.code == "FORBIDDEN"
    assert calls == [("user",)]
    assert original.context.attributes["roles"] == ["user"]


async def test_handler_payload_mutation_is_rejected_without_changing_caller():
    original = AdmissionInput(BusinessContext("test", "request"), "original", {"role": "user"})

    async def handler(event, ops, next_handler):
        event.event_input.attributes["role"] = "admin"
        return await next_handler(event)

    result = await _invoke_admission(handler, value=original)
    assert result == Rejected("FORBIDDEN", "authorized resource cannot be modified")
    assert original.attributes == {"role": "user"}


async def test_nested_cancel_under_another_event_cannot_overwrite_host_receipt():
    from agent_gateway.extensions_v2.business_models import Cancelled, CancelInput
    from agent_gateway.extensions_v2.business_runtime import _CANCEL_RECEIPT, _CancelReceipt

    runtime = await _runtime()
    receipt = _CancelReceipt()
    token = _CANCEL_RECEIPT.set(receipt)
    host_value = CancelInput(
        BusinessContext("e2a", "southbound_cancel", session_id="session"), source="host",
    )
    nested_value = CancelInput(
        BusinessContext("e2a", "southbound_cancel", session_id="session"), source="nested",
    )
    host_result = Cancelled(({"session_id": "session", "run_id": "host"},))
    nested_result = Cancelled(({"session_id": "session", "run_id": "nested"},))

    async def admission_native(value):
        return Admitted()

    async def nested_native(value):
        return nested_result

    async def admission_handler(event, ops, next_handler):
        nested = await invoke_business(
            "gateway.southbound_cancel", nested_value, nested_native, runtime=runtime,
        )
        assert nested is nested_result
        return await next_handler(event)

    async def host_native(value):
        return host_result

    async def cancel_handler(event, ops, next_handler):
        if event.event_input.source == "host":
            other = await invoke_business(
                "gateway.admission_decide",
                AdmissionInput(BusinessContext("test", "request"), "trigger"),
                admission_native, runtime=runtime,
            )
            assert isinstance(other, Admitted)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.admission_decide", admission_handler, {})
    runtime.bus.register_event_handler("gateway.southbound_cancel", cancel_handler, {})
    try:
        result = await invoke_business("gateway.southbound_cancel", host_value, host_native, runtime=runtime)
        assert result is host_result
        assert receipt.result is host_result
        assert receipt.value == host_value
    finally:
        _CANCEL_RECEIPT.reset(token)


async def test_concurrent_nested_cancels_cannot_overwrite_host_receipt():
    import asyncio

    from agent_gateway.extensions_v2.business_models import Cancelled, CancelInput
    from agent_gateway.extensions_v2.business_runtime import _CANCEL_RECEIPT, _CancelReceipt

    runtime = await _runtime()
    receipt = _CancelReceipt()
    token = _CANCEL_RECEIPT.set(receipt)
    host_value = CancelInput(
        BusinessContext("e2a", "southbound_cancel", session_id="session"), source="host",
    )
    host_result = Cancelled(({"session_id": "session", "run_id": "host"},))
    nested_results = []

    async def admission_native(value):
        return Admitted()

    async def nested_native(value):
        return Cancelled(({"session_id": "session", "run_id": value.run_id},))

    async def admission_handler(event, ops, next_handler):
        run_id = event.event_input.intent
        nested = await invoke_business(
            "gateway.southbound_cancel",
            CancelInput(
                BusinessContext("e2a", "southbound_cancel", session_id="session"),
                source="nested", run_id=run_id,
            ),
            nested_native, runtime=runtime,
        )
        nested_results.append(nested)
        return await next_handler(event)

    async def host_native(value):
        return host_result

    async def cancel_handler(event, ops, next_handler):
        if event.event_input.source == "host":
            others = await asyncio.gather(
                invoke_business(
                    "gateway.admission_decide",
                    AdmissionInput(BusinessContext("test", "request"), "nested-a"),
                    admission_native, runtime=runtime,
                ),
                invoke_business(
                    "gateway.admission_decide",
                    AdmissionInput(BusinessContext("test", "request"), "nested-b"),
                    admission_native, runtime=runtime,
                ),
            )
            assert all(isinstance(item, Admitted) for item in others)
        return await next_handler(event)

    runtime.bus.register_event_handler("gateway.admission_decide", admission_handler, {})
    runtime.bus.register_event_handler("gateway.southbound_cancel", cancel_handler, {})
    try:
        result = await invoke_business("gateway.southbound_cancel", host_value, host_native, runtime=runtime)
        assert result is host_result
        assert sorted(item.targets[0]["run_id"] for item in nested_results) == ["nested-a", "nested-b"]
        assert receipt.result is host_result
        assert receipt.value == host_value
    finally:
        _CANCEL_RECEIPT.reset(token)


async def test_nested_handler_cannot_use_another_activation_ops():
    runtime = await _runtime()
    outer_ops = object()
    inner_ops = object()
    outer_activation = object()
    inner_activation = object()
    calls = []
    observed = []

    async def native(value):
        calls.append(value)
        return Admitted()

    async def inner(event, ops, next_handler):
        observed.append(await execute_operation(outer_ops, event.event_type, {}))
        return Admitted()

    async def outer(event, ops, next_handler):
        nested = await run_business_handler(inner, inner_activation, event, inner_ops, next_handler)
        assert isinstance(nested, Admitted)
        return await execute_operation(outer_ops, event.event_type, {})

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(outer, outer_activation, event, outer_ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Admitted)
    assert len(calls) == 1
    assert observed == [Rejected("FORBIDDEN", "operation belongs to another handler activation")]


async def test_invalid_context_is_rejected_before_native():
    async def native(value):
        raise AssertionError("invalid input must not run native")

    result = await invoke_business("gateway.admission_decide", AdmissionInput("invalid", "original"), native)
    assert result == Rejected("INVALID_ARGUMENT", "invalid business input")


def test_direct_response_text_requirement_is_preserved_for_message_normalize():
    assert validate_result(EVENT_MESSAGE_NORMALIZE, DirectResponse("answer"))
    assert not validate_result(EVENT_MESSAGE_NORMALIZE, DirectResponse({"event": "done"}))
    assert validate_result("gateway.method_route", DirectValue({"event": "done"}))
    assert not validate_result("gateway.method_route", DirectResponse("answer"))


async def test_execute_operation_unbound_scope_is_forbidden():
    async def handler(event, ops, next_handler):
        assert await execute_operation(object(), event.event_type, {}) == Rejected(
            "FORBIDDEN", "handler scope has ended",
        )
        return Admitted()

    assert isinstance(await _invoke_admission(handler), Admitted)


async def test_execute_service_notify_injects_parent_trace():
    received = []
    service_results = []

    async def notify(value):
        received.append(value)
        return DeliveryReceipt(sent=1)

    async def handler(event, ops, next_handler):
        service_results.append(await execute_service(ops, "notify", {"event": "gateway.admitted", "payload": {}}))
        return Admitted()

    result = await _invoke_admission(handler, services={"notify": notify})
    assert isinstance(result, Admitted)
    assert service_results == [DeliveryReceipt(sent=1)]
    assert len(received) == 1
    assert isinstance(received[0], DeliveryInput)
    assert received[0].context.attributes["parent_trace"] == {
        "event": "gateway.admission_decide",
        "session_id": None,
        "request_id": "",
    }


async def test_execute_service_rejects_recursive_notify():
    saved_ops = []
    nested = []
    service_results = []

    async def notify(value):
        nested.append(await execute_service(saved_ops[0], "notify", {"event": "again", "payload": {}}))
        return DeliveryReceipt(sent=1)

    async def handler(event, ops, next_handler):
        saved_ops.append(ops)
        service_results.append(await execute_service(ops, "notify", {"event": "once", "payload": {}}))
        return Admitted()

    result = await _invoke_admission(handler, services={"notify": notify})
    assert isinstance(result, Admitted)
    assert service_results == [DeliveryReceipt(sent=1)]
    assert nested and nested[0] == Rejected("RECURSIVE_NOTIFY", "notify action cannot notify recursively")


async def test_execute_service_identity_verify_validation_and_errors():
    async def verify(value):
        assert isinstance(value, IdentityVerifyInput)
        if value.credential_ref == "fail":
            raise ValueError("boom")
        if value.credential_ref == "invalid":
            return "invalid"
        if value.credential_ref == "mutate":
            value.context.attributes["role"] = "admin"
        return VerifiedEvidence(value.provider, "subject")

    async def handler(event, ops, next_handler):
        assert isinstance(await _verify(ops, "pass"), VerifiedEvidence)
        assert await _verify(ops, "fail") == Rejected("IDENTITY_VERIFICATION_FAILED", "identity verification failed")
        assert await _verify(ops, "invalid") == Rejected("INTERNAL_ERROR", "invalid identity evidence")
        assert await _verify(ops, "mutate") == Rejected("FORBIDDEN", "trusted context cannot be modified")
        assert await _verify(ops, "", provider="") == Rejected("INVALID_ARGUMENT", "provider is required")
        return Admitted()

    assert isinstance(await _invoke_admission(handler, services={"identity_verify": verify}), Admitted)


async def test_execute_service_guards_context_scope_and_activation():
    async def notify(value):
        return DeliveryReceipt(sent=1)

    async def handler(event, ops, next_handler):
        changed = await execute_service(
            ops, "notify", {"event": "x", "payload": {}, "context": BusinessContext("other", "phase")},
        )
        assert changed == Rejected("FORBIDDEN", "trusted context cannot be replaced")
        assert await execute_service(ops, "unknown", {}) == Rejected(
            "NOT_SUPPORTED", "service is not bound at this boundary",
        )
        assert await execute_service(object(), "notify", {"event": "x", "payload": {}}) == Rejected(
            "FORBIDDEN", "handler is no longer active",
        )
        return Admitted()

    assert isinstance(await _invoke_admission(handler, services={"notify": notify}), Admitted)


async def test_execute_service_rejects_released_activation():
    activation = SimpleNamespace(released=False)

    async def notify(value):
        return DeliveryReceipt(sent=1)

    async def handler(event, ops, next_handler):
        activation.released = True
        return await execute_service(ops, "notify", {"event": "x", "payload": {}})

    result = await _invoke_admission(handler, services={"notify": notify}, activation=activation)
    assert result == Rejected("INACTIVE_PACKAGE", "package activation is no longer active")


async def test_execute_service_rejects_other_handler_activation():
    outer_ops = object()
    inner_ops = object()
    outer_activation = object()
    inner_activation = object()
    calls = []
    service_results = []
    observed = []

    async def notify(value):
        calls.append(value)
        return DeliveryReceipt(sent=1)

    async def inner(event, ops, next_handler):
        observed.append(await execute_service(outer_ops, "notify", {"event": "x", "payload": {}}))
        return Admitted()

    async def outer(event, ops, next_handler):
        nested = await run_business_handler(inner, inner_activation, event, inner_ops, next_handler)
        assert isinstance(nested, Admitted)
        service_results.append(await execute_service(outer_ops, "notify", {"event": "x", "payload": {}}))
        return Admitted()

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(outer, outer_activation, event, outer_ops, next_handler)

    runtime = await _runtime()
    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})

    async def native(value):
        return Admitted()

    result = await invoke_business(
        "gateway.admission_decide", _input(), native, runtime=runtime, services={"notify": notify},
    )
    assert isinstance(result, Admitted)
    assert service_results == [DeliveryReceipt(sent=1)]
    assert len(calls) == 1
    assert observed == [Rejected("FORBIDDEN", "service belongs to another handler activation")]


async def test_identity_resolve_forbids_cross_boundary_operations_and_services():
    runtime = await _runtime()
    context = BusinessContext("test", "request")

    async def native(value):
        raise AssertionError("cross-boundary operation must not execute")

    async def notify(value):
        return DeliveryReceipt(sent=1)

    async def handler(event, ops, next_handler):
        result = await execute_operation(ops, "gateway.method_route", {})
        assert result == Rejected("FORBIDDEN", "identity has not been established")
        result = await execute_service(ops, "notify", {"event": "gateway.admitted", "payload": {}})
        assert result == Rejected("FORBIDDEN", "identity has not been established")
        return ResolvedPrincipal("user-1")

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.identity_resolve", wrapped, {})
    result = await invoke_business(
        "gateway.identity_resolve", IdentityInput(context, "oidc"), native, runtime=runtime,
        operations={"gateway.method_route": (MethodRouteInput(context, "session.create", {}), native)},
        services={"notify": notify},
    )
    assert result == ResolvedPrincipal("user-1")


def test_has_active_user_handler_checks_runtime_state_and_event(monkeypatch):
    from agent_gateway.extensions_v2 import assembly

    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    assert has_active_user_handler("gateway.event_project") is False

    def runtime(**overrides):
        values = {
            "config": SimpleNamespace(enabled=True),
            "_started": True,
            "active": True,
            "has_user_handler": lambda event_type: True,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    assert has_active_user_handler("gateway.event_project", runtime=runtime()) is True
    assert has_active_user_handler(
        "gateway.event_project", runtime=runtime(config=SimpleNamespace(enabled=False)),
    ) is False
    assert has_active_user_handler("gateway.event_project", runtime=runtime(_started=False)) is False
    assert has_active_user_handler("gateway.event_project", runtime=runtime(active=False)) is False
    assert has_active_user_handler(
        "gateway.event_project",
        runtime=runtime(has_user_handler=lambda event_type: event_type != "gateway.event_project"),
    ) is False

    fake_runtime = SimpleNamespace(config=SimpleNamespace(enabled=True), _started=True)
    assert has_active_user_handler("gateway.event_project", runtime=fake_runtime) is True
