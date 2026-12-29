# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for Runtime routing errors and reverse RPC affinity."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest
from e2a.models import E2AEnvelope

from agent_gateway.extensions.runtime_management_extension import runtime_routed_client as routed
from agent_gateway.southbound.contracts import TransportKind
from agent_gateway.southbound.control.interfaces import TargetRequest
from agent_gateway.southbound.control.runtime import (
    FatalRouteError,
    RetryableRouteError,
    RouteResult,
    RuntimeSessionRouteClient,
    RuntimeTargetControl,
    _error_from_response,
)


async def test_runtime_target_resolver_preserves_route_identity():
    client = AsyncMock()
    client.route.return_value = RouteResult("https://pod1:8080/sse", "pod-1", "r", "dep", "bind", 2)

    result = await RuntimeTargetControl(client).resolve_target(TargetRequest("s", "r", "g", "b", "u"))

    client.route.assert_awaited_once_with(session_id="s", request_id="r", group_id="g", bot_id="b", user_id="u")
    assert result.route_request_id == "r"
    assert result.target.transport is TransportKind.HTTP_SSE
    assert result.target.endpoint == "https://pod1:8080"
    assert result.target.instance_id == "pod-1"
    assert result.target.binding is not None
    assert result.target.binding.mtls_binding_epoch == 2


@pytest.mark.parametrize(
    ("status", "body", "expected_type", "expected_code"),
    [
        (429, {}, RetryableRouteError, "TRANSPORT"),
        (429, {"error_code": "TRANSPORT"}, RetryableRouteError, "TRANSPORT"),
        (429, {"error_code": "VALIDATION"}, FatalRouteError, "VALIDATION"),
        (429, {"error_code": "CONFIG_NOT_FOUND"}, FatalRouteError, "CONFIG_NOT_FOUND"),
        (429, {"error_code": "UNKNOWN"}, RetryableRouteError, "UNKNOWN"),
        (503, {}, RetryableRouteError, "TRANSPORT"),
        (400, {}, FatalRouteError, "VALIDATION"),
    ],
)
def test_route_error_preserves_explicit_business_codes(status, body, expected_type, expected_code):
    response = httpx.Response(status, headers={"Retry-After": "2"})
    error = _error_from_response(response, body)
    assert isinstance(error, expected_type)
    assert error.code == expected_code
    assert error.retry_after == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"not-json", b"{}"])
async def test_http_429_without_business_code_retries_route(body):
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, content=body, headers={"Retry-After": "0"})
        return httpx.Response(200, json={
            "ok": True, "rawdata": {"pod_id": "pod-1", "pod_sse_url": "http://pod1/sse"},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        route = RuntimeSessionRouteClient(http_client=http)
        client = routed.RuntimeRoutedAgentClient(route_client=route, http_client=AsyncMock())
        base_url, _ = await client._pod_router.lookup(TargetRequest(
            session_id="s1", group_id="g", bot_id="b", request_id="r", user_id="u",
        ))
    assert base_url == "http://pod1"
    assert len(requests) == 2
    assert [json.loads(request.content) for request in requests] == [
        {"type": "route", "metadata": {
            "session_id": "s1", "bot_id": "b",
            "request_id": "r", "user_id": "u", "extra": {"group_id": "g"},
        }, "rawdata": {}}
    ] * 2


def _reply(session_id, rpc_id=1):
    return E2AEnvelope(
        method="acp.tool_response",
        request_id="reply-1",
        session_id=session_id,
        params={"jsonrpc_id": rpc_id},
    )


def _client(monkeypatch):
    monkeypatch.setattr(routed, "authorize_agent", AsyncMock(return_value=None))
    http = AsyncMock()
    client = routed.RuntimeRoutedAgentClient(route_client=AsyncMock(), http_client=http)
    client._connected = True
    return client, http


@pytest.mark.asyncio
async def test_reverse_rpc_ambiguous_fallback_preserves_other_sessions(monkeypatch):
    client, http = _client(monkeypatch)
    origins = {("s1", "1"): "http://pod1", ("s2", "1"): "http://pod2"}
    for key, base in origins.items():
        client._rpc_origins.remember(key, base)
    with pytest.raises(RuntimeError, match="ambiguous"):
        await client.send_request(_reply("missing"))
    http.send_request.assert_not_awaited()
    assert {key: origin.base_url for key, origin in client._rpc_origins._entries.items()} == origins


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc_id", [0, 1])
async def test_reverse_rpc_exact_match_keeps_same_id_in_other_session(monkeypatch, rpc_id):
    client, http = _client(monkeypatch)
    client._rpc_origins.remember(("s1", str(rpc_id)), "http://pod1")
    client._rpc_origins.remember(("s2", str(rpc_id)), "http://pod2")
    envelope = _reply("s2", rpc_id)
    await client.send_request(envelope)
    http.send_request.assert_awaited_once_with(envelope, base_url="http://pod2", timeout=None)
    assert list(client._rpc_origins._entries) == [("s1", str(rpc_id))]


@pytest.mark.asyncio
async def test_reverse_rpc_unique_fallback_remains_compatible(monkeypatch):
    client, http = _client(monkeypatch)
    client._rpc_origins.remember(("synthetic-session", "1"), "http://pod1")
    envelope = _reply(None)
    await client.send_request(envelope)
    http.send_request.assert_awaited_once_with(envelope, base_url="http://pod1", timeout=None)
    assert client._rpc_origins._entries == {}


@pytest.mark.asyncio
async def test_reverse_rpc_missing_origin_does_not_send(monkeypatch):
    client, http = _client(monkeypatch)
    with pytest.raises(RuntimeError, match="unavailable"):
        await client.send_request(_reply("missing"))
    http.send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_session_request_protocol():
    requests = []

    def respond(request):
        requests.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/route"):
            rawdata = {
                "pod_id": "pod-1", "pod_sse_url": "http://pod1/sse",
                "mtls_deployment_id": "deployment", "mtls_binding_id": "binding",
                "mtls_binding_epoch": 3,
            }
        elif request.url.path.endswith("/touch"):
            rawdata = {"touched": True}
        else:
            rawdata = {"action": "rebound"}
        return httpx.Response(200, json={"ok": True, "rawdata": rawdata})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        route = RuntimeSessionRouteClient(http_client=http)
        result = await route.route(session_id="s", group_id="g", bot_id="b",
                                   request_id="r", user_id="u")
        assert (result.mtls_deployment_id, result.mtls_binding_id,
                result.mtls_binding_epoch) == ("deployment", "binding", 3)
        assert await route.touch(session_id="s", request_id="t")
        await route.rebind(from_session_id="s", to_session_id="new", request_id="x")
        await route.rebind(from_session_id="s", to_session_id=None, request_id="y")

    assert requests == [
        ("/api/session/route", {"type": "route", "metadata": {
            "session_id": "s", "bot_id": "b", "user_id": "u", "request_id": "r",
            "extra": {"group_id": "g"},
        }, "rawdata": {}}),
        ("/api/session/touch", {"type": "touch", "metadata": {
            "session_id": "s", "request_id": "t",
        }, "rawdata": {}}),
        ("/api/session/rebind", {"type": "rebind", "metadata": {
            "session_id": "s", "request_id": "x",
        }, "rawdata": {"to": "new"}}),
        ("/api/session/rebind", {"type": "rebind", "metadata": {
            "session_id": "s", "request_id": "y",
        }, "rawdata": {"to": ""}}),
    ]
