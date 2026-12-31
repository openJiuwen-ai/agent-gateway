import asyncio
import base64
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes,
)


async def _file_runtime(monkeypatch, handler):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    calls = []

    async def wrapped(event, ops, next_handler):
        calls.append(event.event_input)
        return await run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_file", wrapped, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return calls


async def _read_request(method="GET", headers=None, params=None):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace(channel_id="web", agent_client=object()))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.request(
            method, "/file-api/raw-file",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u", **(headers or {})},
            params=params or {"path": "uploads/original.txt", "session_id": "session"},
        )


def _read_rpc(monkeypatch):
    from agent_gateway.routing import e2a_proxy

    async def read(**kwargs):
        options = kwargs["params"]
        data = b"abcdef"[options["offset"]:options["offset"] + options["limit"]]
        return True, {"data_base64": base64.b64encode(data).decode(), "offset": options["offset"],
                      "chunk_size": len(data), "size": 6, "name": "file.txt", "mime_type": "text/plain", "eof": False}

    rpc = AsyncMock(side_effect=read)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
    return rpc


def _disable_file_runtime(monkeypatch):
    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(bus=None, config=SimpleNamespace(enabled=False), _started=False)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [True, False])
async def test_enterprise_raw_takeover_and_reject_have_no_io(monkeypatch, rejected):
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected

    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return Rejected("FORBIDDEN", "secret") if rejected else FileRead(b"owned")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == (403 if rejected else 200)
    if rejected:
        assert response.content == b'{"error":"upload read failed","code":"FORBIDDEN"}'
    else:
        assert response.content == b"owned"
    assert len(calls) == 1
    rpc.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"options": "invalid"},
    {"path": 123},
    {"options": {"range": 123}},
    {"options": {"range": "bytes=0-1\u2603"}},
])
async def test_enterprise_raw_native_revalidates_rewritten_input(monkeypatch, changes):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, **changes)))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == 502
    assert response.json() == {"error": "upload read failed", "code": "INVALID_ARGUMENT"}
    assert len(calls) == 1
    rpc.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("code,status", [
    ("GONE", 502),
    ("RANGE_NOT_SATISFIABLE", 502),
    ("SERVICE_UNAVAILABLE", 503),
])
async def test_enterprise_raw_rejected_codes_follow_baseline_mapping(monkeypatch, code, status):
    from agent_gateway.extensions_v2.business_models import Rejected

    async def handler(event, ops, next_handler):
        return Rejected(code, "rejected")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == status
    assert response.json() == {"error": "upload read failed", "code": code}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_enterprise_raw_rejected_without_code_does_not_echo_extension_message(monkeypatch):
    from agent_gateway.extensions_v2.business_models import Rejected

    async def handler(event, ops, next_handler):
        return Rejected("", "OBS_SECRET_KEY=must-not-leak")

    await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == 502
    assert response.json() == {"error": "upload read failed"}
    assert "must-not-leak" not in response.text

    async def native_shape(event, ops, next_handler):
        return Rejected("", "invalid_upload_response")

    await _file_runtime(monkeypatch, native_shape)
    response = await _read_request()
    assert response.status_code == 502
    assert response.json() == {"error": "invalid_upload_response"}


@pytest.mark.asyncio
async def test_enterprise_raw_range_accepts_latin1_header_value(monkeypatch):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(
            event, event_input=replace(event.event_input, options={"range": "bytes=0-1\u00e9"}),
        ))

    await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == 416
    assert rpc.await_count == 1


@pytest.mark.asyncio
async def test_enterprise_raw_unsatisfiable_range_keeps_416(monkeypatch):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request(headers={"Range": "bytes=99-"})
    assert response.status_code == 416
    assert response.headers["content-range"] == "bytes */6"
    assert len(calls) == 1
    assert rpc.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_enterprise_raw_next_uses_final_path_range_and_original_scope(monkeypatch, method):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(
            event.event_input, path="uploads/changed.txt", options={"range": "bytes=2-3"},
        )))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request(method=method)
    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 2-3/6"
    assert response.content == (b"cd" if method == "GET" else b"")
    assert len(calls) == 1
    assert rpc.await_count == (2 if method == "GET" else 1)
    for call in rpc.call_args_list:
        assert call.kwargs["params"]["path"] == "uploads/changed.txt"
        assert call.kwargs["session_id"] == "session"
        assert call.kwargs["user_id"] == "u"


@pytest.mark.asyncio
async def test_enterprise_raw_reentry_is_forbidden_and_reads_once(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    rpc = _read_rpc(monkeypatch)
    results = []

    async def handler(event, ops, next_handler):
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "read", "path": "uploads/one.txt"},
        ))
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "read", "path": "uploads/two.txt"},
        ))
        return FileRead(b"final")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.content == b"final" and len(calls) == 1
    assert isinstance(results[0], FileRead)
    assert isinstance(results[1], Rejected) and results[1].code == "FORBIDDEN"
    assert [call.kwargs["params"]["path"] for call in rpc.call_args_list] == ["uploads/one.txt"]


@pytest.mark.asyncio
async def test_enterprise_raw_reentry_reraises_first_native_error(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_runtime import execute_operation
    from agent_gateway.routing import e2a_proxy

    failure = RuntimeError("agent server unreachable")
    rpc = AsyncMock(side_effect=failure)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
    errors = []

    async def handler(event, ops, next_handler):
        for _ in range(2):
            try:
                await execute_operation(
                    ops, "gateway.southbound_file",
                    {"operation": event.event_input.operation, "path": event.event_input.path},
                )
            except RuntimeError as exc:
                errors.append(exc)
        return FileRead(b"owned")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request()
    assert response.status_code == 200 and response.content == b"owned"
    assert len(calls) == 1
    assert len(errors) == 2 and errors[0] is errors[1]
    assert rpc.await_count == 1


@pytest.mark.asyncio
async def test_no_handler_raw_file_matches_baseline(monkeypatch):
    rpc = _read_rpc(monkeypatch)
    _disable_file_runtime(monkeypatch)
    response = await _read_request(headers={"Range": "bytes=2-3"})
    assert response.status_code == 206
    assert response.content == b"cd"
    assert response.headers["content-range"] == "bytes 2-3/6"
    assert response.headers["content-length"] == "2"
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["cache-control"] == "no-store"
    assert rpc.await_count == 2


@pytest.mark.asyncio
async def test_no_handler_raw_file_failure_matches_baseline(monkeypatch):
    from agent_gateway.routing import e2a_proxy

    _disable_file_runtime(monkeypatch)
    rpc = AsyncMock(return_value=(False, {"code": "NOT_FOUND"}))
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
    response = await _read_request()
    assert response.status_code == 404
    assert response.json() == {"error": "upload read failed", "code": "NOT_FOUND"}
    assert rpc.await_count == 1


@pytest.mark.asyncio
async def test_observed_file_stream_records_interruption_trace():
    from agent_gateway.channel_manager.web.enterprise_files import _observed_file_stream

    class Trace:
        channel = "file-api"

        def __init__(self):
            self.outcomes = []
            self.events = []

        def record_outcome(self, outcome, **kwargs):
            self.outcomes.append((outcome, kwargs))

        def event(self, name, fields):
            self.events.append((name, fields))

    class FailingStreamingResponse:
        def __init__(self):
            trace = Trace()
            self._transfer_trace = trace

            async def body():
                yield b"first"
                raise asyncio.CancelledError()

            self.body_iterator = body()

    response = FailingStreamingResponse()
    chunks = []
    with pytest.raises(asyncio.CancelledError):
        async for chunk in _observed_file_stream(response):
            chunks.append(chunk)
    assert chunks == [b"first"]
    assert response._transfer_trace.outcomes == [("cancelled", {"reason": "file_stream_interrupted"})]
    assert response._transfer_trace.events == [
        ("file.stream.interrupted", {"outcome": "cancelled"}),
    ]
