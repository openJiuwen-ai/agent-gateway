# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for AgentServer WebUI resource HTTP serving and size limits."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.web import webui_resource_http
from agent_gateway.common.webui_resources import (
    MAX_RESOURCE_BYTES,
    MAX_STATIC_RESOURCE_BYTES,
    MAX_STATIC_RESOURCE_BYTES_ENV,
    RESOURCE_PREFIX,
    encode_resource_route,
)

_RESOURCE_ID = "A" * 43
_ROUTE = encode_resource_route("u1", "s1", "")


def _resource_url(path: str) -> str:
    return f"{RESOURCE_PREFIX}/{_ROUTE}/{_RESOURCE_ID}/{path}"


def _build_app() -> FastAPI:
    app = FastAPI()
    webui_resource_http.attach_webui_resource_routes(app, SimpleNamespace(agent_client=object()))
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "media_type", "size"),
    (
        ("molstar.js", "text/javascript; charset=utf-8", 3_962_863),
        ("bundle.js", "text/javascript; charset=utf-8", 4 * 1024 * 1024),
        ("exact-limit.js", "text/javascript; charset=utf-8", MAX_STATIC_RESOURCE_BYTES),
        ("styles.css", "text/css; charset=utf-8", 4 * 1024 * 1024),
    ),
)
async def test_static_large_js_and_css_assets_are_served_with_security_headers(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    media_type: str,
    size: int,
) -> None:
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    payload_bytes = b"/*" + b"a" * (size - 4) + b"*/"
    encoded = base64.b64encode(payload_bytes).decode("ascii")
    fetch_mock = AsyncMock(
        return_value=(True, {"data": encoded, "media_type": media_type, "static_asset": True})
    )
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = _build_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(_resource_url(path))
        assert response.status_code == 200
        assert len(response.content) == size
        assert response.content == payload_bytes
        assert response.headers["content-type"] == media_type
        assert response.headers["content-length"] == str(size)
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["access-control-allow-origin"] == "*"
        assert "allow-same-origin" not in response.headers["content-security-policy"]

        head = await client.head(_resource_url(path))
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == str(size)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "media_type", "static_asset", "size"),
    (
        # Static JS/CSS exceeding static cap by 1 byte -> 502
        ("too-big.js", "text/javascript; charset=utf-8", True, MAX_STATIC_RESOURCE_BYTES + 1),
        ("too-big.css", "text/css; charset=utf-8", True, MAX_STATIC_RESOURCE_BYTES + 1),
        # Dynamic JS/CSS exceeding 1 MiB by 1 byte -> 502
        ("dynamic.js", "text/javascript; charset=utf-8", False, MAX_RESOURCE_BYTES + 1),
        ("dynamic.css", "text/css; charset=utf-8", False, MAX_RESOURCE_BYTES + 1),
        # Non-JS/CSS static asset exceeding 1 MiB by 1 byte -> 502
        ("page.html", "text/html; charset=utf-8", True, MAX_RESOURCE_BYTES + 1),
        ("image.png", "image/png", True, MAX_RESOURCE_BYTES + 1),
        # Spoofed media_type on .js path -> capped at 1 MiB -> 502
        ("spoofed.js", "image/png", True, MAX_RESOURCE_BYTES + 1),
    ),
)
async def test_oversized_responses_return_502(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    media_type: str,
    static_asset: bool,
    size: int,
) -> None:
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    encoded = base64.b64encode(b"x" * size).decode("ascii")
    fetch_mock = AsyncMock(
        return_value=(True, {"data": encoded, "media_type": media_type, "static_asset": static_asset})
    )
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = _build_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(_resource_url(path))
        assert response.status_code == 502
        assert response.headers["access-control-allow-origin"] == "*"


@pytest.mark.asyncio
async def test_resource_too_large_error_returns_413_with_sanitized_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reason = "WebUI resource 'molstar.js' exceeds the 5 MiB limit (6,291,456 bytes > 5,242,880 bytes)."
    fetch_mock = AsyncMock(return_value=(False, {"code": "RESOURCE_TOO_LARGE", "error": reason}))
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = _build_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(_resource_url("molstar.js"))
        assert response.status_code == 413
        assert response.text == reason
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
        assert response.headers["access-control-allow-origin"] == "*"

        head = await client.head(_resource_url("molstar.js"))
        assert head.status_code == 413
        assert head.content == b""


@pytest.mark.asyncio
async def test_resource_too_large_strips_url_leakage(monkeypatch: pytest.MonkeyPatch) -> None:
    leaky = f"Failed at {RESOURCE_PREFIX}/{_ROUTE}/{_RESOURCE_ID}/molstar.js"
    fetch_mock = AsyncMock(return_value=(False, {"code": "RESOURCE_TOO_LARGE", "error": leaky}))
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = _build_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(_resource_url("molstar.js"))
        assert response.status_code == 413
        assert response.text == "WebUI resource exceeds size limit"
        assert _RESOURCE_ID not in response.text


@pytest.mark.asyncio
async def test_invalid_route_and_traversal_paths_return_404_without_e2a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetch_mock = AsyncMock()
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = _build_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for bad_url in (
            f"{RESOURCE_PREFIX}/bad-route/{_RESOURCE_ID}/molstar.js",
            f"{RESOURCE_PREFIX}/{_ROUTE}/short/molstar.js",
            f"{RESOURCE_PREFIX}/{_ROUTE}/{_RESOURCE_ID}/%2e%2e/secret.js",
            f"{RESOURCE_PREFIX}/{_ROUTE}/{_RESOURCE_ID}/script.txt",
        ):
            response = await client.get(bad_url)
            assert response.status_code == 404
            assert response.headers["access-control-allow-origin"] == "*"
    assert fetch_mock.await_count == 0
