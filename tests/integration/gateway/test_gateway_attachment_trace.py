# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Attachment pre-uploads and final persistence share the browser request trace."""

import base64
import json

import pytest
from e2a.agent_models import AgentResponse
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_response_for_wire
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_gateway import telemetry
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.web.app_web_handlers import WebHandlersBindParams, _register_web_handlers
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.routing import agent_http_bridge
from agent_gateway.routing.agent_client import WebSocketAgentServerClient

pytestmark = pytest.mark.integration


class BrowserSocket:
    closed = False
    remote_address = ("127.0.0.1", 12345)

    def __init__(self):
        self.replies = []

    async def send(self, value):
        self.replies.append(json.loads(value))


class UploadSocket:
    closed = False

    def __init__(self, client, failed_call):
        self.client = client
        self.failed_call = failed_call
        self.calls = []

    async def send(self, value):
        req = E2AEnvelope.from_dict(json.loads(value))
        self.calls.append(req)
        ok = len(self.calls) != self.failed_call
        response = AgentResponse(
            request_id=req.request_id, channel_id="web", ok=ok,
            payload={"path": "uploads/saved"} if ok else {"error": "upload rejected"},
        )
        self.client._message_queues[req.request_id].put_nowait(
            encode_agent_response_for_wire(response, response_id=req.request_id),
        )


@pytest.fixture
async def exporter(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    monkeypatch.setattr(telemetry, "_runtime", None)
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    result = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(result))
    try:
        yield result
    finally:
        await telemetry.shutdown_gateway_telemetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming", [None, "00-11111111111111111111111111111111-2222222222222222-01"])
@pytest.mark.parametrize("method,field,item", [
    ("media.persist", "media_items", {"type": "image", "mimeType": "image/png", "filename": "example.png"}),
    ("document.persist", "documents", {"type": "document", "filename": "example.txt"}),
])
@pytest.mark.parametrize("size,failed_call,chunk_count", [
    pytest.param(150, None, 3, id="chunked"),
    pytest.param(8, None, 0, id="inline"),
    pytest.param(150, 2, 2, id="chunk-fallback"),
    pytest.param(150, 4, 3, id="persist-failed"),
])
async def test_attachment_pre_upload_trace(
    monkeypatch, exporter, incoming, method, field, item, size, failed_call, chunk_count,
):
    # Scale down the limits while exercising the real pre-upload and E2A codecs.
    monkeypatch.setattr(agent_http_bridge, "E2A_PAYLOAD_MAX_BYTES", 128)
    monkeypatch.setattr(agent_http_bridge, "_E2A_UPLOAD_CHUNK_BYTES", 64)
    client = WebSocketAgentServerClient()
    agent = UploadSocket(client, failed_call)
    client._ws = agent
    client._server_ready = True
    channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
    channel.on_message(lambda message: False)
    _register_web_handlers(WebHandlersBindParams(channel=channel, agent_client=client))
    socket = BrowserSocket()
    channel._resolve_connection_user_id({"user_id": "alice"}, socket)
    attachment = dict(item, base64Data=base64.b64encode(b"x" * size).decode("ascii"))
    frame = {
        "type": "req", "id": "save", "method": method,
        "params": {"session_id": "session", field: [attachment]},
    }
    if incoming:
        frame["trace_context"] = {"traceparent": incoming}
    try:
        await channel.register_ws(socket, None)
        await channel.ensure_extensions()
        await channel._handle_raw_message(socket, json.dumps(frame), {})
    finally:
        # Normal disconnect flushes the writer before releasing the request trace.
        await channel.unregister_ws(socket)

    assert [req.method for req in agent.calls] == ["file.upload_chunk"] * chunk_count + [method]
    saved = agent.calls[-1].params[field][0]
    chunk_failed = failed_call is not None and failed_call <= chunk_count
    if chunk_count and not chunk_failed:
        chunks = [req.params for req in agent.calls[:-1]]
        assert b"".join(base64.b64decode(chunk["data"]) for chunk in chunks) == b"x" * size
        assert [chunk["final"] for chunk in chunks] == [False, False, True]
        assert saved["_persisted"] and saved["path"] == "uploads/saved"
        assert "base64Data" not in saved
    else:
        # Small files go inline. A rejected chunk falls back to the original attachment.
        assert saved == attachment
    persisted = failed_call != len(agent.calls)
    # A fresh connection may also receive extension announcements.
    reply, = [frame for frame in socket.replies if frame.get("type") == "res"]
    assert reply["id"] == "save" and reply["ok"] is persisted
    if persisted:
        assert reply["payload"] == {"path": "uploads/saved"}
    else:
        assert reply["error"] == "upload rejected"

    spans = exporter.get_finished_spans()
    root, = [s for s in spans if s.name == "gw.session.message"]
    if incoming:
        assert root.context.trace_id == int("1" * 32, 16)
        assert root.parent.span_id == int("2" * 16, 16)
    else:
        assert root.parent is None and root.context.is_valid
    assert root.attributes["gateway.outcome"] == ("success" if persisted else "failed")
    assert any(event.name == "client.written" for event in root.events)
    calls = [s for s in spans if s.name in ("gw.agent.request", "gw.e2a.request")]
    assert [s.name for s in calls] == ["gw.agent.request"] * chunk_count + ["gw.e2a.request"]
    for index, (req, span) in enumerate(zip(agent.calls, calls), start=1):
        assert span.parent.span_id == root.context.span_id
        assert span.context.trace_id == root.context.trace_id
        assert span.attributes["request_id"] == req.request_id
        assert span.attributes["rpc.method"] == req.method
        assert span.attributes["gateway.outcome"] == ("failed" if index == failed_call else "success")
        _, trace_id, parent_id, flags = req.traceparent.split("-")
        assert int(trace_id, 16) == root.context.trace_id
        assert int(parent_id, 16) == span.context.span_id
        assert int(flags, 16) & 1
