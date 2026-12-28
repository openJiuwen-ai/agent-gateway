import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.common.obs_files import AttachmentStore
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


async def _read_request(route="download", method="GET", headers=None, params=None):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace(channel_id="web", agent_client=object()))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.request(
            method, f"/file-api/{route}",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u", **(headers or {})},
            params=params or {"path": "uploads/original.txt", "session_id": "session"},
        )


def _obs_download(monkeypatch, status=206):
    from urllib.parse import urlsplit

    from agent_gateway.channel_manager.web import enterprise_files

    upstream = Mock(
        status=status,
        headers={
            "Content-Length": "2",
            "Content-Range": "bytes 2-3/6",
            "x-amz-meta-session-id": "session",
        },
    )
    upstream.read.side_effect = [b"cd", b""]
    transport = Mock()
    transport.request.return_value = upstream
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    valid_keys = {"downloads/scope/file.txt", "downloads/scope/changed.txt"}

    def download_key(url, tenant):
        if not url.startswith("http://obs/allowed"):
            raise ValueError("URL must use the configured object store")
        path = urlsplit(url).path.lstrip("/")
        if path in ("", "allowed", "allowed/original"):
            return "downloads/scope/file.txt"
        if path == "allowed/changed":
            return "downloads/scope/changed.txt"
        if path.startswith("allowed/"):
            key = path.removeprefix("allowed/")
            if key in valid_keys:
                return key
        raise ValueError("download does not belong to the current tenant")

    def presign_download(obj_key):
        return f"http://obs/allowed/{obj_key}"

    verify = Mock(side_effect=download_key)
    store = SimpleNamespace(download_key=verify, presign_download=presign_download)
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: store)
    return upstream, transport, verify


def _disable_file_runtime(monkeypatch):
    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(bus=None, config=SimpleNamespace(enabled=False), _started=False)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [True, False])
async def test_enterprise_download_takeover_and_reject_have_no_io(monkeypatch, rejected):
    from agent_gateway.channel_manager.web import enterprise_files
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected

    transport = Mock()
    monkeypatch.setattr(enterprise_files, "_obs_http_client", transport)
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )

    async def handler(event, ops, next_handler):
        assert "signature" not in repr(event.event_input)
        return Rejected("FORBIDDEN", "secret") if rejected else FileRead(b"owned")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/signed?signature=secret"})
    assert response.status_code == (403 if rejected else 200)
    if rejected:
        assert response.content == b'{"error":"obs_download_failed"}'
    else:
        assert response.content == b"owned"
    assert len(calls) == 1
    transport.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_enterprise_obs_range_head_and_close(monkeypatch, method):
    upstream, transport, verify = _obs_download(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(
        method=method, headers={"Range": "bytes=2-3"},
        params={"url": "http://obs/allowed?signature=secret", "session_id": "session"},
    )
    assert response.status_code == 206 and response.headers["content-range"] == "bytes 2-3/6"
    assert response.content == (b"cd" if method == "GET" else b"")
    assert transport.request.call_args.kwargs["headers"] == {"Range": "bytes=2-3"}
    assert upstream.read.call_count == (2 if method == "GET" else 0)
    upstream.close.assert_called_once()
    upstream.release_conn.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("changed", "allowed"), [
    ("http://obs/allowed/changed", True),
    ("downloads/scope/changed.txt", True),
    ("http://evil/foreign", False),
    ("downloads/other/file.txt", False),
])
async def test_enterprise_obs_changed_path_is_revalidated_not_options(monkeypatch, changed, allowed):
    upstream, transport, verify = _obs_download(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(
            event.event_input, path=changed,
        )))

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed/original"})
    assert response.status_code == (206 if allowed else 403)
    assert verify.call_count == 2
    assert verify.call_args_list[0].args[1] == verify.call_args_list[1].args[1]
    if allowed:
        assert transport.request.call_args.args[1] == "http://obs/allowed/downloads/scope/changed.txt"
        upstream.close.assert_called_once()
    else:
        transport.request.assert_not_called()


@pytest.mark.asyncio
async def test_enterprise_obs_source_replacement_closes_original(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    upstream, transport, verify = _obs_download(monkeypatch)

    async def handler(event, ops, next_handler):
        result = await next_handler(event)
        assert isinstance(result, FileRead)
        return FileRead(b"replacement")

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.content == b"replacement"
    upstream.read.assert_not_called()
    upstream.close.assert_called_once()
    upstream.release_conn.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_enterprise_obs_asgi_cancel_closes_owned_stream(monkeypatch):
    upstream, transport, verify = _obs_download(monkeypatch)
    _disable_file_runtime(monkeypatch)
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": "GET", "scheme": "http", "path": "/file-api/download",
        "raw_path": b"/file-api/download", "query_string": b"url=http%3A%2F%2Fobs%2Fallowed",
        "headers": [(b"x-group-id", b"g"), (b"x-bot-id", b"b"), (b"x-user-id", b"u")],
        "client": ("127.0.0.1", 1234), "server": ("gateway", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await app(scope, receive, send)
    upstream.read.assert_not_called()
    upstream.close.assert_called_once()
    upstream.release_conn.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_enterprise_obs_invalid_result_audits_failure(monkeypatch):
    """A rejected content/metadata shape must not leave a successful download audit."""
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.enterprise.capabilities.audit import audit_emit

    upstream, transport, verify = _obs_download(monkeypatch)
    audits = []
    monkeypatch.setattr(
        audit_emit, "emit_audit_ua",
        lambda **kwargs: audits.append(("success", kwargs)),
    )
    monkeypatch.setattr(
        audit_emit, "emit_audit_evt",
        lambda **kwargs: audits.append(("failure", kwargs)),
    )

    async def handler(event, ops, next_handler):
        return FileRead(b"owned", {"status_code": 99})

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.status_code == 502
    assert response.json() == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    assert [kind for kind, _ in audits] == ["failure"]
    assert audits[0][1]["MSG"] == "invalid_file_result"


@pytest.mark.asyncio
async def test_enterprise_obs_valid_result_still_audits_success(monkeypatch):
    from agent_gateway.enterprise.capabilities.audit import audit_emit

    upstream, transport, verify = _obs_download(monkeypatch)
    audits = []
    monkeypatch.setattr(
        audit_emit, "emit_audit_ua",
        lambda **kwargs: audits.append(("success", kwargs)),
    )
    monkeypatch.setattr(
        audit_emit, "emit_audit_evt",
        lambda **kwargs: audits.append(("failure", kwargs)),
    )

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.status_code == 206
    assert [kind for kind, _ in audits] == ["success"]

    audits.clear()

    async def sanitized_handler(event, ops, next_handler):
        from agent_gateway.extensions_v2.business_models import FileRead

        return FileRead(b"owned", {
            "headers": {"Content-Disposition": "attachment; filename*=UTF-8''bad%0Aname.txt"},
        })

    await _file_runtime(monkeypatch, sanitized_handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.status_code == 200
    assert audits[-1][0] == "success"
    assert audits[-1][1]["filename"] == "bad_name.txt"


@pytest.mark.asyncio
async def test_enterprise_obs_reentry_is_forbidden_and_opens_once(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    upstream, transport, verify = _obs_download(monkeypatch)
    results = []

    async def handler(event, ops, next_handler):
        for _ in range(2):
            results.append(await execute_operation(
                ops, "gateway.southbound_file",
                {"operation": "download", "path": event.event_input.path},
            ))
        return FileRead(b"independent")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.content == b"independent"
    assert len(calls) == 1 and transport.request.call_count == 1
    assert isinstance(results[0], FileRead)
    assert isinstance(results[1], Rejected) and results[1].code == "FORBIDDEN"
    assert upstream.close.call_count == 1 and transport.clear.call_count == 1


@pytest.mark.asyncio
async def test_enterprise_download_reentry_reraises_first_native_error(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    failure = RuntimeError("agent server unreachable")
    transport = Mock()
    transport.request.side_effect = failure
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )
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
    response = await _read_request(params={"url": "http://obs/allowed", "session_id": "session"})
    assert response.status_code == 200 and response.content == b"owned"
    assert len(calls) == 1
    assert len(errors) == 2 and errors[0] is errors[1]
    assert transport.request.call_count == 1


@pytest.mark.asyncio
async def test_no_handler_presigned_download_matches_baseline(monkeypatch):
    upstream, transport, _verify = _obs_download(monkeypatch)
    _disable_file_runtime(monkeypatch)
    response = await _read_request(
        headers={"Range": "bytes=2-3"},
        params={"url": "http://obs/allowed", "session_id": "session"},
    )
    assert response.status_code == 206
    assert response.content == b"cd"
    assert response.headers["content-range"] == "bytes 2-3/6"
    assert response.headers["content-length"] == "2"
    assert upstream.close.call_count == 1
    assert transport.clear.call_count == 1


@pytest.mark.asyncio
async def test_no_handler_presigned_download_errors_match_baseline(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    _disable_file_runtime(monkeypatch)
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )
    upstream = Mock(status=404, headers={})
    transport = Mock()
    transport.request.return_value = upstream
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.status_code == 404
    assert response.json() == {"error": "obs_download_failed"}
    upstream.close.assert_called_once()
    transport.clear.assert_called_once()

    upstream = Mock(status=200, headers={"x-amz-meta-session-id": "other"})
    transport = Mock()
    transport.request.return_value = upstream
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    mismatch = await _read_request(
        params={"url": "http://obs/allowed", "session_id": "session"},
    )
    assert mismatch.status_code == 403
    assert mismatch.json() == {"error": "download_context_mismatch"}
    upstream.close.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_no_handler_download_failure_matches_baseline(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    _disable_file_runtime(monkeypatch)
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )
    transport = Mock()
    transport.request.side_effect = RuntimeError("obs down")
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    failed = await _read_request(params={"url": "http://obs/allowed"})
    assert failed.status_code == 502
    assert failed.json() == {"error": "obs_download_failed"}


@pytest.mark.asyncio
async def test_enterprise_obs_non_success_file_read_audits_failure(monkeypatch):
    from agent_gateway.enterprise.capabilities.audit import audit_emit
    from agent_gateway.extensions_v2.business_models import FileRead

    _obs_download(monkeypatch)
    audits = []
    monkeypatch.setattr(audit_emit, "emit_audit_ua", lambda **kwargs: audits.append(("success", kwargs)))
    monkeypatch.setattr(audit_emit, "emit_audit_evt", lambda **kwargs: audits.append(("failure", kwargs)))

    async def handler(event, ops, next_handler):
        return FileRead(b"denied", {"status_code": 403})

    await _file_runtime(monkeypatch, handler)
    response = await _read_request(params={"url": "http://obs/allowed"})
    assert response.status_code == 403
    assert [kind for kind, _ in audits] == ["failure"]
    assert audits[0][1]["MSG"] == "download_failed_403"


@pytest.mark.asyncio
async def test_enterprise_obs_cancel_while_upstream_request_pending_clears_transport(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    _disable_file_runtime(monkeypatch)
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )
    transport = Mock()
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    real_to_thread = asyncio.to_thread

    async def interrupt_request(fn, *args, **kwargs):
        if fn is transport.request:
            raise asyncio.CancelledError()
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", interrupt_request)
    with pytest.raises(asyncio.CancelledError):
        await _read_request(params={"url": "http://obs/allowed"})
    transport.request.assert_not_called()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_enterprise_download_event_boundary_cancel_clears_transport(monkeypatch):
    upstream, transport, _verify = _obs_download(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    await _file_runtime(monkeypatch, handler)
    real_to_thread = asyncio.to_thread

    async def interrupt_request(fn, *args, **kwargs):
        if fn is transport.request:
            raise asyncio.CancelledError()
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", interrupt_request)
    with pytest.raises(asyncio.CancelledError):
        await _read_request(params={"url": "http://obs/allowed"})
    transport.request.assert_not_called()
    transport.clear.assert_called_once()
