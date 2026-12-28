import base64
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from agent_gateway.common.obs_files import AttachmentStore, object_prefix
from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes
)



def _verified_download_token(**extra) -> str:
    payload = {
        "kind": "verified_asset_v1",
        "sid": "sess-1",
        "path": "/sealed/export.zip",
        "asset_id": "asset-1",
        "size": 12,
        "digest": "abc",
        "exp": 4_000_000_000,
    }
    payload.update(extra)
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{encoded}.sig"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("../中文.txt", "中文.txt"),
        ("file:with|bad*chars?.md", "file_with_bad_chars_.md"),
        ("CON.md", "upload"),
        ("", "upload"),
        ("evil\u202egnp.md", "evilgnp.md"),
    ],
)
async def test_upload_uses_routing_scope_without_identity_service(monkeypatch, filename, expected):
    app = FastAPI()
    monkeypatch.delenv("GATEWAY_IDENTITY_HTTP_URL", raising=False)

    captured = []

    def upload(*args):
        captured.append(args)
        return {"url": "http://obs/signed", "name": args[1], "size": len(args[0])}

    monkeypatch.setattr(
        AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload)
    )
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        response = await client.post(
            "/file-api/upload-obs",
            headers={
                "X-Group-Id": "g",
                "X-Bot-Id": "b",
                "X-User-Id": "u",
            },
            json={
                "filename": filename,
                "content_base64": base64.b64encode(b"hello").decode(),
            },
        )
        assert response.json()["ok"]
        assert captured == [(b"hello", expected, object_prefix("g", "b", "u"))]
        invalid = await client.post(
            "/file-api/upload-obs", json={"content_base64": "!"}
        )
        assert invalid.status_code == 400


@pytest.mark.asyncio
async def test_upload_requires_routing_identity():
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        assert (await client.post("/file-api/upload-obs", json={})).status_code == 400


@pytest.mark.parametrize(
    "url",
    [
        "http://other/bucket/uploads/x/a",
        "http://obs/other/uploads/x/a",
        "http://obs/bucket/uploads/y/a",
        "http://obs/bucket/uploads/x/../a",
        "http://obs/bucket/uploads/x/%2e%2e/a",
        "http://obs/bucket/uploads/x/a#fragment",
    ],
)
def test_import_rejects_unconfigured_or_cross_scope_urls(url):
    store = AttachmentStore(None, "bucket", "http://obs")
    with pytest.raises(ValueError):
        store.read(url, "uploads/x/")


@pytest.mark.parametrize(
    "scope",
    ["own", "user", "group", "bot", "bucket", "origin", "download", "traversal"],
)
@pytest.mark.asyncio
async def test_upload_cleanup_is_restricted_to_routed_temporary_scope(
    monkeypatch, scope
):
    app = FastAPI()

    sdk = Mock()
    store = AttachmentStore(sdk, "bucket", "http://obs")
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: store)
    prefix = object_prefix("g", "b", "u")
    key = f"{prefix}{'a' * 32}/中文.txt"
    url = f"http://obs/bucket/{key}?signature=test"
    if scope in {"user", "group", "bot"}:
        triple = {"group": "g", "bot": "b", "user": "u"}
        triple[scope] = "other"
        url = url.replace(
            prefix, object_prefix(triple["group"], triple["bot"], triple["user"])
        )
    elif scope == "bucket":
        url = url.replace("/bucket/", "/other/")
    elif scope == "origin":
        url = url.replace("http://obs/", "http://other/")
    elif scope == "download":
        url = url.replace("uploads/", "downloads/")
    elif scope == "traversal":
        url = url.replace("中文.txt", "%2e%2e/中文.txt")
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://gateway"
    ) as client:
        response = await client.request(
            "DELETE", "/file-api/upload-obs", json={"url": url},
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
        )
    assert response.status_code == (200 if scope == "own" else 400)
    if scope == "own":
        sdk.remove_object.assert_called_once_with("bucket", key)
    else:
        sdk.remove_object.assert_not_called()


@pytest.mark.asyncio
async def test_cleanup_requires_routing_identity():
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://gateway"
    ) as client:
        assert (
            await client.request("DELETE", "/file-api/upload-obs", json={})
        ).status_code == 400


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


async def _file_request(method="POST", payload=None):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.request(
            method, "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json=payload if payload is not None else {
                "filename": "original.txt", "content_base64": base64.b64encode(b"hello").decode(),
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_file_handler_takeover_has_no_store_effect(monkeypatch, method):
    from agent_gateway.extensions_v2.business_models import FileMutation, FileWritten

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        if method == "POST":
            return FileWritten("owned.txt", {"name": "owned.txt", "size": 9, "url": "owned"})
        return FileMutation(event.event_input.path, "delete")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request(method, {"url": "http://obs/bucket/owned"} if method == "DELETE" else None)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    if method == "POST":
        assert response.json() == {"ok": True, "name": "owned.txt", "size": 9, "url": "owned"}
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_next_rewrites_final_upload_and_cannot_change_prefix(monkeypatch):
    upload = Mock(return_value={"url": "signed", "name": "changed.txt", "size": 7})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, path="../changed.txt", content=b"changed")
        result = await next_handler(replace(event, event_input=value))
        assert await next_handler(replace(event, event_input=value)) == result
        return result

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert response.json()["name"] == "changed.txt"
    upload.assert_called_once_with(b"changed", "changed.txt", object_prefix("g", "b", "u"))
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [None, ["invalid"], {"url": b"bytes"}])
async def test_file_upload_invalid_metadata_fails_closed(monkeypatch, metadata):
    from agent_gateway.extensions_v2.business_models import FileWritten

    async def handler(event, ops, next_handler):
        return FileWritten("owned.txt", metadata)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "invalid_upload_result"}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_rejected_delete_never_removes_and_hides_message(monkeypatch):
    from agent_gateway.extensions_v2.business_models import Rejected

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return Rejected("FORBIDDEN", "OBS_SECRET_KEY=not-for-response")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("DELETE", {"url": "http://obs/bucket/upload"})
    assert response.status_code == 403
    assert "OBS_SECRET_KEY" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_ops_reentry_reuses_first_native_result(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileMutation, FileWritten
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    upload = Mock(side_effect=lambda data, name, prefix: {"name": name, "size": len(data), "url": name})
    remove = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload, remove_upload=remove))
    results = []

    async def handler(event, ops, next_handler):
        results.append(await execute_operation(
            ops, "gateway.southbound_file",
            {"operation": "write", "path": "one.txt", "content": b"one"},
        ))
        results.append(await execute_operation(
            ops, "gateway.southbound_file",
            {"operation": "write", "path": "two.txt", "content": b"two"},
        ))
        return results[-1]

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert response.json()["name"] == "one.txt"
    assert upload.call_args_list == [((b"one", "one.txt", object_prefix("g", "b", "u")), {})]
    assert isinstance(results[0], FileWritten) and results[0] is results[1]
    assert len(calls) == 1

    results.clear()

    async def delete_handler(event, ops, next_handler):
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "delete", "path": "one"},
        ))
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "delete", "path": "two"},
        ))
        return results[-1]

    calls = await _file_runtime(monkeypatch, delete_handler)
    assert (await _file_request("DELETE", {"url": "original"})).status_code == 200
    assert remove.call_args_list == [(("one", object_prefix("g", "b", "u")), {})]
    assert isinstance(results[0], FileMutation) and results[0] is results[1]
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method,changes", [
    ("POST", {"operation": "delete"}),
    ("POST", {"content": "not bytes"}),
    ("POST", {"path": 123}),
    ("POST", {"content": b""}),
    ("DELETE", {"operation": "write"}),
    ("DELETE", {"path": 123}),
])
async def test_file_native_revalidates_final_input(monkeypatch, method, changes):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, **changes)))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request(method, {"url": "original"} if method == "DELETE" else None)
    assert response.status_code == 400
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_delete_next_cannot_cross_tenant_scope(monkeypatch):
    sdk = Mock()
    store = AttachmentStore(sdk, "bucket", "http://obs")
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: store)
    foreign = f"http://obs/bucket/{object_prefix('g', 'b', 'other')}{'a' * 32}/x.txt"

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(
            event.event_input, path=foreign, options={"prefix": object_prefix("g", "b", "other")},
        )))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request("DELETE", {"url": "original"})
    assert response.status_code == 400
    sdk.remove_object.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_file_wrong_typed_result_fails_closed(monkeypatch, method):
    from agent_gateway.extensions_v2.business_models import FileRead

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return FileRead(b"not a mutation")

    await _file_runtime(monkeypatch, handler)
    response = await _file_request(method, {"url": "original"} if method == "DELETE" else None)
    assert response.status_code == 502
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_next_cannot_replace_verified_context(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        changed = replace(event.event_input.context, principal_id="other", tenant_id="other")
        return await next_handler(replace(event, event_input=replace(event.event_input, context=changed)))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 403
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_file_store_failure_never_exposes_details(monkeypatch, method):
    factory = Mock(side_effect=RuntimeError("OBS_SECRET_KEY=must-not-leak"))
    monkeypatch.setattr(AttachmentStore, "from_env", factory)
    response = await _file_request(method, {"url": "original"} if method == "DELETE" else None)
    assert response.status_code == 503
    assert "must-not-leak" not in response.text
    factory.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
@pytest.mark.parametrize("code,status,error", [
    ("INVALID_ARGUMENT", 400, "invalid_upload"),
    ("INTERNAL_ERROR", 502, "upload_failed"),
    ("GONE", 502, "upload_failed"),
    ("SERVICE_UNAVAILABLE", 503, "object_store_unavailable"),
    ("FORBIDDEN", 403, "forbidden_upload"),
])
async def test_file_rejected_codes_do_not_mask_server_failures(monkeypatch, method, code, status, error):
    """Only INVALID_ARGUMENT is a client input error; internal failures stay 502."""
    from agent_gateway.extensions_v2.business_models import Rejected

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return Rejected(code, "OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request(method, {"url": "http://obs/bucket/upload"} if method == "DELETE" else None)
    assert response.status_code == status
    assert response.json() == {"ok": False, "error": error}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_file_handler_crash_is_not_reported_as_invalid_upload(monkeypatch, method):
    """A crashing extension handler yields INTERNAL_ERROR and must map to 502."""
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        raise RuntimeError("OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request(method, {"url": "http://obs/bucket/upload"} if method == "DELETE" else None)
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "upload_failed"}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_body_and_final_content_limits_stay_enforced(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)
    monkeypatch.setattr(enterprise_files, "MAX_FILE_BYTES", 8)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, content=b"x" * 9)))

    calls = await _file_runtime(monkeypatch, handler)
    assert (await _file_request()).status_code == 400
    assert len(calls) == 1
    assert (await _file_request(payload={"content_base64": "x" * 9000})).status_code == 413
    assert (await _file_request("DELETE", {"url": "x" * 17000})).status_code == 400
    assert len(calls) == 1
    factory.assert_not_called()


async def _read_request(route="raw-file", method="GET", headers=None, params=None):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace(channel_id="web", agent_client=object()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        return await client.request(
            method, f"/file-api/{route}",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u", **(headers or {})},
            params=params or {"path": "uploads/original.txt", "session_id": "session"},
        )


def _read_rpc(monkeypatch):
    from unittest.mock import AsyncMock
    from agent_gateway.routing import e2a_proxy

    async def read(**kwargs):
        options = kwargs["params"]
        data = b"abcdef"[options["offset"]:options["offset"] + options["limit"]]
        return True, {"data_base64": base64.b64encode(data).decode(), "offset": options["offset"],
                      "chunk_size": len(data), "size": 6, "name": "file.txt", "mime_type": "text/plain", "eof": False}

    rpc = AsyncMock(side_effect=read)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
    return rpc


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["raw-file", "download"])
@pytest.mark.parametrize("rejected", [True, False])
async def test_enterprise_read_takeover_and_reject_have_no_io(monkeypatch, route, rejected):
    from agent_gateway.channel_manager.web import enterprise_files
    from agent_gateway.extensions_v2.business_models import FileRead, Rejected

    rpc = _read_rpc(monkeypatch)
    transport = Mock()
    monkeypatch.setattr(enterprise_files, "_obs_http_client", transport)
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"))

    async def handler(event, ops, next_handler):
        assert "signature" not in repr(event.event_input)
        return Rejected("FORBIDDEN", "secret") if rejected else FileRead(b"owned")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request(route, params={"url": "http://obs/signed?signature=secret"} if route == "download" else None)
    assert response.status_code == (403 if rejected else 200)
    if rejected:
        if route == "download":
            assert response.content == b'{"error":"obs_download_failed"}'
        else:
            assert response.content == b'{"error":"upload read failed","code":"FORBIDDEN"}'
    else:
        assert response.content == b"owned"
    assert len(calls) == 1
    rpc.assert_not_called()
    transport.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    None,
    ["invalid"],
    {"headers": "invalid"},
    {"status_code": "invalid"},
    {"status_code": True},
    {"status_code": 99},
    {"status_code": 100},
    {"status_code": 101},
    {"status_code": 199},
    {"status_code": 600},
    {"media_type": 123},
])
async def test_enterprise_read_invalid_metadata_fails_closed(monkeypatch, metadata):
    from agent_gateway.extensions_v2.business_models import FileRead

    async def handler(event, ops, next_handler):
        return FileRead(b"owned", metadata)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 502
    assert response.json() == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"headers": "invalid"},
    {"status_code": True},
    {"status_code": 600},
    {"media_type": 123},
])
async def test_enterprise_read_invalid_metadata_closes_owned_stream(monkeypatch, metadata):
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    streams = []

    async def source():
        yield b"owned"

    async def handler(event, ops, next_handler):
        stream = wrap_stream(source())
        streams.append(stream)
        return FileRead(stream, metadata)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 502
    assert response.json() == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    assert len(calls) == 1
    assert [stream._closed for stream in streams] == [True]


@pytest.mark.asyncio
async def test_enterprise_read_stream_removes_unverified_content_length(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    async def source():
        yield b"owned"

    async def handler(event, ops, next_handler):
        return FileRead(wrap_stream(source()), {"headers": {"Content-Length": "99"}})

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 200
    assert response.content == b"owned"
    assert "content-length" not in response.headers


@pytest.mark.asyncio
async def test_enterprise_read_accepts_valid_content_range(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    async def handler(event, ops, next_handler):
        return FileRead(b"owned", {
            "status_code": 206,
            "headers": {"Content-Range": "bytes 0-4/5", "Content-Disposition": "inline"},
        })

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 0-4/5"
    assert response.content == b"owned"


@pytest.mark.asyncio
async def test_enterprise_read_csp_cannot_be_relaxed(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    async def handler(event, ops, next_handler):
        return FileRead(b"owned", {"headers": {
            "Content-Security-Policy": "default-src * 'unsafe-inline'",
            "Content-Disposition": "inline",
        }})

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"options": "invalid"},
    {"path": 123},
    {"options": {"range": 123}},
])
async def test_enterprise_raw_native_revalidates_rewritten_input(monkeypatch, changes):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, **changes)))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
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
async def test_enterprise_read_rejected_codes_follow_baseline_mapping(monkeypatch, code, status):
    from agent_gateway.extensions_v2.business_models import Rejected

    async def handler(event, ops, next_handler):
        return Rejected(code, "rejected")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == status
    assert response.json() == {"error": "upload read failed", "code": code}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_enterprise_raw_unsatisfiable_range_keeps_416(monkeypatch):
    rpc = _read_rpc(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file", headers={"Range": "bytes=99-"})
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


def _obs_download(monkeypatch, status=206):
    from agent_gateway.channel_manager.web import enterprise_files

    upstream = Mock(status=status, headers={"Content-Length": "2", "Content-Range": "bytes 2-3/6", "x-amz-meta-session-id": "session"})
    upstream.read.side_effect = [b"cd", b""]
    transport = Mock()
    transport.request.return_value = upstream
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    key = "downloads/scope/file.txt"
    verify = Mock(side_effect=lambda url, tenant: key if url.startswith("http://obs/allowed") else (_ for _ in ()).throw(ValueError()))
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(download_key=verify))
    return upstream, transport, verify


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_enterprise_obs_range_head_and_close(monkeypatch, method):
    upstream, transport, verify = _obs_download(monkeypatch)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("download", method, headers={"Range": "bytes=2-3"},
                                   params={"url": "http://obs/allowed?signature=secret", "session_id": "session"})
    assert response.status_code == 206 and response.headers["content-range"] == "bytes 2-3/6"
    assert response.content == (b"cd" if method == "GET" else b"")
    assert transport.request.call_args.kwargs["headers"] == {"Range": "bytes=2-3"}
    assert upstream.read.call_count == (2 if method == "GET" else 0)
    upstream.close.assert_called_once()
    upstream.release_conn.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_enterprise_obs_changed_path_is_revalidated_not_options(monkeypatch, allowed):
    upstream, transport, verify = _obs_download(monkeypatch)
    changed = "http://obs/allowed/changed" if allowed else "http://evil/foreign"

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(
            event.event_input, path=changed,
        )))

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("download", params={"url": "http://obs/allowed/original"})
    assert response.status_code == (206 if allowed else 403)
    assert verify.call_count == 2
    assert verify.call_args_list[0].args[1] == verify.call_args_list[1].args[1]
    if allowed:
        assert transport.request.call_args.args[1] == changed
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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
    assert response.content == b"replacement"
    upstream.read.assert_not_called()
    upstream.close.assert_called_once()
    upstream.release_conn.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_enterprise_obs_asgi_cancel_closes_owned_stream(monkeypatch):
    import asyncio

    upstream, transport, verify = _obs_download(monkeypatch)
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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
    assert response.status_code == 206
    assert [kind for kind, _ in audits] == ["success"]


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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
    assert response.content == b"independent"
    assert len(calls) == 1 and transport.request.call_count == 1
    assert isinstance(results[0], FileRead)
    assert isinstance(results[1], Rejected) and results[1].code == "FORBIDDEN"
    assert upstream.close.call_count == 1 and transport.clear.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["raw-file", "download"])
async def test_enterprise_read_reentry_reraises_first_native_error(monkeypatch, route):
    from unittest.mock import AsyncMock
    from agent_gateway.channel_manager.web import enterprise_files
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_runtime import execute_operation
    from agent_gateway.routing import e2a_proxy

    failure = RuntimeError("agent server unreachable")
    rpc = AsyncMock(side_effect=failure)
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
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
    response = await _read_request(
        route, params={"url": "http://obs/allowed", "session_id": "session"} if route == "download" else None,
    )
    assert response.status_code == 200 and response.content == b"owned"
    assert len(calls) == 1
    assert len(errors) == 2 and errors[0] is errors[1]
    assert rpc.await_count == (1 if route == "raw-file" else 0)
    assert transport.request.call_count == (1 if route == "download" else 0)


@pytest.mark.asyncio
async def test_download_token_uses_verified_branch(monkeypatch):
    app = FastAPI()
    channel = SimpleNamespace(channel_id="web", agent_client=None)
    calls = []

    async def fake_verified(
        request, ch, uid, token, token_payload, *, routing_identity=None
    ):
        calls.append(
            {
                "uid": uid,
                "token": token,
                "kind": token_payload.get("kind"),
                "identity": routing_identity,
                "channel": ch,
            }
        )
        return JSONResponse({"ok": True, "via": "verified"})

    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.enterprise_files.serve_verified_download",
        fake_verified,
    )
    register_enterprise_file_routes(app, channel)
    token = _verified_download_token()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        response = await client.get(
            f"/file-api/download?token={token}&user_id=u1",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u1"},
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "via": "verified"}
    assert len(calls) == 1
    assert calls[0]["uid"] == "u1"
    assert calls[0]["token"] == token
    assert calls[0]["kind"] == "verified_asset_v1"
    assert calls[0]["channel"] is channel
    assert calls[0]["identity"]["user_id"] == "u1"


@pytest.mark.asyncio
async def test_download_rejects_non_verified_or_empty_token():
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace(channel_id="web"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        missing = await client.get("/file-api/download")
        assert missing.status_code == 400
        assert missing.json()["error"] == "invalid_download_url"

        bad = await client.get("/file-api/download?token=not-a-token&user_id=u1")
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_download_token"

        path_kind = _verified_download_token(kind="path_v1")
        wrong_kind = await client.get(
            f"/file-api/download?token={path_kind}&user_id=u1"
        )
        assert wrong_kind.status_code == 400
        assert wrong_kind.json()["error"] == "invalid_download_token"

        no_uid = await client.get(
            f"/file-api/download?token={_verified_download_token()}"
        )
        assert no_uid.status_code == 400
        assert no_uid.json()["error"] == "routing_identity_required"

        only_user = await client.get(
            f"/file-api/download?token={_verified_download_token()}&user_id=u1"
        )
        assert only_user.status_code == 400
        assert only_user.json()["error"] == "routing_identity_required"


@pytest.mark.asyncio
async def test_download_url_still_uses_presigned_branch(monkeypatch):
    app = FastAPI()
    calls = []

    async def fake_presigned(request, url, identity):
        calls.append({"url": url, "identity": identity})
        return JSONResponse({"ok": True, "via": "obs"})

    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.enterprise_files.serve_presigned_download",
        fake_presigned,
    )
    register_enterprise_file_routes(app, SimpleNamespace(channel_id="web"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        response = await client.get(
            "/file-api/download?url=http://obs/bucket/uploads/x/a",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "via": "obs"}
    assert calls == [
        {
            "url": "http://obs/bucket/uploads/x/a",
            "identity": {"group_id": "g", "bot_id": "b", "user_id": "u"},
        }
    ]


@pytest.mark.asyncio
async def test_download_token_preferred_over_url(monkeypatch):
    app = FastAPI()
    channel = SimpleNamespace(channel_id="web", agent_client=None)
    verified_calls = []
    presigned_calls = []

    async def fake_verified(
        request, ch, uid, token, token_payload, *, routing_identity=None
    ):
        verified_calls.append(
            {
                "uid": uid,
                "token": token,
                "kind": token_payload.get("kind"),
                "identity": routing_identity,
            }
        )
        return JSONResponse({"ok": True, "via": "verified"})

    async def fake_presigned(request, url, identity):
        presigned_calls.append({"url": url, "identity": identity})
        return JSONResponse({"ok": True, "via": "obs"})

    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.enterprise_files.serve_verified_download",
        fake_verified,
    )
    monkeypatch.setattr(
        "agent_gateway.channel_manager.web.enterprise_files.serve_presigned_download",
        fake_presigned,
    )
    register_enterprise_file_routes(app, channel)
    token = _verified_download_token()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        response = await client.get(
            f"/file-api/download?token={token}"
            "&url=http://obs/bucket/uploads/x/a&user_id=u1",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u1"},
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "via": "verified"}
    assert len(verified_calls) == 1
    assert verified_calls[0]["token"] == token
    assert verified_calls[0]["kind"] == "verified_asset_v1"
    assert verified_calls[0]["identity"]["user_id"] == "u1"
    assert presigned_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["reject", "raise"])
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_file_committed_side_effect_survives_post_native_handler_failure(
    monkeypatch, failure, method,
):
    from agent_gateway.enterprise.capabilities.audit import audit_emit
    from agent_gateway.extensions_v2.business_models import Rejected

    upload = Mock(return_value={"url": "signed", "name": "original.txt", "size": 5})
    remove = Mock()
    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(upload=upload, remove_upload=remove),
    )
    audits = []
    monkeypatch.setattr(audit_emit, "emit_audit_ua", lambda **kwargs: audits.append(("success", kwargs)))
    monkeypatch.setattr(audit_emit, "emit_audit_evt", lambda **kwargs: audits.append(("failure", kwargs)))

    async def handler(event, ops, next_handler):
        await next_handler(event)
        if failure == "reject":
            return Rejected("INTERNAL_ERROR", "post-processing failed")
        raise RuntimeError("post-processing failed")

    await _file_runtime(monkeypatch, handler)
    response = await _file_request(
        method, {"url": "http://obs/bucket/uploads/x/a"} if method == "DELETE" else None,
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    if method == "POST":
        upload.assert_called_once()
        assert audits and audits[-1][0] == "success"
    else:
        remove.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
@pytest.mark.parametrize("options", ["invalid", {"permissions": "public-read"}])
async def test_file_mutation_options_reject_invalid_values(monkeypatch, method, options):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, options=options)
        return await next_handler(replace(event, event_input=value))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request(
        method, {"url": "http://obs/bucket/uploads/x/a"} if method == "DELETE" else None,
    )
    assert response.status_code == 400
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata,status,length,body", [
    ({"headers": {"Content-Length": "99"}}, 502, None, None),
    ({"headers": {"Content-Length": "1"}}, 502, None, None),
    ({"headers": {"Content-Length": "abc"}}, 502, None, None),
    ({"headers": {"Content-Length": "5"}}, 200, "5", b"owned"),
    ({"status_code": 204, "headers": {"Content-Length": "5"}}, 204, None, b""),
    ({"status_code": 204}, 204, None, b""),
    ({"status_code": 304, "headers": {"Content-Length": "5"}}, 304, None, b""),
    ({"status_code": 416, "headers": {"Content-Length": "0"}}, 416, "0", b""),
    ({"status_code": float("inf")}, 502, None, None),
    ({"status_code": 200.0}, 502, None, None),
    ({"status_code": 10 ** 30}, 502, None, None),
])
async def test_enterprise_read_content_length_and_status_semantics(
    monkeypatch, metadata, status, length, body,
):
    from agent_gateway.extensions_v2.business_models import FileRead

    content = b"" if metadata.get("status_code") == 416 else b"owned"

    async def handler(event, ops, next_handler):
        return FileRead(content, metadata)

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == status
    if status == 502:
        assert response.json() == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    else:
        assert response.headers.get("content-length") == length
        assert response.content == body


@pytest.mark.asyncio
async def test_file_upload_audit_uses_final_written_name(monkeypatch):
    from agent_gateway.enterprise.capabilities.audit import audit_emit

    upload = Mock(return_value={"url": "signed", "name": "changed.txt", "size": 7})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))
    audits = []
    monkeypatch.setattr(audit_emit, "emit_audit_ua", lambda **kwargs: audits.append(("success", kwargs)))
    monkeypatch.setattr(audit_emit, "emit_audit_evt", lambda **kwargs: audits.append(("failure", kwargs)))

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, path="../changed.txt", content=b"changed")
        return await next_handler(replace(event, event_input=value))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert upload.call_args.args[1] == "changed.txt"
    assert audits[-1][0] == "success"
    assert audits[-1][1]["filename"] == "changed.txt"


def _disable_file_runtime(monkeypatch):
    from agent_gateway.extensions_v2 import assembly

    runtime = SimpleNamespace(bus=None, config=SimpleNamespace(enabled=False), _started=False)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)


@pytest.mark.asyncio
async def test_no_handler_raw_file_matches_baseline(monkeypatch):
    rpc = _read_rpc(monkeypatch)
    _disable_file_runtime(monkeypatch)
    response = await _read_request("raw-file", headers={"Range": "bytes=2-3"})
    assert response.status_code == 206
    assert response.content == b"cd"
    assert response.headers["content-range"] == "bytes 2-3/6"
    assert response.headers["content-length"] == "2"
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["cache-control"] == "no-store"
    assert rpc.await_count == 2


@pytest.mark.asyncio
async def test_no_handler_presigned_download_matches_baseline(monkeypatch):
    upstream, transport, _verify = _obs_download(monkeypatch)
    _disable_file_runtime(monkeypatch)
    response = await _read_request(
        "download", headers={"Range": "bytes=2-3"},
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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
    assert response.status_code == 404
    assert response.json() == {"error": "obs_download_failed"}
    upstream.close.assert_called_once()
    transport.clear.assert_called_once()

    upstream = Mock(status=200, headers={"x-amz-meta-session-id": "other"})
    transport = Mock()
    transport.request.return_value = upstream
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    mismatch = await _read_request(
        "download", params={"url": "http://obs/allowed", "session_id": "session"},
    )
    assert mismatch.status_code == 403
    assert mismatch.json() == {"error": "download_context_mismatch"}
    upstream.close.assert_called_once()
    transport.clear.assert_called_once()


@pytest.mark.asyncio
async def test_no_handler_download_failures_match_baseline(monkeypatch):
    from unittest.mock import AsyncMock
    from agent_gateway.channel_manager.web import enterprise_files
    from agent_gateway.routing import e2a_proxy

    _disable_file_runtime(monkeypatch)
    rpc = AsyncMock(return_value=(False, {"code": "NOT_FOUND"}))
    monkeypatch.setattr(e2a_proxy, "fetch_agent_unary", rpc)
    response = await _read_request("raw-file")
    assert response.status_code == 404
    assert response.json() == {"error": "upload read failed", "code": "NOT_FOUND"}
    assert rpc.await_count == 1

    monkeypatch.setattr(
        AttachmentStore, "from_env",
        lambda: SimpleNamespace(download_key=lambda url, tenant: "downloads/scope/file.txt"),
    )
    transport = Mock()
    transport.request.side_effect = RuntimeError("obs down")
    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: transport)
    failed = await _read_request("download", params={"url": "http://obs/allowed"})
    assert failed.status_code == 502
    assert failed.json() == {"error": "obs_download_failed"}


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"media_type": "text/plain\r\nX-Injected: 1"},
    {"media_type": "text/plain\x00"},
    {"headers": {"Content-Disposition": "inline\r\nX-Injected: 1"}},
    {"headers": {"Content-Range": "bytes 5-2/6"}},
    {"headers": {"Content-Range": "bytes 0-4/5\n"}},
    {"headers": {"Content-Length": "5\r\n"}},
])
async def test_enterprise_read_rejects_invalid_headers_and_closes_stream(monkeypatch, metadata):
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    class Source:
        def __init__(self):
            self.closed = False

        def __aiter__(self):
            async def generate():
                yield b"owned"

            return generate()

        async def aclose(self):
            self.closed = True

    source = Source()

    async def handler(event, ops, next_handler):
        return FileRead(wrap_stream(source), metadata)

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 502
    assert response.json() == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    assert source.closed is True


@pytest.mark.asyncio
async def test_enterprise_read_filters_non_whitelisted_headers(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    async def handler(event, ops, next_handler):
        return FileRead(b"owned", {"headers": {"X-Injected": "1", "Content-Type": "text/plain"}})

    await _file_runtime(monkeypatch, handler)
    response = await _read_request("raw-file")
    assert response.status_code == 200
    assert "x-injected" not in response.headers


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
    response = await _read_request("download", params={"url": "http://obs/allowed"})
    assert response.status_code == 403
    assert [kind for kind, _ in audits] == ["failure"]
    assert audits[0][1]["MSG"] == "download_failed_403"


@pytest.mark.asyncio
async def test_enterprise_obs_cancel_while_upstream_request_pending_clears_transport(monkeypatch):
    import asyncio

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
        await _read_request("download", params={"url": "http://obs/allowed"})
    transport.request.assert_not_called()
    transport.clear.assert_called_once()
