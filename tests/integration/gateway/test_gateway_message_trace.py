# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from opentelemetry import trace
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ParentBased
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_response_for_wire, encode_agent_chunk_for_wire
from e2a.message import ReqMethod

from agent_gateway import telemetry
from agent_gateway.application import inbound
from agent_gateway.application.inbound import MessagePreprocessor
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.channel_manager.web.app_web_handlers import WebHandlersBindParams, _register_web_handlers
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.channel_manager.web.webui_handlers import register_webui_handlers
from agent_gateway.common.log_sanitize import mask_sensitive
from agent_gateway.message_handler.message_handler import MessageHandler
from agent_gateway.routing import agent_http_bridge
from agent_gateway.routing.agent_client import WebSocketAgentServerClient
from agent_gateway.routing.e2a_proxy import proxy_unary_request
from agent_gateway.routing.keys import AgentRef, RoutingKey
from agent_gateway.routing.ws_outbound_buffer import OutboundBudget, WsOutboundBuffer
from tests._support.null_session_login_bindings import NullSessionLoginBindings


@pytest.fixture(autouse=True)
def isolated_workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / ".jiuwenswarm"))
    yield


pytestmark = pytest.mark.integration


async def wait_for(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.001)
    await asyncio.wait_for(poll(), 5)


def _build_test_preprocessor():
    return MessagePreprocessor()


@pytest.fixture
def collector():
    requests = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, ExportTraceServiceRequest.FromString(payload)))
            body = ExportTraceServiceResponse().SerializeToString()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", requests
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def spans(requests):
    return [span for _, request in requests for resource in request.resource_spans
            for scope in resource.scope_spans for span in scope.spans]


def assert_delivery_chain(found, operation, traceparent, *, sampled, stream, outcome):
    """Match the actual OTLP parent ids on both sides of the E2A wire."""
    _, wire_id, wire_parent, flags = traceparent.split("-")
    assert bool(int(flags, 16) & 1) is sampled
    assert wire_id == operation.trace_id
    roots = [s for s in found if s.name == "gw.session.message"]
    calls = [s for s in found if s.name == "gw.e2a.request"]
    children = [s for s in found if s.name == "controlled.agent"]
    assert len(roots) == len(calls) == len(children) == int(sampled)
    if not sampled:
        assert int(wire_parent, 16) == operation.span.get_span_context().span_id
        return
    root, call, child = roots[0], calls[0], children[0]
    assert root.trace_id == call.trace_id == child.trace_id == bytes.fromhex(wire_id)
    assert int.from_bytes(root.span_id, "big") == operation.span.get_span_context().span_id
    assert call.kind == Span.SPAN_KIND_CLIENT
    assert call.parent_span_id == root.span_id
    assert child.parent_span_id == call.span_id == bytes.fromhex(wire_parent)
    attrs = {attr.key: attr.value for attr in call.attributes}
    assert attrs["request_id"].string_value == operation.request_id
    assert attrs["rpc.method"].string_value == operation.method
    assert attrs["is_stream"].bool_value is stream
    assert attrs["gateway.outcome"].string_value == outcome
    assert [event.name for event in call.events] == ["send.returned", "response.first", "response.received"]


class ClientSocket:
    closed = False
    remote_address = ("127.0.0.1", 12345)

    def __init__(self, block=False):
        self.block = block
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.sent = []
        self.fail_send = False

    @property
    def responses(self) -> list[dict]:
        # The same connection also carries events such as client.declarations.
        return [frame for frame in self.sent if frame["type"] == "res"]

    async def send(self, value):
        frame = json.loads(value)
        self.entered.set()
        if self.fail_send:
            raise OSError("controlled client write failure")
        if self.block:
            await self.release.wait()
        self.sent.append(frame)


@pytest.fixture
def agent_tracer(collector):
    # The Gateway sampler intentionally re-evaluates remote *browser* parents.
    # An AgentServer instead follows the incoming Gateway sampling decision.
    endpoint, _ = collector
    downstream = provider(endpoint, 'controlled-agent', sampler=ParentBased(ALWAYS_ON))
    try:
        yield downstream.get_tracer('controlled-agent')
    finally:
        downstream.shutdown()


class AgentSocket:
    closed = False

    def __init__(self, client, tracer=None):
        self.client = client
        self.tracer = tracer
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.operation = None
        self.envelope = None
        self.wire = None
        self.fail_send = False

    async def send(self, value):
        self.operation = telemetry.current_request_trace()
        self.wire = json.loads(value)
        self.envelope = E2AEnvelope.from_dict(self.wire)
        self.entered.set()
        await self.release.wait()
        if self.fail_send:
            raise OSError("controlled agent send failure")
        if self.tracer is not None:
            parent = TraceContextTextMapPropagator().extract({"traceparent": self.envelope.traceparent})
            with self.tracer.start_as_current_span(
                "controlled.agent", context=parent,
            ):
                pass

    def chunk(self, payload, *, complete=False, sequence=0):
        rid = self.envelope.request_id
        self.client._message_queues[rid].put_nowait(encode_agent_chunk_for_wire(
            AgentResponseChunk(request_id=rid, channel_id="web", payload=payload, is_complete=complete),
            response_id=rid, sequence=sequence,
        ))


class UnaryAgentSocket:
    closed = False

    def __init__(self, client, tracer, response_ok=True):
        self.client = client
        self.tracer = tracer
        self.response_ok = response_ok
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.requests = []
        self.operation = None

    async def send(self, value):
        self.operation = telemetry.current_request_trace()
        self.entered.set()
        await self.release.wait()
        envelope = E2AEnvelope.from_dict(json.loads(value))
        self.requests.append(envelope)
        parent = TraceContextTextMapPropagator().extract({"traceparent": envelope.traceparent})
        with self.tracer.start_as_current_span("controlled.agent", context=parent):
            response = AgentResponse(
                request_id=envelope.request_id, channel_id="web",
                ok=self.response_ok, payload={"models": []},
            )
            self.client._message_queues[envelope.request_id].put_nowait(
                encode_agent_response_for_wire(response, response_id=envelope.request_id),
            )


async def wait_finished(operation):
    while not operation.finished:
        await asyncio.sleep(0)


_BROWSER_PARENT = {"traceparent": "00-11111111111111111111111111111111-2222222222222222-01"}


@pytest.mark.asyncio
@pytest.mark.parametrize("req_method,action,sampled,incoming,response_ok", [
    (method, None, method == ReqMethod.MODELS_GET, incoming, ok)
    for method in (ReqMethod.MODELS_LIST, ReqMethod.SESSION_LIST, ReqMethod.CONFIG_GET, ReqMethod.MODELS_GET)
    for incoming in (_BROWSER_PARENT, {"trace_id": "1" * 32}, None)
    for ok in (True, False)
] + [
    # The delivery matrix above covers success and failure. Exercise each sampling decision once.
    (ReqMethod.WEBUI_DISPATCH, "ui.ready", False, _BROWSER_PARENT, True),
    (ReqMethod.WEBUI_DISPATCH, "ui.click", True, None, True),
    (ReqMethod.PLUGIN_PACKAGES_LIST, None, False, None, True),
    (ReqMethod.COMMAND_MCP, "show", False, _BROWSER_PARENT, True),
    (ReqMethod.COMMAND_MCP, "connect", True, None, False),
])
async def test_registered_unary_exports_after_actual_client_write(
    collector, agent_tracer, monkeypatch, response_ok, req_method, action, sampled, incoming,
):
    endpoint, requests = collector
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: trace.ProxyTracerProvider())
    runtime = telemetry.configure_gateway_telemetry(
        {"telemetry": {"enabled": True, "exporter": "otlp", "protocol": "http", "endpoint": endpoint}},
        user_id_formatter=lambda value: mask_sensitive(f"user_id={value}").removeprefix("user_id="),
    )
    client = WebSocketAgentServerClient()
    agent = UnaryAgentSocket(client, agent_tracer, response_ok)
    client._ws = agent
    client._server_ready = True
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.on_message(lambda message: False)
    socket = ClientSocket(block=True)
    channel._resolve_connection_user_id({"user_id": "alice"}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id="alice", channel_id="web", app_id="default",
        agent_ref=AgentRef(mode="agent", id="default"), session_id="session",
    ))

    async def proxy_request(ws, req_id, params, session_id, *, user_id=None):
        await proxy_unary_request(
            channel=channel, agent_client=client, ws=ws, req_id=req_id,
            params=params, session_id=session_id, user_id=user_id,
            req_method=req_method,
        )

    params = {}
    if req_method == ReqMethod.WEBUI_DISPATCH:
        register_webui_handlers(channel, lambda: client)
        params = {
            "session_id": "session", "event": action,
            "target": {"slot_id": "message.assistant.meta", "instance_key": "turn"},
            "payload": {} if action == "ui.ready" else {"value": "private input"},
        }
    else:
        if req_method == ReqMethod.COMMAND_MCP:
            params = {"action": action}
        channel.register_method(req_method.value, proxy_request)
    await channel.ensure_extensions()
    task = asyncio.create_task(channel._handle_raw_message(socket, json.dumps({
        "type": "req", "id": "rpc-example", "method": req_method.value, "params": params,
        "trace_context": incoming,
    }), {}))
    try:
        await asyncio.wait_for(agent.entered.wait(), 5)
        operation = agent.operation
        assert operation is not None
        assert not operation.finished
        assert not any(event.name == "send.returned" for event in operation.span.events)

        agent.release.set()
        await asyncio.wait_for(task, 5)
        await asyncio.wait_for(socket.entered.wait(), 5)
        assert operation.delivery_pending and not operation.finished
        runtime.provider.force_flush(timeout_millis=5000)
        assert not any(span.name == "gw.session.message" for span in spans(requests))
        assert sum(s.name == "gw.e2a.request" for s in spans(requests)) == int(sampled)

        socket.release.set()
        await asyncio.wait_for(wait_finished(operation), 5)
        runtime.provider.force_flush(timeout_millis=5000)
        found = spans(requests)
        if req_method == ReqMethod.WEBUI_DISPATCH:
            assert "private input" not in str(found)
        assert_delivery_chain(
            found, operation, agent.requests[0].traceparent, sampled=sampled,
            stream=False, outcome="success" if response_ok else "failed",
        )
        if incoming is not None:
            assert operation.trace_id == "1" * 32
        else:
            assert int(operation.trace_id, 16) != 0
        if incoming is not None and "traceparent" in incoming:
            assert operation.span.parent.span_id == int("2" * 16, 16)
        else:
            assert operation.span.parent is None
        attributes = operation.span.attributes
        assert attributes["request_id"] == "rpc-example"
        assert attributes["method"] == req_method.value
        assert attributes["gateway.outcome"] == ("success" if response_ok else "failed")
        assert "alice" not in attributes["user_id"]
        assert "fp:" in attributes["user_id"]
        assert {event.name for event in operation.span.events} >= {
            "received", "send.returned", "response.received", "client.written",
        }
        assert all(path == "/v1/traces" for path, _ in requests)
        responses = socket.responses
        assert len(responses) == 1
        assert responses[0]["id"] == "rpc-example"
        assert responses[0]["ok"] is response_ok
        if response_ok:
            assert responses[0] == {
                "type": "res", "id": "rpc-example", "ok": True, "payload": {"models": []},
            }
        assert agent.requests[0].traceparent
        assert not {"traceparent", "tracestate"} & agent.requests[0].channel_context.keys()
        assert not channel._request_traces
        assert telemetry.current_request_trace() is None
    finally:
        agent.release.set()
        socket.release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await channel._shutdown_all_writers()
        await telemetry.shutdown_gateway_telemetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,incoming,size,failed_call,chunks", [
    pytest.param("media.persist", None, 150, None, 3, id="image-chunked"),
    pytest.param("document.persist", _BROWSER_PARENT, 150, None, 3, id="document-chunked"),
    pytest.param("document.persist", None, 8, None, 0, id="inline"),
    pytest.param("media.persist", _BROWSER_PARENT, 150, 2, 2, id="chunk-fallback"),
    pytest.param("document.persist", None, 150, 4, 3, id="persist-failed"),
])
async def test_attachment_pre_upload_trace(monkeypatch, method, incoming, size, failed_call, chunks):
    """Pre-upload chunks and final persistence must share the browser request's span."""
    monkeypatch.setattr(agent_http_bridge, "E2A_PAYLOAD_MAX_BYTES", 128)
    monkeypatch.setattr(agent_http_bridge, "_E2A_UPLOAD_CHUNK_BYTES", 64)
    client = WebSocketAgentServerClient()
    calls = []

    class UploadSocket:
        closed = False

        async def send(self, value):
            req = E2AEnvelope.from_dict(json.loads(value))
            calls.append(req)
            ok = len(calls) != failed_call
            response = AgentResponse(
                request_id=req.request_id, channel_id="web", ok=ok,
                payload={"path": "uploads/saved"} if ok else {"error": "upload rejected"},
            )
            client._message_queues[req.request_id].put_nowait(
                encode_agent_response_for_wire(response, response_id=req.request_id),
            )

    client._ws = UploadSocket()
    client._server_ready = True
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.on_message(lambda message: False)
    _register_web_handlers(WebHandlersBindParams(channel=channel, agent_client=client))
    socket = ClientSocket()
    channel._resolve_connection_user_id({"user_id": "alice"}, socket)
    if method == "media.persist":
        field, item = "media_items", {"type": "image", "mimeType": "image/png", "filename": "example.png"}
    else:
        field, item = "documents", {"type": "document", "filename": "example.txt"}
    item["base64Data"] = base64.b64encode(b"x" * size).decode("ascii")
    frame = {
        "type": "req", "id": "save", "method": method, "trace_context": incoming,
        "params": {"session_id": "session", field: [item]},
    }

    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    monkeypatch.setattr(telemetry, "_runtime", None)
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        await channel.register_ws(socket, None)
        await channel.ensure_extensions()
        await channel._handle_raw_message(socket, json.dumps(frame), {})
    finally:
        await channel.unregister_ws(socket)
        await telemetry.shutdown_gateway_telemetry()

    assert [req.method for req in calls] == ["file.upload_chunk"] * chunks + [method]
    persisted = failed_call != len(calls)
    reply, = [frame for frame in socket.sent if frame.get("type") == "res"]
    assert reply["ok"] is persisted
    finished = exporter.get_finished_spans()
    root, = [s for s in finished if s.name == "gw.session.message"]
    if incoming:
        assert root.context.trace_id == int("1" * 32, 16)
        assert root.parent.span_id == int("2" * 16, 16)
    else:
        assert root.parent is None
    assert root.attributes["gateway.outcome"] == ("success" if persisted else "failed")
    assert any(event.name == "client.written" for event in root.events)
    children = [s for s in finished if s.name in ("gw.agent.request", "gw.e2a.request")]
    assert [s.name for s in children] == ["gw.agent.request"] * chunks + ["gw.e2a.request"]
    for index, (req, child) in enumerate(zip(calls, children), start=1):
        assert child.parent.span_id == root.context.span_id
        assert child.context.trace_id == root.context.trace_id
        assert child.attributes["request_id"] == req.request_id
        assert child.attributes["gateway.outcome"] == ("failed" if index == failed_call else "success")
        context = TraceContextTextMapPropagator().extract({"traceparent": req.traceparent})
        wire = trace.get_current_span(context).get_span_context()
        assert wire.trace_flags.sampled
        assert (wire.trace_id, wire.span_id) == (child.context.trace_id, child.context.span_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('method,action', [
    ('chat.send', None), ('history.get', None), ('command.goal', 'set'), ('command.goal', 'resume'),
])
@pytest.mark.parametrize('incoming', [
    {'traceparent': '00-11111111111111111111111111111111-2222222222222222-01'},
    {'trace_id': '11111111-1111-1111-1111-111111111111'},
])
async def test_stream_trace_waits_for_producer_and_web_writer(
    collector, agent_tracer, monkeypatch, method, action, incoming,
):
    endpoint, requests = collector
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.delenv('OTEL_TRACES_SAMPLER', raising=False)
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.setattr(trace, 'get_tracer_provider', lambda: trace.ProxyTracerProvider())
    monkeypatch.setattr(MessageHandler, '_instance', None)

    async def no_refresh(_msg):
        pass

    monkeypatch.setattr(inbound, '_refresh_expired_login_credential', no_refresh)

    async def no_hook(_self, _msg):
        pass

    monkeypatch.setattr(MessageHandler, '_trigger_before_chat_request_hook', no_hook)
    runtime = telemetry.configure_gateway_telemetry(
        {'telemetry': {'enabled': True, 'exporter': 'otlp', 'protocol': 'http', 'endpoint': endpoint}},
        user_id_formatter=lambda value: mask_sensitive(f'user_id={value}').removeprefix('user_id='),
    )
    client = WebSocketAgentServerClient()
    agent = AgentSocket(client, agent_tracer)
    client._ws = agent
    client._server_ready = True
    handler = MessageHandler(client, session_login_bindings=NullSessionLoginBindings())
    manager = ChannelManager(handler, {})
    handler.set_channel_manager(manager)
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    socket = ClientSocket()
    channel._resolve_connection_user_id({'user_id': 'alice'}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id='alice', channel_id='web', app_id='default',
        agent_ref=AgentRef(mode='agent', id='default'), session_id='session',
    ))

    preprocessor = _build_test_preprocessor()

    async def forward(msg):
        await preprocessor.forward(msg, manager)
        return True

    async def ack(ws, req_id, params, session_id, *, user_id=None):
        await channel.send_response(ws, req_id, ok=True)

    channel.register_method('chat.send', ack)
    # Extension imports are synchronous on first use, outside the delivery timeout.
    await channel.ensure_extensions(socket)
    manager.register_channel_with_inbound(channel, forward)
    await handler.start_forwarding()
    await manager.start_dispatch()
    request = {
        'type': 'req', 'id': 'stream-example', 'method': method,
        'params': {'session_id': 'session', 'content': 'hello'},
        'trace_context': incoming,
    }
    if method == 'command.goal':
        request['is_stream'] = True
        request['params'] = {'session_id': 'session', 'action': action, 'mode': 'agent'}
        if action == 'set':
            request['params'].update(objective='private goal', overwrite_confirmed=True)
    task = asyncio.create_task(channel._handle_raw_message(socket, json.dumps(request), {}))
    try:
        await asyncio.wait_for(agent.entered.wait(), 5)
        operation = agent.operation
        assert operation is not None and not operation.finished
        assert telemetry.current_request_trace() is None
        assert not any(event.name == 'send.returned' for event in operation.span.events)
        assert agent.envelope.traceparent
        assert agent.envelope.is_stream is True
        assert not {'traceparent', 'tracestate'} & agent.envelope.channel_context.keys()
        assert '_gateway_trace' not in json.dumps(agent.wire)
        if method == 'chat.send':
            await wait_for(lambda: any(frame.get('type') == 'res' for frame in socket.sent))
            assert not operation.finished
        agent.release.set()
        agent.chunk({'event_type': 'chat.final', 'content': 'phase complete'}, sequence=0)
        await wait_for(lambda: any(frame.get('event') == 'chat.final' for frame in socket.sent))
        assert not operation.finished
        runtime.provider.force_flush(timeout_millis=5000)
        assert not any(span.name in ('gw.session.message', 'gw.e2a.request') for span in spans(requests))

        socket.block = True
        agent.chunk({'event_type': 'chat.delta', 'content': 'last'}, sequence=1)
        await asyncio.wait_for(socket.entered.wait(), 5)
        queue = channel._send_queues[socket._jiuwen_ws_id]
        agent.chunk({'event_type': 'chat.delta', 'content': 'one'}, sequence=2)
        agent.chunk({'event_type': 'chat.delta', 'content': 'two'}, sequence=3)
        await wait_for(lambda: queue.qsize() >= 2)
        agent.chunk({'is_complete': True}, complete=True, sequence=4)
        await wait_for(lambda: 'stream-example' not in handler._stream_tasks)
        assert not operation.finished and operation.pending_deliveries >= 3
        socket.release.set()
        await wait_for(lambda: operation.finished)
        assert operation.pending_deliveries == 0
        contents = [frame.get('payload', {}).get('content') for frame in socket.sent]
        assert 'onetwo' in contents
        runtime.provider.force_flush(timeout_millis=5000)
        sampled = method != 'history.get'
        assert_delivery_chain(
            spans(requests), operation, agent.envelope.traceparent, sampled=sampled,
            stream=True, outcome="success",
        )
        assert operation.trace_id == '1' * 32
        if sampled:
            root = next(span for span in spans(requests) if span.name == 'gw.session.message')
            assert root.parent_span_id.hex() == ('2' * 16 if 'traceparent' in incoming else '')
        assert {event.name for event in operation.span.events} >= {
            'received', 'send.returned', 'response.received', 'client.written',
        }
        attributes = operation.span.attributes
        assert attributes['gateway.outcome'] == 'success'
        assert attributes['method'] == method
        assert attributes['request_id'] == 'stream-example'
        if method == 'command.goal':
            assert attributes['goal.action'] == action
            assert agent.envelope.params['action'] == action
            assert b'private goal' not in root.SerializeToString()
        assert 'alice' not in attributes['user_id']
        assert not channel._request_traces
        assert not client._message_queues
        assert telemetry.current_request_trace() is None
    finally:
        agent.release.set()
        socket.release.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        await asyncio.wait_for(manager.stop_dispatch(), 5)
        await asyncio.wait_for(handler.stop_forwarding(), 5)
        await asyncio.wait_for(channel._shutdown_all_writers(), 5)
        await asyncio.wait_for(telemetry.shutdown_gateway_telemetry(), 5)


@pytest.mark.asyncio
@pytest.mark.parametrize('method,action,failure', [
    (method, action, failure)
    for method, action in [('chat.send', None), ('command.goal', 'set'), ('history.get', None)]
    for failure in ('send', 'cancel', 'writer', 'queue_full')
] + [('chat.send', None, close) for close in (
    'close_final', 'close_delta', 'close_team', 'close_stop', 'close_timeout', 'close_cancel',
)])
async def test_stream_trace_finishes_on_failure_or_cancellation(
    collector, agent_tracer, monkeypatch, failure, method, action,
):
    endpoint, requests = collector
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.delenv('OTEL_TRACES_SAMPLER', raising=False)
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.setattr(trace, 'get_tracer_provider', lambda: trace.ProxyTracerProvider())
    monkeypatch.setattr(MessageHandler, '_instance', None)

    async def no_refresh(_msg):
        pass

    monkeypatch.setattr(inbound, '_refresh_expired_login_credential', no_refresh)

    async def no_hook(_self, _msg):
        pass

    monkeypatch.setattr(MessageHandler, '_trigger_before_chat_request_hook', no_hook)
    runtime = telemetry.configure_gateway_telemetry(
        {'telemetry': {'enabled': True, 'exporter': 'otlp', 'protocol': 'http', 'endpoint': endpoint}},
        user_id_formatter=lambda value: mask_sensitive(f'user_id={value}').removeprefix('user_id='),
    )
    client = WebSocketAgentServerClient()
    agent = AgentSocket(client, agent_tracer)
    agent.fail_send = failure == 'send'
    client._ws = agent
    client._server_ready = True
    handler = MessageHandler(client, session_login_bindings=NullSessionLoginBindings())
    manager = ChannelManager(handler, {})
    handler.set_channel_manager(manager)
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    socket = ClientSocket()
    channel._resolve_connection_user_id({'user_id': 'alice'}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id='alice', channel_id='web', app_id='default',
        agent_ref=AgentRef(mode='agent', id='default'), session_id='session',
    ))

    preprocessor = _build_test_preprocessor()

    async def forward(msg):
        await preprocessor.forward(msg, manager)
        return True

    manager.register_channel_with_inbound(channel, forward)
    await handler.start_forwarding()
    await manager.start_dispatch()
    await channel.ensure_extensions(socket)
    request = {
        'type': 'req', 'id': 'failed-stream', 'method': method,
        'params': {'session_id': 'session'},
        'trace_context': {'trace_id': '11111111-1111-1111-1111-111111111111'},
    }
    if failure.startswith('close_'):
        request['params']['content'] = 'hello'
        if failure != 'close_final':  # Web defaults to single Agent when mode is absent.
            request['params']['mode'] = 'team' if failure == 'close_team' else 'agent'
    if method == 'command.goal':
        request['is_stream'] = True
        request['params'] = {'session_id': 'session', 'action': action, 'mode': 'agent'}
        if action == 'set':
            request['params'].update(objective='failure goal', overwrite_confirmed=True)
    task = asyncio.create_task(channel._handle_raw_message(socket, json.dumps(request), {}))
    try:
        await asyncio.wait_for(agent.entered.wait(), 5)
        operation = agent.operation
        assert operation is not None and not operation.finished
        if failure == 'cancel':
            handler._stream_tasks['failed-stream'].cancel()
        elif failure.startswith('close_'):
            event = 'chat.delta' if failure == 'close_delta' else 'chat.final'
            agent.release.set()
            agent.chunk({'event_type': event, 'content': 'reply'})
            await wait_for(lambda: any(frame.get('event') == event for frame in socket.sent))
            stop = {'event_type': 'chat.processing_status', 'is_processing': False}
            if failure == 'close_stop':
                socket.fail_send = True
                agent.chunk(stop, sequence=1)
                await wait_for(lambda: channel._writers[socket._jiuwen_ws_id].done())
            if failure == 'close_timeout':
                monkeypatch.setattr('agent_gateway.routing.base_ws_channel._FINAL_TRACE_GRACE_SECONDS', 0.05)
            await channel.unregister_ws(socket)
            if failure == 'close_timeout':
                await wait_for(lambda: operation.finished)
            else:
                assert operation.finished == (failure in ('close_delta', 'close_team'))
            if failure == 'close_final':
                agent.chunk(stop, sequence=1)
            if failure == 'close_cancel':
                handler._stream_tasks['failed-stream'].cancel()
            else:
                sequence = 2 if failure in ('close_final', 'close_stop') else 1
                agent.chunk({'is_complete': True}, complete=True, sequence=sequence)
            await wait_for(lambda: 'failed-stream' not in handler._stream_tasks)
        elif failure == 'queue_full':
            socket.block = True
            queue = channel._send_queues[socket._jiuwen_ws_id]
            if isinstance(queue, WsOutboundBuffer):
                # The budget includes the blocked write as well as the next queued frame.
                queue.budget = OutboundBudget(normal_events=2, reserve_events=0)
                drop_reason = 'outbound_normal_budget_exhausted'
            else:
                queue._maxsize = 1
                drop_reason = 'queue_full'
            agent.release.set()
            agent.chunk({'event_type': 'chat.delta', 'content': 'first'})
            await asyncio.wait_for(socket.entered.wait(), 5)
            agent.chunk({'event_type': 'chat.delta', 'content': 'second'}, sequence=1)
            await wait_for(lambda: queue.qsize() == 1)
            agent.chunk({'event_type': 'chat.delta', 'content': 'dropped'}, sequence=2)
            await wait_for(lambda: operation.dropped_frames > 0)
            agent.chunk({'is_complete': True}, complete=True, sequence=3)
            await wait_for(lambda: 'failed-stream' not in handler._stream_tasks)
            assert not operation.finished
            socket.release.set()
        elif failure == 'writer':
            socket.fail_send = True
            agent.release.set()
            agent.chunk({'event_type': 'chat.delta', 'content': 'dropped'})
            await asyncio.wait_for(socket.entered.wait(), 5)
            await wait_for(lambda: operation.finished)
            agent.chunk({'is_complete': True}, complete=True, sequence=1)
            await wait_for(lambda: 'failed-stream' not in handler._stream_tasks)
        else:
            agent.release.set()
        await wait_for(lambda: operation.finished)
        runtime.provider.force_flush(timeout_millis=5000)
        # Control-plane history stays unexported; user turns and goal execution are exported.
        sampled = method != 'history.get'
        assert bool(int(agent.envelope.traceparent.split('-')[3], 16) & 1) is sampled
        roots = [span for span in spans(requests) if span.name == 'gw.session.message']
        assert len(roots) == int(sampled)
        calls = [span for span in spans(requests) if span.name == 'gw.e2a.request']
        assert len(calls) == int(sampled)
        if sampled:
            call = calls[0]
            assert call.parent_span_id == roots[0].span_id
            assert call.span_id.hex() == agent.envelope.traceparent.split('-')[2]
            outcome = next(a.value.string_value for a in call.attributes if a.key == 'gateway.outcome')
            assert outcome == {'send': 'failed', 'cancel': 'cancelled', 'close_cancel': 'cancelled'}.get(failure, 'success')
        attributes = operation.span.attributes
        expected = {
            'send': 'failed', 'cancel': 'cancelled', 'writer': 'incomplete', 'queue_full': 'incomplete',
            'close_final': 'success', 'close_stop': 'success', 'close_cancel': 'cancelled',
            'close_delta': 'incomplete', 'close_team': 'incomplete', 'close_timeout': 'incomplete',
        }
        assert attributes['gateway.outcome'] == expected[failure]
        assert operation.close_timer is None and not channel._request_traces
        if failure in ('close_delta', 'close_team', 'close_timeout'):
            assert attributes['gateway.reason'] == 'writer_stopped'
        elif failure in ('close_final', 'close_stop'):
            assert 'client.final_written' in {e.name for e in operation.span.events}
            assert 'gateway.reason' not in attributes
        if failure == 'writer':
            assert attributes['gateway.reason'] in {'send_failed', 'writer_stopped'}
        elif failure == 'queue_full':
            assert attributes['gateway.reason'] == drop_reason
        assert not client._message_queues
        assert telemetry.current_request_trace() is None
    finally:
        agent.release.set()
        socket.release.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        await asyncio.wait_for(manager.stop_dispatch(), 5)
        await asyncio.wait_for(handler.stop_forwarding(), 5)
        await asyncio.wait_for(channel._shutdown_all_writers(), 5)
        await asyncio.wait_for(telemetry.shutdown_gateway_telemetry(), 5)


@pytest.mark.asyncio
@pytest.mark.parametrize('method', ['chat.send', 'history.get'])
async def test_stream_business_delivery_without_tracing(collector, monkeypatch, method):
    endpoint, requests = collector
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.delenv('OTEL_TRACES_SAMPLER', raising=False)
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.setattr(trace, 'get_tracer_provider', lambda: trace.ProxyTracerProvider())
    monkeypatch.setattr(MessageHandler, '_instance', None)

    async def no_refresh(_msg):
        pass

    monkeypatch.setattr(inbound, '_refresh_expired_login_credential', no_refresh)

    async def no_hook(_self, _msg):
        pass

    monkeypatch.setattr(MessageHandler, '_trigger_before_chat_request_hook', no_hook)
    runtime = telemetry.configure_gateway_telemetry(
        {'telemetry': {'enabled': False, 'exporter': 'otlp', 'protocol': 'http', 'endpoint': endpoint}},
        user_id_formatter=lambda value: mask_sensitive(f'user_id={value}').removeprefix('user_id='),
    )
    client = WebSocketAgentServerClient()
    agent = AgentSocket(client)
    client._ws = agent
    client._server_ready = True
    handler = MessageHandler(client, session_login_bindings=NullSessionLoginBindings())
    manager = ChannelManager(handler, {})
    handler.set_channel_manager(manager)
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    socket = ClientSocket()
    channel._resolve_connection_user_id({'user_id': 'alice'}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id='alice', channel_id='web', app_id='default',
        agent_ref=AgentRef(mode='agent', id='default'), session_id='session',
    ))

    preprocessor = _build_test_preprocessor()

    async def forward(msg):
        await preprocessor.forward(msg, manager)
        return True

    async def ack(ws, req_id, params, session_id, *, user_id=None):
        await channel.send_response(ws, req_id, ok=True)

    channel.register_method('chat.send', ack)
    manager.register_channel_with_inbound(channel, forward)
    await handler.start_forwarding()
    await manager.start_dispatch()
    task = asyncio.create_task(channel._handle_raw_message(socket, json.dumps({
        'type': 'req', 'id': 'stream-example', 'method': method,
        'params': {'session_id': 'session', 'content': 'hello'},
        'trace_context': {'traceparent': '00-11111111111111111111111111111111-2222222222222222-01'},
    }), {}))
    try:
        await asyncio.wait_for(agent.entered.wait(), 5)
        assert agent.operation is None
        assert telemetry.current_request_trace() is None
        assert agent.envelope.traceparent is None
        assert agent.wire['traceparent'] is None
        assert not {'traceparent', 'tracestate'} & agent.envelope.channel_context.keys()
        assert '_gateway_trace' not in json.dumps(agent.wire)
        assert agent.envelope.method == method
        assert agent.envelope.is_stream
        agent.release.set()
        agent.chunk({'event_type': 'chat.final', 'content': 'complete'})
        agent.chunk({'is_complete': True}, complete=True, sequence=1)
        await wait_for(lambda: any(frame.get('event') == 'chat.final' for frame in socket.sent))
        await wait_for(lambda: 'stream-example' not in handler._stream_tasks)
        assert not spans(requests)
        assert not channel._request_traces
        assert not client._message_queues
        if method == 'chat.send':
            assert any(frame.get('type') == 'res' and frame.get('ok') for frame in socket.sent)
    finally:
        agent.release.set()
        socket.release.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        await asyncio.wait_for(manager.stop_dispatch(), 5)
        await asyncio.wait_for(handler.stop_forwarding(), 5)
        await asyncio.wait_for(channel._shutdown_all_writers(), 5)
        await asyncio.wait_for(telemetry.shutdown_gateway_telemetry(), 5)


def provider(endpoint, name, *, sampler=None):
    result = TracerProvider(resource=Resource.create({'service.name': name}), sampler=sampler, shutdown_on_exit=False)
    result.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=endpoint + '/v1/traces')))
    return result


def exported(requests):
    return [
        (next(a.value.string_value for a in resource.resource.attributes if a.key == 'service.name'), span)
        for _, request in requests for resource in request.resource_spans
        for scope in resource.scope_spans for span in scope.spans
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['sampled', 'unsampled', 'disabled'])
@pytest.mark.parametrize('method', [ReqMethod.MODELS_LIST, ReqMethod.MODELS_GET])
async def test_three_provider_wire_acceptance_and_request_isolation(collector, monkeypatch, mode, method):
    endpoint, requests = collector
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.setenv('OTEL_TRACES_SAMPLER', 'always_off' if mode == 'unsampled' else 'always_on')
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.setattr(trace, 'get_tracer_provider', lambda: trace.ProxyTracerProvider())
    browser = provider(endpoint, 'controlled-browser')
    downstream = provider(endpoint, 'controlled-downstream', sampler=ParentBased(ALWAYS_ON))
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {
        'enabled': mode != 'disabled', 'exporter': 'otlp', 'protocol': 'http', 'endpoint': endpoint,
    }})
    client = WebSocketAgentServerClient()
    captured = {}

    class AgentSocket:
        closed = False

        async def send(self, value):
            envelope = E2AEnvelope.from_dict(json.loads(value))
            captured[envelope.request_id] = envelope
            assert not {"traceparent", "tracestate"} & envelope.channel_context.keys()
            parent = TraceContextTextMapPropagator().extract({"traceparent": envelope.traceparent})
            with downstream.get_tracer('downstream').start_as_current_span('controlled.downstream', context=parent):
                response = AgentResponse(request_id=envelope.request_id, channel_id='web', ok=True,
                                         payload={'models': []})
                client._message_queues[envelope.request_id].put_nowait(
                    encode_agent_response_for_wire(response, response_id=envelope.request_id),
                )

    client._ws = AgentSocket()
    client._server_ready = True
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.on_message(lambda message: False)
    socket = ClientSocket()
    socket.release.set()
    channel._resolve_connection_user_id({'user_id': 'alice'}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id='alice', channel_id='web', app_id='default',
        agent_ref=AgentRef(mode='agent', id='default'), session_id='session',
    ))

    async def list_models(ws, req_id, params, session_id, *, user_id=None):
        await proxy_unary_request(channel=channel, agent_client=client, ws=ws, req_id=req_id,
                                  params=params, session_id=session_id, user_id=user_id,
                                  req_method=method)

    channel.register_method(method.value, list_models)
    try:
        with browser.get_tracer('browser').start_as_current_span('browser.request') as span:
            browser_context = span.get_span_context()
            carrier = {}
            TraceContextTextMapPropagator().inject(carrier)
            async def request(rid, incoming):
                await channel._handle_raw_message(socket, json.dumps({
                    'type': 'req', 'id': rid, 'method': method.value, 'params': {},
                    'trace_context': incoming,
                }), {})
            await asyncio.wait_for(asyncio.gather(
                request('one', carrier), request('two', carrier), request('independent', None),
            ), 5)
        async def deliveries_done():
            while len(socket.responses) < 3 or channel._request_traces:
                await asyncio.sleep(0.001)
        await asyncio.wait_for(deliveries_done(), 5)
        if runtime.provider:
            await asyncio.to_thread(runtime.provider.force_flush, timeout_millis=5000)
        found = exported(requests)
        assert sorted(frame['id'] for frame in socket.responses) == ['independent', 'one', 'two']
        assert all(frame['ok'] and frame['payload'] == {'models': []} for frame in socket.responses)
        assert not client._message_queues
        assert telemetry.current_request_trace() is None
        if mode == 'disabled':
            assert runtime.provider is None
            assert all(item.traceparent is None for item in captured.values())
            assert not any(name == 'jiuwenswarm-gateway' for name, _ in found)
        else:
            one = captured['one'].traceparent.split('-')
            two = captured['two'].traceparent.split('-')
            independent = captured['independent'].traceparent.split('-')
            assert one[1] == two[1] == format(browser_context.trace_id, '032x')
            assert one[2] != two[2]
            assert independent[1] != one[1]
            # A control-plane method stays capped even under an always-on policy.
            sampled = mode == 'sampled' and method != ReqMethod.MODELS_LIST
            assert bool(int(one[3], 16) & 1) is sampled
            assert bool(int(two[3], 16) & 1) is sampled
            roots = [span for name, span in found if name == 'jiuwenswarm-gateway' and span.name == 'gw.session.message']
            calls = [span for name, span in found if name == 'jiuwenswarm-gateway' and span.name == 'gw.e2a.request']
            children = [span for name, span in found if name == 'controlled-downstream']
            if not sampled:
                assert not roots and not calls and not children
            else:
                assert len(roots) == 3, ([(name, span.name) for name, span in found], telemetry.gateway_telemetry_stats())
                browser_spans = [span for name, span in found if name == 'controlled-browser']
                assert len(browser_spans) == 1 and len(children) == 3
                linked = [root for root in roots if root.trace_id == browser_spans[0].trace_id]
                assert len(linked) == 2
                assert all(root.parent_span_id == browser_spans[0].span_id for root in linked)
                assert len(calls) == 3
                assert {(call.trace_id, call.parent_span_id) for call in calls} == {
                    (root.trace_id, root.span_id) for root in roots
                }
                assert {(child.trace_id, child.parent_span_id) for child in children} == {
                    (call.trace_id, call.span_id) for call in calls
                }
                for call in calls:
                    rid = next(a.value.string_value for a in call.attributes if a.key == 'request_id')
                    assert captured[rid].traceparent.split('-')[2] == call.span_id.hex()
    finally:
        await channel._shutdown_all_writers()
        await telemetry.shutdown_gateway_telemetry()
        browser.shutdown()
        downstream.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['slow', 'reject'])
async def test_collector_failure_does_not_block_web_messages(monkeypatch, failure):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    entered = threading.Event()
    release = threading.Event()

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            entered.set()
            if failure == 'slow':
                release.wait(4)
            self.send_response(503 if failure == 'reject' else 200)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    monkeypatch.setenv('OTEL_TRACES_SAMPLER', 'always_on')
    monkeypatch.setenv('OTEL_BSP_SCHEDULE_DELAY', '1')
    monkeypatch.setattr(trace, 'get_tracer_provider', lambda: trace.ProxyTracerProvider())
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {
        'enabled': True, 'exporter': 'otlp', 'protocol': 'http',
        'endpoint': f'http://127.0.0.1:{server.server_port}',
    }})
    client = WebSocketAgentServerClient()

    class AgentSocket:
        closed = False

        async def send(self, value):
            envelope = E2AEnvelope.from_dict(json.loads(value))
            response = AgentResponse(request_id=envelope.request_id, channel_id='web', ok=True,
                                     payload={'models': []})
            client._message_queues[envelope.request_id].put_nowait(
                encode_agent_response_for_wire(response, response_id=envelope.request_id),
            )

    client._ws = AgentSocket()
    client._server_ready = True
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.on_message(lambda message: False)
    socket = ClientSocket()
    socket.release.set()
    channel._resolve_connection_user_id({'user_id': 'alice'}, socket)
    await channel.register_ws(socket, RoutingKey(
        user_id='alice', channel_id='web', app_id='default',
        agent_ref=AgentRef(mode='agent', id='default'), session_id='session',
    ))

    async def list_models(ws, req_id, params, session_id, *, user_id=None):
        await proxy_unary_request(channel=channel, agent_client=client, ws=ws, req_id=req_id,
                                  params=params, session_id=session_id, user_id=user_id,
                                  req_method=ReqMethod.MODELS_GET)

    # A business method, so an export is really attempted against the failing collector.
    channel.register_method('models.get', list_models)

    async def send(rid):
        await channel._handle_raw_message(socket, json.dumps({
            'type': 'req', 'id': rid, 'method': 'models.get', 'params': {},
        }), {})
        while not any(frame['id'] == rid for frame in socket.responses):
            await asyncio.sleep(0.001)

    try:
        assert runtime.provider is not None
        await asyncio.wait_for(send('first'), 3)
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.wait_for(send('during-export'), 3)
        assert [frame['id'] for frame in socket.responses] == ['first', 'during-export']
        assert all(frame['ok'] and frame['payload'] == {'models': []} for frame in socket.responses)
        assert not channel._request_traces
        assert not client._message_queues
    finally:
        release.set()
        await channel._shutdown_all_writers()
        await telemetry.shutdown_gateway_telemetry()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
async def test_real_websocket_wire_has_sdk_parent(monkeypatch, stream):
    from websockets.legacy.client import connect
    from websockets.legacy.server import serve

    monkeypatch.setattr(telemetry, '_runtime', None)
    monkeypatch.delenv('OTEL_ENABLED', raising=False)
    runtime = telemetry.configure_gateway_telemetry({'telemetry': {'enabled': True, 'exporter': 'none'}})
    parent = telemetry.start_request_trace('parent', 'chat.send', channel='web', connection_id='c')
    captured = {}
    async def handler(ws, path):
        wire = json.loads(await ws.recv())
        captured.update(wire)
        if stream:
            response = AgentResponseChunk(request_id='child', channel_id='web', payload={'content': 'x'}, is_complete=True)
            result = encode_agent_chunk_for_wire(response, response_id='child', sequence=0)
        else:
            response = AgentResponse(request_id='child', channel_id='web', ok=True, payload={})
            result = encode_agent_response_for_wire(response, response_id='child')
        await ws.send(json.dumps(result))
        await ws.wait_closed()
    server = await serve(handler, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    client = WebSocketAgentServerClient()
    client._ws = await connect(f'ws://127.0.0.1:{port}')
    client._server_ready = True
    client._running = True
    client._receiver_task = asyncio.create_task(client._message_receiver_loop())
    envelope = E2AEnvelope(request_id='child', method='chat.send', channel='web',
                           channel_context={'business': 'preserved'},
                           traceparent='00-11111111111111111111111111111111-2222222222222222-01')
    try:
        with telemetry.bind_request_trace(parent):
            if stream:
                assert [chunk async for chunk in client.send_request_stream(envelope)]
            else:
                assert (await client.send_request(envelope)).ok
        remote = trace.get_current_span(TraceContextTextMapPropagator().extract({'traceparent': captured['traceparent']})).get_span_context()
        assert remote.trace_id == parent.span.get_span_context().trace_id
        assert remote.span_id != parent.span.get_span_context().span_id
        assert captured['channel_context'] == {'business': 'preserved'}
        assert envelope.channel_context == {'business': 'preserved'}
        assert envelope.traceparent == '00-11111111111111111111111111111111-2222222222222222-01'
    finally:
        await client.disconnect()
        server.close()
        await server.wait_closed()
        parent.finish('success')
        runtime.provider.shutdown()

