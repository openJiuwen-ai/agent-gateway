# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Gateway business Ops actions bound to one invocation scope."""

from types import SimpleNamespace

import pytest

from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus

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


async def test_control_ops_keep_bound_arguments_when_params_are_omitted():
    from agent_gateway.extensions_v2.business_models import ControlApplied, ControlInput

    runtime = await _runtime()
    value = ControlInput(BusinessContext("test", "control"), "workspace.switch", {"workspace_id": "bound"})
    calls = []

    async def native(current):
        calls.append(current)
        return ControlApplied(dict(current.args))

    async def handler(event, ops, next_handler):
        return await ops.gateway.control("workspace.switch")

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_control", wrapped, {})
    result = await invoke_business("gateway.southbound_control", value, native, runtime=runtime)
    # An omitted argument keeps the bound input value instead of clearing it.
    assert result.state == {"workspace_id": "bound"}
    assert len(calls) == 1
    assert calls[0].args == {"workspace_id": "bound"}
    assert calls[0].target is None


async def test_file_ops_pass_explicit_business_target():
    from agent_gateway.extensions_v2.business_models import FileInput, FileRead, TargetSpec

    runtime = await _runtime()
    target = TargetSpec(instance_id="selected-agent")
    value = FileInput(BusinessContext("test", "file"), "read", "/workspace/a.txt")
    calls = []

    async def native(current):
        calls.append(current)
        return FileRead(current.content, current.options)

    async def handler(event, ops, next_handler):
        return await ops.gateway.file("read", "/workspace/a.txt", "body", None, target)

    async def wrapped(event, ops, next_handler):
        return await run_business_handler(handler, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_file", wrapped, {})
    result = await invoke_business("gateway.southbound_file", value, native, runtime=runtime)
    assert result == FileRead("body", {})
    assert len(calls) == 1
    assert calls[0].target == target
    assert calls[0].context == value.context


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


async def test_method_route_ops_override_only_explicit_arguments():
    from agent_gateway.extensions_v2.business_models import LocalRoute, MethodRouteInput

    runtime = await _runtime()
    value = MethodRouteInput(BusinessContext("test", "route"), "session.create", {"original": True})
    calls = []
    saved = []
    foreign = []

    async def native(current):
        calls.append(current)
        if current.method != value.method:
            return Rejected("NOT_SUPPORTED", "native route does not support method changes")
        return LocalRoute(current.method, current.params, "local")

    async def outer(event, ops, next_handler):
        saved.append(ops)
        assert await ops.gateway.method_route("session.create", {"changed": True}) == LocalRoute(
            "session.create", {"changed": True}, "local",
        )
        assert (await ops.gateway.method_route("session.create")).params == {"original": True}
        assert await ops.gateway.method_route("session.resume") == Rejected(
            "NOT_SUPPORTED", "native route does not support method changes",
        )
        assert await ops.gateway.dispatch("chat.send") == Rejected(
            "NOT_SUPPORTED", "operation is not bound at this business boundary",
        )
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        foreign.append(await saved[0].gateway.method_route("session.create"))
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.method_route", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.method_route", wrapped_inner, {})
    result = await invoke_business("gateway.method_route", value, native, runtime=runtime)
    assert isinstance(result, LocalRoute)
    assert [current.method for current in calls] == [
        "session.create", "session.create", "session.resume", "session.create",
    ]
    assert foreign == [Rejected("FORBIDDEN", "operation belongs to another handler activation")]


async def test_cancel_ops_override_only_explicit_arguments():
    from agent_gateway.extensions_v2.business_models import CancelInput, Cancelled

    runtime = await _runtime()
    value = CancelInput(BusinessContext("test", "cancel"), "user", run_id="run-1", reason="original")
    calls = []
    saved = []
    foreign = []

    async def native(current):
        calls.append(current)
        if current.reason != value.reason:
            return Rejected("NOT_SUPPORTED", "native cancel does not support reason changes")
        return Cancelled(({"run_id": current.run_id},))

    async def outer(event, ops, next_handler):
        saved.append(ops)
        assert await ops.gateway.cancel("run-2", "original") == Cancelled(({"run_id": "run-2"},))
        assert (await ops.gateway.cancel()).targets == ({"run_id": "run-1"},)
        assert await ops.gateway.cancel("run-3", "changed") == Rejected(
            "NOT_SUPPORTED", "native cancel does not support reason changes",
        )
        assert await ops.gateway.method_route("session.create") == Rejected(
            "NOT_SUPPORTED", "operation is not bound at this business boundary",
        )
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        foreign.append(await saved[0].gateway.cancel("run-9"))
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_cancel", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.southbound_cancel", wrapped_inner, {})
    result = await invoke_business("gateway.southbound_cancel", value, native, runtime=runtime)
    assert result == Cancelled(({"run_id": "run-1"},))
    assert [current.run_id for current in calls] == ["run-2", "run-1", "run-3", "run-1"]
    assert foreign == [Rejected("FORBIDDEN", "operation belongs to another handler activation")]


async def test_cancel_ops_override_request_id_only_when_explicit():
    from agent_gateway.extensions_v2.business_models import CancelInput, Cancelled

    runtime = await _runtime()
    value = CancelInput(
        BusinessContext("test", "cancel"), "user", run_id="run-1", request_id="req-1",
    )
    calls = []

    async def native(current):
        calls.append(current)
        return Cancelled(({"request_id": current.request_id},))

    async def outer(event, ops, next_handler):
        assert await ops.gateway.cancel(request_id="req-2") == Cancelled(({"request_id": "req-2"},))
        assert (await ops.gateway.cancel()).targets == ({"request_id": "req-1"},)
        assert await ops.gateway.cancel("run-3", "reason", request_id="req-3") == Cancelled(
            ({"request_id": "req-3"},),
        )
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_cancel", wrapped_outer, {})
    result = await invoke_business("gateway.southbound_cancel", value, native, runtime=runtime)
    assert result == Cancelled(({"request_id": "req-1"},))
    assert [current.request_id for current in calls] == ["req-2", "req-1", "req-3", "req-1"]


async def test_identity_resolve_ops_keep_native_contract_and_block_other_boundaries():
    from agent_gateway.extensions_v2.business_models import (
        IdentityInput, MethodRouteInput, ResolvedPrincipal,
    )

    runtime = await _runtime()
    value = IdentityInput(BusinessContext("test", "identity"), "oidc", {"mode": "strict"})
    calls = []
    saved = []
    foreign = []

    async def native(current):
        calls.append(current)
        if current.provider != value.provider or current.hint != value.hint:
            return Rejected("NOT_SUPPORTED", "native identity does not support input changes")
        return ResolvedPrincipal("user-1", provenance="native")

    async def outer(event, ops, next_handler):
        saved.append(ops)
        assert await ops.gateway.identity_resolve() == ResolvedPrincipal("user-1", provenance="native")
        assert await ops.gateway.identity_resolve({"mode": "loose"}) == Rejected(
            "NOT_SUPPORTED", "native identity does not support input changes",
        )
        assert await ops.gateway.method_route("session.create") == Rejected(
            "FORBIDDEN", "identity has not been established",
        )
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        foreign.append(await saved[0].gateway.identity_resolve())
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.identity_resolve", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.identity_resolve", wrapped_inner, {})
    result = await invoke_business(
        "gateway.identity_resolve", value, native, runtime=runtime,
        operations={"gateway.method_route": (MethodRouteInput(value.context, "session.create", {}), native)},
    )
    assert result == ResolvedPrincipal("user-1", provenance="native")
    assert len(calls) == 3
    assert calls[1].hint == {"mode": "loose"}
    assert foreign == [Rejected("FORBIDDEN", "operation belongs to another handler activation")]


async def test_file_ops_override_only_explicit_arguments():
    from agent_gateway.extensions_v2.business_models import FileInput, FileRead

    runtime = await _runtime()
    value = FileInput(BusinessContext("test", "file"), "read", "/workspace/a.txt", None, {"encoding": "utf-8"})
    calls = []
    saved = []
    foreign = []

    async def native(current):
        calls.append(current)
        if current.path != value.path:
            return Rejected("NOT_SUPPORTED", "native file does not support path changes")
        return FileRead(current.content, current.options)

    async def outer(event, ops, next_handler):
        saved.append(ops)
        assert await ops.gateway.file("read", "/workspace/a.txt", "body", {"encoding": "utf-8"}) == FileRead(
            "body", {"encoding": "utf-8"},
        )
        kept = await ops.gateway.file("read", "/workspace/a.txt")
        assert kept.content is None and kept.metadata == {"encoding": "utf-8"}
        assert await ops.gateway.file("read", "/etc/passwd") == Rejected(
            "NOT_SUPPORTED", "native file does not support path changes",
        )
        assert await ops.gateway.control("workspace.switch") == Rejected(
            "NOT_SUPPORTED", "operation is not bound at this business boundary",
        )
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        foreign.append(await saved[0].gateway.file("read", "/workspace/a.txt"))
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.southbound_file", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.southbound_file", wrapped_inner, {})
    result = await invoke_business("gateway.southbound_file", value, native, runtime=runtime)
    assert result == FileRead(None, {"encoding": "utf-8"})
    assert [current.path for current in calls] == [
        "/workspace/a.txt", "/workspace/a.txt", "/etc/passwd", "/workspace/a.txt",
    ]
    assert foreign == [Rejected("FORBIDDEN", "operation belongs to another handler activation")]


async def test_identity_verify_ops_use_bound_service_and_reject_foreign_scope():
    from agent_gateway.extensions_v2.business_models import (
        IdentityInput, ResolvedPrincipal, VerifiedEvidence,
    )

    runtime = await _runtime()
    value = IdentityInput(BusinessContext("test", "identity"), "oidc")
    calls = []
    saved = []
    foreign = []

    async def native(current):
        return ResolvedPrincipal("user-1", provenance="native")

    async def verify(current):
        calls.append(current)
        if current.provider != value.provider:
            return Rejected("NOT_SUPPORTED", "identity provider is not configured for this request")
        if current.credential_ref is not None:
            return Rejected("FORBIDDEN", "credential reference does not belong to this invocation")
        return VerifiedEvidence(current.provider, "user-1")

    async def outer(event, ops, next_handler):
        saved.append(ops)
        assert await ops.gateway.identity_verify("oidc") == VerifiedEvidence("oidc", "user-1")
        assert await ops.gateway.identity_verify("other") == Rejected(
            "NOT_SUPPORTED", "identity provider is not configured for this request",
        )
        assert await ops.gateway.identity_verify("oidc", "foreign") == Rejected(
            "FORBIDDEN", "credential reference does not belong to this invocation",
        )
        assert await ops.gateway.identity_verify("") == Rejected("INVALID_ARGUMENT", "provider is required")
        assert await ops.gateway.notify("notice", {}) == Rejected(
            "FORBIDDEN", "identity has not been established",
        )
        return await next_handler(event)

    async def inner(event, ops, next_handler):
        foreign.append(await saved[0].gateway.identity_verify("oidc"))
        return await next_handler(event)

    async def wrapped_outer(event, ops, next_handler):
        return await run_business_handler(outer, object(), event, ops, next_handler)

    async def wrapped_inner(event, ops, next_handler):
        return await run_business_handler(inner, object(), event, ops, next_handler)

    runtime.bus.register_event_handler("gateway.identity_resolve", wrapped_outer, {})
    runtime.bus.register_event_handler("gateway.identity_resolve", wrapped_inner, {})
    result = await invoke_business(
        "gateway.identity_resolve", value, native, runtime=runtime, services={"identity_verify": verify},
    )
    assert result == ResolvedPrincipal("user-1", provenance="native")
    assert [current.provider for current in calls] == ["oidc", "other", "oidc"]
    assert foreign == [Rejected("FORBIDDEN", "service belongs to another handler activation")]
