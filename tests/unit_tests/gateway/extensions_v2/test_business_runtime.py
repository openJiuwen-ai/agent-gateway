# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Business boundary substitution and at-most-once effects."""

from dataclasses import replace
from types import SimpleNamespace

from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE, SessionContext

from agent_gateway.extensions_v2.business_models import (
    Admitted, AdmissionInput, BusinessContext, Rejected,
)
from agent_gateway.extensions_v2.business_runtime import (
    execute_operation, invoke_business, register_business_events, run_business_handler,
)


async def _runtime():
    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)


def _input():
    return AdmissionInput(BusinessContext("test", "request"), "original")


async def test_business_event_preserves_core_session_scope():
    from agent_gateway.extensions_v2.business_runtime import current_invocation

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


async def test_nested_handler_cannot_use_another_activation_ops():
    runtime = await _runtime()
    outer_ops = object()
    inner_ops = object()
    outer_activation = object()
    inner_activation = object()
    calls = []

    async def native(value):
        calls.append(value)
        return Admitted()

    async def inner(event, ops, next_handler):
        result = await execute_operation(outer_ops, event.event_type, {})
        assert result.code == "FORBIDDEN"
        return Admitted()

    async def outer(event, ops, next_handler):
        await run_business_handler(inner, inner_activation, event, inner_ops, next_handler)
        return await execute_operation(outer_ops, event.event_type, {})

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(outer, outer_activation, event, outer_ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Admitted)
    assert len(calls) == 1
