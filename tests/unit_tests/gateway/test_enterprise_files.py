import base64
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
