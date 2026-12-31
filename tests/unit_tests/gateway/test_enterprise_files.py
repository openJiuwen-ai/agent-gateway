import base64
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from agent_gateway.common.obs_files import AttachmentStore, object_prefix
from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes,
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


def _read_result_request(method: str = "GET"):
    from starlette.requests import Request

    return Request({"type": "http", "method": method, "headers": []})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("SERVICE_UNAVAILABLE", 503),
        ("GONE", 502),
        ("FORBIDDEN", 403),
        ("NOT_FOUND", 404),
        ("PAYLOAD_TOO_LARGE", 413),
        ("NOT_IMPLEMENTED", 501),
    ],
)
async def test_enterprise_read_result_rejected_status_mapping(code, status):
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_result
    from agent_gateway.extensions_v2.business_models import Rejected

    response = await _enterprise_read_result(_read_result_request(), Rejected(code, "secret"))
    assert response.status_code == status
    assert json.loads(response.body) == {"error": "file_read_rejected", "code": code}


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, {"content": b"owned"}, "owned", object()])
async def test_enterprise_read_result_rejects_foreign_results(result):
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_result

    response = await _enterprise_read_result(_read_result_request(), result)
    assert response.status_code == 502
    assert json.loads(response.body) == {"error": "invalid file result", "code": "INTERNAL_ERROR"}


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
    {"media_type": "text/plain\r\n"},
    {"headers": {"Content-Type": "\n"}},
])
async def test_enterprise_read_content_invalid_metadata_fails_closed(metadata):
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead

    response = await _enterprise_read_content(_read_result_request(), FileRead(b"owned", metadata))
    assert response.status_code == 502
    assert json.loads(response.body) == {"error": "invalid file result", "code": "INTERNAL_ERROR"}


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"headers": "invalid"},
    {"status_code": True},
    {"status_code": 600},
    {"media_type": 123},
    {"headers": {"Content-Disposition": "inline\r\nX-Injected: 1"}},
    {"headers": {"Content-Range": "bytes 5-2/6"}},
    {"headers": {"Content-Range": "bytes 0-4/5\n"}},
    {"headers": {"Content-Length": "5\r\n"}},
])
async def test_enterprise_read_content_invalid_metadata_closes_owned_stream(metadata):
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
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
    stream = wrap_stream(source)
    response = await _enterprise_read_content(
        _read_result_request(), FileRead(stream, metadata),
    )
    assert response.status_code == 502
    assert json.loads(response.body) == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    assert source.closed is True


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
    metadata, status, length, body,
):
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead

    content = b"" if metadata.get("status_code") == 416 else b"owned"
    response = await _enterprise_read_content(
        _read_result_request(), FileRead(content, metadata),
    )
    assert response.status_code == status
    if status == 502:
        assert json.loads(response.body) == {"error": "invalid file result", "code": "INTERNAL_ERROR"}
    else:
        assert response.headers.get("content-length") == length
        assert response.body == body


@pytest.mark.asyncio
async def test_enterprise_read_content_validates_and_filters_headers():
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead

    response = await _enterprise_read_content(
        _read_result_request(),
        FileRead(b"owned", {
            "status_code": 206,
            "headers": {
                "Content-Range": "bytes 0-4/5",
                "Content-Disposition": "inline",
                "Content-Security-Policy": "default-src * 'unsafe-inline'",
                "X-Injected": "1",
            },
        }),
    )
    assert response.status_code == 206
    assert response.headers["content-range"] == "bytes 0-4/5"
    assert response.headers["content-disposition"] == "inline"
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "x-injected" not in response.headers
    assert response.body == b"owned"


@pytest.mark.asyncio
async def test_enterprise_read_content_head_and_unsatisfiable_semantics():
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead

    head = await _enterprise_read_content(
        _read_result_request("HEAD"), FileRead(b"owned", {"headers": {"Content-Length": "5"}}),
    )
    assert head.status_code == 200
    assert head.headers["content-length"] == "5"
    assert head.body == b""

    empty_head = await _enterprise_read_content(_read_result_request("HEAD"), FileRead(b""))
    assert empty_head.headers["content-length"] == "0"

    unsatisfiable = await _enterprise_read_content(
        _read_result_request(), FileRead(b"", {"status_code": 416}),
    )
    assert unsatisfiable.status_code == 416
    assert unsatisfiable.headers["content-length"] == "0"


@pytest.mark.asyncio
async def test_enterprise_read_content_stream_lifecycle():
    from agent_gateway.channel_manager.web.enterprise_files import (
        _EnterpriseFileResponse,
        _enterprise_read_content,
    )
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    async def source():
        yield b"owned"

    stream = wrap_stream(source())
    response = await _enterprise_read_content(
        _read_result_request(),
        FileRead(stream, {"headers": {"Content-Length": "99"}}),
    )
    assert isinstance(response, _EnterpriseFileResponse)
    assert "content-length" not in response.headers
    chunks = [chunk async for chunk in response.body_iterator]
    assert chunks == [b"owned"]
    assert stream._closed is True


@pytest.mark.asyncio
async def test_enterprise_read_content_trusted_stream_length():
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    async def source():
        yield b"owned"

    response = await _enterprise_read_content(
        _read_result_request(), FileRead(wrap_stream(source())),
        trusted_stream_length="5",
    )
    assert response.status_code == 200
    assert response.headers["content-length"] == "5"
    await response.body_iterator.aclose()

    stream = wrap_stream(source())
    rejected = await _enterprise_read_content(
        _read_result_request(),
        FileRead(stream, {"headers": {"Content-Length": "5"}}),
        trusted_stream_length="6",
    )
    assert rejected.status_code == 502
    assert stream._closed is True

    bad_length = wrap_stream(source())
    invalid = await _enterprise_read_content(
        _read_result_request(), FileRead(bad_length), trusted_stream_length="5x",
    )
    assert invalid.status_code == 502
    assert bad_length._closed is True


@pytest.mark.asyncio
async def test_enterprise_read_content_416_body_and_close_failure():
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    response = await _enterprise_read_content(
        _read_result_request(),
        FileRead(b"detail", {"status_code": 416}),
    )
    assert response.status_code == 416
    assert response.headers["content-length"] == "6"
    assert response.body == b"detail"

    class FailingCloseSource:
        def __aiter__(self):
            async def generate():
                yield b"owned"

            return generate()

        async def aclose(self):
            raise RuntimeError("close failed")

    stream = wrap_stream(FailingCloseSource())
    closed = await _enterprise_read_content(
        _read_result_request(), FileRead(stream, {"status_code": 416}),
    )
    assert closed.status_code == 416
    assert closed.headers["content-length"] == "0"
    assert closed.body == b""

    failed = await _enterprise_read_content(
        _read_result_request(), FileRead(wrap_stream(FailingCloseSource()), {"headers": "invalid"}),
    )
    assert failed.status_code == 502

    head = await _enterprise_read_content(
        _read_result_request("HEAD"), FileRead(wrap_stream(FailingCloseSource())),
    )
    assert head.status_code == 200


@pytest.mark.asyncio
async def test_enterprise_read_content_head_stream_length_semantics():
    from agent_gateway.channel_manager.web.enterprise_files import _enterprise_read_content
    from agent_gateway.extensions_v2.business_models import FileRead
    from agent_gateway.extensions_v2.business_streams import wrap_stream

    async def source():
        yield b"owned"

    head = await _enterprise_read_content(
        _read_result_request("HEAD"),
        FileRead(wrap_stream(source()), {"headers": {"Content-Length": "5"}}),
        trusted_stream_length="5",
    )
    assert head.status_code == 200
    assert head.headers["content-length"] == "5"
    assert head.body == b""

    untrusted_stream = wrap_stream(source())
    untrusted = await _enterprise_read_content(
        _read_result_request("HEAD"),
        FileRead(untrusted_stream, {"headers": {"Content-Length": "5"}}),
    )
    assert untrusted.status_code == 200
    assert "content-length" not in untrusted.headers
    assert untrusted_stream._closed is True

    mismatch_stream = wrap_stream(source())
    mismatch = await _enterprise_read_content(
        _read_result_request("HEAD"),
        FileRead(mismatch_stream, {"headers": {"Content-Length": "5"}}),
        trusted_stream_length="6",
    )
    assert mismatch.status_code == 502
    assert mismatch_stream._closed is True

    bad_bytes = await _enterprise_read_content(
        _read_result_request("HEAD"),
        FileRead(b"owned", {"headers": {"Content-Length": "6"}}),
    )
    assert bad_bytes.status_code == 502

    empty_with_length = await _enterprise_read_content(
        _read_result_request("HEAD"),
        FileRead(b"", {"headers": {"Content-Length": "5"}}),
    )
    assert empty_with_length.status_code == 200
    assert empty_with_length.headers["content-length"] == "5"


@pytest.mark.asyncio
async def test_enterprise_file_response_call_closes_stream_and_swallows_close_error():
    from agent_gateway.channel_manager.web.enterprise_files import _EnterpriseFileResponse

    class FailingCloseIterator:
        def __init__(self):
            self._done = False
            self.closed = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._done:
                raise StopAsyncIteration
            self._done = True
            return b"owned"

        async def aclose(self):
            self.closed = True
            raise RuntimeError("close failed")

    stream = FailingCloseIterator()
    response = _EnterpriseFileResponse(stream)
    disconnected = asyncio.Event()
    messages = []
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": "GET", "scheme": "http", "path": "/",
        "raw_path": b"/", "root_path": "", "query_string": b"", "headers": [],
        "server": ("test", 80), "client": ("test", 1234),
    }

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            disconnected.set()

    await response(scope, receive, send)
    assert b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    ) == b"owned"
    assert stream.closed is True
