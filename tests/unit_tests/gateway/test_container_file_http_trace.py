# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File API request traces and their downstream ADX transfers."""

from __future__ import annotations

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from starlette.requests import Request

from agent_gateway import telemetry
from agent_gateway.channel_manager.web.container_file_http import (
    _FileApiTraceMiddleware,
    _bind_file_api_request_trace,
    _incoming_trace_context,
    attach_container_file_routes,
    serve_file_chunks,
)
from agent_gateway.extensions.adx.control_client import AdxControlClient
from agent_gateway.extensions.adx.router_client import AdxRouterClient
from tests.unit_tests.extensions.test_adx_router import _config


@pytest.fixture(autouse=True)
async def _isolate_gateway_telemetry():
    """Keep one test's provider from observing later tests' requests."""
    await telemetry.shutdown_gateway_telemetry()
    yield
    await telemetry.shutdown_gateway_telemetry()


def _request(headers: dict[str, str]) -> Request:
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/file-api/upload",
        "raw_path": b"/file-api/upload",
        "query_string": b"",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 19000),
    })


def test_incoming_trace_context_collects_only_trace_headers() -> None:
    context = _incoming_trace_context(_request({
        "Traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "Tracestate": "vendor=value",
        "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
        "X-User-Id": "ignored",
    }))

    assert context == {
        "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "tracestate": "vendor=value",
        "x-trace-id": "4906fe76-a145-4693-b5b9-585038270249",
    }


@pytest.mark.asyncio
async def test_file_api_trace_prefers_traceparent() -> None:
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    request = _request({
        "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "tracestate": "vendor=value",
        "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
    })

    async with _bind_file_api_request_trace(request) as operation:
        assert operation is not None
        assert operation.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
        assert operation.span.parent is not None
        assert operation.span.parent.is_remote
        assert telemetry.current_request_trace() is operation

        outbound = telemetry.inject_request_headers({})
        assert outbound["X-Trace-Id"] == str(UUID(hex=operation.trace_id))
        assert outbound["traceparent"].split("-")[1] == operation.trace_id

        child = telemetry.start_gateway_trace("gw.agent.create")
        assert child is not None
        assert child.trace_id == operation.trace_id
        child.finish("success")

    assert telemetry.current_request_trace() is None
    assert operation.finished


@pytest.mark.asyncio
async def test_file_api_trace_falls_back_to_x_trace_id() -> None:
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    request = _request({
        "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
    })

    async with _bind_file_api_request_trace(request) as operation:
        assert operation is not None
        assert operation.trace_id == "4906fe76a1454693b5b9585038270249"
        assert operation.span.parent is None
        assert telemetry.current_request_trace() is operation

    assert telemetry.current_request_trace() is None
    assert operation.finished


@pytest.mark.asyncio
async def test_file_api_trace_keeps_existing_operation() -> None:
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    existing = telemetry.start_request_trace(
        "outer", "upload", channel="file-api", connection_id="c",
    )
    assert existing is not None
    with telemetry.bind_request_trace(existing):
        async with _bind_file_api_request_trace(_request({
            "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
        })) as operation:
            assert operation is existing
    existing.finish("success")


@pytest.mark.asyncio
async def test_file_api_trace_middleware_reaches_route() -> None:
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    app = FastAPI()

    @app.middleware("http")
    async def _middleware(request, call_next):
        async with _bind_file_api_request_trace(request):
            return await call_next(request)

    @app.post("/file-api/upload")
    async def _upload():
        operation = telemetry.current_request_trace()
        return {"trace_id": operation.trace_id if operation is not None else ""}

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/file-api/upload",
            headers={
                "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
                "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
            },
        )

    assert response.status_code == 200
    assert response.json()["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"


@pytest.mark.asyncio
async def test_file_api_trace_pure_asgi_middleware_reaches_route() -> None:
    """The outer ASGI bind survives the BaseHTTPMiddleware task boundary."""
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    app = FastAPI()
    app.add_middleware(_FileApiTraceMiddleware)

    @app.post("/file-api/upload")
    async def _upload():
        operation = telemetry.current_request_trace()
        return {"trace_id": operation.trace_id if operation is not None else ""}

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post(
            "/file-api/upload",
            headers={
                "X-Trace-Id": "4906fe76-a145-4693-b5b9-585038270249",
            },
        )

    assert response.status_code == 200
    assert response.json()["trace_id"] == "4906fe76a1454693b5b9585038270249"


_FILE_IDS = {"user_id": "alice", "session_id": "chat-1"}
_FILE_QUERY = {**_FILE_IDS, "path": "/home/agentos/note.md"}


@asynccontextmanager
async def _file_api(monkeypatch, *responses, agent_client=None):
    """Use the real HTTP middleware and ADX client, with a warm sandbox and local transport."""
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))
    parents = []
    transfers = iter(responses)

    def handle(request):
        parents.append(request.headers["traceparent"])
        if request.url.path.endswith("/invoke"):
            return httpx.Response(200, json={
                "type": "file", "size": 5, "exit_code": 0, "stdout": "created", "entries": [], "created": True,
            })
        return next(transfers)

    async def create(info):
        info.sandbox_id = "test-alice"
        return info

    config = _config(monkeypatch)
    control = AdxControlClient(config, transport=httpx.MockTransport(handle))
    router = AdxRouterClient(config, control_client=control)
    try:
        await router._agent_manager.get_or_create_agent("alice", "jiuwenswarm", creator=create)
        app = FastAPI()
        attach_container_file_routes(app, SimpleNamespace(
            container_file_client=router, agent_client=agent_client, channel_id="web",
        ))
        async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client, exporter, parents
    finally:
        await control.close()


def _assert_file_trace(exporter, parents, *, status=200, outcome="success"):
    spans = exporter.get_finished_spans()
    entries = [s for s in spans if s.name == "gw.session.message"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.attributes["http.response.status_code"] == status
    assert entry.attributes["gateway.outcome"] == outcome
    assert all(s.attributes["session_id"] == "chat-1" for s in spans)
    children = [s for s in spans if s is not entry]
    assert {s.name for s in children} == {"adx.control.invoke", "adx.file.request"}
    assert all(s.parent.span_id == entry.context.span_id for s in children)
    assert all(s.context.trace_id == entry.context.trace_id for s in children)
    assert sorted(parents) == sorted(
        f"00-{s.context.trace_id:032x}-{s.context.span_id:016x}-01" for s in children
    )
    assert telemetry.current_request_trace() is None
    return entry, [s for s in children if s.name == "adx.file.request"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["raw-file", "download", "file-content"])
async def test_file_reads_without_trace_headers_share_one_parent(monkeypatch, route):
    params = _FILE_QUERY
    if route == "download":
        payload = json.dumps({"path": params["path"], "sid": params["session_id"]}).encode()
        params = {"user_id": "alice", "token": base64.urlsafe_b64encode(payload).decode()}
    status = 206 if route == "file-content" else 200
    async with _file_api(monkeypatch, httpx.Response(status, content=b"hello")) as (client, exporter, parents):
        response = await client.get(f"/file-api/{route}", params=params)
    assert response.status_code == 200
    assert response.content == b"hello"
    entry, _ = _assert_file_trace(exporter, parents)
    assert entry.parent is None


@pytest.mark.asyncio
async def test_file_content_save_uses_session_from_json(monkeypatch):
    async with _file_api(monkeypatch, httpx.Response(200, json={"size": 5})) as (client, exporter, parents):
        body = {**_FILE_IDS, "path": "note.md", "content": "hello"}
        response = await client.post("/file-api/file-content", json=body)
    assert response.json() == {"ok": True}
    _assert_file_trace(exporter, parents)


@pytest.mark.asyncio
@pytest.mark.parametrize("statuses,outcome", [
    ([200], "success"), ([500], "failed"), ([200, 500], "incomplete"),
])
async def test_file_upload_records_batch_result_without_changing_http_success(monkeypatch, statuses, outcome):
    replies = [httpx.Response(status, json={"size": 5}) for status in statuses]
    files = [("file", (f"{i}.txt", b"hello")) for i in range(len(statuses))]
    async with _file_api(monkeypatch, *replies) as (client, exporter, parents):
        response = await client.post("/file-api/upload", data=_FILE_IDS, files=files)
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is True
    assert len(result["files"]) == statuses.count(200)
    assert len(result["errors"]) == statuses.count(500)
    entry, transfers = _assert_file_trace(exporter, parents, outcome=outcome)
    assert entry.attributes["file.upload.succeeded"] == statuses.count(200)
    assert entry.attributes["file.upload.failed"] == statuses.count(500)
    assert entry.attributes["http.route"] == "/file-api/upload"
    assert "0.txt" not in str(entry.attributes)
    assert [s.attributes["gateway.outcome"] for s in transfers] == [
        "success" if status == 200 else "failed" for status in statuses
    ]


@pytest.mark.asyncio
async def test_file_error_preserves_remote_parent_and_distinct_http_statuses(monkeypatch):
    headers = {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}
    async with _file_api(monkeypatch, httpx.Response(500)) as (client, exporter, parents):
        response = await client.get("/file-api/raw-file", params=_FILE_QUERY, headers=headers)
    assert response.status_code == 502
    entry, (transfer,) = _assert_file_trace(exporter, parents, status=502, outcome="failed")
    assert entry.context.trace_id == int("4bf92f3577b34da6a3ce929d0e0e4736", 16)
    assert entry.parent.is_remote and entry.parent.span_id == int("00f067aa0ba902b7", 16)
    assert transfer.attributes["http.response.status_code"] == 500
    assert transfer.attributes["gateway.outcome"] == "failed"


def _assert_interrupted_stream(exporter, parents, outcome):
    entry, (transfer,) = _assert_file_trace(exporter, parents, outcome=outcome)
    assert [e.attributes["outcome"] for e in entry.events if e.name == "file.stream.interrupted"] == [outcome]
    assert transfer.attributes["http.response.status_code"] == 200
    assert transfer.attributes["adx.file.phase"] == "transfer"
    assert transfer.attributes["gateway.outcome"] == outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("error,outcome", [(httpx.ReadError, "failed"), (httpx.ReadTimeout, "timeout")])
async def test_stream_read_failure_after_headers_preserves_http_status(monkeypatch, error, outcome):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 65536
            raise error("upstream disconnected")

    upstream = httpx.Response(200, stream=BrokenStream())
    async with _file_api(monkeypatch, upstream) as (client, exporter, parents):
        with pytest.raises(error, match="upstream disconnected"):
            await client.get("/file-api/raw-file", params=_FILE_QUERY)
    assert upstream.is_closed
    _assert_interrupted_stream(exporter, parents, outcome)


@pytest.mark.asyncio
async def test_file_validation_error_records_422_without_downstream_calls(monkeypatch):
    async with _file_api(monkeypatch) as (client, exporter, parents):
        response = await client.get("/file-api/raw-file", params=_FILE_IDS)  # Missing path.
    assert response.status_code == 422
    assert not parents
    entry, = exporter.get_finished_spans()
    assert entry.name == "gw.session.message"
    assert entry.attributes["http.response.status_code"] == 422
    assert entry.attributes["gateway.outcome"] == "failed"


@pytest.mark.asyncio
async def test_concurrent_downloads_keep_session_and_trace_isolated(monkeypatch):
    replies = [httpx.Response(200, content=b"hello") for _ in range(2)]
    async with _file_api(monkeypatch, *replies) as (client, exporter, parents):
        responses = await asyncio.gather(
            client.get("/file-api/raw-file", params=_FILE_QUERY),
            client.get("/file-api/raw-file", params={**_FILE_QUERY, "session_id": "chat-2"}),
        )
    assert [r.content for r in responses] == [b"hello", b"hello"]
    spans = exporter.get_finished_spans()
    entries = [s for s in spans if s.name == "gw.session.message"]
    assert len(entries) == len({s.context.trace_id for s in spans}) == 2
    assert {s.attributes["session_id"] for s in entries} == {"chat-1", "chat-2"}
    for entry in entries:
        children = [s for s in spans if s.parent and s.parent.span_id == entry.context.span_id]
        assert sorted(s.name for s in children) == ["adx.control.invoke", "adx.file.request"]
        assert all(s.attributes["session_id"] == entry.attributes["session_id"] for s in children)
        assert all(s.context.trace_id == entry.context.trace_id for s in children)
    assert len(parents) == 4


@pytest.mark.asyncio
async def test_cancelled_file_stream_releases_upstream_and_closes_both_spans(monkeypatch):
    streaming = asyncio.Event()

    class PausedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 65536
            streaming.set()
            await asyncio.Event().wait()

    upstream = httpx.Response(200, stream=PausedStream())
    async with _file_api(monkeypatch, upstream) as (client, exporter, parents):
        task = asyncio.create_task(client.get("/file-api/raw-file", params=_FILE_QUERY))
        try:
            await asyncio.wait_for(streaming.wait(), timeout=5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert upstream.is_closed
    _assert_interrupted_stream(exporter, parents, "cancelled")


@pytest.mark.asyncio
@pytest.mark.parametrize("method,route,params,explicit,sampled", [
    ("GET", "list-files", {}, False, False),
    ("POST", "mkdir", {"recursive": "true"}, False, False),
    ("GET", "list-files", {"session_id": "chat-1"}, False, True),
    ("GET", "list-files", {}, True, True),
    ("POST", "mkdir", {"recursive": "true"}, True, True),
    ("POST", "mkdir", {"recursive": "true", "session_id": "chat-1"}, False, True),
    ("POST", "mkdir", {}, False, True),
])
async def test_directory_setup_propagates_sampling_to_adx(monkeypatch, method, route, params, explicit, sampled):
    directory = {"dir" if method == "GET" else "path": "/home/agentos/workspace/work"}
    headers = {"traceparent": f"00-{'1' * 32}-{'2' * 16}-01"} if explicit else {}
    async with _file_api(monkeypatch) as (client, exporter, parents):
        response = await client.request(
            method, f"/file-api/{route}", headers=headers, params={"user_id": "alice", **directory, **params},
        )
    assert response.status_code == 200
    assert len(parents) >= 1
    trace_ids = set()
    for parent in parents:
        version, trace_id, span_id, flags = parent.split("-")
        assert version == "00" and int(trace_id, 16) and int(span_id, 16)
        assert flags == ("01" if sampled else "00")
        trace_ids.add(trace_id)
    assert len(trace_ids) == 1
    spans = exporter.get_finished_spans()
    if not sampled:
        assert not spans
        return
    entry, = (s for s in spans if s.name == "gw.session.message")
    assert trace_ids == {f"{entry.context.trace_id:032x}"}
    assert all(s.parent.span_id == entry.context.span_id for s in spans if s is not entry)
    if explicit:
        assert entry.parent.span_id == int("2" * 16, 16)


@pytest.mark.asyncio
async def test_upstream_range_error_is_forwarded_and_reported(monkeypatch):
    upstream = httpx.Response(416, headers={"Content-Range": "bytes */2"})
    async with _file_api(monkeypatch, upstream) as (client, exporter, parents):
        response = await client.get("/file-api/raw-file", params=_FILE_QUERY, headers={"Range": "bytes=2-4"})
    assert response.status_code == 416 and response.headers["Content-Range"] == "bytes */2"
    _, (transfer,) = _assert_file_trace(exporter, parents, status=416, outcome="failed")
    assert transfer.attributes["gateway.outcome"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("headers,status", [({}, 200), ({"Range": "bytes=0-2"}, 206)])
async def test_verified_download_records_disconnect_after_first_chunk(headers, status):
    """ASGI 2.3 cancels the body task on disconnect but returns normally to middleware."""
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))
    reading_next_chunk = asyncio.Event()
    sent = []

    async def read_chunk(offset, limit):
        if offset:
            reading_next_chunk.set()
            await asyncio.Event().wait()
        return b"h", 5, "note.txt", "text/plain", False

    async def download(scope, receive, send):
        response = await serve_file_chunks(Request(scope), read_chunk)
        await response(scope, receive, send)

    async def receive():
        await reading_next_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = _request(headers).scope
    scope.update(method="GET", path="/file-api/download", raw_path=b"/file-api/download",
                 asgi={"version": "3.0", "spec_version": "2.3"})
    await asyncio.wait_for(_FileApiTraceMiddleware(download)(scope, receive, send), timeout=5)

    assert sent[0]["status"] == status and sent[1]["body"] == b"h" and sent[1]["more_body"]
    entry, = exporter.get_finished_spans()
    assert entry.attributes["http.response.status_code"] == status
    assert entry.attributes["gateway.outcome"] == "cancelled"
    assert [e.attributes["outcome"] for e in entry.events if e.name == "file.stream.interrupted"] == ["cancelled"]


@pytest.mark.asyncio
async def test_verified_download_keeps_file_entry_across_web_chunk_requests(monkeypatch):
    from e2a.agent_models import AgentResponse
    from e2a.models import E2AEnvelope
    from e2a.wire_codec import encode_agent_response_for_wire
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    payload = json.dumps({"kind": "verified_asset_v1", "sid": "chat-1"}).encode()
    token = base64.urlsafe_b64encode(payload).decode() + ".opaque"
    agent = WebSocketAgentServerClient()
    calls = []

    class ChunkSocket:
        closed = False

        async def send(self, value):
            req = E2AEnvelope.from_dict(json.loads(value))
            calls.append(req)
            offset = req.params["offset"]
            chunk = b"hello"[offset:offset + req.params["limit"]]
            response = AgentResponse(
                request_id=req.request_id, channel_id="web", ok=True, payload={
                    "offset": offset, "chunk_size": len(chunk), "size": 5,
                    "data_base64": base64.b64encode(chunk).decode(), "name": "private.txt",
                },
            )
            agent._message_queues[req.request_id].put_nowait(
                encode_agent_response_for_wire(response, response_id=req.request_id),
            )

    agent._ws = ChunkSocket()
    agent._server_ready = True
    async with _file_api(monkeypatch, agent_client=agent) as (client, exporter, parents):
        response = await client.get("/file-api/download", params={"user_id": "alice", "token": token})
    assert response.status_code == 200 and response.content == b"hello"
    assert not parents and len(calls) == 2  # Size probe and body, both via AgentServer.
    spans = exporter.get_finished_spans()
    entry, = (s for s in spans if s.name == "gw.session.message")
    assert entry.attributes["channel"] == "file-api" and entry.attributes["session_id"] == "chat-1"
    assert entry.attributes["gateway.outcome"] == "success"
    assert all(token not in str(s.attributes) and "private.txt" not in str(s.attributes) for s in spans)
    for req in calls:
        assert req.channel == "web" and req.method == "file.download_verified_chunk"
        assert req.params["token"] == token
        assert req.traceparent
        child, = (s for s in spans if s.attributes.get("request_id") == req.request_id)
        assert child.name == "gw.agent.request" and child.attributes["channel"] == "web"
        assert child.attributes["session_id"] == "chat-1"
        assert child.parent.span_id == entry.context.span_id and child.context.trace_id == entry.context.trace_id
        version, trace_id, parent_id, flags = req.traceparent.split("-")
        assert version == "00" and int(flags, 16) & 1
        assert int(trace_id, 16) == entry.context.trace_id and int(parent_id, 16) == child.context.span_id


@pytest.mark.asyncio
@pytest.mark.parametrize("verb,channel,method", [
    ("post", "web", "file.download_verified_chunk"),
    ("get", "tui", "file.download_verified_chunk"),
    ("get", "web", "chat.send"),
])
async def test_other_channels_do_not_inherit_file_request(verb, channel, method):
    telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True, "exporter": "none"}})
    request = _request({})
    request.scope.update(method=verb.upper(), path="/file-api/download")
    envelope = SimpleNamespace(request_id="other", channel=channel, method=method)
    async with _bind_file_api_request_trace(request) as entry:
        assert entry is not None
        with telemetry.bind_agent_request_trace(envelope) as child:
            assert child is None and telemetry.current_request_trace() is None
        assert telemetry.current_request_trace() is entry
