"""Control-plane RPCs must not open sampled traces."""

import pytest

from agent_gateway import telemetry
from agent_gateway.telemetry import CONVERSATION_TRACE_METHODS

CONVERSATION_METHODS = ("chat.send", "chat.resume", "chat.user_answer",
                        "chat.interrupt", "chat.swarmflow_reply")
CONTROL_METHODS = ("session.get_metadata", "session.switch", "history.get",
                   "command.goal", "models.list", "skills.list", "mcp.list",
                   "config.get", "project.list")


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


@pytest.mark.parametrize("method", CONTROL_METHODS)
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


def test_control_plane_context_still_reaches_downstream(monkeypatch):
    """An unsampled operation must still inject a usable, unsampled traceparent."""
    from agent_gateway.telemetry import inject_request_trace
    from e2a.gateway_normalize import e2a_from_agent_fields

    _enable_trace(monkeypatch)
    operation = telemetry.start_request_trace(
        "req-1", "command.goal", channel="web", connection_id="conn")
    envelope = e2a_from_agent_fields(
        request_id="req-1", channel_id="web", req_method="command.goal", params={})
    with telemetry.bind_request_trace(operation):
        inject_request_trace(envelope)
    operation.finish("success")

    assert envelope.traceparent, "control-plane calls must still carry a parent"
    version, trace_id, span_id, flags = envelope.traceparent.split("-")
    assert version == "00"
    assert trace_id == format(operation.span.get_span_context().trace_id, "032x")
    assert int(flags, 16) & 0x01 == 0, "sampled bit must be clear for control-plane"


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


def test_conversation_set_is_explicit_allowlist():
    """A new method must default to control-plane until it is listed."""
    assert CONVERSATION_TRACE_METHODS == frozenset(CONVERSATION_METHODS)
    assert "command.goal" not in CONVERSATION_TRACE_METHODS


@pytest.mark.parametrize("flags", ["00", "01"])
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
