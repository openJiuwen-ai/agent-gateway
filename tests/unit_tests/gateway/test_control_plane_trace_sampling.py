"""Control-plane RPCs must not open sampled traces."""

from types import SimpleNamespace

import pytest

from agent_gateway import telemetry
from agent_gateway.telemetry import CONTROL_PLANE_TRACE_METHODS

CONVERSATION_METHODS = ("chat.send", "chat.resume", "chat.user_answer",
                        "chat.interrupt", "chat.swarmflow_reply")


@pytest.fixture(autouse=True)
async def _isolate_gateway_telemetry():
    await telemetry.shutdown_gateway_telemetry()
    yield
    await telemetry.shutdown_gateway_telemetry()


def _enable_trace(monkeypatch):
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})


@pytest.mark.parametrize("method", CONVERSATION_METHODS)
def test_conversation_methods_stay_sampled(monkeypatch, method):
    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace("req-1", method, channel="web", connection_id="conn")
    assert operation is not None
    context = operation.span.get_span_context()
    assert context.is_valid
    assert context.trace_flags.sampled is True
    operation.finish("success")


@pytest.mark.parametrize("method", sorted(CONTROL_PLANE_TRACE_METHODS))
def test_control_plane_methods_are_not_sampled(monkeypatch, method):
    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace("req-1", method, channel="web", connection_id="conn")
    assert operation is not None
    context = operation.span.get_span_context()
    # The context must stay valid so downstream calls keep a real parent, while
    # staying unsampled so ParentBased samplers downstream skip the whole trace.
    assert context.is_valid
    assert context.trace_flags.sampled is False
    operation.finish("success")


def test_startup_queries_are_control_plane():
    assert {
        "extensions.v2.catalog", "plugin_packages.list", "agent_templates.list",
        "agent_groups.list", "project.pinned_sessions",
        "team.history.get", "personal_context.fetch.list_services", "personal_context.runtime.status",
        "personal_context.fetch.get_run_status", "jiuwenmate.conversation.list", "jiuwenmate.schedule.list",
        "group.get", "group.history.get", "group.execution.list",
    } <= CONTROL_PLANE_TRACE_METHODS


@pytest.mark.parametrize("method,params,sampled", [
    ("project.get_cron_sessions", {"project_id": "default", "cron_id": "job"}, False),
    ("session.input.intent", {"session_id": "session"}, False),
    ("chat.send", {"attach_only": True, "query": "", "mode": "team"}, False),
    ("chat.send", {"attach_only": True, "query": "private input"}, True),
    ("chat.send", {"attach_only": True, "media_items": [{"id": "image"}]}, True),
    ("chat.send", {"attach_only": "true"}, True),
    ("group.history.clear", {"group_id": "group"}, True),
    ("command.mcp", {"action": "show"}, False),
    ("command.mcp", {"action": "install"}, True),
    ("webui.dispatch", {"event": "ui.ready"}, False),
    ("webui.dispatch", {"event": "ui.ready", "payload": {"preview": False}}, False),
    ("webui.dispatch", {"event": "ui.ready", "payload": {"preview": True}}, True),
    ("webui.dispatch", {"event": "ui.ready", "payload": None}, True),
    ("webui.dispatch", {"event": "ui.click", "payload": {"value": "private input"}}, True),
    ("webui.dispatch", {"event": "private input"}, True),
])
def test_queued_action_sampling_reaches_adx(monkeypatch, method, params, sampled):
    _enable_trace(monkeypatch)
    message = SimpleNamespace(
        type="req", id="query-1", channel_id="web", req_method=method, params=params,
        metadata={"trace_context": {"traceparent": f"00-{'1' * 32}-{'2' * 16}-01"}},
    )
    operation = telemetry.queue_request_trace(message)
    assert operation is not None
    try:
        assert operation.trace_id == "1" * 32
        assert operation.span.get_span_context().trace_flags.sampled is sampled
        assert "private input" not in str(operation.span.attributes)
        with telemetry.bind_request_trace(operation), telemetry.trace_operation("adx.control.invoke") as child:
            assert child.trace_id == operation.trace_id
            assert child.span.get_span_context().trace_flags.sampled is sampled
    finally:
        operation.finish("success")


@pytest.mark.parametrize("action,expected", [
    ("set", True), ("resume", True), (" RESUME ", True),
    ("get", False), ("pause", False), ("clear", False), ("status", False),
    (None, False), ("", False), ("untrusted-text", False), (["set"], False), ({}, False),
])
def test_queued_goal_classified_before_sampling(monkeypatch, action, expected):
    _enable_trace(monkeypatch)
    params = {"objective": "private objective"}
    if action is not None:
        params["action"] = action
    message = SimpleNamespace(type="req", id="goal-1", channel_id="tui", req_method="command.goal",
                              params=params, is_stream=not expected)
    operation = telemetry.queue_request_trace(message)
    assert operation is not None
    try:
        assert operation.span.get_span_context().trace_flags.sampled is expected
        assert operation.span.is_recording()
        attrs = operation.span.attributes
        assert attrs["method"] == "command.goal"
        assert "private objective" not in str(attrs) and "untrusted-text" not in str(attrs)
        if expected:
            assert attrs["goal.action"] == action.strip().lower()
        assert telemetry.queue_request_trace(message) is operation
        assert params.get("action") == action
    finally:
        operation.finish("success")


@pytest.mark.parametrize("sampler", ["always_off", "parentbased_traceidratio"])
def test_goal_execution_respects_disabled_or_zero_sampling(monkeypatch, sampler):
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", sampler)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0")
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    operation = telemetry.start_request_trace(
        "goal-1", "command.goal", channel="web", connection_id="conn", goal_action="set",
        trace_context={"traceparent": f"00-{'1' * 32}-{'2' * 16}-01"},
    )
    assert operation is not None
    assert not operation.span.get_span_context().trace_flags.sampled
    operation.finish("success")


@pytest.mark.parametrize("action,sampled", [("get", False), ("set", True), ("resume", True), (None, False)])
def test_goal_sampling_reaches_downstream(monkeypatch, action, sampled):
    """All goal actions propagate the real parent, including unsampled queries."""
    from agent_gateway.telemetry import inject_request_trace
    from e2a.gateway_normalize import e2a_from_agent_fields

    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace(
        "req-1", "command.goal", channel="web", connection_id="conn", goal_action=action)
    envelope = e2a_from_agent_fields(
        request_id="req-1", channel_id="web", req_method="command.goal", params={"action": action})
    with telemetry.bind_request_trace(operation):
        inject_request_trace(envelope)
    operation.finish("success")

    version, trace_id, span_id, flags = envelope.traceparent.split("-")
    assert version == "00"
    assert trace_id == operation.trace_id
    assert int(span_id, 16) == operation.span.get_span_context().span_id
    assert bool(int(flags, 16) & 1) is sampled


def test_plane_sampler_ignores_non_request_spans(monkeypatch):
    """Only the request root is plane-classified; child spans follow their parent."""
    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace(
        "req-1", "chat.send", channel="web", connection_id="conn")
    with telemetry.bind_request_trace(operation):
        with telemetry.trace_operation("adx.control.request") as child:
            assert child is not None
            assert child.span.get_span_context().trace_flags.sampled is True
    operation.finish("success")


@pytest.mark.parametrize("flags", ["01", "00"])
def test_browser_parent_cannot_force_control_plane_sampling(monkeypatch, flags):
    """The server owns the plane decision, whatever the incoming flags say."""
    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace(
        "req-1", "command.goal", channel="web", connection_id="conn",
        trace_context={"traceparent": f"00-{'1' * 32}-{'2' * 16}-{flags}"},
    )
    assert operation is not None
    assert operation.span.get_span_context().trace_flags.sampled is False
    operation.finish("success")


@pytest.mark.parametrize("name", ["adx.control.request", "adx.control.invoke",
                                  "adx.file.request", "gw.connect.warmup"])
def test_southbound_span_is_never_capped(monkeypatch, name):
    """Southbound spans must stay visible even without a parent.

    Sandbox creation also runs detached, so a parentless southbound span is not
    proof of background work. Capping it hides ADX from real user traces.
    """
    _enable_trace(monkeypatch)
    with telemetry.bind_request_trace(None):
        with telemetry.trace_operation(name) as operation:
            assert operation is not None
            assert operation.span.get_span_context().trace_flags.sampled is True


@pytest.mark.parametrize("name", ["adx.control.request", "adx.control.invoke",
                                  "adx.file.request"])
def test_southbound_span_inside_a_request_stays_sampled(monkeypatch, name):
    """A southbound call that belongs to a user request must stay visible."""
    _enable_trace(monkeypatch)
    request = telemetry.start_request_trace(
        "req-1", "chat.send", channel="web", connection_id="conn")
    with telemetry.bind_request_trace(request):
        with telemetry.trace_operation(name) as operation:
            assert operation is not None
            assert operation.span.get_span_context().trace_flags.sampled is True
    request.finish("success")


def test_operator_policy_that_records_nothing_is_untouched(monkeypatch):
    """Capping must not turn an off policy into a recording one."""
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "parentbased_always_off")
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    operation = telemetry.start_request_trace(
        "req-1", "command.goal", channel="web", connection_id="conn")
    assert operation is not None
    assert operation.span.get_span_context().trace_flags.sampled is False
    assert operation.span.is_recording() is False
    operation.finish("success")
