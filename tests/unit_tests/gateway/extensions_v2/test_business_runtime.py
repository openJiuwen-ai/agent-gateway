# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Business boundary substitution and at-most-once effects."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, SessionContext

from agent_gateway.extensions_v2.business_models import (
    Admitted, AdmissionInput, BusinessContext, Rejected,
)
from agent_gateway.extensions_v2.business_runtime import (
    execute_operation, invoke_business, register_business_events, run_business_handler,
)
from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler


async def _runtime():
    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)


def _input():
    return AdmissionInput(BusinessContext("test", "request"), "original")


async def test_notify_without_host_is_explicitly_unsupported():
    runtime = await _runtime()
    results = []

    async def native(value):
        return Admitted()

    async def handler(event, ops, next_handler):
        results.append(await ops.gateway.notify("notice", {"content": "new"}))
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert results == [Rejected("NOT_SUPPORTED", "service is not bound at this boundary")]


async def test_notify_foreign_handler_cannot_use_saved_ops():
    from agent_gateway.extensions_v2.business_models import DeliveryReceipt

    runtime = await _runtime()
    saved = []
    results = []
    calls = []

    async def native(value):
        return Admitted()

    async def output(value):
        calls.append(value)
        return DeliveryReceipt(1)

    async def outer(event, ops, next_handler):
        saved.append(ops)
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        results.append(await saved[0].gateway.notify("notice", {}))
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.admission_decide", wrapped_inner, {})
    await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime, services={"notify": output})
    assert len(results) == 1
    assert results[0].code == "FORBIDDEN"
    assert calls == []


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


async def test_explicit_cross_boundary_service_is_independent_and_scoped():
    from agent_gateway.extensions_v2.business_models import BoundSession, SessionBindInput

    runtime = await _runtime()
    value = _input()
    calls = []
    saved = []

    async def bind(current):
        calls.append(current.session_id)
        return BoundSession(current.session_id)

    async def native(current):
        return Admitted()

    async def handler(event, ops, next_handler):
        saved.append(ops)
        first = await ops.gateway.session_bind("resume", "first")
        second = await ops.gateway.session_bind("resume", "second")
        assert first.session_id == "first"
        assert second.session_id == "second"
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business(
        "gateway.admission_decide", value, native, runtime=runtime,
        operations={"gateway.session_bind_decide": (SessionBindInput(value.context, "new"), bind)},
    )
    assert isinstance(result, Admitted)
    assert calls == ["first", "second"]
    assert (await saved[0].gateway.session_bind("new")).code == "FORBIDDEN"


@pytest.mark.parametrize("kind", ["authorize", "event_project", "delivery_plan"])
async def test_decision_ops_use_final_inputs_and_repeat_independently(kind):
    from agent_gateway.extensions_v2.business_models import (
        AuthorizationInput, Authorized, DeliveryInput, DeliveryPlan,
        ProjectInput, ProjectedFrames, ProtocolFrame, RecipientSpec,
    )

    runtime = await _runtime()
    context = BusinessContext("test", "decision")
    recipient = RecipientSpec("test", "target")
    if kind == "authorize":
        event_type = "gateway.authorization_decide"
        value = AuthorizationInput(context, "old", {})
    elif kind == "event_project":
        event_type = "gateway.event_project"
        value = ProjectInput(context, "old", {}, recipient)
    else:
        event_type = "gateway.delivery_decide"
        value = DeliveryInput(context, "old", {})
    calls = []
    saved = []

    async def native(current):
        calls.append(current)
        if kind == "authorize":
            return Authorized()
        if kind == "event_project":
            return ProjectedFrames((ProtocolFrame(current.event, current.payload),))
        return DeliveryPlan(current.targets)

    async def handler(event, ops, next_handler):
        saved.append(ops)
        for index in range(2):
            if kind == "authorize":
                result = await ops.gateway.authorize("read", {"id": index}, {"purpose": "test"})
            elif kind == "event_project":
                result = await ops.gateway.event_project("delta", {"index": index}, recipient)
            else:
                result = await ops.gateway.delivery_plan("delta", {"index": index}, (recipient,), {"order": index})
            assert not isinstance(result, Rejected)
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler(event_type, wrapped, {})
    await invoke_business(event_type, value, native, runtime=runtime)
    assert len(calls) == 3
    assert all(current.context == context for current in calls)
    if kind == "authorize":
        assert [current.resource for current in calls[:2]] == [{"id": 0}, {"id": 1}]
        assert calls[0].action == "read"
        assert calls[0].attributes == {"purpose": "test"}
        stale = await saved[0].gateway.authorize("read", {})
    elif kind == "event_project":
        assert [current.payload for current in calls[:2]] == [{"index": 0}, {"index": 1}]
        assert calls[0].recipient == recipient
        stale = await saved[0].gateway.event_project("delta", {})
    else:
        assert [current.options for current in calls[:2]] == [{"order": 0}, {"order": 1}]
        assert calls[0].targets == (recipient,)
        stale = await saved[0].gateway.delivery_plan("delta", {})
    assert stale.code == "FORBIDDEN"


async def test_target_ops_preserve_current_scope_and_run_independently():
    from agent_gateway.extensions_v2.business_models import ResolvedTarget, TargetInput, TargetRef, TargetSpec

    runtime = await _runtime()
    calls = []
    target = TargetSpec(instance_id="configured", transport="websocket")
    value = TargetInput(BusinessContext("test", "target"), "chat.send", target, False)

    async def native(current):
        calls.append(current)
        return ResolvedTarget(target, TargetRef(str(len(calls))))

    async def handler(event, ops, next_handler):
        first = await ops.gateway.target_resolve("chat.send", target, False)
        second = await ops.gateway.target_resolve("chat.send", target, False)
        assert first.reference != second.reference
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_target", wrapped, {})
    result = await invoke_business("gateway.southbound_target", value, native, runtime=runtime)
    assert result.reference.token == "3"
    assert calls == [value, value, value]


async def test_dispatch_ops_pass_explicit_mode_target_and_timeout():
    from agent_gateway.extensions_v2.business_models import DispatchInput, TargetRef, UnaryResult

    runtime = await _runtime()
    reference = TargetRef("scoped-target")
    calls = []
    value = DispatchInput(BusinessContext("test", "dispatch"), "original", {}, "unary")

    async def native(current):
        calls.append(current)
        return UnaryResult(current.method)

    async def handler(event, ops, next_handler):
        return await ops.gateway.dispatch("changed", {"text": "hello"}, 12.0, "stream", reference)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_dispatch", wrapped, {})
    result = await invoke_business("gateway.southbound_dispatch", value, native, runtime=runtime)
    assert result.value == "changed"
    assert len(calls) == 1
    assert calls[0].mode == "stream"
    assert calls[0].target == reference
    assert calls[0].timeout == 12.0
    assert calls[0].params == {"text": "hello"}


async def test_control_ops_pass_explicit_business_target():
    from agent_gateway.extensions_v2.business_models import ControlApplied, ControlInput, TargetSpec

    runtime = await _runtime()
    target = TargetSpec(instance_id="selected-agent")
    value = ControlInput(BusinessContext("test", "control"), "workspace.switch")
    calls = []

    async def native(current):
        calls.append(current)
        return ControlApplied({"workspace_id": current.args["workspace_id"]})

    async def handler(event, ops, next_handler):
        return await ops.gateway.control("workspace.switch", {"workspace_id": "chosen"}, target)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_control", wrapped, {})
    result = await invoke_business("gateway.southbound_control", value, native, runtime=runtime)
    assert result.state == {"workspace_id": "chosen"}
    assert len(calls) == 1
    assert calls[0].target == target
    assert calls[0].context == value.context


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


async def test_ops_actions_are_independent_of_next_and_expire_with_invocation():
    runtime = await _runtime()
    calls = []
    retained = []

    async def native(value):
        calls.append(value.intent)
        return Admitted({"intent": value.intent})

    async def handler(event, ops, next_handler):
        retained.append(ops)
        first = await ops.gateway.admission_check("one")
        second = await ops.gateway.admission_check("two")
        assert first.attributes == {"intent": "one"}
        assert second.attributes == {"intent": "two"}
        return await next_handler(event)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    result = await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime)
    assert isinstance(result, Admitted)
    assert calls == ["one", "two", "original"]
    assert (await retained[0].gateway.admission_check()).code == "FORBIDDEN"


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


async def test_ops_cannot_replace_trusted_context_or_cross_identity_boundary():
    runtime = await _runtime()

    async def native(value):
        return Admitted()

    async def handler(event, ops, next_handler):
        forbidden = await execute_operation(ops, event.event_type, {"context": BusinessContext("evil", "evil")})
        assert forbidden.code == "FORBIDDEN"
        assert (await ops.gateway.session_bind("new")).code == "NOT_SUPPORTED"
        return Admitted()

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.admission_decide", wrapped, {})
    assert isinstance(await invoke_business("gateway.admission_decide", _input(), native, runtime=runtime), Admitted)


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
