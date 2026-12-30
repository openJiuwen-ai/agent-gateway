# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for AgentServer WebUI resource HTTP serving and size limits."""

from __future__ import annotations

import asyncio
import base64
import json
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



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "media_type", "size", "oversized_envelope"),
    (
        ("molstar.js", "text/javascript; charset=utf-8", 3_962_863, False),
        ("near-limit.js", "text/javascript; charset=utf-8", MAX_STATIC_RESOURCE_BYTES - 1, False),
        ("exact-limit.js", "text/javascript; charset=utf-8", MAX_STATIC_RESOURCE_BYTES, False),
        ("exact-limit.css", "text/css; charset=utf-8", MAX_STATIC_RESOURCE_BYTES, False),
        ("envelope.js", "text/javascript; charset=utf-8", MAX_STATIC_RESOURCE_BYTES, True),
    ),
)
async def test_static_assets_across_serialized_websocket_send_budget(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    media_type: str,
    size: int,
    oversized_envelope: bool,
) -> None:
    """Exercise E2A encoding and the real Gateway WebSocket request/receive path.

    AgentServer lives in jiuwenswarm, which Gateway must not import. The peer
    below applies the shared send budget in the same way as AgentServer.
    """
    from e2a.agent_models import AgentResponse
    from e2a.wire_codec import encode_agent_response_for_wire

    from agent_gateway.common.ws_limits import (
        AGENT_WS_MAX_MESSAGE_BYTES,
        AGENT_WS_SEND_BUDGET_BYTES,
    )
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    monkeypatch.delenv("AGENT_GATEWAY_WEBUI_MAX_STATIC_RESOURCE_BYTES", raising=False)
    content = b"/" + b"+" * (size - 1)
    records: list[tuple[int, bool]] = []

    class Peer:
        def __init__(self) -> None:
            self.incoming: asyncio.Queue[str] = asyncio.Queue()

        async def send(self, raw: str) -> None:
            request = json.loads(raw)
            request_id = request["request_id"]
            wire = encode_agent_response_for_wire(
                AgentResponse(
                    request_id=request_id,
                    channel_id="web",
                    ok=True,
                    payload={
                        "data": base64.b64encode(content).decode("ascii"),
                        "media_type": media_type,
                        "static_asset": True,
                    },
                ),
                response_id=request_id,
            )
            wire["session_id"] = "s1"
            if oversized_envelope:
                wire["metadata"] = {"padding": "中" * (AGENT_WS_SEND_BUDGET_BYTES // 3)}
            serialized = json.dumps(wire, ensure_ascii=False)
            actual_bytes = len(serialized.encode("utf-8"))
            accepted = actual_bytes <= AGENT_WS_SEND_BUDGET_BYTES
            records.append((actual_bytes, accepted))
            if not accepted:
                serialized = json.dumps(
                    encode_agent_response_for_wire(
                        AgentResponse(
                            request_id=request_id,
                            channel_id="web",
                            ok=False,
                            payload={
                                "error": "AgentServer response exceeds WebSocket send budget",
                                "code": "response_too_large",
                            },
                        ),
                        response_id=request_id,
                    ),
                    ensure_ascii=False,
                )
            self.incoming.put_nowait(serialized)

        async def recv(self) -> str:
            return await self.incoming.get()

        async def close(self) -> None:
            pass

    client = WebSocketAgentServerClient()
    client._ws = Peer()
    client._server_ready = True
    client._running = True
    client._receiver_task = asyncio.create_task(client._message_receiver_loop())
    try:
        app = FastAPI()
        webui_resource_http.attach_webui_resource_routes(app, SimpleNamespace(agent_client=client))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as http:
            response = await asyncio.wait_for(http.get(_resource_url(path)), timeout=15)
        assert len(records) == 1
        actual_bytes, accepted = records[0]
        assert AGENT_WS_SEND_BUDGET_BYTES < AGENT_WS_MAX_MESSAGE_BYTES
        if oversized_envelope:
            assert not accepted
            assert response.status_code == 503
        else:
            assert accepted, f"encoded response is {actual_bytes} bytes"
            assert response.status_code == 200
            assert response.content == content
            assert response.headers["content-type"] == media_type
    finally:
        await client.disconnect()
